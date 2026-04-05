import logging
import os
import re
import time

from services.file_service import (
    append_text_file,
    read_text_lines,
    write_json_file,
    write_text_file,
)

WORLD_SYNTHESIS_TEMPLATE = """[KENSHI WORLD SYNERGY]
The following is a log of recent interactions in the world of Kenshi, grouped by location.
Your task is to synthesize these events into a single, high-impact 'Global Rumor'.

RECENT LOGS:
{events_text}
{past_rumors_block}

INSTRUCTIONS:
1. Treat the PLAYER and their squad ({p_fact}) as just another group of wanderers.
2. DO NOT make the player out to be a hero or legend unless they have performed a truly massive 
feat (e.g. liberating a city or killing a faction leader).
3. ONLY attribute events to the player if their name or 'Player's Squad' 
actually appears as an actor in the logs.
4. If an actor is 'Unknown', do NOT assume it is the player. 
Treat it as a mysterious figure or a random incident.
5. If the player is merely starving, dying, or performing minor trades, 
either ignore it or mention it as a minor misfortune of another 'unlucky nomad'.
6. Focus on patterns: frequent battles, faction clashes, or specific NPC actions.
7. Write one flavorful, cynical rumor — 1 to 3 sentences. Ground it in Kenshi's brutal reality.
8. Output ONLY the rumor text itself, with no prefix tags or formatting.
9. DO NOT blow minor scuffles out of proportion; keep it grounded.
10. VARIETY: Do NOT produce a rumor that is logically identical to the PREVIOUS RUMORS listed above.
"""


def save_campaign_history(event_history, get_campaign_dir):
    try:
        cdir = get_campaign_dir()
        hist_path = os.path.join(cdir, "event_history.json")
        write_json_file(
            hist_path, event_history, indent=2, ensure_ascii=False, log_label="event_history.json"
        )
    except Exception as exc:
        logging.error(f"Failed to save event history: {exc}")


def _build_event_capture_summary(etype, actor, target, location, actor_faction, target_faction):
    parts = [f"type={etype}", f"actor={actor}", f"target={target}"]
    if actor_faction:
        parts.append(f"actor_faction={actor_faction}")
    if target_faction:
        parts.append(f"target_faction={target_faction}")
    if location:
        parts.append(f"location={location}")
    return "EVENT_CAPTURE: " + " | ".join(parts)


def _log_world_state_result(result, etype, actor, target, request_id=None):
    if not isinstance(result, dict):
        return
    status = "applied" if result.get("applied") else "skipped"
    reason = result.get("reason", "unknown")
    subject = result.get("subject") or target or actor or "unknown"
    state = result.get("state", "")
    bits = [f"status={status}", f"reason={reason}", f"subject={subject}"]
    if state:
        bits.append(f"state={state}")
    prefix = f"[{request_id}] " if request_id else ""
    logging.info(prefix + "WORLD_STATE: " + " | ".join(bits))


def _request_prefix(request_id=None):
    return f"[{request_id}] " if request_id else ""


def _display_faction(faction, player_faction):
    if faction == "Nameless" or faction == player_faction:
        return f"Player's Squad: {player_faction}"
    return faction


def _display_actor_target(actor, target, actor_faction, target_faction):
    actor_part = (
        f"{actor} ({actor_faction})" if actor_faction and actor_faction != "None" else actor
    )
    target_part = (
        f"{target} ({target_faction})" if target_faction and target_faction != "None" else target
    )
    return actor_part, target_part


def _resolve_event_location(player_context):
    if not player_context:
        return ""
    env = player_context.get("environment", {})
    town = env.get("town_name", "") if isinstance(env, dict) else ""
    return f" @ {town}" if town else ""


def _build_event_record(
    etype,
    actor,
    target,
    msg,
    actor_faction,
    target_faction,
    player_context,
    get_current_time_prefix,
):
    player_faction = player_context.get("faction", "Nameless")
    actor_display = _display_faction(actor_faction, player_faction)
    target_display = _display_faction(target_faction, player_faction)
    actor_part, target_part = _display_actor_target(actor, target, actor_display, target_display)
    location = _resolve_event_location(player_context)
    time_str = get_current_time_prefix().strip()
    evt_prefix = f"{time_str} " if time_str else ""
    evt_str = f"{evt_prefix}[{etype}] {actor_part} -> {target_part}{location}: {msg}"
    capture_summary = _build_event_capture_summary(
        etype,
        actor,
        target,
        location or "unknown",
        actor_display,
        target_display,
    )
    return {
        "actor_display": actor_display,
        "target_display": target_display,
        "actor_part": actor_part,
        "target_part": target_part,
        "location": location,
        "event_text": evt_str,
        "capture_summary": capture_summary,
    }


def _record_duplicate_state(last_state_log, state_lock, state_key, msg):
    with state_lock:
        if last_state_log.get(state_key) == msg:
            return True
        last_state_log[state_key] = msg
        if len(last_state_log) > 2000:
            last_state_log.clear()
    return False


