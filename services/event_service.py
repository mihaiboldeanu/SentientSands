import logging
import os
import re
import time

from config import EVENT_CONFIG
from services.file_service import (
    FILE_IO_LOCK,
    append_text_file,
    read_json_file,
    read_text_lines,
    write_json_file,
    write_text_file,
)
from services.utils import display_faction, extract_environment_fields


def save_campaign_history(event_history, get_campaign_dir):
    """Merge-append so a stale in-memory list can never clobber newer entries.

    Reads the current file under lock, adds entries missing from disk, writes
    back, and syncs the owner's list in place. Whole-file overwrites from
    detached snapshots (campaign switch A->B->A) used to lose events.
    The merged result keeps arrival order and is bounded to the configured
    history limit, so the disk file obeys the same cap as memory.
    """
    limit = max(1, int(EVENT_CONFIG.get("max_history", 500)))
    path = os.path.join(get_campaign_dir(), "event_history.json")
    with FILE_IO_LOCK:
        stored = read_json_file(path, default=[])
        if not isinstance(stored, list):
            stored = []
        merged = list(stored)
        seen = set(stored)
        for entry in event_history or []:
            if entry not in seen:
                seen.add(entry)
                merged.append(entry)
        bounded = merged[-limit:]
        write_json_file(path, bounded)
        if isinstance(event_history, list):
            event_history[:] = bounded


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


def _display_actor_target(actor, target, actor_faction, target_faction):
    actor_part = (
        f"{actor} ({actor_faction})" if actor_faction and actor_faction != "None" else actor
    )
    target_part = (
        f"{target} ({target_faction})" if target_faction and target_faction != "None" else target
    )
    return actor_part, target_part


def _resolve_event_location(player_context):
    town, _ = extract_environment_fields(player_context)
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
    actor_display = display_faction(actor_faction, player_faction)
    target_display = display_faction(target_faction, player_faction)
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
        if len(last_state_log) > EVENT_CONFIG["max_state_log"]:
            last_state_log.clear()
    return False


def _record_event_throttle(event_throttle, throttle_lock, throttle_key):
    now = time.time()
    with throttle_lock:
        last_time = event_throttle.get(throttle_key, 0)
        if now - last_time < EVENT_CONFIG["throttle_seconds"]:
            return True
        event_throttle[throttle_key] = now
        if len(event_throttle) > EVENT_CONFIG["max_throttle_entries"]:
            old_keys = [
                key
                for key, _ in sorted(event_throttle.items(), key=lambda item: item[1])[
                    : EVENT_CONFIG["max_throttle_entries"] // 2
                ]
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
        logging.exception("Failed to store global event: %s", capture_summary)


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
    if len(event_history) > EVENT_CONFIG["max_history"]:
        del event_history[: -EVENT_CONFIG["max_history"]]
    return global_event_counter


def _extract_event_location(event_line):
    if " @ " not in event_line:
        return "Unknown Region"
    try:
        parts = event_line.split(" @ ")
        if len(parts) > 1:
            return parts[1].split(":")[0].strip()
    except Exception:
        logging.debug("Failed to extract event location from: %s", event_line)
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
        recent_count = 2 * EVENT_CONFIG["min_events_for_synthesis"]
        for line in read_text_lines(world_events_path, default=[], log_label="world_events.txt")[
            -recent_count:
        ]:
            match = re.search(r"\[RUMOR:\s*(.*?)\]", line)
            if match:
                rumor_lines.append(f"- {match.group(1).strip()}")
        if rumor_lines:
            return "\nPREVIOUS RUMORS (Do NOT repeat these):\n" + "\n".join(
                rumor_lines[-EVENT_CONFIG["min_events_for_synthesis"] :]
            )
    except Exception:
        return ""
    return ""


def _build_world_synthesis_prompt(
    player_context, settings, events_text, past_rumors_block, load_prompt_component
):
    player_faction = player_context.get("faction", "The Nameless")
    template = load_prompt_component("prompt_world_synthesis.txt", "")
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


def _check_event_preconditions(msg):
    if not msg:
        return False
    return True


def _check_event_filters(
    event_record,
    last_state_log,
    state_lock,
    event_throttle,
    throttle_lock,
    etype,
    msg,
    request_id=None,
):
    state_key = f"{event_record['target_part']}|{etype}"
    if _record_duplicate_state(last_state_log, state_lock, state_key, msg):
        _log_event_status(event_record["capture_summary"], "duplicate_state", request_id=request_id)
        return False

    throttle_key = f"{etype}|{event_record['actor_part']}|{event_record['target_part']}|{msg}"
    if _record_event_throttle(event_throttle, throttle_lock, throttle_key):
        _log_event_status(event_record["capture_summary"], "throttled", request_id=request_id)
        return False

    return True


def _should_skip_event_type(etype, event_record, request_id=None):
    if etype in EVENT_CONFIG["ignored_event_types"]:
        _log_event_status(event_record["capture_summary"], "ignored", request_id=request_id)
        return True
    return False


def _log_and_store_event(
    event_record,
    get_campaign_dir,
    event_history,
    save_campaign_history_fn,
    world_state_update_fn,
    etype,
    actor,
    target,
    msg,
    actor_faction,
    target_faction,
    global_event_counter,
    request_id=None,
):
    _append_global_event_log(
        get_campaign_dir,
        event_record["event_text"],
        event_record["capture_summary"],
        request_id=request_id,
    )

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
    if not _check_event_preconditions(msg):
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

    if not _check_event_filters(
        event_record,
        last_state_log,
        state_lock,
        event_throttle,
        throttle_lock,
        etype,
        msg,
        request_id,
    ):
        return global_event_counter

    if _should_skip_event_type(etype, event_record, request_id):
        return global_event_counter

    return _log_and_store_event(
        event_record,
        get_campaign_dir,
        event_history,
        save_campaign_history_fn,
        world_state_update_fn,
        etype,
        actor,
        target,
        msg,
        actor_faction,
        target_faction,
        global_event_counter,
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
    check_revision_fn=None,
):
    min_needed = EVENT_CONFIG["min_events_for_synthesis"]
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
    if len(rumor_text) <= EVENT_CONFIG["min_rumor_length"]:
        return None

    # The model call above runs unlocked; a rewind may have landed while it
    # was in flight. Validate under the same lock as the append so a stale
    # rumor can never recreate future data.
    with FILE_IO_LOCK:
        if check_revision_fn is not None:
            check_revision_fn()
        return _persist_world_rumor(
            rumor_text,
            world_events_path,
            get_current_time_prefix,
            send_to_pipe,
            request_id=request_id,
        )


def rebuild_world_state(event_history, canon_characters):
    """Replay retained observations, without generating dialogue or executing game actions."""
    from services.world_state_service import reconcile_world_state, record_world_observation

    state = reconcile_world_state({}, canon_characters, {})
    pattern = r"(?:\[Day[^]]+\]\s*)?\[([^]]+)\] (.*?) -> (.*?): (.*)"
    for line in event_history:
        match = re.fullmatch(pattern, line)
        if not match:
            continue
        kind, actor, target, message = match.groups()
        target = target.split(" @ ", 1)[0]
        participants = []
        for text in (actor, target):
            name, sep, faction = text.rpartition(" (")
            participants.append(
                (name, faction[:-1]) if sep and faction.endswith(")") else (text, "None")
            )
        record_world_observation(
            state,
            kind,
            participants[0][0],
            participants[1][0],
            message,
            actor_faction=participants[0][1],
            target_faction=participants[1][1],
        )
    return state
