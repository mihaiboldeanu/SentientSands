import json
import logging
import threading
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from config import (
    ANIMAL_RACES,
    LIVE_CONTEXT_MAX_NONCANON,
    LIVE_CONTEXT_STALE_DAYS,
    NONE_VALUE,
    UNKNOWN,
)
from services.chat_history_service import load_character_profile
from services.domain_records import resolve_job_source
from services.utils import (
    first_meaningful_value,
    is_meaningful_value,
    meaningful_id,
    normalize_profile_lookup,
)
from services.utils import (
    numeric_id as _extract_numeric_id,
)
from services.world_state_service import get_lifecycle, is_canon_character

# Serial-aware live state is shared by request handlers.
LIVE_CONTEXT_LOCK = threading.RLock()


def clear_live_contexts(live_contexts: dict[str, Any]) -> None:
    if isinstance(live_contexts, dict):
        with LIVE_CONTEXT_LOCK:
            live_contexts.clear()


def is_animal_entity(name="", race=""):
    haystacks = [str(name or "").lower(), str(race or "").lower()]
    return any(keyword.lower() in haystack for keyword in ANIMAL_RACES for haystack in haystacks)


def can_join_group_interaction(name="", race=""):
    return not is_animal_entity(name, race)


def context_numeric_id(source):
    return next(
        (
            value
            for key in ("serial", "id", "storage_id")
            if (value := _extract_numeric_id((source or {}).get(key)))
        ),
        None,
    )


