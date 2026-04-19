import logging
import traceback

from services.conversation_support import split_speaker_line
from services.memory_service import maybe_rollup_character_memory
from services.utils import append_history_line, trim_history


def load_character_profile(
    server,
    char_datas,
    name,
    get_local_context_and_id,
    *,
    allow_generation,
    id=None,
    request_id=None,
):
    if name in char_datas:
        return char_datas[name]

    # ID TRACKING: Log when loading profile for chat
    from services.utils import log_id_tracking

    ctx, local_id = get_local_context_and_id(name)
    resolved_id = id if id else local_id
    log_id_tracking(name, resolved_id, "CHAT_LOAD", context=request_id or "")

    char_datas[name] = server.get_character_data(
        name,
        ctx,
        id=resolved_id,
        skip_generate=not allow_generation,
        request_id=request_id,
    )
    return char_datas[name]


def _ensure_listener_profile(
    server,
    char_datas,
    name,
    get_local_context_and_id,
    allow_generation,
    request_id=None,
):
    load_character_profile(
        server,
        char_datas,
        name,
        get_local_context_and_id,
        allow_generation=allow_generation,
        request_id=request_id,
    )


def _build_history_lines(primary_npc, content, actions, name_to_id=None):
    # Create reverse lookup: id -> name
    id_to_name = {v: k for k, v in (name_to_id or {}).items()}

    def normalize_speaker(line):
        """Replace numeric ID speakers with their names"""
        speaker, speech = split_speaker_line(line)
        if speaker and speaker.isdigit() and speaker in id_to_name:
            return f"{id_to_name[speaker]}: {speech}"
        return line

    if "\n" not in content:
        history_line = content if ":" in content else f"{primary_npc}: {content}"
        history_line = normalize_speaker(history_line)
        history_entry = history_line
        if actions:
            history_entry += f" {' '.join(actions)}"
        return [history_entry]

    content_lines = [line for line in content.split("\n") if line.strip()]
    history_lines = []
    for index, line in enumerate(content_lines):
        history_line = line.strip()
        if ":" not in history_line:
            history_line = f"{primary_npc}: {history_line}"
        history_line = normalize_speaker(history_line)
        if index == len(content_lines) - 1 and actions:
            history_line += f" {' '.join(actions)}"
        history_lines.append(history_line)
    return history_lines


def _record_response_event(
    server,
    history_line,
    primary_npc,
    player_name,
    char_datas,
    primary_faction,
    player_faction,
    request_id=None,
):
    speaker_name, msg = split_speaker_line(history_line)
    if speaker_name:
        speaker_faction = char_datas.get(speaker_name, {}).get("Faction", "None")
        server.record_event_to_history(
            "CHAT",
            speaker_name,
            player_name,
            msg,
            actor_faction=speaker_faction,
            target_faction=player_faction,
            request_id=request_id,
        )
        return

    server.record_event_to_history(
        "CHAT",
        primary_npc,
        player_name,
        history_line,
        actor_faction=primary_faction,
        target_faction=player_faction,
        request_id=request_id,
    )


def _build_listener_prefix(time_prefix, name, npcs, player_name, mode_action):
    overheard_tag = "(Overheard) " if name not in npcs else ""
    return f"{time_prefix}{overheard_tag}{player_name}{mode_action}: "


def _append_listener_history(char_data, player_line, history_lines, time_prefix, name, npcs):
    append_history_line(char_data, player_line)
    overheard_tag = "(Overheard) " if name not in npcs else ""
    for history_line in history_lines:
        append_history_line(char_data, f"{time_prefix}{overheard_tag}{history_line}")


def _record_chat_events(
    server,
    history_lines,
    primary_npc,
    player_name,
    char_datas,
    primary_faction,
    player_faction,
    request_id=None,
):
    for history_line in history_lines:
        _record_response_event(
            server,
            history_line,
            primary_npc,
            player_name,
            char_datas,
            primary_faction,
            player_faction,
            request_id=request_id,
        )


def _save_listener_profile(server, name, char_data, mode=None, request_id=None):
    storage_id = char_data.get("ID", name)
    has_history = len(char_data.get("ConversationHistory", [])) > 0
    if char_data.get("_transient") and not has_history:
        logging.warning(
            "[%s] SKIP SAVE: %s is using a transient fallback profile with no history."
            + " Blocking disk override.",
            request_id,
            name,
        )
        return
    if server.should_save_profile(name, storage_id, char_data):
        # Only add to INTERACTIONS_INDEX for direct conversations (talk/whisper), not yelling
        server.save_character_data(storage_id, char_data, mode=mode)


def persist_chat_history(
    server,
    listeners,
    npcs,
    char_datas,
    primary_npc,
    player_name,
    mode_action,
    player_message,
    content,
    actions,
    get_local_context_and_id,
    rich_profile_names,
    mode=None,
    request_id=None,
    name_to_id=None,
):
    time_prefix = server.get_current_time_prefix()
    player_faction = server.PLAYER_CONTEXT.get("faction", "None")
    primary_faction = char_datas.get(primary_npc, {}).get("Faction", "None")
    server.record_event_to_history(
        "CHAT",
        player_name,
        primary_npc,
        player_message,
        actor_faction=player_faction,
        target_faction=primary_faction,
        request_id=request_id,
    )

    history_lines = _build_history_lines(primary_npc, content, actions, name_to_id)
    _record_chat_events(
        server,
        history_lines,
        primary_npc,
        player_name,
        char_datas,
        primary_faction,
        player_faction,
        request_id=request_id,
    )
    for name in listeners:
        try:
            allow_generation = name in (rich_profile_names or set())
            _ensure_listener_profile(
                server,
                char_datas,
                name,
                get_local_context_and_id,
                allow_generation,
                request_id=request_id,
            )
            _append_listener_history(
                char_datas[name],
                _build_listener_prefix(time_prefix, name, npcs, player_name, mode_action)
                + player_message,
                history_lines,
                time_prefix,
                name,
                npcs,
            )

            if name == primary_npc:
                maybe_rollup_character_memory(
                    server,
                    name,
                    char_datas[name],
                    request_id=request_id,
                )
            trim_history(char_datas[name])
            _save_listener_profile(server, name, char_datas[name], mode=mode, request_id=request_id)
        except Exception as exc:
            logging.error(
                "[%s] CHAT HISTORY PERSIST FAILED for listener %s: %s",
                request_id,
                name,
                exc,
            )
            logging.debug(traceback.format_exc())


__all__ = ["load_character_profile", "persist_chat_history"]
