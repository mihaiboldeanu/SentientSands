import logging
import re
import traceback

from config import (
    CHAT_CONFIG,
    LONG_TERM_MEM,
    MEMORY_CONFIG,
    SHORT_TERM_MEM,
)
from services.dialogue import dialogue_lines, split_speaker_line
from services.file_service import FILE_IO_LOCK, read_json_file
from services.llm_service import robust_json_parse
from services.utils import (
    append_history_line,
    build_profile_path,
    clean_memory_line,
    clip_text,
    game_time_minutes,
    normalize_key,
    normalize_memory_codes,
)

_HISTORY_TIMESTAMP_RE = re.compile(r"^\[Day \d+(?:, \d+:\d+)?\]\s*")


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


def _build_history_lines(primary_npc, content, actions, name_to_id=None):
    speakers = list(name_to_id or {})
    lines = [
        f"{line.speaker}: {line.text}" for line in dialogue_lines(content, primary_npc, speakers)
    ]
    if not lines:
        lines = [f"{primary_npc}: ..."]
    if actions:
        lines[-1] += " " + " ".join(actions)
    return lines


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


def persist_profile_lines(server, storage_id, profile, lines, *, relation_delta=0, mode=None):
    with FILE_IO_LOCK:
        server.check_revision()
        path = build_profile_path(server.CHARACTERS_DIR, storage_id)
        latest = read_json_file(path, default=None)
        if not latest:
            latest = dict(profile)
            # The caller already applied the judgment to its in-memory profile.
            relation_delta = 0
        for line in lines:
            append_history_line(latest, line)
        if relation_delta:
            previous = int(latest.get("Relation", 0))
            latest["Relation"] = max(
                -100, min(100, int(latest.get("Relation", 0)) + relation_delta)
            )
            latest.setdefault("relation_history", []).append(
                {
                    "at": game_time_minutes(server.PLAYER_CONTEXT),
                    "delta": latest["Relation"] - previous,
                }
            )
        if server.should_save_profile(latest.get("Name", storage_id), storage_id, latest):
            server.save_character_data(storage_id, latest, mode=mode)
        profile.clear()
        profile.update(latest)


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
    relation_deltas=None,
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
    primary_error = None
    for name in listeners:
        try:
            allow_generation = name in (rich_profile_names or set())
            load_character_profile(
                server,
                char_datas,
                name,
                get_local_context_and_id,
                allow_generation=allow_generation,
                request_id=request_id,
            )
            prefix = time_prefix + ("(Overheard) " if name not in npcs else "")
            lines = [
                _build_listener_prefix(time_prefix, name, npcs, player_name, mode_action)
                + player_message,
                *(prefix + line for line in history_lines),
            ]
            persist_profile_lines(
                server,
                char_datas[name].get("ID", name),
                char_datas[name],
                lines,
                relation_delta=(relation_deltas or {}).get(name, 0),
                mode=mode,
            )
            if name == primary_npc:
                server.schedule_memory(
                    name, char_datas[name].get("ID", name), request_id=request_id
                )
        except Exception as exc:
            logging.error(
                "[%s] CHAT HISTORY PERSIST FAILED for listener %s: %s",
                request_id,
                name,
                exc,
            )
            logging.debug(traceback.format_exc())
            if name == primary_npc and primary_error is None:
                primary_error = exc
    if primary_error is not None:
        # The speaking NPC's own history is part of a successful chat: a saved
        # mission reward must never outlive its recorded conversation. Overhearer
        # failures above stay best-effort.
        raise primary_error


def _clean_history_prompt_line(line):
    cleaned = _HISTORY_TIMESTAMP_RE.sub("", str(line or "").strip())
    return re.sub(r"^\(Overheard\)\s*", "", cleaned).strip()


def _is_player_history_line(line, player_name):
    if not player_name:
        return False
    pattern = rf"^{re.escape(str(player_name).strip())}(?:\s+\[[^\]]+\])?:\s*"
    return bool(re.match(pattern, str(line or "").strip()))


def _primary_name_keys(primary_npc):
    if primary_npc is None:
        return set()
    if isinstance(primary_npc, (list, tuple, set)):
        names = primary_npc
    else:
        names = (primary_npc,)
    return {normalize_key(name) for name in names if normalize_key(name)}


