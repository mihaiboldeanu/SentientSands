import logging
import re
import traceback
from dataclasses import dataclass
from typing import Any

from config import CHAT_CONFIG
from services.action_registry import TRANSFER_ACTION_CANONICALS, dedupe_actions
from services.chat_history_service import persist_chat_history
from services.chat_participant_service import prepare_chat_participants
from services.chat_prompt_service import build_chat_prompt_bundle
from services.conversation_support import (
    apply_judgment_effects,
    build_debug_command_response,
    extract_actions_and_judgments,
    filter_visible_response,
)
from services.debug_log_service import (
    build_compact_inventory_summary,
    build_compact_player_summary,
    write_llm_debug_log,
    write_llm_debug_short_log,
)
from services.profile_persistence_service import extract_id_from_context

SAFE_HANDOFF_DISTANCE = CHAT_CONFIG["safe_handoff_distance"]


@dataclass
class ChatRequest:
    request_id: str
    primary_npc: str
    name_to_id: dict[str, str]
    npcs: list[str]
    player_name: str
    mode: str
    nearby_data: list[dict[str, Any]]
    player_message: str
    event: str | None
    is_ambient: bool
    context: Any
    primary_id: Any


def _parse_action_keyword(action):
    text = str(action or "").strip()
    if not (text.startswith("[") and text.endswith("]")):
        return ""
    inner = text[1:-1].strip()
    inner = re.sub(r"^(ACTION|TASK|TAG):\s*", "", inner, flags=re.IGNORECASE).strip()
    if ":" in inner:
        inner = inner.split(":", 1)[0].strip()
    return inner.upper()


def _filter_distance_unsafe_actions(actions, player_dist):
    try:
        distance = float(player_dist)
    except Exception:
        return actions, False

    if distance <= SAFE_HANDOFF_DISTANCE:
        return actions, False

    filtered = []
    blocked = False
    for action in actions or []:
        keyword = _parse_action_keyword(action)
        if keyword in TRANSFER_ACTION_CANONICALS:
            blocked = True
            continue
        filtered.append(action)
    return filtered, blocked


def _write_short_debug_snapshot(
    server,
    debug_short_log,
    primary_npc,
    mode,
    npcs,
    listeners,
    primary_mission,
    prompt_summary,
    recent_exchanges,
    player_message,
    content=None,
    mission_result=None,
    failed=False,
    request_id=None,
    debug_enabled=True,
):
    write_llm_debug_short_log(
        debug_short_log,
        primary_npc,
        mode,
        npcs,
        listeners,
        build_compact_player_summary(server.PLAYER_CONTEXT),
        build_compact_inventory_summary(server.PLAYER_CONTEXT),
        server.format_mission_brief(primary_mission)
        if primary_mission
        else "[CURRENT MISSION STATE]\nNone",
        prompt_summary,
        len([line for line in str(recent_exchanges or "").splitlines() if line.strip()]),
        player_message,
        content=content,
        mission_result=mission_result,
        failed=failed,
        request_id=request_id,
        enabled=debug_enabled,
    )


def _build_postprocess_fallback_payload(server, request, participants, prompt_bundle, content, exc):
    logging.error(
        "[%s] CHAT POSTPROCESS FAILED for %s: %s", request.request_id, request.primary_npc, exc
    )
    logging.debug(traceback.format_exc())
    try:
        visible_content = filter_visible_response(
            content or "...",
            request.mode,
            participants.npcs,
            request.player_name,
            request.primary_npc,
            request.name_to_id,
        )
    except Exception:
        visible_content = str(content or "...").strip() or "..."
        visible_content = visible_content[:500]

    try:
        _write_short_debug_snapshot(
            server,
            prompt_bundle.debug_short_log,
            request.primary_npc,
            request.mode,
            participants.npcs,
            participants.listeners,
            prompt_bundle.primary_mission,
            prompt_bundle.prompt_summary,
            prompt_bundle.memory_sections.get("recent", ""),
            request.player_message,
            content=f"{content}\n\n[POSTPROCESS ERROR] {exc}",
            request_id=request.request_id,
            debug_enabled=prompt_bundle.debug_enabled,
        )
    except Exception:
        pass

    logging.info(
        "[%s] AI RESPONSE (FALLBACK): %s | ACTIONS: []",
        request.request_id,
        visible_content,
    )
    return {"text": visible_content or "...", "actions": []}, 200