def _record_event_throttle(event_throttle, throttle_lock, throttle_key):
    now = time.time()
    with throttle_lock:
        last_time = event_throttle.get(throttle_key, 0)
        if now - last_time < 30.0:
            return True
        event_throttle[throttle_key] = now
        if len(event_throttle) > 1000:
            old_keys = [
                key for key, _ in sorted(event_throttle.items(), key=lambda item: item[1])[:500]
            ]
            for key in old_keys:
                event_throttle.pop(key, None)
    return False


def _append_global_event_log(get_campaign_dir, event_text, capture_summary, request_id=None):
    try:
        log_dir = os.path.join(get_campaign_dir(), "logs")
        append_text_file(
            os.path.join(log_dir, "global_events.log"),
            f"{event_text}\n",
            log_label="global_events.log",
        )
        prefix = _request_prefix(request_id)
        logging.info(prefix + f"{capture_summary} | status=stored")
        logging.info(prefix + f"EVENT: {event_text}")
    except Exception:
        pass


def _log_event_status(capture_summary, status, request_id=None):
    logging.info(_request_prefix(request_id) + f"{capture_summary} | status={status}")


def _update_world_state_from_event(
    world_state_update_fn,
    etype,
    actor,
    target,
    msg,
    actor_faction,
    target_faction,
    request_id=None,
):
    if not callable(world_state_update_fn):
        return
    try:
        world_state_result = world_state_update_fn(
            etype,
            actor,
            target,
            msg,
            actor_faction=actor_faction,
            target_faction=target_faction,
        )
        _log_world_state_result(world_state_result, etype, actor, target, request_id=request_id)
    except Exception as exc:
        logging.error(
            _request_prefix(request_id) + f"WORLD STATE: Failed to update from event: {exc}"
        )


def _store_event_history_entry(
    event_history,
    event_text,
    *,
    global_event_counter,
    save_campaign_history_fn,
    world_state_update_fn,
    etype,
    actor,
    target,
    msg,
    actor_faction,
    target_faction,
    capture_summary,
    request_id=None,
):
    if event_text in event_history:
        _log_event_status(capture_summary, "duplicate", request_id=request_id)
        return global_event_counter

    event_history.append(event_text)
    global_event_counter += 1
    save_campaign_history_fn()
    _update_world_state_from_event(
        world_state_update_fn,
        etype,
        actor,
        target,
        msg,
        actor_faction,
        target_faction,
        request_id=request_id,
    )
    if len(event_history) > 500:
        del event_history[:-500]
    return global_event_counter


def _extract_event_location(event_line):
    if " @ " not in event_line:
        return "Unknown Region"
    try:
        parts = event_line.split(" @ ")
        if len(parts) > 1:
            return parts[1].split(":")[0].strip()
    except Exception:
        pass
    return "Unknown Region"


def _group_events_by_location(event_lines):
    grouped_events = {}
    for event_line in event_lines:
        grouped_events.setdefault(_extract_event_location(event_line), []).append(event_line)
    return grouped_events


def _format_grouped_events(grouped_events):
    blocks = []
    for location, events in grouped_events.items():
        blocks.append(f"\n--- {location.upper()} ---\n" + "\n".join(events) + "\n")
    return "".join(blocks)


def _load_recent_rumors_block(world_events_path):
    if not os.path.exists(world_events_path):
        return ""
    try:
        rumor_lines = []
        for line in read_text_lines(world_events_path, default=[], log_label="world_events.txt")[
            -20:
        ]:
            match = re.search(r"\[RUMOR:\s*(.*?)\]", line)
            if match:
                rumor_lines.append(f"- {match.group(1).strip()}")
        if rumor_lines:
            return "\nPREVIOUS RUMORS (Do NOT repeat these):\n" + "\n".join(rumor_lines[-5:])
    except Exception:
        return ""
    return ""


def _build_world_synthesis_prompt(
    player_context, settings, events_text, past_rumors_block, load_prompt_component
):
    player_faction = player_context.get("faction", "The Nameless")
    template = load_prompt_component("prompt_world_synthesis.txt", WORLD_SYNTHESIS_TEMPLATE)
    prompt = template.format(
        events_text=events_text,
        past_rumors_block=past_rumors_block,
        p_fact=player_faction,
    )
    language = settings.get("language", "English")
    if language and language.lower() != "english":
        prompt += f"\nLANGUAGE: You MUST write the rumor ONLY in {language}. Do not use English."
    return prompt


def _normalize_rumor_text(rumor_text):
    if not rumor_text:
        return ""
    rumor_text = rumor_text.strip()
    tag_match = re.search(r"\[RUMOR:\s*(.*?)\]", rumor_text, re.DOTALL)
    if tag_match:
        rumor_text = tag_match.group(1).strip()
    return re.sub(r"^[-•*]\s*", "", rumor_text).strip()


