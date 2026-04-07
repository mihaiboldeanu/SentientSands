import logging
import os
import re

from services.faction_service import get_faction_info
from services.file_service import read_text_file
from services.lore_geography_service import (
    build_geography_summary,
    find_geography_mentions,
    get_geography_entry,
    load_geography_data,
)
from services.lore_knowledge_service import (
    build_faction_knowledge_bundle,
    get_faction_data,
    get_faction_description,
    _get_lore_value,
)


def load_prompt_component(filename, default_text, get_campaign_dir, active_campaign, templates_dir):
    # First check campaign directory for custom overrides
    path = os.path.join(get_campaign_dir(), filename)
    source = f"campaign:{active_campaign}"

    content = read_text_file(path, default="", strip=True, log_label=f"{source}:{filename}")
    if content:
        logging.info(f"PROMPT: Loaded {filename} from {source}")
        return content

    # Fall back to templates directory (read-only)
    template_path = os.path.join(templates_dir, filename)
    content = read_text_file(
        template_path, default="", strip=True, log_label=f"templates:{filename}"
    )
    if content:
        logging.info(f"PROMPT: Loaded {filename} from templates (read-only)")
        return content

    # Return empty string if not found anywhere
    logging.warning(f"PROMPT: Template {filename} not found in campaign or templates")
    return ""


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


def _clip_sentence(text, max_chars):
    text = re.sub(r"\s+", " ", (text or "").strip())
    if len(text) <= max_chars:
        return text

    for marker in [". ", "! ", "? ", "; ", ", "]:
        idx = text.rfind(marker, 0, max_chars)
        if idx > 40:
            return text[: idx + 1].strip()

    idx = text.rfind(" ", 0, max_chars - 3)
    if idx > 20:
        return text[:idx].strip() + "..."
    return text[: max_chars - 3].strip() + "..."


def _collect_relevant_factions(player_context, participants):
    factions = []
    player_faction = (player_context or {}).get("faction")
    if player_faction:
        factions.append(player_faction)

    for participant in participants:
        if not participant:
            continue
        faction = participant.get("Faction") or participant.get("faction")
        origin_faction = participant.get("OriginFaction") or participant.get("origin_faction")
        if faction:
            factions.append(faction)
        if origin_faction and origin_faction != faction:
            factions.append(origin_faction)

    return factions


def build_location_paragraph(player_context, geography_data=None):
    if not player_context:
        return (
            "You are somewhere in the wasteland. "
            "Public order is fragile and danger is always close."
        )

    env = player_context.get("environment", {})
    if not isinstance(env, dict):
        env = {}

    town = env.get("town_name", "")
    biome = env.get("biome", "")
    building_name = env.get("building_name", "")
    indoors = bool(env.get("indoors"))
    geography_data = geography_data or load_geography_data()
    entry = get_geography_entry(town, geography_data) if town else {}

    details = []
    if town:
        details.append(f"in {town}")
    elif biome:
        details.append(f"in the {biome}")
    else:
        details.append("somewhere in the wasteland")

    if indoors and building_name:
        details.append(f"inside {building_name}")
    elif indoors:
        details.append("indoors")
    elif town:
        details.append("within town limits")

    state_bits = []
    if entry.get("controlling_faction"):
        state_bits.append(f"under {entry['controlling_faction']} control")
    if entry.get("status"):
        state_bits.append(f"currently {entry['status']}")
    if entry.get("law_level"):
        state_bits.append(f"with {entry['law_level']} law")
    hazards = entry.get("hazards", [])[:2]
    hazard_note = ""
    if hazards:
        hazard_note = f" Local hazards include {', '.join(hazards)}."
    biome_note = f" The surrounding region is {biome}." if biome and town else ""
    state_note = f" This settlement is {' and '.join(state_bits)}." if state_bits else ""

    return (
        "You are currently "
        + ", ".join(details)
        + ". Let the immediate social setting, local law, and "
        + "public danger shape your tone before distant world history."
        + state_note
        + biome_note
        + hazard_note
    )


