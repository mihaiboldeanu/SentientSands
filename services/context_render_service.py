import re

from config import (
    CONTEXT_RENDER_OPTIONS,
    LONG_TERM_MEM,
    SHORT_TERM_MEM,
    STATE_LABELS,
    SUPPORTED_NPC_STATS,
)
from services.file_service import read_json_file
from services.identity_resolver_service import is_renamed_generic_profile, resolve_effective_job
from services.live_context_service import lookup_live_context
from services.utils import (
    clip_text,
    extract_environment_fields,
    first_meaningful_value,
    format_distance,
)

_MAJOR_FACTIONS = None
_TOPIC_STOP_WORDS = set(
    """
    the and that this with from what about would could should have your you they them
    their then than just into dont can't cant will shall does doesnt is are was were
    for not but how why who where when tell like am ama going answer
    """.split()
)


def get_context_render_options(mode="talk", participant_count=1):
    mode = (mode or "talk").lower()
    options = dict(CONTEXT_RENDER_OPTIONS.get("default", {}))

    if mode in CONTEXT_RENDER_OPTIONS:
        options.update(CONTEXT_RENDER_OPTIONS[mode])
        if mode == "yell":
            options["nearby_limit"] = 5 if participant_count > 1 else 3

    return options


def _major_factions():
    global _MAJOR_FACTIONS
    if _MAJOR_FACTIONS is None:
        _MAJOR_FACTIONS = tuple(read_json_file("data/factions.json", default={}).keys())
    return _MAJOR_FACTIONS


def format_player_status(player_ctx):
    if not player_ctx:
        return "No status data."

    result = "PLAYER STATUS:\n"
    result += f"- Race: {player_ctx.get('race', 'Unknown')}\n"
    result += f"- Gender: {player_ctx.get('gender', 'male')}\n"

    med = player_ctx.get("medical", {})
    if med:
        hunger = med.get("hunger", 300)
        blood = med.get("blood", 100)
        max_blood = med.get("max_blood", 100)
        blood_pct = blood / max_blood if max_blood > 0 else 1.0
        blood_rate = med.get("blood_rate", 0.0)
        status = []

        if hunger < 80:
            status.append("STARVING")
        elif hunger < 200:
            status.append("VERY HUNGRY")
        elif hunger < 250:
            status.append("HUNGRY")

        if blood_rate > 0.01:
            status.append("BLEEDING")
        elif blood_pct < 0.5:
            status.append("CRITICAL BLOODLOSS")
        elif blood_pct < 0.85:
            status.append("INJURED")

        result += f"- Condition: {', '.join(status) if status else 'Healthy/Fed'}\n"

    result += f"- Money: {player_ctx.get('money', 0)} cats\n"
    result += f"- Faction: {player_ctx.get('faction', 'Nameless')}\n"
    return result


def format_player_inventory(player_ctx, include_concealed=True, normalize_item_name_fn=None):
    if not player_ctx:
        return "No inventory data."

    inventory = player_ctx.get("inventory", [])
    if not inventory:
        return "Inventory: Empty or not visible."

    normalize_item_name_fn = normalize_item_name_fn or (lambda value: str(value or "").strip())
    visible = {}
    bag = {}
    for item in inventory:
        name = item.get("name", "Unknown Item")
        count = item.get("count", 1)
        equipped = item.get("equipped", False)
        slot = item.get("slot", "none")
        if equipped:
            key = f"{name}|{slot.upper()}"
            visible[key] = {
                "name": name,
                "slot": slot.upper(),
                "count": int(visible.get(key, {}).get("count", 0)) + int(count or 1),
            }
        else:
            key = normalize_item_name_fn(name)
            bag[key] = {
                "name": name,
                "count": int(bag.get(key, {}).get("count", 0)) + int(count or 1),
            }

    visible_lines = [
        f"- {entry['name']} (x{entry['count']}) [{entry['slot']}]" for entry in visible.values()
    ]
    bag_lines = [f"- {entry['name']} (x{entry['count']})" for entry in bag.values()]

    result = "PLAYER EQUIPMENT & INVENTORY:\n"
    result += (
        "VISIBLE (Worn/Held):\n"
        + ("\n".join(visible_lines) if visible_lines else "- Nothing visible.")
        + "\n"
    )
    if include_concealed:
        result += "CONCEALED (In Bag/Pack):\n" + (
            "\n".join(bag_lines[:15]) if bag_lines else "- Bag appears empty."
        )
        if len(bag_lines) > 15:
            result += f"\n- ... and {len(bag_lines) - 15} more items."
    return result


