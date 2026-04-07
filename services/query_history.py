import logging
import os
import re
import textwrap

from services.file_service import read_json_file, read_text_lines
from services.profile_identity_service import (
    build_character_profile_path,
    resolve_existing_storage_id,
)
from services.profile_persistence_service import extract_id_from_context
from services.profile_runtime_service import prune_live_contexts, upsert_live_context
from services.world_state_service import build_character_world_state_note


def manual_synthesize(server):
    request_id = getattr(server, "new_request_id", lambda *_: None)("rumor")
    rumor = server.generate_global_narrative_thread(request_id=request_id)
    if rumor:
        return {"status": "ok", "rumor": rumor}, 200
    return {
        "status": "error",
        "message": "Failed to generate rumor or not enough events (need 5).",
    }, 400


def list_events_payload(server):
    world_events_path = os.path.join(server.get_campaign_dir(), "world_events.txt")
    rumors = []

    if os.path.exists(world_events_path):
        lines = read_text_lines(world_events_path, default=[], log_label="world_events.txt")
        rumor_count = 0
        for index, line in enumerate(lines):
            stripped = line.strip()
            match = re.search(r"\[RUMOR:\s*(.*?)\]", stripped)
            if not match:
                continue

            rumor_count += 1
            inner = match.group(1).strip()
            words = inner.split()
            short = " ".join(words[:7]) + ("..." if len(words) > 7 else "")
            label = f"{rumor_count}. {short}"
            rumors.append(
                {"id": str(index + 1), "title": label[:80], "content": stripped, "inner": inner}
            )

    formatted = (
        "--- DYNAMIC WORLD RUMORS ---\n" + "\n".join(rumor["content"] for rumor in rumors)
        if rumors
        else "(No rumors yet. Use 'Synthesize Rumors' to generate some.)"
    )
    return {"status": "ok", "text": formatted, "events": rumors}, 200


def event_content_payload(server, line_id):
    world_events_path = os.path.join(server.get_campaign_dir(), "world_events.txt")
    try:
        line_num = int(line_id) - 1
        lines = read_text_lines(world_events_path, default=[], log_label="world_events.txt")
        if 0 <= line_num < len(lines):
            raw = lines[line_num].strip()
            match = re.search(r"\[RUMOR:\s*(.*?)\]", raw)
            if match:
                inner = match.group(1).strip()
                wrapped = textwrap.wrap(inner, width=76)
                card_lines = (
                    ["=" * 38, "  WORLD RUMOR", "=" * 38, ""]
                    + wrapped
                    + ["", "(Synthesized from recent world events)"]
                )
                return {"status": "ok", "text": "\n".join(card_lines)}, 200
    except Exception as exc:
        logging.error(f"events/content error: {exc}")
    return {"status": "error", "text": "Entry not found."}, 404


def update_context_state(server, data):
    if not data:
        return {"status": "error"}, 400

    request_id = data.get("request_id") or getattr(server, "new_request_id", lambda *_: None)(
        "context"
    )
    is_paused = data.get("is_paused", False)
    game_speed = data.get("gamespeed", 1.0)

    if not is_paused and game_speed > 0.05:
        for event in data.get("events", []):
            server.record_event_to_history(
                event.get("type", "EVENT"),
                event.get("actor", "Unknown"),
                event.get("target", "None"),
                event.get("msg", ""),
                actor_faction=event.get("actor_faction", "None"),
                target_faction=event.get("target_faction", "None"),
                request_id=request_id,
            )

    if data.get("type") == "player":
        prev_paused = server.PLAYER_CONTEXT.get("is_paused")
        server.PLAYER_CONTEXT = data
        with server.STATE_LOCK:
            server.LAST_STATE_LOG["player"] = data
            prune_live_contexts(
                server.LIVE_CONTEXTS,
                current_day=data.get("day"),
                canon_characters=server.CANON_CHARACTERS,
            )
        if prev_paused != data.get("is_paused"):
            logging.info(
                "CONTEXT: Player pause state changed to "
                f"{data.get('is_paused')} (Speed: {data.get('gamespeed')})"
            )
    else:
        name = data.get("name")
        if name:
            with server.STATE_LOCK:
                upsert_live_context(
                    server.LIVE_CONTEXTS,
                    name,
                    data,
                    current_day=data.get("day", server.PLAYER_CONTEXT.get("day")),
                    canon_characters=server.CANON_CHARACTERS,
                    world_state=server.WORLD_STATE,
                )
                prune_live_contexts(
                    server.LIVE_CONTEXTS,
                    current_day=data.get("day", server.PLAYER_CONTEXT.get("day")),
                    canon_characters=server.CANON_CHARACTERS,
                    protected_names=[name],
                )
                server.LAST_NPC_NAME = name
                server.LAST_STATE_LOG["npc"] = data
    if hasattr(server, "reconcile_pending_mission_transfers"):
        try:
            server.reconcile_pending_mission_transfers()
        except Exception as exc:
            logging.error(f"MISSION RECONCILE: update_context_state failed: {exc}")
    return {"status": "ok"}, 200