def _speaker_matches_primary(speaker, primary_keys):
    speaker_key = normalize_key(str(speaker or "").split(" [", 1)[0])
    return bool(speaker_key and speaker_key in primary_keys)


def _is_low_signal_assistant_history(content):
    return not re.sub(r"[\s._=\-]+", "", str(content or ""))


def build_recent_history_messages(
    data,
    player_name,
    raw_line_limit=None,
    primary_npc=None,
    mode=None,
):
    if raw_line_limit is None:
        raw_line_limit = int(CHAT_CONFIG.get("npc_profile_history_lines", 8))

    history = data.get("ConversationHistory", [])
    if not isinstance(history, list) or not history:
        return []

    direct_mode = (mode or "").lower() in ("talk", "whisper")
    primary_keys = _primary_name_keys(primary_npc)
    messages = []
    current_role = None
    current_lines = []
    for raw_line in history[-raw_line_limit:]:
        cleaned = _clean_history_prompt_line(raw_line)
        if not cleaned:
            continue

        role = "user" if _is_player_history_line(cleaned, player_name) else "assistant"
        speaker, text = split_speaker_line(cleaned)
        if role == "assistant":
            if (
                direct_mode
                and primary_keys
                and speaker
                and not _speaker_matches_primary(speaker, primary_keys)
            ):
                continue
            content = text if direct_mode and speaker else cleaned
            if direct_mode:
                content = clean_memory_line(content)
            if _is_low_signal_assistant_history(content):
                continue
        else:
            content = cleaned if speaker else text
        if not content:
            continue

        if role != current_role and current_lines:
            messages.append({"role": current_role, "content": "\n".join(current_lines)})
            current_lines = []
        current_role = role
        current_lines.append(content)

    if current_role and current_lines:
        messages.append({"role": current_role, "content": "\n".join(current_lines)})
    return messages


def build_memory_prompt_sections(data, raw_line_limit=None):
    if raw_line_limit is None:
        raw_line_limit = int(CHAT_CONFIG.get("npc_profile_history_lines", 8))
    history = data.get("ConversationHistory", [])
    summary = render_memory_summary(data)

    sections = {"summary": "", "recent": ""}
    if summary:
        sections["summary"] = summary

    if history:
        recent_lines = history[-raw_line_limit:]
        sections["recent"] = "[RECENT EXCHANGES]\n" + "\n".join(recent_lines)

    return sections


def render_memory_summary(data):
    if isinstance(data, dict):
        bullets = []
        memories = data.get("memories")
        if isinstance(memories, dict):
            bullets = memories.get("summary_bullets", [])
        if bullets:
            cleaned = [clip_text(bullet, 220) for bullet in bullets]
            cleaned = [b for b in cleaned if b]
            if cleaned:
                return "Remembered interaction beats:\n" + "\n".join(f"- {b}" for b in cleaned)
    return ""


def _render_summary_bullets(bullets):
    return render_memory_summary({"memories": {"summary_bullets": bullets}})


def _build_memory_prompt(server, name, char_data, chunk_lines, existing_summary="", compact=False):
    race = char_data.get("Race", "Unknown")
    faction = char_data.get("Faction", "Unknown")
    job = char_data.get("Job", "None")
    relation = char_data.get("Relation", 0)
    memory_mode = "compress" if compact else "summarize"
    lines_text = "\n".join(chunk_lines)
    summary_text = existing_summary.strip() or "(none)"
    system_template = server.load_prompt_component("prompt_memory_system.txt", "")
    user_template = server.load_prompt_component("prompt_memory_user.txt", "")
    return [
        {
            "role": "system",
            "content": system_template,
        },
        {
            "role": "user",
            "content": user_template.format(
                memory_mode=memory_mode,
                name=name,
                race=race,
                faction=faction,
                job=job,
                relation=relation,
                summary_text=summary_text,
                lines_text=lines_text,
            ),
        },
    ]


def _merge_memory_state(char_data):
    memories = char_data.get("memories")
    if not isinstance(memories, dict):
        memories = {}

    memories.setdefault("short_term", [])
    memories.setdefault("long_term", [])
    memories.setdefault("summary_cursor", 0)
    memories.setdefault("summary_bullets", [])

    memories["short_term"] = normalize_memory_codes(memories.get("short_term", []), SHORT_TERM_MEM)
    memories["long_term"] = normalize_memory_codes(memories.get("long_term", []), LONG_TERM_MEM)
    memories["summary_cursor"] = max(0, int(memories.get("summary_cursor", 0) or 0))
    memories["summary_bullets"] = [
        bullet
        for bullet in (clip_text(item, 240) for item in memories.get("summary_bullets", []))
        if bullet
    ]
    char_data["memories"] = memories
    return memories