def test_llm_payload(server):
    try:
        messages = [
            {
                "role": "user",
                "content": "Keep your response extremely short. Reply with the word: Success",
            }
        ]
        response = server.call_llm(messages, request_type="test_chat")
        if response:
            logging.info(f"TEST_LLM: Success! Response: {response}")
            return {"status": "ok", "llm": "ok", "response": response}, 200
        logging.error("TEST_LLM: call_llm returned None.")
        return {"status": "ok", "llm": "error", "message": "Global LLM call failed."}, 200
    except Exception as exc:
        logging.error(f"TEST_LLM: Exception during test: {exc}")
        return {"status": "error", "message": str(exc)}, 200


def _parse_chat_request(server, data):
    if not data:
        return None, ({"text": "Error: No JSON data provided"}, 400)

    request_id = server.new_request_id("chat")
    raw_npc = data.get("npc", "Someone")
    raw_npcs = data.get("npcs", [])
    name_to_id = {}
    primary_npc = raw_npc.split("|")[0] if raw_npc else ""
    if primary_npc:
        name_to_id[primary_npc] = raw_npc
    npcs = []
    for npc in raw_npcs:
        clean_npc = npc.split("|")[0] if npc else ""
        if clean_npc:
            name_to_id[clean_npc] = npc
        npcs.append(clean_npc)
    player_name = data.get("player", "Drifter")
    mode = data.get("mode", "talk")
    nearby_data = data.get("nearby", [])

    npcs = [npc for npc in npcs if npc != player_name]
    if primary_npc == player_name and len(npcs) > 0:
        primary_npc = npcs[0]

    player_message = data.get("message", "")
    if player_message.startswith("/"):
        command_result = build_debug_command_response(player_message, server.PLAYER_CONTEXT)
        if command_result is not None:
            return None, command_result

    event = data.get("event")
    if event == "selection_clear":
        return None, ({"status": "ignored"}, 200)

    if not player_message and event != "ambient_flavor":
        return None, ({"text": "...", "actions": []}, 200)

    is_ambient = event == "ambient_flavor"
    if is_ambient:
        player_message = "[AMBIENT CONVERSATION TRIGGERED]"

    context = data.get("context", "")
    primary_id = extract_id_from_context(context)
    return ChatRequest(
        request_id=request_id,
        primary_npc=primary_npc,
        name_to_id=name_to_id,
        npcs=npcs,
        player_name=player_name,
        mode=mode,
        nearby_data=nearby_data,
        player_message=player_message,
        event=event,
        is_ambient=is_ambient,
        context=context,
        primary_id=primary_id,
    ), None


def _log_chat_prompt(server, request, participants, prompt_bundle):
    write_llm_debug_log(
        prompt_bundle.debug_log,
        request.primary_npc,
        request.mode,
        prompt_bundle.rich_prompt,
        request.player_message,
        messages=prompt_bundle.messages,
        request_id=request.request_id,
        enabled=prompt_bundle.debug_enabled,
    )
    _write_short_debug_snapshot(
        server,
        prompt_bundle.debug_short_log,
        request.primary_npc,
        request.mode,
        participants.npcs,
        participants.listeners,
        prompt_bundle.primary_mission,
        prompt_bundle.prompt_summary,
        prompt_bundle.memory_sections.get("recent", ""),
        request.player_message,
        request_id=request.request_id,
        debug_enabled=prompt_bundle.debug_enabled,
    )