def _extract_topic_keywords(current_topic):
    words = re.findall(r"[A-Za-z']+", (current_topic or "").lower())
    seen = []
    for word in words:
        if len(word) < 4 or word in _TOPIC_STOP_WORDS:
            continue
        if word not in seen:
            seen.append(word)
    return seen[:6]


def build_relevant_events_block(
    events_list,
    mode,
    current_topic="",
    npc_names=None,
    relevant_factions=None,
    player_faction="",
    location_terms=None,
):
    if not events_list:
        return ""

    mode = (mode or "talk").lower()
    topic_keywords = _extract_topic_keywords(current_topic)
    npc_names = [name.lower() for name in (npc_names or []) if name]
    location_terms = [term.lower() for term in (location_terms or []) if term]
    relevant_factions = [f.lower() for f in (relevant_factions or []) if f]
    player_faction = (player_faction or "").lower()
    non_player_factions = [f for f in relevant_factions if f != player_faction]

    filtered = []
    for event in events_list:
        event_lower = event.lower()
        topic_match = any(keyword in event_lower for keyword in topic_keywords)
        npc_match = any(name in event_lower for name in npc_names)
        faction_match = any(faction in event_lower for faction in non_player_factions)
        location_match = any(term in event_lower for term in location_terms)

        include = topic_match or npc_match or faction_match
        if mode in ("ambient", "yell"):
            include = include or location_match

        if "[chat]" in event_lower:
            if mode in ("talk", "whisper") and not (topic_match or npc_match):
                continue

        if include:
            filtered.append(clip_text(event, 180))

    if not filtered:
        return ""

    max_items = 1 if mode in ("talk", "whisper") else 3
    block = "WORLD STATUS & RUMORS (Hearsay):\n"
    block += "The following are bits of gossip and recent news circulating in the wasteland. "
    block += "Do NOT prioritize these over your core identity or immediate situation."
    block += "Mention them only if relevant to the conversation.\n"
    block += "\n".join(filtered[-max_items:])
    return block


def _render_state_lines(npc_name, ctx):
    label = STATE_LABELS.get(ctx.get("character_state", "normal"))
    if label:
        label = label.format(npc_name=npc_name)
    return [label] if label else []


def _render_world_state_lines(ctx):
    if not ctx.get("_pinned_canon"):
        return []
    state = str(ctx.get("character_state", "") or "").strip().lower()
    if state == "alive":
        return ["- WORLD STATE: ALIVE"]
    return []


def _identity_value(ctx, char_data, ctx_key, data_key, default):
    return first_meaningful_value(
        ctx.get(ctx_key),
        ctx.get(data_key),
        char_data.get(data_key),
        default=default,
    )


