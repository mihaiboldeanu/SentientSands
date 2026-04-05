import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

from config import LIVE_CONTEXT_CONFIG
from services.profile_identity_service import (
    build_character_profile_path,
    resolve_existing_storage_id,
)
from services.world_state_service import get_character_lifecycle_state, is_canon_character

LIVE_CONTEXT_MAX_NONCANON = max(1, int(LIVE_CONTEXT_CONFIG.get("max_noncanon_entries", 400)))
LIVE_CONTEXT_STALE_DAYS = max(1, int(LIVE_CONTEXT_CONFIG.get("stale_after_game_days", 2)))


@dataclass(frozen=True)
class ProfileLookup:
    name: str
    context: Any = ""
    storage_id: str = ""
    char_id: Any = None


class CharacterDataCache:
    def __init__(self, server):
        self.server = server
        self._cache: dict[tuple[str, str, str, bool], dict[str, Any]] = {}

    def get(self, lookup: ProfileLookup, skip_generate: bool = False) -> dict[str, Any]:
        key = (
            lookup.name,
            str(lookup.context or ""),
            str(lookup.char_id or ""),
            skip_generate,
        )
        if key not in self._cache:
            self._cache[key] = self.server.get_character_data(
                lookup.name,
                context=lookup.context,
                char_id=lookup.char_id,
                skip_generate=skip_generate,
            )
        return self._cache[key]


def _clean_live_context_name(name: Any) -> str:
    return str(name or "").split("|")[0].strip()


def _resolve_current_day(*sources) -> int | None:
    for source in sources:
        if not isinstance(source, dict):
            continue
        day = source.get("day")
        if day in (None, ""):
            continue
        try:
            return int(day)
        except Exception:
            continue
    return None


def _meaningful_character_state(value: Any) -> str:
    state = str(value or "").strip().lower()
    if state in {"", "unknown", "normal"}:
        return ""
    return state


def _resolve_live_character_state(
    name: str,
    entry: dict[str, Any],
    *,
    canon_characters=None,
    world_state=None,
) -> str:
    explicit_state = _meaningful_character_state(entry.get("character_state"))
    if explicit_state:
        return explicit_state
    if not is_canon_character(name, canon_characters):
        return str(entry.get("character_state", "") or "").strip().lower()

    lifecycle = get_character_lifecycle_state(world_state or {}, name) or {}
    lifecycle_state = str(lifecycle.get("state", "") or "").strip().lower()
    if lifecycle_state and lifecycle_state != "unknown":
        return lifecycle_state
    return "alive"


