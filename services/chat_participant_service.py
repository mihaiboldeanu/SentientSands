import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from services.profile_identity_service import get_profile_file_status, resolve_effective_job
from services.profile_runtime_service import (
    build_local_context_getter,
    prune_live_contexts,
    register_nearby_live_contexts,
    register_primary_live_context,
)


@dataclass
class ChatParticipants:
    live_ctx: dict[str, Any]
    listeners: list[str]
    npcs: list[str]
    rich_profile_names: set[str]
    get_local_context_and_id: Any
    char_datas: dict[str, dict[str, Any]]


def merge_mission_giver_profile(data_obj, live_ctx, generic_config=None):
    profile = dict(data_obj or {})
    live_ctx = live_ctx or {}
    for src_key, dst_key in (
        ("faction", "Faction"),
        ("origin_faction", "OriginFaction"),
        ("role", "Role"),
        ("title", "Title"),
        ("original_generic_role", "OriginalGenericRole"),
    ):
        value = live_ctx.get(src_key)
        if value not in (None, "", []):
            profile[dst_key] = value

    live_job = live_ctx.get("job")
    effective_job = (
        live_job
        if str(live_job or "").strip() not in ("", "None", "Unknown")
        else profile.get("Job", "None")
    )
    profile["Job"] = resolve_effective_job(
        profile.get("Name", ""),
        effective_job,
        profile.get("OriginalGenericRole", live_ctx.get("original_generic_role", "")),
        generic_config,
    )
    if isinstance(live_ctx.get("inventory"), list):
        profile["inventory"] = live_ctx.get("inventory")
    return profile


def _build_listeners(server, primary_npc, player_name, mode, nearby_data):
    _, talk_radius, yell_radius = server.get_config_radii()
    npcs_in_radius = []
    for npc in nearby_data:
        name = npc.get("name")
        if not name or name == player_name or name == primary_npc:
            continue

        dist = npc.get("dist", 999.0)
        if mode == "whisper":
            continue
        if mode == "talk" and dist <= talk_radius:
            npcs_in_radius.append(name)
        elif mode == "yell" and dist <= yell_radius:
            npcs_in_radius.append(name)

    raw_listeners = list(set([primary_npc] + npcs_in_radius))
    listeners = []
    for listener in raw_listeners:
        clean_listener = listener.split("|")[0] if "|" in listener else listener
        if clean_listener not in listeners:
            listeners.append(clean_listener)
    npcs = listeners if mode == "yell" else [primary_npc]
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
    threads = []
    rich_profile_names = set(rich_profile_names or [])

    def fetch_npc_thread(name, cid, delay):
        if delay > 0:
            time.sleep(delay)
        try:
            npc_context, local_cid = get_local_context_and_id(name)
            thread_cid = cid if cid else local_cid
            char_datas[name] = server.get_character_data(
                name,
                npc_context,
                char_id=thread_cid,
                skip_generate=name not in rich_profile_names,
                request_id=request_id,
            )
        except Exception as exc:
            logging.error("[%s] Thread Error fetching %s: %s", request_id, name, exc)

    delay_counter = 0
    for name in listeners:
        cid = primary_id if name == primary_npc else None
        delay = 0
        status = get_profile_file_status(server.CHARACTERS_DIR, name, cid)
        if not status["exists"] or status["needs_generation"]:
            delay = delay_counter
            delay_counter += 1

        thread = threading.Thread(target=fetch_npc_thread, args=(name, cid, delay), daemon=True)
        thread.start()
        threads.append(thread)

    for thread in threads:
        thread.join()
    return char_datas


def _ensure_profile_defaults(primary_npc, npcs, char_datas):
    for name in npcs:
        if name not in char_datas or not char_datas[name]:
            logging.error("Failed to retrieve data for %s, using fallback.", name)
            char_datas[name] = {
                "Name": name,
                "Personality": "A generic NPC.",
                "Backstory": "Unknown",
                "ConversationHistory": [],
                "Race": "Unknown",
                "Faction": "Unknown",
                "Job": "None",
            }
    if primary_npc not in char_datas:
        char_datas[primary_npc] = {
            "Name": primary_npc,
            "Personality": "A generic NPC.",
            "Backstory": "Unknown",
            "ConversationHistory": [],
            "Race": "Unknown",
            "Faction": "Unknown",
            "Job": "None",
        }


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
    primary_id = request.primary_id or live_ctx.get("id")
    listeners, npcs = _build_listeners(
        server,
        request.primary_npc,
        request.player_name,
        request.mode,
        request.nearby_data,
    )
    get_local_context_and_id = build_local_context_getter(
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


__all__ = ["merge_mission_giver_profile", "prepare_chat_participants"]
