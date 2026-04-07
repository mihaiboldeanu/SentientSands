import re

from config import CHAT_CONFIG, LONG_TERM_MEM, SHORT_TERM_MEM
from services.file_service import read_json_file

_MAJOR_FACTIONS = None


def get_context_render_options(mode="talk", participant_count=1):
    mode = (mode or "talk").lower()
    options = {
        "include_stats": True,
        "include_memories": True,
        "include_inventory": True,
        "include_nearby": True,
        "inventory_limit": 12,
        "nearby_limit": 8,
        "skill_limit": 12,
    }

    if mode in {"whisper", "talk"}:
        options.update(
            {
                "include_stats": False,
                "include_inventory": False,
                "include_nearby": False,
                "skill_limit": 0,
            }
        )
    elif mode == "yell":
        options.update(
            {
                "include_stats": False,
                "include_inventory": False,
                "include_nearby": True,
                "nearby_limit": 5 if participant_count > 1 else 3,
                "skill_limit": 0,
            }
        )

    return options


def _resolve_context_source(npc_name, live_contexts, char_data=None):
    ctx = live_contexts.get(npc_name)
    if ctx:
        return ctx
    return char_data or {}


def _major_factions():
    global _MAJOR_FACTIONS
    if _MAJOR_FACTIONS is None:
        _MAJOR_FACTIONS = tuple(read_json_file("data/factions.json", default={}).keys())
    return _MAJOR_FACTIONS


def _render_state_lines(npc_name, ctx):
    state_labels = {
        "imprisoned": f"CRITICAL: {npc_name} is currently IMPRISONED."
        + " They are locked up and cannot move freely. "
        + "They should speak with desperation, resignation, or defiance.",
        "enslaved": f"CRITICAL: {npc_name} is ENSLAVED and wearing shackles. "
        + "They are bound to a master. "
        + "They should speak with fear, exhaustion, or suppressed rage.",
        "escaped-slave": f"CRITICAL: {npc_name} is an ESCAPED SLAVE - "
        + "no longer chained but hunted. They should be paranoid, guarded, and desperate.",
        "unconscious": f"CRITICAL: {npc_name} is UNCONSCIOUS and cannot speak.",
        "dead": f"CRITICAL: {npc_name} is DEAD.",
    }
    label = state_labels.get(ctx.get("character_state", "normal"))
    return [label] if label else []


def _render_world_state_lines(ctx):
    if not ctx.get("_pinned_canon"):
        return []
    state = str(ctx.get("character_state", "") or "").strip().lower()
    if state == "alive":
        return ["- WORLD STATE: ALIVE"]
    return []


def _resolve_identity_fields(ctx, char_data=None):
    current_goal = (
        ctx.get("current_goal") or ctx.get("goal") or char_data.get("CurrentGoal", "None")
        if char_data
        else (ctx.get("current_goal") or ctx.get("goal") or "None")
    )
    personal_relation = char_data.get("Relation") if char_data else None
    if personal_relation is None:
        personal_relation = ctx.get("personal_relation")
    return {
        "race": ctx.get("race") or ctx.get("Race", "Unknown"),
        "gender": ctx.get("gender") or ctx.get("Sex", "Unknown"),
        "faction": ctx.get("faction") or ctx.get("Faction", "Unknown"),
        "job": ctx.get("job") or ctx.get("Job", "None"),
        "current_goal": current_goal,
        "money": ctx.get("money") or 0,
        "faction_relation": ctx.get("relation"),
        "personal_relation": personal_relation,
    }


def _render_role_lines(npc_name, ctx, job, current_goal, money):
    lines = [f"- CURRENT GOAL: {current_goal or 'None'}", f"- MONEY: {money} cats"]
    is_trader = ctx.get("is_trader", False)
    in_shop = ctx.get("in_shop", False)
    if is_trader or in_shop or "shopkeeper" in str(job).lower():
        shop_note = f"ROLE: {npc_name} is a SHOPKEEPER/TRADER."
        if in_shop:
            shop_note += (
                f" They are currently IN THEIR SHOP ({ctx.get('building_name', 'Unknown')})."
            )
        shop_note += (
            " They are authorized to sell items and cats from their inventory in exchange "
            + "for the player's cats or items."
        )
        lines.insert(0, shop_note)
    if ctx.get("is_leader", False):
        lines.insert(
            0,
            f"ROLE: {npc_name} is the LEADER of their faction. "
            + "They speak with authority and make final decisions for their group.",
        )
    return lines