def _touch_live_context_metadata(
    name: str,
    entry: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = _clean_live_context_name(name)
    day = _resolve_current_day(entry, {"day": current_day})
    if day is not None:
        entry["_last_seen_day"] = day
    entry["_last_seen_at"] = time.monotonic()

    if is_canon_character(clean_name, canon_characters):
        entry["_pinned_canon"] = True
        entry["character_state"] = _resolve_live_character_state(
            clean_name,
            entry,
            canon_characters=canon_characters,
            world_state=world_state,
        )
    return entry


def upsert_live_context(
    live_contexts: dict[str, dict[str, Any]],
    name: Any,
    source: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = _clean_live_context_name(name)
    if not clean_name:
        return {}

    existing = live_contexts.get(clean_name, {})
    merged = dict(existing if isinstance(existing, dict) else {})
    if isinstance(source, dict):
        merged.update(source)
    merged = _touch_live_context_metadata(
        clean_name,
        merged,
        current_day=current_day,
        canon_characters=canon_characters,
        world_state=world_state,
    )
    live_contexts[clean_name] = merged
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

    protected = {_clean_live_context_name(name) for name in (protected_names or []) if name}
    removed = 0
    eligible_noncanon = []
    stale_keys = []

    for key, value in list(live_contexts.items()):
        clean_name = _clean_live_context_name(key)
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


def copy_context_fields(target: dict[str, Any], source: dict[str, Any]) -> None:
    if not isinstance(target, dict) or not isinstance(source, dict):
        return

    field_map = {
        "race": "race",
        "faction": "faction",
        "gender": "gender",
        "origin_faction": "origin_faction",
        "job": "job",
        "original_generic_role": "original_generic_role",
        "memories": "memories",
        "is_trader": "is_trader",
        "in_shop": "in_shop",
        "money": "money",
        "current_goal": "current_goal",
        "role": "role",
        "title": "title",
        "character_state": "character_state",
    }
    for src_key, dst_key in field_map.items():
        value = source.get(src_key)
        if value not in (None, "", []):
            target[dst_key] = value


def parse_profile_context(raw_context: Any) -> dict[str, Any]:
    if isinstance(raw_context, dict):
        return dict(raw_context)
    if isinstance(raw_context, str) and raw_context:
        try:
            parsed = json.loads(raw_context)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            logging.warning("Failed to decode profile context")
    return {}


def build_profile_seed_context(
    lookup: ProfileLookup,
    *,
    live_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ctx_dict = parse_profile_context(lookup.context)
    storage_id = lookup.storage_id or lookup.name

    if not ctx_dict:
        live = live_context or {}
        ctx_dict = {
            "name": lookup.name,
            "race": live.get("race", "Unknown"),
            "gender": live.get("gender", "Unknown"),
            "faction": live.get("faction", "Unknown"),
            "storage_id": storage_id,
        }
    else:
        ctx_dict["storage_id"] = storage_id
        ctx_dict.setdefault("name", lookup.name)

    if lookup.char_id and "id" not in ctx_dict:
        ctx_dict["id"] = lookup.char_id

    return ctx_dict


def profile_exists(characters_dir: str, storage_id: Any) -> bool:
    return os.path.exists(build_character_profile_path(characters_dir, storage_id))


def profile_exists_for_lookup(characters_dir: str, name: Any, char_id: Any = None) -> bool:
    resolved = resolve_existing_storage_id(characters_dir, name, char_id)
    return os.path.exists(build_character_profile_path(characters_dir, resolved))


def register_nearby_live_contexts(
    live_contexts: dict[str, dict[str, Any]],
    nearby: list[dict[str, Any]],
    *,
    primary_npc: str,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> None:
    for npc in nearby:
        name = npc.get("name")
        sid = npc.get("storage_id") or npc.get("id")
        if not name:
            continue

        entry = {
            "id": f"{name}|{sid}" if sid else name,
            "race": npc.get("race", "Unknown"),
            "faction": npc.get("faction", "Unknown"),
            "gender": npc.get("gender", "Unknown"),
            "nearby": [x for x in nearby if x.get("name") != name],
            "player_dist": npc.get("dist", 999.0),
        }
        copy_context_fields(entry, npc)
        merged = upsert_live_context(
            live_contexts,
            name,
            entry,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )
        if name == primary_npc:
            merged["id"] = f"{name}|{sid}" if sid else name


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

    try:
        ctx_dict = parse_profile_context(context)
        if not ctx_dict:
            return

        target = {
            "id": primary_id if primary_id else (ctx_dict.get("id") or primary_npc),
        }
        if ctx_dict.get("storage_id"):
            target["storage_id"] = ctx_dict.get("storage_id")
        if ctx_dict.get("race"):
            target["race"] = ctx_dict.get("race")
        if ctx_dict.get("faction"):
            target["faction"] = ctx_dict.get("faction")
        if ctx_dict.get("origin_faction"):
            target["origin_faction"] = ctx_dict.get("origin_faction")
        if "nearby" in ctx_dict:
            target["nearby"] = ctx_dict["nearby"]
        if "dist" in ctx_dict:
            target["player_dist"] = ctx_dict["dist"]
        copy_context_fields(target, ctx_dict)
        upsert_live_context(
            live_contexts,
            primary_npc,
            target,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )
    except Exception as exc:
        logging.error(f"Error registering primary context: {exc}")


def build_local_context_getter(
    *,
    primary_npc: str,
    context: Any,
    primary_id: Any,
    nearby_data: list[dict[str, Any]],
    live_contexts: dict[str, dict[str, Any]],
):
    def get_local_context_and_id(target_name):
        clean_target = target_name.split("|")[0] if "|" in target_name else target_name
        if clean_target == primary_npc:
            return context, primary_id

        for npc in nearby_data:
            npc_name = npc.get("name", "")
            clean_name = npc_name.split("|")[0] if "|" in npc_name else npc_name
            if clean_name == clean_target:
                return json.dumps(npc), (npc.get("storage_id") or npc.get("id"))

        if clean_target in live_contexts:
            cached = live_contexts[clean_target]
            return json.dumps(cached), (cached.get("storage_id") or cached.get("id"))

        return "", None

    return get_local_context_and_id


__all__ = [
    "CharacterDataCache",
    "ProfileLookup",
    "build_local_context_getter",
    "build_profile_seed_context",
    "copy_context_fields",
    "parse_profile_context",
    "profile_exists",
    "profile_exists_for_lookup",
    "prune_live_contexts",
    "register_nearby_live_contexts",
    "register_primary_live_context",
    "upsert_live_context",
]
