from config import (
    ACTION_INTENT_CONFIG,
    HARSH_KEYWORDS,
    HELPFUL_KEYWORDS,
    INTENT_PHRASES,
    TRADE_INTENT_PHRASES,
)
from services.utils import extract_speaker_and_text, parse_game_timestamp

MAX_DIRECT_HISTORY_LINES = ACTION_INTENT_CONFIG["direct_history_lines"]
MAX_DIRECT_HISTORY_AGE_MINUTES = ACTION_INTENT_CONFIG["direct_history_age_minutes"]


def extract_recent_direct_conversation(
    history_lines,
    *,
    player_name,
    npc_name,
    current_time_prefix,
    max_lines=MAX_DIRECT_HISTORY_LINES,
    max_age_minutes=MAX_DIRECT_HISTORY_AGE_MINUTES,
):
    now_minutes = parse_game_timestamp(current_time_prefix)
    player_lower = str(player_name or "").strip().lower()
    npc_lower = str(npc_name or "").strip().lower()
    selected = []

    for line in reversed(history_lines or []):
        speaker, text = extract_speaker_and_text(line)
        if not speaker or not text:
            continue
        speaker_lower = speaker.lower()
        if speaker_lower not in {player_lower, npc_lower}:
            continue
        line_minutes = parse_game_timestamp(line)
        if now_minutes is not None and line_minutes is not None:
            age = now_minutes - line_minutes
            if age > max_age_minutes:
                break
            if age < 0:
                continue
        selected.append(f"{speaker}: {text}")
        if len(selected) >= max_lines:
            break

    return list(reversed(selected))


def _intent_hit(text, phrases):
    return any(phrase in text for phrase in phrases)


def _personality_disposition(personality_text="", relation_score=0, faction_stance=0):
    text = (personality_text or "").lower()

    generous = (
        relation_score >= 50
        or faction_stance >= 75
        or any(keyword in text for keyword in HELPFUL_KEYWORDS)
    )
    guarded = relation_score < 10 or any(keyword in text for keyword in HARSH_KEYWORDS)
    return generous, guarded


def _append_category(categories, category):
    if category and category not in categories:
        categories.append(category)


def _build_analysis_text(player_message="", recent_conversation_lines=None):
    current_text = (player_message or "").lower()
    recent_text = " ".join(recent_conversation_lines or []).lower()
    return f"{recent_text} {current_text}".strip()


def _detect_intent_flags(analysis_text, *, is_trader=False, in_shop=False):
    flags = {name: _intent_hit(analysis_text, phrases) for name, phrases in INTENT_PHRASES.items()}
    flags["trade_intent"] = (
        bool(is_trader) or bool(in_shop) or _intent_hit(analysis_text, TRADE_INTENT_PHRASES)
    )
    return flags


def _build_intent_categories(intent_flags, mission=None, can_offer_mission=False):
    categories = ["basic"]
    if (
        any(intent_flags.get(key) for key in ("trade_intent", "aid_intent", "theft_intent"))
        or mission
    ):
        _append_category(categories, "trade")
    if intent_flags.get("recruit_intent"):
        _append_category(categories, "recruitment")
    if intent_flags.get("movement_intent"):
        _append_category(categories, "movement")
    if intent_flags.get("rescue_intent") or intent_flags.get("aid_intent"):
        _append_category(categories, "support")
    if intent_flags.get("notify_intent"):
        _append_category(categories, "notify")
    if intent_flags.get("raid_intent") or intent_flags.get("violent_intent"):
        _append_category(categories, "combat")
    if intent_flags.get("diplomacy_intent"):
        _append_category(categories, "diplomacy")
    if mission or can_offer_mission:
        _append_category(categories, "mission")
    return tuple(categories)


def build_action_intent_context(
    *,
    mode,
    player_message="",
    mission=None,
    recent_conversation_lines=None,
    relation_score=0,
    faction_stance=0,
    personality_text="",
    faction_name="",
    is_trader=False,
    in_shop=False,
    can_offer_mission=False,
):
    mode = (mode or "talk").lower()
    recent_lines = list(recent_conversation_lines or [])
    analysis_text = _build_analysis_text(player_message, recent_lines)
    intent_flags = _detect_intent_flags(analysis_text, is_trader=is_trader, in_shop=in_shop)
    generous, guarded = _personality_disposition(
        personality_text,
        relation_score=relation_score,
        faction_stance=faction_stance,
    )
    categories = _build_intent_categories(
        intent_flags,
        mission=mission,
        can_offer_mission=can_offer_mission,
    )

    return {
        "mode": mode,
        "player_message": player_message,
        "recent_conversation_lines": recent_lines,
        "analysis_text": analysis_text,
        "mission": mission,
        "faction_name": (faction_name or "").strip(),
        "is_trader": bool(is_trader),
        "in_shop": bool(in_shop),
        "can_offer_mission": bool(can_offer_mission),
        **intent_flags,
        "generous": generous,
        "guarded": guarded,
        "categories": categories,
    }


__all__ = [
    "build_action_intent_context",
    "extract_recent_direct_conversation",
]
