import logging
import traceback

from services.conversation_support import append_history_line, trim_history
from services.memory_service import maybe_rollup_character_memory


def _ensure_listener_profile(
    server,
    char_datas,
    name,
    get_local_context_and_id,
    allow_generation,
    request_id=None,
):
    if name in char_datas:
        return
    ctx, sid = get_local_context_and_id(name)
    char_datas[name] = server.get_character_data(
        name,
        ctx,
        char_id=sid,
        skip_generate=not allow_generation,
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
    if ":" in history_line:
        header, msg = history_line.split(":", 1)
        speaker_name = header.strip()
        speaker_faction = char_datas.get(speaker_name, {}).get("Faction", "None")
        server.record_event_to_history(
            "CHAT",
            speaker_name,
            player_name,
            msg.strip(),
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
    for name in listeners:
        try:
            is_overhearing = name not in npcs
            overheard_tag = "(Overheard) " if is_overhearing else ""
            allow_generation = name in (rich_profile_names or set())
            _ensure_listener_profile(
                server,
                char_datas,
                name,
                get_local_context_and_id,
                allow_generation,
                request_id=request_id,
            )
            append_history_line(
                char_datas[name],
                f"{time_prefix}{overheard_tag}{player_name}{mode_action}: {player_message}",
            )

            for history_line in history_lines:
                append_history_line(
                    char_datas[name],
                    f"{time_prefix}{overheard_tag}{history_line}",
                )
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

            if name == primary_npc:
                maybe_rollup_character_memory(
                    server,
                    name,
                    char_datas[name],
                    request_id=request_id,
                )
            trim_history(char_datas[name])

            storage_id = char_datas[name].get("ID", name)
            has_history = len(char_datas[name].get("ConversationHistory", [])) > 0
            if char_datas[name].get("_transient") and not has_history:
                logging.warning(
                    "[%s] SKIP SAVE: %s is using a transient fallback profile with no history."
                    + " Blocking disk override.",
                    request_id,
                    name,
                )
            elif server.should_save_profile(name, storage_id, char_datas[name]):
                server.save_character_data(storage_id, char_datas[name])
        except Exception as exc:
            logging.error(
                "[%s] CHAT HISTORY PERSIST FAILED for listener %s: %s",
                request_id,
                name,
                exc,
            )
            logging.debug(traceback.format_exc())


__all__ = ["persist_chat_history"]
