"""
Common utility functions shared across all services.

This module centralizes frequently-used helper functions to reduce
code duplication and improve maintainability.
"""

import logging
import os
import re
from datetime import UTC, datetime
from typing import Any


def build_profile_path(characters_dir: str, id: Any) -> str:
    return os.path.join(characters_dir, f"{sanitize_name(id)}.json")


def resolve_id(name: Any, id: Any = None) -> str:
    clean_id = meaningful_id(id)
    return clean_id or normalize_profile_lookup(name)[0]


REASONING_TAG_NAMES = ("think", "thinking", "thought", "reasoning", "reason")


def sanitize_llm_text(text):
    if not text:
        return ""

    replacements = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)

    text = text.replace("\r\n", "\n")
    text = text.replace("\\n", "\n")
    text = text.replace("\\r", "")
    return text


def _strip_reasoning_markup(content, current_model_key=""):
    """Strip explicit model reasoning channels; never guess from spoken words."""
    tags = "|".join(REASONING_TAG_NAMES)
    content = re.sub(
        rf"<({tags})\b[^>]*>.*?</\1\s*>", "", str(content or ""), flags=re.DOTALL | re.IGNORECASE
    )
    content = re.sub(rf"<(?:{tags})\b[^>]*>.*$", "", content, flags=re.DOTALL | re.IGNORECASE)
    # Some chat templates omit the opening tag but still emit a closing delimiter.
    content = re.split(rf"</(?:{tags})\s*>", content, flags=re.IGNORECASE)[-1]
    return content.strip()


def parse_game_timestamp(text: Any) -> int | None:
    match = re.search(r"\[Day (\d+)(?:, (\d+):(\d+))?\]", str(text or ""))
    if not match:
        return None
    day = int(match.group(1))
    hour = int(match.group(2) or 0)
    minute = int(match.group(3) or 0)
    return (day * 24 * 60) + (hour * 60) + minute


def game_time_minutes(context):
    return sum(
        int((context or {}).get(key, 0) or 0) * scale
        for key, scale in (("day", 1440), ("hour", 60), ("minute", 1))
    )


def normalize_faction_key(faction_name: Any) -> str:
    if not faction_name:
        return ""
    return str(faction_name).lower().replace("the ", "").strip().replace("'", "")


def extract_environment_fields(context: dict | None) -> tuple[str, str]:
    if not isinstance(context, dict):
        return "", ""
    environment = context.get("environment", {})
    if not isinstance(environment, dict):
        return "", ""
    town = str(environment.get("town_name", "")).strip()
    biome = str(environment.get("biome", "")).strip()
    return town, biome


def extract_day_value(context: dict | None, default: int = 0) -> int:
    if not isinstance(context, dict):
        return int(default)
    day = context.get("day", default)
    try:
        return int(day)
    except Exception:
        return int(default)


def get_text_field(obj: dict | None, key: str, default: str = "") -> str:
    if not isinstance(obj, dict):
        return default
    value = obj.get(key, default)
    return str(value) if value is not None else default


def get_list_field(obj: dict | None, key: str, default=None) -> list:
    if default is None:
        default = []
    if not isinstance(obj, dict):
        return list(default)
    value = obj.get(key, default)
    return list(value) if isinstance(value, list) else list(default)


def deterministic_choice(seed: str, options: list) -> Any:
    import random

    if not options:
        return None
    if not seed:
        return random.choice(options)
    return random.Random(seed).choice(options)


def build_seed_string(*parts: str) -> str:
    cleaned = [str(part).strip().lower() for part in parts if str(part).strip()]
    return "|".join(cleaned)


def is_meaningful_value(value: Any, unknown: str = "Unknown", none_value: str = "None") -> bool:
    text = str(value or "").strip()
    return bool(text and text not in (unknown, none_value))


def first_meaningful_value(*values: Any, default: Any = "") -> Any:
    unknown = "Unknown"
    none_value = "None"
    for value in values:
        text = str(value or "").strip()
        if text and text not in (unknown, none_value):
            return value
    return default


def clean_string(value: Any, default: str = "") -> str:
    text = str(value or "").strip()
    return text or default


def sanitize_name(value: Any) -> str:
    return re.sub(r"[^a-zA-Z0-9 _-]", "", str(value)).strip()


def clip_text(text: str, max_chars: int = 120) -> str:
    text = normalize_whitespace(text)
    if len(text) <= max_chars:
        return text

    for marker in [". ", "! ", "? ", "; ", ", "]:
        idx = text.rfind(marker, 0, max_chars)
        if idx > 35:
            return text[: idx + 1].strip()

    idx = text.rfind(" ", 0, max_chars - 3)
    if idx > 20:
        return text[:idx].strip() + "..."
    return text[: max_chars - 3].strip() + "..."


def extract_speaker_and_text(history_line: Any) -> tuple[str | None, str | None]:
    raw_str = str(history_line or "")
    # Must check for Overheard before cleaning, as clean_memory_line removes the tag
    if "(Overheard)" in raw_str:
        return None, None

    cleaned = clean_memory_line(raw_str)
    if ":" not in cleaned:
        return None, None

    speaker, text = cleaned.split(":", 1)

    # Remove trailing bracketed info from speaker (e.g., "Name [Faction]" -> "Name")
    speaker = speaker.split(" [", 1)[0].strip()

    return speaker, text.strip()