def build_geography_intel_block(player_context, current_topic="", geography_data=None):
    geography_data = geography_data or load_geography_data()
    mentions = find_geography_mentions(current_topic, geography_data, limit=2)
    if not mentions:
        return ""

    env = (player_context or {}).get("environment", {})
    current_town = env.get("town_name", "") if isinstance(env, dict) else ""
    lines = []
    for entry in mentions:
        if current_town and entry.get("name", "").lower() == current_town.lower():
            continue
        lines.append(f"- {build_geography_summary(entry, detail='regional')}")
    if not lines:
        return ""
    return "SETTLEMENT INTEL:\n" + "\n".join(lines[:2])


def build_relevant_faction_lore(
    relevant_factions,
    player_faction_desc="",
    get_faction_info_fn=get_faction_info,
    max_factions=4,
):
    if not relevant_factions:
        return ""

    ordered = []
    seen = set()
    for faction in relevant_factions:
        clean = (faction or "").strip()
        if not clean or clean == "Unknown":
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(clean)

    if not ordered:
        return ""

    if player_faction_desc.strip():
        ordered = [f for f in ordered if f.lower() not in {"nameless", "player", "player's squad"}]

    if not ordered:
        return ""

    ordered.sort(
        key=lambda faction: 0 if build_faction_knowledge_bundle(faction).get("Knowledge") else 1
    )

    lore_lines = []
    for faction in ordered[:max_factions]:
        faction_data = get_faction_data(faction)
        if faction_data:
            summary_parts = []
            desc = faction_data.get("description", "")
            if desc:
                summary_parts.append(desc)
            common = _get_lore_value(faction_data.get("knowledge", {}), "common")
            if common:
                summary_parts.append(common)
            regional = _get_lore_value(faction_data.get("knowledge", {}), "regional")
            if regional:
                summary_parts.append(regional)
            summary = _clip_sentence(" ".join(summary_parts).strip(), 260)
            if summary:
                lore_lines.append(f"- {faction}: {summary}")
            else:
                lore_lines.append(f"- {get_faction_info_fn(faction)}")
        else:
            lore_lines.append(f"- {get_faction_info_fn(faction)}")

    return "RELEVANT FACTION LORE:\n" + "\n".join(lore_lines)


def _extract_topic_keywords(current_topic):
    words = re.findall(r"[A-Za-z']+", (current_topic or "").lower())
    stop_words = {
        "the",
        "and",
        "that",
        "this",
        "with",
        "from",
        "what",
        "about",
        "would",
        "could",
        "should",
        "have",
        "your",
        "you",
        "they",
        "them",
        "their",
        "then",
        "than",
        "just",
        "into",
        "dont",
        "can't",
        "cant",
        "will",
        "shall",
        "does",
        "doesnt",
        "is",
        "are",
        "was",
        "were",
        "for",
        "not",
        "but",
        "how",
        "why",
        "who",
        "where",
        "when",
        "tell",
        "like",
        "am",
        "ama",
        "going",
        "answer",
    }
    seen = []
    for word in words:
        if len(word) < 4 or word in stop_words:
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

        if include:
            filtered.append(_clip_sentence(event, 180))

    if not filtered:
        return ""

    max_items = 1 if mode in ("talk", "whisper") else 3
    block = "WORLD STATUS & RUMORS (Hearsay):\n"
    block += "The following are bits of gossip and recent news circulating in the wasteland. "
    block += "Do NOT prioritize these over your core identity or immediate situation."
    block += "Mention them only if relevant to the conversation.\n"
    block += "\n".join(filtered[-max_items:])
    return block


__all__ = [
    "_clip_sentence",
    "_collect_relevant_factions",
    "build_geography_intel_block",
    "build_location_paragraph",
    "build_relevant_events_block",
    "build_relevant_faction_lore",
    "format_player_inventory",
    "format_player_status",
    "load_prompt_component",
]
