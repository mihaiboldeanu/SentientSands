import logging
import random
import re
import traceback
from dataclasses import dataclass
from typing import Any

from config import CHAT_CONFIG, DEBUG_COMMANDS_HELP
from services.action_registry import (
    TRANSFER_ACTION_CANONICALS,
    format_action_tag,
    resolve_command_alias,
)
from services.chat_history_service import persist_chat_history
from services.chat_participant_service import prepare_chat_participants
from services.conversation_support import (
    apply_judgment_effects,
    extract_action_keyword,
    extract_actions_and_judgments,
    filter_visible_response,
)
from services.debug_log_service import (
    write_llm_debug_log,
)
from services.profile_identity_service import extract_id_from_context
from services.prompt_service import build_chat_prompt_bundle
from services.utils import (
    dedupe_actions,
    is_within_distance,
    meaningful_id,
)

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


def _filter_distance_unsafe_actions(actions, player_dist):
    try:
        distance = float(player_dist)
    except Exception:
        return actions, False

    if is_within_distance(distance, SAFE_HANDOFF_DISTANCE):
        return actions, False

    filtered = []
    blocked = False
    for action in actions or []:
        keyword = extract_action_keyword(action)
        if keyword in TRANSFER_ACTION_CANONICALS:
            blocked = True
            continue
        filtered.append(action)
    return filtered, blocked


def _build_debug_command_response(player_message, player_context):
    cmd_parts = player_message[1:].split(" ", 1)
    cmd = cmd_parts[0].lower()
    args = cmd_parts[1].strip() if len(cmd_parts) > 1 else ""

    if cmd in {"help", "commands"}:
        return {"text": DEBUG_COMMANDS_HELP, "actions": []}, 200

    if cmd == "take":
        inventory = player_context.get("inventory", [])
        if inventory:
            item_name = inventory[0].get("name", "Unknown Item")
            action = format_action_tag("TAKE_ITEM", item_name, prefer_command_format=True)
            return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200
        return {
            "text": "[DEBUG] Error: Player inventory is empty or unknown. "
            + "Call /context to refresh.",
            "actions": [],
        }, 200

    if cmd == "relations":
        relation_parts = args.rsplit(" ", 1)
        if len(relation_parts) == 2:
            action = format_action_tag(
                "FACTION_RELATIONS",
                f"{relation_parts[0].strip()}: {relation_parts[1].strip()}",
                prefer_command_format=True,
            )
            return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200
        return None

    if cmd == "task":
        action = f"[TASK: {args.upper()}]"
        logging.info("TEST COMMAND: %s -> %s", cmd, action)
        return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200

    canonical = resolve_command_alias(cmd)
    if not canonical:
        return None

    action = format_action_tag(canonical, args, prefer_command_format=True)
    logging.info("TEST COMMAND: %s -> %s", cmd, action)
    return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200


def _safe_visible_response(content, request, participants):
    try:
        return filter_visible_response(
            content or "...",
            request.mode,
            participants.npcs,
            request.player_name,
            request.primary_npc,
            request.name_to_id,
        )
    except Exception:
        visible_content = str(content or "...").strip() or "..."
        return visible_content[:500]


def _build_postprocess_fallback_payload(server, request, participants, prompt_bundle, content, exc):
    logging.error(
        "[%s] CHAT POSTPROCESS FAILED for %s: %s", request.request_id, request.primary_npc, exc
    )
    logging.debug(traceback.format_exc())
    visible_content = _safe_visible_response(content, request, participants)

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


def _split_npc_token(token):
    text = str(token or "").strip()
    if not text:
        return "", ""
    parts = text.split("|")
    name = parts[0]
    npc_id = parts[1] if len(parts) > 1 else name
    # Strip game prefixes like "hand_" that create duplicate profiles
    if npc_id:
        npc_id = re.sub(r"^(hand_|npc_)", "", npc_id, flags=re.IGNORECASE)
    return name, npc_id


def _normalize_npc_targets(raw_npc, raw_npcs, player_name):
    name_to_id = {}
    primary_npc, primary_token = _split_npc_token(raw_npc)
    if primary_npc:
        name_to_id[primary_npc] = primary_token

    npcs = []
    for npc in raw_npcs or []:
        clean_npc, raw_token = _split_npc_token(npc)
        if clean_npc:
            name_to_id[clean_npc] = raw_token
            npcs.append(clean_npc)

    npcs = [npc for npc in npcs if npc != player_name]
    if primary_npc == player_name and npcs:
        primary_npc = npcs[0]

    # DEBUG: Log the raw_npcs format
    if raw_npcs:
        logging.info(f"RAW_NPCS: {raw_npcs[:5]}")
        logging.info(f"NORMALIZED_NPCS: {npcs[:5]}")

    return primary_npc, npcs, name_to_id


def _resolve_message_and_event(server, player_message, event):
    if player_message.startswith("/"):
        settings = getattr(server, "load_settings", lambda: {})() or {}
        if not bool(settings.get("debug_commands", False)):
            return (
                None,
                None,
                None,
                ({"text": "[DEBUG] Slash commands are disabled.", "actions": []}, 200),
            )
        command_result = _build_debug_command_response(player_message, server.PLAYER_CONTEXT)
        if command_result is not None:
            return None, None, None, command_result

    if event == "selection_clear":
        return None, None, None, ({"status": "ignored"}, 200)

    if not player_message and event != "ambient_flavor":
        return None, None, None, ({"text": "...", "actions": []}, 200)

    is_ambient = event == "ambient_flavor"
    if is_ambient:
        player_message = "[AMBIENT CONVERSATION TRIGGERED]"
    return player_message, event, is_ambient, None