def _persist_world_rumor(
    rumor_text, world_events_path, get_current_time_prefix, send_to_pipe, request_id=None
):
    time_prefix = get_current_time_prefix().strip()
    rumor_tagged = f"- {time_prefix} [RUMOR: {rumor_text}]"
    if not os.path.exists(world_events_path):
        write_text_file(
            world_events_path,
            "# Dynamic rumors generated for this campaign\n",
            log_label="world_events.txt",
        )
    try:
        if os.path.exists(world_events_path):
            append_text_file(world_events_path, f"\n{rumor_tagged}\n", log_label="world_events.txt")
            logging.info(
                _request_prefix(request_id)
                + f"NARRATIVE: Generated and saved new global event: {rumor_tagged}"
            )
            send_to_pipe(f"NOTIFY: [WORLD EVENT] {rumor_text}")
            return rumor_tagged
        logging.warning(
            _request_prefix(request_id) + f"Could not find world_events.txt at {world_events_path}"
        )
    except Exception as exc:
        logging.error(_request_prefix(request_id) + f"Error saving global event rumor: {exc}")
    return None


def record_event_to_history(
    etype,
    actor,
    target,
    msg,
    actor_faction,
    target_faction,
    player_context,
    event_history,
    event_throttle,
    last_state_log,
    state_lock,
    throttle_lock,
    get_current_time_prefix,
    get_campaign_dir,
    save_campaign_history_fn,
    global_event_counter,
    world_state_update_fn=None,
    request_id=None,
):
    """Centralized helper to record events for both the log and narrative synthesis."""
    if not msg:
        return global_event_counter

    event_record = _build_event_record(
        etype,
        actor,
        target,
        msg,
        actor_faction,
        target_faction,
        player_context,
        get_current_time_prefix,
    )
    state_key = f"{event_record['target_part']}|{etype}"
    if _record_duplicate_state(last_state_log, state_lock, state_key, msg):
        _log_event_status(event_record["capture_summary"], "duplicate_state", request_id=request_id)
        return global_event_counter

    throttle_key = f"{etype}|{event_record['actor_part']}|{event_record['target_part']}|{msg}"
    if _record_event_throttle(event_throttle, throttle_lock, throttle_key):
        _log_event_status(event_record["capture_summary"], "throttled", request_id=request_id)
        return global_event_counter

    _append_global_event_log(
        get_campaign_dir,
        event_record["event_text"],
        event_record["capture_summary"],
        request_id=request_id,
    )

    if etype == "looting":
        _log_event_status(event_record["capture_summary"], "ignored_looting", request_id=request_id)
        return global_event_counter

    return _store_event_history_entry(
        event_history,
        event_record["event_text"],
        global_event_counter=global_event_counter,
        save_campaign_history_fn=save_campaign_history_fn,
        world_state_update_fn=world_state_update_fn,
        etype=etype,
        actor=actor,
        target=target,
        msg=msg,
        actor_faction=actor_faction,
        target_faction=target_faction,
        capture_summary=event_record["capture_summary"],
        request_id=request_id,
    )


def generate_global_narrative_thread(
    event_history,
    player_context,
    load_settings,
    get_campaign_dir,
    load_prompt_component,
    call_llm,
    get_current_time_prefix,
    send_to_pipe,
    request_id=None,
):
    min_needed = 5
    if len(event_history) < min_needed:
        logging.warning(
            f"NARRATIVE: Not enough events to synthesize (have {len(event_history)},"
            + f" need {min_needed})."
        )
        return None

    settings = load_settings()
    ge_count = settings.get("global_events_count", 10)
    sample_size = min(len(event_history), max(ge_count, 100))
    last_chunk = event_history[-sample_size:]
    grouped_events = _group_events_by_location(last_chunk)
    events_text = _format_grouped_events(grouped_events)
    prefix = _request_prefix(request_id)
    logging.info(
        prefix
        + f"NARRATIVE: Grouped {len(last_chunk)} events into {len(grouped_events)} locations."
    )

    world_events_path = os.path.join(get_campaign_dir(), "world_events.txt")
    past_rumors_block = _load_recent_rumors_block(world_events_path)
    prompt = _build_world_synthesis_prompt(
        player_context,
        settings,
        events_text,
        past_rumors_block,
        load_prompt_component,
    )

    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": "Synthesize the rumors of the borderlands."},
    ]

    logging.info(prefix + "NARRATIVE: Calling LLM to synthesize world events...")
    rumor_text = call_llm(messages, request_type="world_rumor")
    if not rumor_text:
        return None

    rumor_text = _normalize_rumor_text(rumor_text)
    if len(rumor_text) <= 10:
        return None

    return _persist_world_rumor(
        rumor_text,
        world_events_path,
        get_current_time_prefix,
        send_to_pipe,
        request_id=request_id,
    )
