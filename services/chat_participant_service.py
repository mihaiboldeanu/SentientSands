import json
import logging
from dataclasses import dataclass
from typing import Any

from config import DEFAULT_NPC_PROFILE_TEMPLATE
from services.chat_history_service import load_character_profile
from services.profile_identity_service import (
    can_join_group_interaction,
    prune_live_contexts,
    register_nearby_live_contexts,
    register_primary_live_context,
)
from services.profile_store import get_profile_file_status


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
        clean_target = target_name.split("|")[0] if "|" in target_name else target_name
        if clean_target == primary_npc:
            logging.debug(f"GET_LOCAL_CONTEXT: {clean_target} == primary_npc -> id={primary_id}")
            return context, primary_id

        for npc in nearby_data:
            npc_name = npc.get("name", "")
            clean_name = npc_name.split("|")[0] if "|" in npc_name else npc_name
            if clean_name == clean_target:
                raw_id = npc.get("id") or npc.get("storage_id")
                from services.utils import meaningful_id

                npc_id = meaningful_id(raw_id) if raw_id else ""
                logging.info(
                    f"GET_LOCAL_CONTEXT: {clean_target} found in nearby_data -> id={npc_id}"
                )
                return json.dumps(npc), npc_id

        if clean_target in live_contexts:
            cached = live_contexts[clean_target]
            raw_cached_id = cached.get("id") or cached.get("storage_id")
            from services.utils import meaningful_id

            cached_id = meaningful_id(raw_cached_id) if raw_cached_id else ""
            logging.info(
                f"GET_LOCAL_CONTEXT (live_ctx): {clean_target} "
                f"found in live_contexts -> id={cached_id}"
            )
            return json.dumps(cached), cached_id

        logging.warning(
            f"GET_LOCAL_CONTEXT: {clean_target} -> id=None "
            "(not found in nearby_data or live_contexts)"
        )
        return "", None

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

        dist = npc.get("dist", 999.0)
        if mode == "whisper":
            continue
        if mode == "talk" and dist <= talk_radius:
            npcs_in_radius.append(name)
        elif mode == "yell" and dist <= yell_radius:
            npcs_in_radius.append(name)

    # DEBUG: Log nearby_data format
    if nearby_data and mode == "yell":
        logging.info(f"NEARBY_DATA: {[(n.get('name'), n.get('id')) for n in nearby_data[:5]]}")
        logging.info(f"NPCS_IN_RADIUS: {npcs_in_radius}")

    raw_listeners = list(set([primary_npc] + npcs_in_radius))
    listeners = []
    for listener in raw_listeners:
        clean_listener = listener.split("|")[0] if "|" in listener else listener
        # Ensure we're using the name, not a numeric ID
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
    rich_profile_names = set(rich_profile_names or [])
    for name in listeners:
        cid = primary_id if name == primary_npc else None
        status = get_profile_file_status(server.CHARACTERS_DIR, name, cid)
        try:
            load_character_profile(
                server,
                char_datas,
                name,
                get_local_context_and_id,
                allow_generation=(name in rich_profile_names),
                id=cid,
                request_id=request_id,
            )
        except Exception as exc:
            detail = (
                "missing/stale profile"
                if (not status["exists"] or status["needs_generation"])
                else "profile load"
            )
            logging.error("[%s] %s failed for %s: %s", request_id, detail, name, exc)
    return char_datas


def _ensure_profile_defaults(primary_npc, npcs, char_datas):
    def _fallback_profile(name):
        profile = DEFAULT_NPC_PROFILE_TEMPLATE.copy()
        profile["Name"] = name
        return profile

    for name in npcs:
        if name not in char_datas or not char_datas[name]:
            logging.error("Failed to retrieve data for %s, using fallback.", name)
            char_datas[name] = _fallback_profile(name)
    if primary_npc not in char_datas:
        char_datas[primary_npc] = _fallback_profile(primary_npc)


def prepare_chat_participants(server, request):
    current_day = (server.PLAYER_CONTEXT or {}).get("day")
    with server.STATE_LOCK:
        if request.nearby_data:
            register_nearby_live_contexts(
                server.LIVE_CONTEXTS,
                request.nearby_data,
                primary_npc=request.primary_npc,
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

    live_ctx = server.LIVE_CONTEXTS.get(request.primary_npc, {})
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
    _ensure_profile_defaults(request.primary_npc, npcs, char_datas)
    return ChatParticipants(
        live_ctx=live_ctx,
        listeners=listeners,
        npcs=npcs,
        rich_profile_names=rich_profile_names,
        get_local_context_and_id=get_local_context_and_id,
        char_datas=char_datas,
    )


__all__ = ["prepare_chat_participants"]