def _build_stance_notes(
    npc_name, ctx, player_context, faction, job, faction_relation, personal_relation
):
    notes = []
    if faction_relation is not None:
        stance = (
            "ALLIED"
            if faction_relation >= 50
            else "FRIENDLY"
            if faction_relation > 0
            else "NEUTRAL"
            if faction_relation == 0
            else "HOSTILE"
            if faction_relation <= -30
            else "UNFRIENDLY"
        )
        notes.append(f"Faction stance toward player: {stance} ({faction_relation})")

    player_faction = player_context.get("faction", "Nameless")
    if faction == player_faction or ctx.get("factionID") == "Nameless":
        notes.append(
            f"{npc_name} belongs to the player's faction ({player_faction}) and "
            "should treat the player as a trusted ally or leader."
        )
    elif any(major.lower() in str(faction).lower() for major in _major_factions()):
        notes.append(
            f"Recruitment resistance: VERY HIGH. {npc_name} is rooted in {faction} and "
            "should strongly resist abandoning that faction."
        )
    if ctx.get("is_trader", False) or ctx.get("in_shop", False) or "shopkeeper" in str(job).lower():
        notes.append(
            f"Trade openness: HIGH. {npc_name} is willing to discuss prices, goods, "
            "and payment if approached seriously."
        )
    if personal_relation is not None:
        personal_stance = (
            "warm"
            if personal_relation >= 60
            else "cooperative"
            if personal_relation >= 20
            else "guarded"
            if personal_relation >= -10
            else "cold"
            if personal_relation >= -40
            else "hostile"
        )
        notes.append(f"Personal attitude toward player: {personal_stance} ({personal_relation}).")
    return notes


def _render_medical_lines(ctx):
    med = ctx.get("medical", {})
    if not med:
        return []
    blood = med.get("blood", 100)
    hunger = med.get("hunger", 300)
    max_blood = med.get("max_blood", 100)
    blood_pct = blood / max_blood if max_blood > 0 else 1.0
    blood_rate = med.get("blood_rate", 0.0)
    status_parts = ["STARVING" if hunger < 100 else "HUNGRY" if hunger < 250 else "WELL FED"]
    if blood_rate > 0.01:
        status_parts.append("BLEEDING")
    elif blood_pct < 0.5:
        status_parts.append("WEAK FROM BLOODLOSS")
    elif blood_pct < 0.85:
        status_parts.append("INJURED")
    if med.get("is_unconscious"):
        status_parts.append("UNCONSCIOUS")

    injuries = []
    limbs = med.get("limbs", {})
    for limb in [limb for limb in limbs.keys() if not limb.endswith("_max")]:
        hp = limbs.get(limb, 100)
        hp_max = limbs.get(f"{limb}_max", 100)
        hp_pct = hp / hp_max if hp_max > 0 else 1.0
        if hp <= -hp_max:
            injuries.append(f"{limb.upper()} GONE/SEVERED")
        elif hp < 0:
            injuries.append(f"{limb.upper()} IS CRIPPLED")
        elif hp_pct < 0.5:
            injuries.append(f"{limb.upper()} IS INJURED")
    status_str = ", ".join(str(x) for x in status_parts) if status_parts else "Healthy"
    injury_str = ", ".join(str(x) for x in injuries) if injuries else "None"
    return [
        f"- CONDITION: {status_str}",
        f"- INJURIES: {injury_str}",
    ]


def _render_location_lines(ctx):
    env = ctx.get("environment", {})
    if not env:
        return []
    loc = []
    if env.get("indoors"):
        loc.append("Indoors")
    if env.get("in_town"):
        loc.append(f"In town ({env.get('town_name', 'Unknown')})")
    loc_str = ", ".join(str(x) for x in loc) if loc else ""
    return [f"- LOCATION: {loc_str}"] if loc_str else []


def _render_distance_lines(ctx):
    try:
        player_dist = float(ctx.get("player_dist"))
    except Exception:
        player_dist = None
    if player_dist is None:
        return []
    if player_dist < 2.5:
        dist_note = "Immediate handoff range"
    elif player_dist <= 6.0:
        dist_note = f"Close ({player_dist:.1f}m)"
    else:
        dist_note = f"Not in handoff range ({player_dist:.1f}m)"
    return [f"- PLAYER DISTANCE: {dist_note}"]


