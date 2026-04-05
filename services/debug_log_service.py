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
                        handle.write(f"- MESSAGE {index}: role={role}\n")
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
        pass


def _compact_value(value, default="unknown"):
    text = str(value or "").strip()
    return text if text else default


def build_compact_player_summary(player_ctx):
    if not player_ctx:
        return "PLAYER: unavailable"

    med = player_ctx.get("medical", {}) if isinstance(player_ctx, dict) else {}
    env = player_ctx.get("environment", {}) if isinstance(player_ctx, dict) else {}
    if not isinstance(med, dict):
        med = {}
    if not isinstance(env, dict):
        env = {}

    hunger = med.get("hunger", 300)
    blood = med.get("blood", 100)
    max_blood = med.get("max_blood", 100)
    blood_pct = blood / max_blood if max_blood > 0 else 1.0

    if med.get("is_unconscious"):
        condition = "unconscious"
    elif hunger < 80:
        condition = "starving"
    elif hunger < 200:
        condition = "hungry"
    elif blood_pct < 0.5:
        condition = "critical"
    elif blood_pct < 0.85:
        condition = "injured"
    else:
        condition = "stable"

    location_bits = []
    town = _compact_value(env.get("town_name"), "")
    biome = _compact_value(env.get("biome"), "")
    if town:
        location_bits.append(town)
    if biome and biome != town:
        location_bits.append(biome)
    location = " / ".join(location_bits) if location_bits else "wilderness"

    return (
        "PLAYER: "
        f"race={_compact_value(player_ctx.get('race'), 'Unknown')} "
        f"gender={_compact_value(player_ctx.get('gender'), 'Unknown')} "
        f"faction={_compact_value(player_ctx.get('faction'), 'Nameless')} "
        f"money={int(player_ctx.get('money', 0) or 0)} "
        f"condition={condition} "
        f"location={location}"
    )


def build_compact_inventory_summary(player_ctx):
    if not player_ctx:
        return "INVENTORY: unavailable"

    inventory = player_ctx.get("inventory", [])
    if not inventory:
        return "INVENTORY: empty"

    visible_count = 0
    concealed_count = 0
    for item in inventory:
        if not isinstance(item, dict):
            continue
        if item.get("equipped", False):
            visible_count += int(item.get("count", 1) or 1)
        else:
            concealed_count += int(item.get("count", 1) or 1)

    return f"INVENTORY: visible={visible_count} concealed={concealed_count}"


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


def write_llm_debug_short_log(
    debug_log,
    primary_npc,
    mode,
    participants,
    listeners,
    player_summary,
    inventory_summary,
    mission_summary,
    prompt_summary,
    recent_exchange_count,
    player_message,
    content=None,
    mission_result=None,
    failed=False,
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
                handle.write(
                    f"PARTICIPANTS: {len(participants or [])} | {', '.join(participants or [])}\n"
                )
                handle.write(f"LISTENERS: {len(listeners or [])} | {', '.join(listeners or [])}\n")
                handle.write(f"{player_summary}\n")
                handle.write(f"{inventory_summary}\n")
                handle.write(f"{mission_summary}\n")
                handle.write(f"{prompt_summary}\n")
                handle.write(f"RECENT EXCHANGES: {int(recent_exchange_count or 0)}\n")
                handle.write(f"USER MESSAGE: {player_message}\n")
                handle.write(f"{'-' * 30}\n")
            elif failed:
                handle.write("LLM RESPONSE FAILED (None)\n")
                handle.write(f"{'=' * 50}\n")
            else:
                handle.write(f"RAW LLM RESPONSE:\n{content}\n")
                mission_debug = format_mission_debug_block(mission_result)
                if mission_debug:
                    handle.write(f"{mission_debug}\n")
                handle.write(f"{'=' * 50}\n")
    except Exception:
        pass


def format_mission_debug_block(mission_result):
    if not mission_result:
        return ""
    lines = ["MISSION DEBUG:"]
    for key in ("mission_id", "status", "completed", "rewards_granted"):
        if key in mission_result:
            lines.append(f"- {key}: {mission_result.get(key)}")

    transfer_debug = (
        mission_result.get("transfer_debug") if isinstance(mission_result, dict) else None
    )
    if isinstance(transfer_debug, dict):
        lines.append(f"- pending_transfer_count: {transfer_debug.get('pending_transfer_count', 0)}")
        pending = transfer_debug.get("pending_transfers", []) or []
        if pending:
            lines.append("- planned_transfers:")
            for entry in pending:
                bits = [entry.get("kind", "unknown")]
                if entry.get("item"):
                    bits.append(str(entry.get("item")))
                if entry.get("count") not in (None, ""):
                    bits.append(f"x{entry.get('count')}")
                if entry.get("cats"):
                    bits.append(f"{entry.get('cats')} cats")
                lines.append(f"  - {' | '.join(bits)}")
        confirmed = transfer_debug.get("confirmed_rows", []) or []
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

    reconciliation = (
        mission_result.get("reconciliation") if isinstance(mission_result, dict) else None
    )
    pending_transfer_count = reconciliation.get("pending_transfer_count", 0)
    if isinstance(reconciliation, dict) and reconciliation:
        lines.append(f"- reconciliation_status: {reconciliation.get('status')}")
        lines.append(f"- reconciliation_pending_transfer_count: {pending_transfer_count}")
    return "\n".join(lines)


__all__ = [
    "build_compact_inventory_summary",
    "build_compact_player_summary",
    "build_prompt_budget_summary",
    "debug_logs_enabled",
    "format_mission_debug_block",
    "write_llm_debug_log",
    "write_llm_debug_short_log",
]