def clean_memory_line(line: Any) -> str:

    text = re.sub(r"\[Day \d+(?:, \d+:\d+)?\]\s*", "", str(line or "")).strip()
    text = text.replace("(Overheard) ", "")
    text = re.sub(r"\[\s*(?:ACTION|TASK|TAG):[^\]]+\]", "", text).strip()
    return normalize_whitespace(text)


def normalize_list_value(value: Any) -> list[Any]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


def normalize_dict_value(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return {}


def coerce_int(value: Any, default: int = 0) -> int:
    try:
        return int(value if value not in (None, "") else default)
    except Exception:
        return default


def coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value if value not in (None, "") else default)
    except Exception:
        return default


def coerce_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("true", "yes", "1", "on")
    return bool(value) if value else default


def normalize_whitespace(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def contains_any_keyword(text: str, keywords: tuple | list) -> bool:
    if not text:
        return False
    text_lower = str(text).lower()
    return any(keyword.lower() in text_lower for keyword in keywords if keyword)


def normalize_key(value: object) -> str:
    return normalize_whitespace(value).lower()


def display_name(value: object) -> str:
    text = normalize_whitespace(value)
    if not text:
        return ""
    return text.title() if text.lower() == text or text.upper() == text else text


def format_distance(dist: float, show_units: bool = True) -> str:
    from config import DISTANCE_CONFIG

    immediate_threshold = DISTANCE_CONFIG.get("immediate_handoff_threshold", 2.5)
    close_threshold = DISTANCE_CONFIG.get("close_handoff_threshold", 6.0)

    if dist < immediate_threshold:
        return "Immediate handoff range"
    elif dist <= close_threshold:
        unit = "m" if show_units else ""
        return f"Close ({dist:.1f}{unit})"
    else:
        unit = "m" if show_units else ""
        return f"Not in handoff range ({dist:.1f}{unit})"


def is_within_distance(actual_dist: float | None, threshold: float) -> bool:
    if actual_dist is None:
        return True
    return actual_dist <= threshold


def display_faction(faction: str | None, player_faction: str | None = None) -> str:
    if faction == "Nameless" or (player_faction and faction == player_faction):
        return f"Player's Squad: {player_faction or faction}"
    return faction or ""


def dedupe_preserve_latest(items: list) -> list:
    seen = set()
    result_reversed = []
    for item in reversed(items):
        if item not in seen:
            seen.add(item)
            result_reversed.append(item)
    return list(reversed(result_reversed))


def dedupe_actions(actions):
    seen = set()
    ordered = []
    for action in actions or []:
        text = str(action or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    return ordered


def append_unique_action(actions, action):
    text = str(action or "").strip()
    if not text:
        return actions
    if text not in set(str(existing or "").strip() for existing in actions or []):
        actions.append(text)
    return actions


def get_character_role_type(ctx_or_profile: dict) -> str:
    from config import ROLE_TOKENS

    job = str(ctx_or_profile.get("Job", "") or "").lower()
    faction = str(ctx_or_profile.get("Faction", "") or "").lower()
    role_haystack = f"{job} {faction}".lower()

    for role_type, tokens in ROLE_TOKENS.items():
        if role_type == "labor":
            if any(token in role_haystack for token in tokens) or "slave" in faction:
                return "laborer"
        if any(token in role_haystack for token in tokens):
            return role_type

    return "unknown"


def normalize_profile_lookup(name: str | None, id: str | None = None) -> tuple[str, str | None]:
    name, _, token = normalize_whitespace(name).partition("|")
    value = id if id not in (None, "") else token.split("|", 1)[0]
    value = re.sub(r"^(?:hand_|npc_)", "", str(value or "").strip(), flags=re.IGNORECASE)
    return name.strip(), value or None


def numeric_id(value):
    _, value = normalize_profile_lookup("", str(value or "").rsplit("|", 1)[-1])
    return value if value and value.lstrip("-").isdigit() else None


def meaningful_id(value: Any) -> str:
    cleaned = clean_string(value)
    if not is_meaningful_value(cleaned):
        return ""
    if cleaned.lower() in {"none", "null", "nil", "unknown"}:
        return ""
    # Strip game prefixes like "hand_" that create duplicate profiles
    _, cleaned = normalize_profile_lookup("", cleaned)
    return sanitize_name(cleaned)


def trim_history(data_obj: dict, limit: int = 250):
    if len(data_obj.get("ConversationHistory", [])) > limit:
        removed = len(data_obj["ConversationHistory"]) - limit
        data_obj["ConversationHistory"] = data_obj["ConversationHistory"][-limit:]
        memories = data_obj.get("memories", {})
        if "summary_cursor" in memories:
            memories["summary_cursor"] = max(0, memories["summary_cursor"] - removed)


def append_history_line(data_obj: dict, line: Any, limit: int = 250):
    data_obj.setdefault("ConversationHistory", []).append(line)
    trim_history(data_obj, limit=limit)


def normalize_value(value: Any, default_value: Any) -> Any:
    if isinstance(default_value, bool):
        return coerce_bool(value, default=default_value)
    if isinstance(default_value, int) and not isinstance(default_value, bool):
        return coerce_int(value, default=default_value)
    if isinstance(default_value, float):
        return coerce_float(value, default=default_value)
    if isinstance(default_value, list):
        return normalize_list_value(value)
    if value is None:
        return default_value
    return value


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def log_id_tracking(name, npc_id, action, context=""):
    logging.debug("%s: NPC=%s id=%s context=%s", action, name, npc_id, context)


def normalize_memory_codes(values, code_map):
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
