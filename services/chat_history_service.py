import logging
import traceback

from services.conversation_support import split_speaker_line
from services.memory_service import maybe_rollup_character_memory


def trim_history(data_obj, limit=250):
    if len(data_obj.get("ConversationHistory", [])) > limit:
        data_obj["ConversationHistory"] = data_obj["ConversationHistory"][-limit:]


def append_history_line(data_obj, line, limit=250):
    data_obj.setdefault("ConversationHistory", []).append(line)
    trim_history(data_obj, limit=limit)


def load_character_profile(
    server,
    char_datas,
    name,
    get_local_context_and_id,
    *,
    allow_generation,
    char_id=None,
    request_id=None,
):
    if name in char_datas:
        return char_datas[name]
    ctx, local_id = get_local_context_and_id(name)
    resolved_id = char_id if char_id else local_id
    char_datas[name] = server.get_character_data(
        name,
        ctx,
        char_id=resolved_id,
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


def _build_history_lines(primary_npc, content, actions):
    if "\n" not in content:
        history_line = content if ":" in content else f"{primary_npc}: {content}"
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


def _save_listener_profile(server, name, char_data, request_id=None):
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
        server.save_character_data(storage_id, char_data)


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
    request_id=None,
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

    history_lines = _build_history_lines(primary_npc, content, actions)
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
            _save_listener_profile(server, name, char_datas[name], request_id=request_id)
        except Exception as exc:
            logging.error(
                "[%s] CHAT HISTORY PERSIST FAILED for listener %s: %s",
                request_id,
                name,
                exc,
            )
            logging.debug(traceback.format_exc())


__all__ = ["append_history_line", "load_character_profile", "persist_chat_history", "trim_history"]