def _resolve_identity_fields(ctx, char_data=None):
    char_data = char_data or {}
    current_goal = (
        ctx.get("current_goal") or ctx.get("goal") or char_data.get("CurrentGoal", "None")
    )
    personal_relation = char_data.get("Relation") if char_data else None
    if personal_relation is None:
        personal_relation = ctx.get("personal_relation")
    display_name = first_meaningful_value(
        char_data.get("Name"),
        ctx.get("name"),
        ctx.get("Name"),
        default="",
    )
    job = resolve_effective_job(
        display_name,
        first_meaningful_value(
            ctx.get("job"),
            ctx.get("Job"),
            char_data.get("Job"),
            default="None",
        ),
        char_data.get("OriginalGenericRole", ""),
        is_renamed_generic=is_renamed_generic_profile(char_data or ctx),
    )
    return {
        "race": _identity_value(ctx, char_data, "race", "Race", "Unknown"),
        "gender": _identity_value(ctx, char_data, "gender", "Sex", "Unknown"),
        "faction": _identity_value(ctx, char_data, "faction", "Faction", "Unknown"),
        "job": job,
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
    town, biome = extract_environment_fields(ctx)
    env = ctx.get("environment", {})
    if not town and not biome and not env:
        return []
    loc = []
    if env.get("indoors"):
        loc.append("Indoors")
    if env.get("in_town") and town:
        loc.append(f"In town ({town})")
    loc_str = ", ".join(str(x) for x in loc) if loc else ""
    return [f"- LOCATION: {loc_str}"] if loc_str else []


def _render_distance_lines(ctx):
    try:
        player_dist = float(ctx.get("player_dist"))
    except Exception:
        player_dist = None
    if player_dist is None:
        return []
    dist_note = format_distance(player_dist)
    return [f"- PLAYER DISTANCE: {dist_note}"]


def _render_stats_lines(npc_name, ctx, skill_limit):
    stats = ctx.get("stats", {})
    if not stats:
        return []
    attribute_stats = SUPPORTED_NPC_STATS[:4]
    notable_stats = SUPPORTED_NPC_STATS[4:]
    core = []
    for key in attribute_stats:
        try:
            val = int(float(stats.get(key, 0)))
            core.append(f"{key[:3].upper()}: {val}")
        except (TypeError, ValueError):
            core.append(f"{key[:3].upper()}: 0")
    core_str = " | ".join(str(x) for x in core)
    lines = [f"VISIBLE POWER of {npc_name}:", f"- ATTRIBUTES: {core_str}"]
    notable = []
    for skill in notable_stats:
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

    def _memory_labels(items, label_map):
        labels = []
        for item in items:
            if isinstance(item, dict):
                labels.append(item.get("text") or item.get("label") or str(item))
            elif isinstance(item, int):
                labels.append(label_map.get(item, str(item)))
            else:
                labels.append(str(item))
        return labels

    st = _memory_labels(mem.get("short_term", []), SHORT_TERM_MEM)
    lt = _memory_labels(mem.get("long_term", []), LONG_TERM_MEM)
    if not (st or lt):
        return []
    lines = ["PERCEPTION OF PLAYER:"]
    if st:
        lines.append(f"- SHORT TERM: {', '.join(str(x) for x in st)}")
    if lt:
        lines.append(f"- HISTORY TAGS: {', '.join(str(x) for x in lt)}")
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


def _parse_render_limits(render_options):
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
    return inventory_limit, nearby_limit, skill_limit


def _build_context_header(npc_name, ctx, char_data):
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
    return lines, identity


def _build_stance_section(npc_name, ctx, player_context, identity):
    stance_notes = _build_stance_notes(
        npc_name,
        ctx,
        player_context,
        identity["faction"],
        identity["job"],
        identity["faction_relation"],
        identity["personal_relation"],
    )
    return (
        ["STANCE TOWARD PLAYER:"] + [f"- {note}" for note in stance_notes] if stance_notes else []
    )


def _build_remaining_sections(
    ctx, player_context, npc_name, render_options, inventory_limit, nearby_limit, skill_limit
):
    lines = []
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
    return lines


def build_detailed_context_string(
    npc_name, live_contexts, player_context, char_data=None, render_options=None
):
    ctx = (
        lookup_live_context(live_contexts, npc_name, id=(char_data or {}).get("ID"))
        or char_data
        or {}
    )
    if not ctx:
        return ""

    render_options = render_options or get_context_render_options()
    inventory_limit, nearby_limit, skill_limit = _parse_render_limits(render_options)

    lines, identity = _build_context_header(npc_name, ctx, char_data)
    lines.extend(_build_stance_section(npc_name, ctx, player_context, identity))
    lines.extend(
        _build_remaining_sections(
            ctx,
            player_context,
            npc_name,
            render_options,
            inventory_limit,
            nearby_limit,
            skill_limit,
        )
    )
    return "\n".join(lines)