def _store_memory_result(memories, result):
    bullet = clip_text(result.get("SummaryBullet", ""), 240)
    if bullet:
        memories.setdefault("summary_bullets", []).append(bullet)

    short_term = normalize_memory_codes(result.get("ShortTermMemories", []), SHORT_TERM_MEM)
    if short_term:
        existing = memories.setdefault("short_term", [])
        memories["short_term"] = normalize_memory_codes(existing + short_term, SHORT_TERM_MEM)

    long_term = normalize_memory_codes(result.get("LongTermMemories", []), LONG_TERM_MEM)
    if long_term:
        existing = memories.setdefault("long_term", [])
        memories["long_term"] = normalize_memory_codes(existing + long_term, LONG_TERM_MEM)


def _compress_summary_bullets(server, name, char_data, memories, request_id=None):
    summary_bullets = list(memories.get("summary_bullets", []) or [])
    if len(summary_bullets) <= 1:
        return False

    prompt = _build_memory_prompt(
        server,
        name,
        char_data,
        summary_bullets,
        existing_summary=_render_summary_bullets(summary_bullets),
        compact=True,
    )
    logging.info("[%s] MEMORY: Compressing %s summary bullets", request_id, name)
    response = server.call_llm(prompt, request_type="npc_memory_summary")
    if not response:
        return False

    try:
        parsed = robust_json_parse(response)
    except Exception:
        parsed = None

    if not parsed:
        compressed = clip_text(response, 220)
    else:
        compressed = clip_text(parsed.get("SummaryBullet", ""), 220)
    if not compressed:
        return False

    memories["summary_bullets"] = [compressed]
    return True


def maybe_rollup_character_memory(server, name, char_data, request_id=None):
    if not isinstance(char_data, dict):
        return False

    history = char_data.get("ConversationHistory", [])
    if not isinstance(history, list) or not history:
        return False

    recent_limit = max(1, int(MEMORY_CONFIG.get("summary_tail_lines", 8)))
    chunk_lines = max(1, int(MEMORY_CONFIG.get("summary_chunk_lines", 8)))
    summary_limit = max(1, int(MEMORY_CONFIG.get("summary_bullet_limit", 4)))

    memories = _merge_memory_state(char_data)
    summary_cursor = max(0, int(memories.get("summary_cursor", 0) or 0))
    rollup_end = max(0, len(history) - recent_limit)
    target_end = (rollup_end // chunk_lines) * chunk_lines
    changed = False

    while summary_cursor + chunk_lines <= target_end:
        chunk = [
            clean_memory_line(line)
            for line in history[summary_cursor : summary_cursor + chunk_lines]
        ]
        chunk = [line for line in chunk if line]
        if not chunk:
            summary_cursor += chunk_lines
            continue

        logging.info(
            "[%s] MEMORY: Summarizing %s lines %s-%s",
            request_id,
            name,
            summary_cursor + 1,
            summary_cursor + len(chunk),
        )
        prompt = _build_memory_prompt(
            server,
            name,
            char_data,
            chunk,
            existing_summary=_render_summary_bullets(memories.get("summary_bullets", [])),
            compact=False,
        )
        response = server.call_llm(prompt, request_type="npc_memory_summary")
        result = None
        if response:
            try:
                result = robust_json_parse(response)
            except Exception:
                result = None

        if not result:
            result = {
                "SummaryBullet": clip_text(" ".join(chunk), 240),
            }

        _store_memory_result(memories, result)
        summary_cursor += chunk_lines
        changed = True

        if len(memories.get("summary_bullets", [])) > summary_limit:
            changed = (
                _compress_summary_bullets(server, name, char_data, memories, request_id=request_id)
                or changed
            )
        break  # One chunk per worker turn; the continuation joins the back of the queue.

    memories["summary_cursor"] = summary_cursor
    if memories.get("short_term") or memories.get("long_term"):
        char_data["memories"] = memories
    elif "memories" in char_data:
        char_data["memories"] = memories
    return changed