def _render_stats_lines(npc_name, ctx, skill_limit):
    stats = ctx.get("stats", {})
    if not stats:
        return []
    core = []
    for key in ["strength", "dexterity", "toughness", "perception"]:
        try:
            val = int(float(stats.get(key, 0)))
            core.append(f"{key[:3].upper()}: {val}")
        except (TypeError, ValueError):
            core.append(f"{key[:3].upper()}: 0")
    core_str = " | ".join(str(x) for x in core)
    lines = [f"VISIBLE POWER of {npc_name}:", f"- ATTRIBUTES: {core_str}"]
    notable = []
    for skill in [
        "melee_attack",
        "melee_defence",
        "dodge",
        "katanas",
        "sabres",
        "hackers",
        "heavy_weapons",
        "blunt",
        "polearms",
        "martial_arts",
        "crossbows",
        "turrets",
        "stealth",
        "athletics",
    ]:
        try:
            val = int(float(stats.get(skill, 0)))
            if val > 15:
                notable.append(f"{skill.replace('_', ' ').capitalize()}: {val}")
        except (TypeError, ValueError):
            pass
    if notable and skill_limit > 0:
        skill_str = ", ".join(str(x) for x in notable[:skill_limit])
        lines.append(f"- NOTABLE SKILLS: {skill_str}")
    return lines


def _render_memory_lines(ctx):
    mem = ctx.get("memories", {})
    st = []
    for item in mem.get("short_term", []):
        if isinstance(item, dict):
            text = item.get("text") or item.get("label") or str(item)
            st.append(text)
        elif isinstance(item, int):
            st.append(SHORT_TERM_MEM.get(item, str(item)))
        else:
            st.append(str(item))
    lt = []
    for item in mem.get("long_term", []):
        if isinstance(item, dict):
            text = item.get("text") or item.get("label") or str(item)
            lt.append(text)
        elif isinstance(item, int):
            lt.append(LONG_TERM_MEM.get(item, str(item)))
        else:
            lt.append(str(item))
    if not (st or lt):
        return []
    lines = ["PERCEPTION OF PLAYER:"]
    if st:
        st_str = ", ".join(str(x) for x in st)
        lines.append(f"- SHORT TERM: {st_str}")
    if lt:
        lt_str = ", ".join(str(x) for x in lt)
        lines.append(f"- HISTORY TAGS: {lt_str}")
    return lines


def _render_inventory_lines(npc_name, ctx, inventory_limit):
    inv = ctx.get("inventory", [])
    if not inv:
        return ["INVENTORY: Empty"]
    lines = []
    worn = [item for item in inv if item.get("equipped")]
    held = [item for item in inv if not item.get("equipped")]
    if worn:
        lines.append(f"EQUIPMENT WORN by {npc_name}:")
        for item in worn:
            lines.append(f"- {item['name']} (x{item.get('count', 1)}) [{item['slot'].upper()}]")
    if held:
        lines.append(f"INVENTORY HELD by {npc_name}:")
        for item in held[:inventory_limit]:
            lines.append(f"- {item['name']} (x{item.get('count', 1)})")
        if len(held) > inventory_limit:
            lines.append(f"- ... (and {len(held) - inventory_limit} other items)")
    return lines


def _render_nearby_lines(ctx, player_context, nearby_limit):
    nearby = ctx.get("nearby", [])
    if not nearby:
        return []
    lines = ["PEOPLE NEARBY (Visual Awareness):"]
    player_faction = player_context.get("faction", "Nameless")
    for person in nearby[:nearby_limit]:
        try:
            dist = float(person.get("dist", 0))
            dist_str = "Immediate proximity" if dist < 2.5 else f"{int(dist)}m away"
        except (TypeError, ValueError):
            dist_str = "Unknown distance"
        p_fact = str(person.get("faction", "Unknown"))
        p_fact_display = (
            f"Player's Squad: {p_fact}"
            if p_fact == "Nameless" or p_fact == player_faction
            else p_fact
        )
        name = str(person.get("name", "Someone"))
        gender = str(person.get("gender", "Unknown"))
        race = str(person.get("race", "Unknown"))
        health = str(person.get("health", "Healthy"))
        p_desc = f"- {name} ({gender} {race}, {p_fact_display}) | Health: {health} | {dist_str}"
        if person.get("equipment"):
            p_desc += f" | Visible Gear: {person.get('equipment', '')}"
        lines.append(p_desc)
    if len(nearby) > nearby_limit:
        lines.append(f"- ... (and {len(nearby) - nearby_limit} more nearby)")
    return lines


