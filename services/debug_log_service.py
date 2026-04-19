import time

from config import DEFAULT_SETTINGS


def debug_logs_enabled(load_settings_fn=None, settings=None):
    default_enabled = bool(DEFAULT_SETTINGS.get("enable_debug_logs", True))
    if isinstance(settings, dict):
        return bool(settings.get("enable_debug_logs", default_enabled))
    if callable(load_settings_fn):
        try:
            loaded = load_settings_fn()
        except Exception:
            return default_enabled
        if isinstance(loaded, dict):
            return bool(loaded.get("enable_debug_logs", default_enabled))
    return default_enabled


def write_llm_debug_log(
    debug_log,
    primary_npc,
    mode,
    rich_prompt,
    player_message,
    messages=None,
    content=None,
    failed=False,
    content_label="RAW LLM RESPONSE",
    player_message_label="USER MESSAGE",
    request_id=None,
    enabled=True,
):
    if not enabled:
        return
    try:
        with open(debug_log, "a", encoding="utf-8") as handle:
            if content is None:
                handle.write(f"\n{'=' * 50}\n")
                handle.write(f"TIMESTAMP: {time.ctime()}\n")
                if request_id:
                    handle.write(f"REQUEST ID: {request_id}\n")
                handle.write(f"REQUEST FOR: {primary_npc} (Mode: {mode})\n")
                if messages:
                    handle.write("LLM INPUT:\n")
                    for index, message in enumerate(messages, start=1):
                        if not isinstance(message, dict):
                            continue
                        role = str(message.get("role", "unknown")).upper()
                        content_text = str(message.get("content", ""))
                        handle.write(f"- MESSAGE {index} [{role}]\n")
                        handle.write(f"{content_text}\n")
                else:
                    handle.write(f"PROMPT:\n{rich_prompt}\n")
                    handle.write(f"{player_message_label}: {player_message}\n")
                handle.write(f"{'-' * 30}\n")
            elif failed:
                handle.write("LLM RESPONSE FAILED (None)\n")
                handle.write(f"{'=' * 50}\n")
            else:
                handle.write(f"{content_label}:\n{content}\n")
                handle.write(f"{'=' * 50}\n")
    except Exception:
        logging.exception("Failed to write debug log file")


def build_prompt_budget_summary(section_defs, budgeted_sections, total_budget):
    if not isinstance(section_defs, list):
        section_defs = []
    if not isinstance(budgeted_sections, dict):
        budgeted_sections = {}

    section_bits = []
    trimmed = []
    actual_total = 0
    for section in section_defs:
        name = str(section.get("name", "")).strip()
        if not name:
            continue
        original_text = str(section.get("text", "") or "")
        final_text = str(budgeted_sections.get(name, "") or "")
        actual_total += len(final_text)
        section_bits.append(f"{name}={len(final_text)}")
        if len(final_text) < len(original_text):
            trimmed.append(name)

    parts = [f"PROMPT: total={actual_total}/{int(total_budget or 0)}"]
    if section_bits:
        parts.append("sections=" + " ".join(section_bits))
    if trimmed:
        parts.append("trimmed=" + ",".join(trimmed))
    return " ".join(parts)


def format_mission_debug_block(mission_result):
    if not mission_result:
        return ""
    lines = ["MISSION DEBUG:"]
    for key in ("mission_id", "status", "completed", "rewards_granted"):
        if key in mission_result:
            lines.append(f"- {key}: {mission_result.get(key)}")

    confirmed = mission_result.get("confirmed_rows", []) if isinstance(mission_result, dict) else []
    if confirmed:
        lines.append("- confirmed_rows:")
        for row in confirmed:
            bits = [str(row.get("kind", "unknown"))]
            if row.get("item"):
                bits.append(str(row.get("item")))
            if row.get("planned") not in (None, ""):
                bits.append(f"planned={row.get('planned')}")
            if row.get("confirmed") not in (None, ""):
                bits.append(f"confirmed={row.get('confirmed')}")
            if row.get("player_delta") not in (None, ""):
                bits.append(f"player_delta={row.get('player_delta')}")
            if row.get("npc_delta") not in (None, ""):
                bits.append(f"npc_delta={row.get('npc_delta')}")
            lines.append(f"  - {' | '.join(bits)}")
    return "\n".join(lines)


__all__ = [
    "build_prompt_budget_summary",
    "debug_logs_enabled",
    "format_mission_debug_block",
    "write_llm_debug_log",
]