def get_context_payload(server):
    last_npc = None
    if server.LIVE_CONTEXTS:
        last_npc_id = list(server.LIVE_CONTEXTS.keys())[-1]
        last_npc = server.LIVE_CONTEXTS[last_npc_id]

    elapsed = server.SYNTHESIS_STATUS.get("elapsed", 0)
    interval = server.SYNTHESIS_STATUS.get("interval", 60)
    return {
        "status": "ok",
        "player": server.PLAYER_CONTEXT or server.LAST_STATE_LOG.get("player", {}),
        "npc": last_npc or server.LAST_STATE_LOG.get("npc", {}),
        "campaign": server.ACTIVE_CAMPAIGN,
        "synthesis": {"elapsed": elapsed, "interval": interval},
    }, 200


def _resolve_history_character_data(server, data):
    npc_name = data.get("npc", data.get("name", "Someone"))
    clean_npc_name = npc_name.split("|")[0] if "|" in npc_name else npc_name
    context = data.get("context", "")
    request_id = data.get("request_id") or getattr(server, "new_request_id", lambda *_: None)(
        "history"
    )

    char_id = extract_id_from_context(context)
    if not char_id:
        live_ctx = (
            server.LIVE_CONTEXTS.get(clean_npc_name, {}) if hasattr(server, "LIVE_CONTEXTS") else {}
        )
        char_id = live_ctx.get("storage_id") or live_ctx.get("id")

    storage_id = resolve_existing_storage_id(server.CHARACTERS_DIR, clean_npc_name, char_id)
    direct_path = build_character_profile_path(server.CHARACTERS_DIR, storage_id)

    char_data = None
    if os.path.exists(direct_path):
        char_data = read_json_file(direct_path, default=None, log_label=f"history:{storage_id}")

    if not char_data:
        char_data = server.get_character_data(
            clean_npc_name,
            context,
            char_id=char_id,
            request_id=request_id,
        )

    char_data.setdefault("ConversationHistory", [])
    char_data.setdefault("Race", "Unknown")
    char_data.setdefault("Faction", "Unknown")
    char_data.setdefault("Job", "None")
    return clean_npc_name, char_data


def _reconcile_history_missions(server):
    if hasattr(server, "reconcile_pending_mission_transfers"):
        try:
            server.reconcile_pending_mission_transfers()
        except Exception as exc:
            logging.error(f"MISSION RECONCILE: get_history_payload failed: {exc}")


def _wrap_history_text(text):
    if not text:
        return ""
    paragraphs = text.split("\n")
    wrapped = []
    for paragraph in paragraphs:
        if not paragraph.strip():
            wrapped.append("")
            continue
        wrapped.extend(textwrap.wrap(paragraph, width=110))
    return "\n".join(wrapped)


def _build_history_lines(server, clean_npc_name, char_data, history):
    job = char_data.get("Job", "None")
    job_display = f" | {job}" if job and job != "None" else ""
    lines = [
        f"--- PROFILE: {char_data.get('Name', clean_npc_name)}{job_display} ---",
        (
            f"Faction: {char_data.get('Faction', 'Unknown')} | "
            f"Race: {char_data.get('Race', 'Unknown')}"
        ),
        server.generate_relation_bar(char_data.get("Relation", 0)),
        "-" * 30,
        "PERSONALITY:",
        _wrap_history_text(char_data.get("Personality", "Unknown")),
        "",
        "BACKSTORY:",
        _wrap_history_text(char_data.get("Backstory", "Unknown")),
    ]

    mission = server.get_active_mission_for_npc(clean_npc_name)
    mission_block = server.format_mission_brief(mission, heading="CURRENT MISSION")
    if mission_block:
        lines.extend(
            [
                "",
                "MISSION:",
                _wrap_history_text(mission_block),
            ]
        )

    world_state_note = build_character_world_state_note(
        getattr(server, "WORLD_STATE", {}),
        clean_npc_name,
        char_data.get("Faction", "Unknown"),
    )
    if world_state_note:
        lines.extend(["", _wrap_history_text(world_state_note)])

    lines.extend(
        [
            "-" * 30,
            f"CONVERSATION LOG (Showing last 250 of {len(history)} lines):",
        ]
    )

    if history:
        for log_line in history[-250:]:
            lines.append(_wrap_history_text(log_line))
    else:
        lines.append("(No history recorded)")

    return lines


def get_history_payload(server, data):
    clean_npc_name, char_data = _resolve_history_character_data(server, data)
    history = char_data.get("ConversationHistory", [])
    _reconcile_history_missions(server)
    lines = _build_history_lines(server, clean_npc_name, char_data, history)
    return {"status": "ok", "text": "\n".join(lines)}, 200


__all__ = [
    "event_content_payload",
    "get_context_payload",
    "get_history_payload",
    "list_events_payload",
    "manual_synthesize",
    "update_context_state",
]