def build_detailed_context_string(
    npc_name, live_contexts, player_context, char_data=None, render_options=None
):
    ctx = _resolve_context_source(npc_name, live_contexts, char_data=char_data)
    if not ctx:
        return ""
    render_options = render_options or get_context_render_options()
    try:
        inventory_limit = max(1, int(render_options.get("inventory_limit", 12)))
    except (TypeError, ValueError):
        inventory_limit = 12
    try:
        nearby_limit = max(1, int(render_options.get("nearby_limit", 8)))
    except (TypeError, ValueError):
        nearby_limit = 8
    try:
        skill_limit = max(0, int(render_options.get("skill_limit", 12)))
    except (TypeError, ValueError):
        skill_limit = 12
    lines = [f"CURRENT SITUATION of {npc_name}:"]
    identity = _resolve_identity_fields(ctx, char_data=char_data)
    lines.extend(_render_state_lines(npc_name, ctx))
    lines.extend(_render_world_state_lines(ctx))
    lines.append(f"- IDENTITY: {identity['gender']} {identity['race']} from {identity['faction']}")
    lines.extend(
        _render_role_lines(
            npc_name,
            ctx,
            identity["job"],
            identity["current_goal"],
            identity["money"],
        )
    )
    stance_notes = _build_stance_notes(
        npc_name,
        ctx,
        player_context,
        identity["faction"],
        identity["job"],
        identity["faction_relation"],
        identity["personal_relation"],
    )
    if stance_notes:
        lines.append("STANCE TOWARD PLAYER:")
        for note in stance_notes:
            lines.append(f"- {note}")
    lines.extend(_render_medical_lines(ctx))
    lines.extend(_render_location_lines(ctx))
    lines.extend(_render_distance_lines(ctx))
    if render_options.get("include_stats", True):
        lines.extend(_render_stats_lines(npc_name, ctx, skill_limit))
    if render_options.get("include_memories", True):
        lines.extend(_render_memory_lines(ctx))
    if render_options.get("include_inventory", True):
        lines.extend(_render_inventory_lines(npc_name, ctx, inventory_limit))
    if render_options.get("include_nearby", True):
        lines.extend(_render_nearby_lines(ctx, player_context, nearby_limit))
    return "\n".join(lines)


def _clean_memory_line(line):
    if not line:
        return ""
    cleaned = re.sub(r"\[Day \d+(?:, \d+:\d+)?\]\s*", "", str(line)).strip()
    cleaned = cleaned.replace("(Overheard) ", "")
    cleaned = re.sub(r"\[\s*(?:ACTION|TASK):[^\]]+\]", "", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _clip_memory_text(text, max_chars=120):
    text = re.sub(r"\s+", " ", (text or "").strip())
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


def summarize_conversation_history(history, max_points=4):
    if not history:
        return ""

    cleaned_lines = []
    seen = set()
    for raw_line in history[-40:]:
        cleaned = _clean_memory_line(raw_line)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        cleaned_lines.append(cleaned)

    if not cleaned_lines:
        return ""

    selected = cleaned_lines[-max_points:]
    summary_points = []
    for line in selected:
        if ":" in line:
            speaker, message = line.split(":", 1)
            summary_points.append(
                f"- {speaker.strip()} said: {_clip_memory_text(message.strip(), 110)}"
            )
        else:
            summary_points.append(f"- {_clip_memory_text(line, 120)}")
    return "Remembered interaction beats:\n" + "\n".join(summary_points)


def build_memory_prompt_sections(data, raw_line_limit=None):
    if raw_line_limit is None:
        raw_line_limit = int(CHAT_CONFIG.get("npc_profile_history_lines", 8))
    history = data.get("ConversationHistory", [])
    summary = data.get("MemorySummary", "").strip()

    sections = {"summary": "", "recent": ""}
    if summary:
        sections["summary"] = "[MEMORY SUMMARY]\n" + summary

    if history:
        recent_lines = history[-raw_line_limit:]
        sections["recent"] = "[RECENT EXCHANGES]\n" + "\n".join(recent_lines)
    else:
        sections["recent"] = "[RECENT EXCHANGES]\n(No prior conversation recorded)"

    return sections


def build_memory_prompt_block(data, raw_line_limit=None):
    sections = build_memory_prompt_sections(data, raw_line_limit=raw_line_limit)
    ordered = [
        block for block in [sections.get("summary", ""), sections.get("recent", "")] if block
    ]
    return "\n\n".join(ordered)


__all__ = [
    "build_detailed_context_string",
    "build_memory_prompt_block",
    "build_memory_prompt_sections",
    "get_context_render_options",
    "summarize_conversation_history",
]