def parse_context_data(context) -> dict[str, Any]:
    def _normalize_job_aliases(data: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(data or {})
        job = resolve_job_source(
            normalized.get("job", NONE_VALUE),
            normalized.get("role", NONE_VALUE),
            normalized.get("title", NONE_VALUE),
        )
        if is_meaningful_value(job):
            normalized["job"] = job
        normalized.pop("role", None)
        normalized.pop("title", None)
        return normalized

    if isinstance(context, dict):
        return _normalize_job_aliases(context)
    if isinstance(context, str) and context.strip().startswith("{"):
        try:
            parsed = json.loads(context)
            return _normalize_job_aliases(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _touch_live_context_metadata(
    name: str,
    entry: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = normalize_profile_lookup(name)[0]
    for source in (entry, {"day": current_day}):
        if not isinstance(source, dict):
            continue
        day = source.get("day")
        if day in (None, ""):
            continue
        try:
            entry["_last_seen_day"] = int(day)
            break
        except Exception:
            continue
    entry["_last_seen_at"] = time.monotonic()

    if is_canon_character(clean_name, canon_characters):
        entry["_pinned_canon"] = True
        explicit_state = first_meaningful_value(entry.get("character_state"))
        if explicit_state:
            entry["character_state"] = explicit_state
        else:
            lifecycle_state = (
                str((get_lifecycle(world_state or {}, clean_name) or {}).get("state", "") or "")
                .strip()
                .lower()
            )
            entry["character_state"] = (
                lifecycle_state if lifecycle_state and lifecycle_state != "unknown" else "alive"
            )
    elif "character_state" in entry:
        entry["character_state"] = str(entry.get("character_state", "") or "").strip().lower()
    return entry


def build_live_context_key(
    name: Any, source: dict[str, Any] | None = None, *, id: Any = None
) -> str:
    clean_name = normalize_profile_lookup(name)[0]
    numeric_id = _extract_numeric_id(id if id not in (None, "") else context_numeric_id(source))
    return f"{clean_name}|{numeric_id}" if clean_name and numeric_id else clean_name


def lookup_live_context(
    live_contexts: dict[str, dict[str, Any]] | None,
    name: Any,
    *,
    id: Any = None,
) -> dict[str, Any]:
    if not isinstance(live_contexts, dict):
        return {}

    with LIVE_CONTEXT_LOCK:
        clean_name, clean_id = normalize_profile_lookup(name, id)
        numeric_id = _extract_numeric_id(clean_id)
        if clean_name and numeric_id:
            exact = live_contexts.get(build_live_context_key(clean_name, id=numeric_id))
            if isinstance(exact, dict):
                return deepcopy(exact)

        if numeric_id:
            for value in live_contexts.values():
                if not isinstance(value, dict):
                    continue
                entry_id = context_numeric_id(value)
                if entry_id == numeric_id:
                    return deepcopy(value)

        if numeric_id:
            return {}

        clean_name_lower = clean_name.lower()
        matches = [
            value
            for key, value in live_contexts.items()
            if normalize_profile_lookup(key)[0].lower() == clean_name_lower
            and isinstance(value, dict)
        ]
        return deepcopy(matches[0]) if len(matches) == 1 else {}


def upsert_live_context(
    live_contexts: dict[str, dict[str, Any]],
    name: Any,
    source: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = normalize_profile_lookup(name)[0]
    if not clean_name:
        return {}

    with LIVE_CONTEXT_LOCK:
        storage_key = build_live_context_key(clean_name, source)
        numeric_id = context_numeric_id(source)
        existing = lookup_live_context(live_contexts, clean_name, id=numeric_id)
        merged = {**existing, **source, "name": clean_name}
        if numeric_id:
            merged.update(id=numeric_id, storage_id=numeric_id)
        # A rename keeps the instance, so retire its previous name key.
        for key, value in list(live_contexts.items()):
            if numeric_id and key != storage_key and context_numeric_id(value) == numeric_id:
                live_contexts.pop(key, None)
        merged = _touch_live_context_metadata(
            clean_name,
            merged,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )
        live_contexts[storage_key] = merged
        return merged


def prune_live_contexts(
    live_contexts: dict[str, dict[str, Any]],
    *,
    current_day: int | None = None,
    canon_characters=None,
    protected_names=None,
) -> int:
    if not isinstance(live_contexts, dict) or not live_contexts:
        return 0

    with LIVE_CONTEXT_LOCK:
        protected = {normalize_profile_lookup(name)[0] for name in (protected_names or []) if name}
        removed = 0
        eligible_noncanon = []
        stale_keys = []

        for key, value in list(live_contexts.items()):
            clean_name = normalize_profile_lookup(key)[0]
            if clean_name in protected:
                continue
            if bool((value or {}).get("_pinned_canon")) or is_canon_character(
                clean_name, canon_characters
            ):
                continue

            last_seen_day = value.get("_last_seen_day")
            if current_day is not None and isinstance(last_seen_day, int):
                if current_day - last_seen_day >= LIVE_CONTEXT_STALE_DAYS:
                    stale_keys.append(key)
                    continue

            eligible_noncanon.append((float(value.get("_last_seen_at", 0.0) or 0.0), key))

        for key in stale_keys:
            if live_contexts.pop(key, None) is not None:
                removed += 1

        overflow = len(eligible_noncanon) - LIVE_CONTEXT_MAX_NONCANON
        if overflow > 0:
            for _, key in sorted(eligible_noncanon, key=lambda item: item[0])[:overflow]:
                if live_contexts.pop(key, None) is not None:
                    removed += 1
        return removed


def _copy_context_fields(target: dict[str, Any], source: dict[str, Any]) -> None:
    if not isinstance(target, dict) or not isinstance(source, dict):
        return

    job = resolve_job_source(
        source.get("job", NONE_VALUE),
        source.get("role", NONE_VALUE),
        source.get("title", NONE_VALUE),
    )
    if is_meaningful_value(job):
        target["job"] = job

    for key in (
        "race",
        "faction",
        "gender",
        "origin_faction",
        "original_generic_role",
        "memories",
        "is_trader",
        "in_shop",
        "money",
        "current_goal",
        "character_state",
    ):
        value = source.get(key)
        if value not in (None, "", []):
            target[key] = value


def register_nearby_live_contexts(
    live_contexts: dict[str, dict[str, Any]],
    nearby: list[dict[str, Any]],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> None:
    for npc in nearby:
        if not isinstance(npc, dict):
            continue
        name = npc.get("name")
        raw_sid = context_numeric_id(npc)
        sid = meaningful_id(raw_sid) if raw_sid else ""
        if not name:
            continue

        entry = {
            "id": f"{name}|{sid}" if sid else name,
            "race": npc.get("race", UNKNOWN),
            "faction": npc.get("faction", UNKNOWN),
            "gender": npc.get("gender", UNKNOWN),
            "nearby": [x for x in nearby if x.get("name") != name],
            "player_dist": npc.get("dist", 999.0),
        }
        if sid:
            entry["storage_id"] = sid
        _copy_context_fields(entry, npc)
        upsert_live_context(
            live_contexts,
            name,
            entry,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )


def register_primary_live_context(
    live_contexts: dict[str, dict[str, Any]],
    *,
    primary_npc: str,
    context: Any,
    primary_id: Any,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> None:
    if not primary_npc or not context:
        return

    ctx = parse_context_data(context)
    if not ctx:
        return
    numeric_id = _extract_numeric_id(primary_id) or context_numeric_id(ctx)
    if numeric_id:
        ctx.update(id=numeric_id, storage_id=numeric_id)
    if "dist" in ctx:
        ctx["player_dist"] = ctx["dist"]
    upsert_live_context(
        live_contexts,
        primary_npc,
        ctx,
        current_day=current_day,
        canon_characters=canon_characters,
        world_state=world_state,
    )


@dataclass
class ChatParticipants:
    live_ctx: dict[str, Any]
    listeners: list[str]
    npcs: list[str]
    rich_profile_names: set[str]
    get_local_context_and_id: Any
    char_datas: dict[str, dict[str, Any]]


def _build_local_context_getter(
    *,
    primary_npc: str,
    context: Any,
    primary_id: Any,
    nearby_data: list[dict[str, Any]],
    live_contexts: dict[str, dict[str, Any]],
):
    def get_local_context_and_id(target_name):
        if target_name == primary_npc:
            return context, primary_id
        clean_name, target_id = normalize_profile_lookup(target_name)
        for npc in nearby_data:
            sid = context_numeric_id(npc)
            if (target_id and sid == str(target_id)) or npc.get("name") == target_name:
                return npc, sid
        cached = lookup_live_context(live_contexts, clean_name, id=target_id)
        return cached, context_numeric_id(cached)

    return get_local_context_and_id


def _build_listeners(server, primary_npc, player_name, mode, nearby_data):
    _, talk_radius, yell_radius = server.get_config_radii()
    npcs_in_radius = []
    for npc in nearby_data:
        name = npc.get("name")
        if not name or name == player_name or name == primary_npc:
            continue
        if not can_join_group_interaction(name, npc.get("race", "")):
            continue

        try:
            dist = float(npc.get("dist", 999.0))
        except (TypeError, ValueError):
            continue
        if mode == "whisper":
            continue
        if mode == "talk" and dist <= talk_radius:
            npcs_in_radius.append(name)
        elif mode == "yell" and dist <= yell_radius:
            npcs_in_radius.append(name)

    if nearby_data and mode == "yell":
        logging.info(f"NEARBY_DATA: {[(n.get('name'), n.get('id')) for n in nearby_data[:5]]}")
        logging.info(f"NPCS_IN_RADIUS: {npcs_in_radius}")

    listeners = []
    for listener in [primary_npc] + npcs_in_radius:
        clean_listener = listener
        if clean_listener.isdigit():
            logging.warning(
                f"Numeric ID found as listener name: {clean_listener} - this should be a name!"
            )
        if clean_listener not in listeners:
            listeners.append(clean_listener)
    npcs = listeners if mode == "yell" else [primary_npc]
    logging.info(f"BUILT_LISTENERS: mode={mode}, listeners={listeners}, npcs={npcs}")
    return listeners, npcs


def _load_listener_profiles(
    server,
    listeners,
    primary_npc,
    primary_id,
    get_local_context_and_id,
    rich_profile_names,
    request_id=None,
):
    char_datas = {}
    for name in listeners:
        load_character_profile(
            server,
            char_datas,
            name,
            get_local_context_and_id,
            allow_generation=name in rich_profile_names,
            id=primary_id if name == primary_npc else None,
            request_id=request_id,
        )
    return char_datas


def prepare_chat_participants(server, request):
    current_day = (server.PLAYER_CONTEXT or {}).get("day")
    with server.STATE_LOCK:
        if request.nearby_data:
            register_nearby_live_contexts(
                server.LIVE_CONTEXTS,
                request.nearby_data,
                current_day=current_day,
                canon_characters=server.CANON_CHARACTERS,
                world_state=server.WORLD_STATE,
            )

        register_primary_live_context(
            server.LIVE_CONTEXTS,
            primary_npc=request.primary_npc,
            context=request.context,
            primary_id=request.primary_id,
            current_day=current_day,
            canon_characters=server.CANON_CHARACTERS,
            world_state=server.WORLD_STATE,
        )
        protected_names = [request.primary_npc] + [
            npc.get("name")
            for npc in request.nearby_data
            if isinstance(npc, dict) and npc.get("name")
        ]
        prune_live_contexts(
            server.LIVE_CONTEXTS,
            current_day=current_day,
            canon_characters=server.CANON_CHARACTERS,
            protected_names=protected_names,
        )

    live_ctx = lookup_live_context(server.LIVE_CONTEXTS, request.primary_npc, id=request.primary_id)
    primary_id = request.primary_id or live_ctx.get("storage_id") or live_ctx.get("id")
    listeners, npcs = _build_listeners(
        server,
        request.primary_npc,
        request.player_name,
        request.mode,
        request.nearby_data,
    )
    get_local_context_and_id = _build_local_context_getter(
        primary_npc=request.primary_npc,
        context=request.context,
        primary_id=primary_id,
        nearby_data=request.nearby_data,
        live_contexts=server.LIVE_CONTEXTS,
    )

    if request.mode == "yell":
        rich_profile_names = set()
        preload_names = listeners
    else:
        rich_profile_names = {request.primary_npc}
        preload_names = [request.primary_npc]

    char_datas = _load_listener_profiles(
        server,
        preload_names,
        request.primary_npc,
        primary_id,
        get_local_context_and_id,
        rich_profile_names,
        request_id=request.request_id,
    )
    return ChatParticipants(
        live_ctx=live_ctx,
        listeners=listeners,
        npcs=npcs,
        rich_profile_names=rich_profile_names,
        get_local_context_and_id=get_local_context_and_id,
        char_datas=char_datas,
    )
