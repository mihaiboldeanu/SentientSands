import logging

from config import LONG_TERM_MEM, MEMORY_CONFIG, SHORT_TERM_MEM
from services.llm_service import robust_json_parse
from services.utils import clean_memory_line, clip_text


def _load_prompt_component(server, filename, default_text=""):
    loader = getattr(server, "load_prompt_component", None)
    if callable(loader):
        return loader(filename, default_text)
    return default_text


def _normalize_memory_codes(values, code_map):
    normalized = []
    seen = set()
    for raw in values or []:
        code = None
        if isinstance(raw, int):
            code = raw if raw in code_map else None
        else:
            text = str(raw or "").strip().lower()
            if not text:
                continue
            if text.isdigit():
                candidate = int(text)
                code = candidate if candidate in code_map else None
            else:
                code = code_map.get(text)
        if code is None or code in seen:
            continue
        seen.add(code)
        normalized.append(code)
    return normalized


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
        legacy = data.get("MemorySummary", "")
        if legacy:
            return legacy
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
    system_template = _load_prompt_component(server, "prompt_memory_system.txt", "")
    user_template = _load_prompt_component(server, "prompt_memory_user.txt", "")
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

    memories["short_term"] = _normalize_memory_codes(memories.get("short_term", []), SHORT_TERM_MEM)
    memories["long_term"] = _normalize_memory_codes(memories.get("long_term", []), LONG_TERM_MEM)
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

    short_term = _normalize_memory_codes(result.get("ShortTermMemories", []), SHORT_TERM_MEM)
    if short_term:
        existing = memories.setdefault("short_term", [])
        memories["short_term"] = _normalize_memory_codes(existing + short_term, SHORT_TERM_MEM)

    long_term = _normalize_memory_codes(result.get("LongTermMemories", []), LONG_TERM_MEM)
    if long_term:
        existing = memories.setdefault("long_term", [])
        memories["long_term"] = _normalize_memory_codes(existing + long_term, LONG_TERM_MEM)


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

    memories["summary_cursor"] = summary_cursor
    if memories.get("short_term") or memories.get("long_term"):
        char_data["memories"] = memories
    elif "memories" in char_data:
        char_data["memories"] = memories
    return changed


__all__ = ["maybe_rollup_character_memory"]