def _parse_chat_request(server, data):
    if not data:
        return None, ({"text": "Error: No JSON data provided"}, 400)

    request_id = server.new_request_id("chat")
    raw_npc = data.get("npc", "Someone")
    raw_npcs = data.get("npcs", [])
    player_name = data.get("player", "Drifter")
    mode = data.get("mode", "talk")
    nearby_data = data.get("nearby", [])
    primary_npc, npcs, name_to_id = _normalize_npc_targets(raw_npc, raw_npcs, player_name)

    # DEBUG: Log raw_npc format and nearby_data
    logging.info(f"PARSE_CHAT: raw_npc={raw_npc}, primary_npc={primary_npc}, mode={mode}")
    logging.info(
        f"PARSE_CHAT: nearby_data has {len(nearby_data)} "
        f"NPCs: {[(n.get('name'), n.get('id')) for n in nearby_data[:10]]}"
    )

    # FIX: If primary_npc is a numeric ID, try to find the name in nearby_data
    if primary_npc.isdigit():
        logging.info(f"PARSE_CHAT: primary_npc is numeric ID {primary_npc}, trying to find name...")
        for npc in nearby_data:
            if isinstance(npc, dict):
                npc_id = npc.get("id")
                npc_name = npc.get("name")
                if npc_id and str(npc_id) == primary_npc and npc_name:
                    primary_npc = npc_name
                    logging.info(f"PARSE_CHAT: Found name for ID {npc_id}: {npc_name}")
                    break

    player_message = data.get("message", "")
    event = data.get("event")
    player_message, event, is_ambient, early_response = _resolve_message_and_event(
        server, player_message, event
    )
    if early_response is not None:
        return None, early_response

    context = data.get("context", "")
    primary_id = extract_id_from_context(context)
    logging.info(
        f"EXTRACT_ID: From context: primary_npc={primary_npc}, "
        f"primary_id={primary_id}, type={type(primary_id)}"
    )

    # If primary_id is still None or is the name itself,
    # try to extract from name_to_id or nearby_data
    if (
        not primary_id
        or primary_id == primary_npc
        or (isinstance(primary_id, str) and not str(primary_id).lstrip("-").isdigit())
    ):
        logging.info(f"EXTRACT_ID: Looking up {primary_npc} in name_to_id and nearby_data...")
        if primary_npc in name_to_id:
            raw_id = name_to_id[primary_npc]
            if raw_id:
                primary_id = meaningful_id(raw_id)
                logging.info(f"EXTRACT_ID: Found ID from name_to_id: {primary_id}")
        if not primary_id:
            for npc in nearby_data:
                if isinstance(npc, dict):
                    npc_name = npc.get("name", "")
                    npc_id = npc.get("id")
                    logging.debug(f"EXTRACT_ID: Checking nearby NPC: name={npc_name}, id={npc_id}")
                    if npc_name == primary_npc and npc_id:
                        primary_id = meaningful_id(npc_id)
                        logging.info(f"EXTRACT_ID: Found ID from nearby_data: {primary_id}")
                        break
        if not primary_id:
            logging.warning(f"EXTRACT_ID: Could not find ID for {primary_npc}, will use name")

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
    return content


def _process_chat_response(server, request, participants, prompt_bundle, content):
    if not content:
        return {"text": "...", "actions": []}, 200

    actions, judges, per_speaker_actions = extract_actions_and_judgments(
        content, request.mode, prompt_bundle.primary_data, request.primary_npc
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

    if request.mode == "yell" and per_speaker_actions:
        logging.info("[%s] YELL ACTIONS: %s", request.request_id, per_speaker_actions)
        actions = per_speaker_actions + actions
    actions = dedupe_actions(actions)

    visible_content = _safe_visible_response(content, request, participants)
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
        mode=request.mode,
        request_id=request.request_id,
    )
    logging.info("[%s] AI RESPONSE: %s | ACTIONS: %s", request.request_id, visible_content, actions)
    return {"text": visible_content, "actions": actions}, 200


def _handle_static_response(primary_profile, request):
    style = primary_profile.get("SpeechStyle")
    name = primary_profile.get("Name", "Unknown")
    race = primary_profile.get("Race", "Unknown")

    if style == "ANIMAL_NOISE":
        noises_cfg = primary_profile.get("SpeciesNoises", {})
        # Use species-specific noise if available, otherwise generic
        noises = noises_cfg.get(race, noises_cfg.get("generic", ["growls"]))
        noise = random.choice(noises)
        return f"*{name} {noise}*", 200

    if style == "BROKEN":
        phrases = primary_profile.get("BrokenPhrases", ["..."])
        return random.choice(phrases), 200

    if style == "COLLECTIVE":
        phrases = primary_profile.get("CollectivePhrases", ["..."])
        return random.choice(phrases), 200

    return None


def handle_chat_request(server, data):
    request, early_response = _parse_chat_request(server, data)
    if early_response is not None:
        return early_response

    participants = prepare_chat_participants(server, request)

    # STATIC PROFILE INTERCEPTION: Bypass LLM only if AllowLLM is false
    primary_profile = participants.char_datas.get(request.primary_npc)
    if primary_profile and primary_profile.get("ProfileTier") == "static":
        if not primary_profile.get("AllowLLM", True):
            static_res = _handle_static_response(primary_profile, request)
            if static_res:
                text, status = static_res
                return {"text": text, "actions": []}, status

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
    "handle_chat_request",
    "test_llm_payload",
]