def _call_chat_llm(server, request, participants, prompt_bundle):
    logging.info("[%s] Calling main chat LLM...", request.request_id)
    content = server.call_llm(prompt_bundle.messages, request_type="npc_chat")

    if content:
        write_llm_debug_log(
            prompt_bundle.debug_log,
            request.primary_npc,
            request.mode,
            prompt_bundle.rich_prompt,
            request.player_message,
            messages=prompt_bundle.messages,
            content=content,
            request_id=request.request_id,
            enabled=prompt_bundle.debug_enabled,
        )
    else:
        logging.error("LLM returned None for chat response.")
        write_llm_debug_log(
            prompt_bundle.debug_log,
            request.primary_npc,
            request.mode,
            prompt_bundle.rich_prompt,
            request.player_message,
            messages=prompt_bundle.messages,
            content="LLM RESPONSE FAILED (None)",
            failed=True,
            request_id=request.request_id,
            enabled=prompt_bundle.debug_enabled,
        )
        _write_short_debug_snapshot(
            server,
            prompt_bundle.debug_short_log,
            request.primary_npc,
            request.mode,
            participants.npcs,
            participants.listeners,
            prompt_bundle.primary_mission,
            prompt_bundle.prompt_summary,
            prompt_bundle.memory_sections.get("recent", ""),
            request.player_message,
            content="LLM RESPONSE FAILED (None)",
            failed=True,
            request_id=request.request_id,
            debug_enabled=prompt_bundle.debug_enabled,
        )
    return content


def _process_chat_response(server, request, participants, prompt_bundle, content):
    if not content:
        return {"text": "...", "actions": []}, 200

    actions, judges, per_speaker_actions = extract_actions_and_judgments(
        content,
        request.mode,
        prompt_bundle.primary_data,
        participants.char_datas,
        request.primary_npc,
    )
    mission_result = None
    if not request.is_ambient:
        apply_judgment_effects(actions, judges, participants.char_datas)
        actions, blocked_for_distance = _filter_distance_unsafe_actions(
            actions, participants.live_ctx.get("player_dist")
        )
        if blocked_for_distance:
            logging.info(
                "[%s] TRANSFER BLOCKED: %s is outside handoff range (player_dist=%s)",
                request.request_id,
                request.primary_npc,
                participants.live_ctx.get("player_dist"),
            )
        actions, mission_result = server.apply_mission_actions(
            request.primary_npc,
            prompt_bundle.primary_data,
            actions,
            player_message=request.player_message,
            request_id=request.request_id,
        )
        if mission_result:
            logging.info(
                "[%s] MISSION: %s mission update -> %s",
                request.request_id,
                request.primary_npc,
                mission_result,
            )
    _write_short_debug_snapshot(
        server,
        prompt_bundle.debug_short_log,
        request.primary_npc,
        request.mode,
        participants.npcs,
        participants.listeners,
        prompt_bundle.primary_mission,
        prompt_bundle.prompt_summary,
        prompt_bundle.memory_sections.get("recent", ""),
        request.player_message,
        content=content,
        mission_result=mission_result,
        request_id=request.request_id,
        debug_enabled=prompt_bundle.debug_enabled,
    )

    if request.mode == "yell" and per_speaker_actions:
        logging.info("[%s] YELL ACTIONS: %s", request.request_id, per_speaker_actions)
        actions = per_speaker_actions + actions
    actions = dedupe_actions(actions)

    visible_content = filter_visible_response(
        content,
        request.mode,
        participants.npcs,
        request.player_name,
        request.primary_npc,
        request.name_to_id,
    )
    persist_chat_history(
        server,
        participants.listeners,
        participants.npcs,
        participants.char_datas,
        request.primary_npc,
        request.player_name,
        prompt_bundle.mode_action,
        request.player_message,
        visible_content,
        actions,
        participants.get_local_context_and_id,
        participants.rich_profile_names,
        request_id=request.request_id,
    )
    logging.info("[%s] AI RESPONSE: %s | ACTIONS: %s", request.request_id, visible_content, actions)
    return {"text": visible_content, "actions": actions}, 200


def handle_chat_request(server, data):
    request, early_response = _parse_chat_request(server, data)
    if early_response is not None:
        return early_response

    participants = prepare_chat_participants(server, request)
    prompt_bundle = build_chat_prompt_bundle(server, request, participants)
    _log_chat_prompt(server, request, participants, prompt_bundle)
    content = _call_chat_llm(server, request, participants, prompt_bundle)
    try:
        return _process_chat_response(server, request, participants, prompt_bundle, content)
    except Exception as exc:
        return _build_postprocess_fallback_payload(
            server, request, participants, prompt_bundle, content, exc
        )


__all__ = [
    "SAFE_HANDOFF_DISTANCE",
    "_filter_distance_unsafe_actions",
    "handle_chat_request",
    "test_llm_payload",
]
