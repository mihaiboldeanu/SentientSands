"""Factions and places: static world reference data and prompt blocks."""

import os
import re
import threading
from copy import deepcopy
from functools import lru_cache

from config import DATA_DIR, GEOGRAPHY_PATH
from services.domain_records import normalize_faction_state
from services.file_service import read_json_file, write_json_file
from services.utils import extract_environment_fields

FACTIONS_PATH = os.path.join(DATA_DIR, "factions.json")
FACTION_STATE_FILENAME = "faction_state.json"
DEFAULT_FACTION_STATE = {"version": 1, "factions": {}}


@lru_cache(maxsize=1)
def load_faction_metadata(path=FACTIONS_PATH):
    raw = read_json_file(path, default={}, log_label="factions.json")
    return raw if isinstance(raw, dict) else {}


def get_faction_info(faction_name):
    """Return a formatted faction description string for prompts and UI."""
    if not faction_name or faction_name == "Unknown":
        return "Unknown Faction (Remnant or Drifter)"

    metadata = load_faction_metadata()
    clean_name = faction_name
    if "Player" in faction_name or faction_name == "Nameless":
        clean_name = "Nameless"

    meta = metadata.get(clean_name)
    if not meta:
        for key, value in metadata.items():
            if key.lower() in clean_name.lower() or clean_name.lower() in key.lower():
                meta = value
                break

    if meta:
        leader = meta.get("Leader")
        leader_part = f" (Led by {leader})" if leader and leader != "None" else ""
        return f"{clean_name}{leader_part}: {meta['Desc']}"

    return f"{faction_name}: A minor or specialized group in the wasteland."


def get_faction_state_path(campaign_dir):
    return os.path.join(campaign_dir, FACTION_STATE_FILENAME)


def ensure_faction_state_file(campaign_dir):
    os.makedirs(campaign_dir, exist_ok=True)
    path = get_faction_state_path(campaign_dir)
    if not os.path.exists(path):
        write_json_file(
            path,
            DEFAULT_FACTION_STATE,
            indent=2,
            ensure_ascii=False,
            log_label=os.path.basename(path),
        )


def load_faction_state(get_campaign_dir):
    campaign_dir = get_campaign_dir()
    ensure_faction_state_file(campaign_dir)
    path = get_faction_state_path(campaign_dir)
    if not os.path.exists(path):
        return normalize_faction_state(deepcopy(DEFAULT_FACTION_STATE))
    data = read_json_file(path, default=None, log_label=os.path.basename(path))
    if not isinstance(data, dict):
        return normalize_faction_state(deepcopy(DEFAULT_FACTION_STATE))
    merged = deepcopy(DEFAULT_FACTION_STATE)
    merged.update(data)
    return normalize_faction_state(merged)


def save_faction_state(get_campaign_dir, state):
    campaign_dir = get_campaign_dir()
    ensure_faction_state_file(campaign_dir)
    write_json_file(
        get_faction_state_path(campaign_dir),
        normalize_faction_state(state),
        indent=2,
        ensure_ascii=False,
        log_label=FACTION_STATE_FILENAME,
    )


def collect_relevant_factions(player_context, participants, *, include_player=True):
    factions = []
    player_faction = (player_context or {}).get("faction")
    if include_player and player_faction:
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

    excluded = {"unknown", "nameless", "player", "player's squad"}
    if not include_player and player_faction:
        excluded.add(player_faction.casefold())
    return list(dict.fromkeys(f for f in factions if f.casefold() not in excluded))


def build_relevant_faction_lore(
    relevant_factions,
    player_faction_desc="",
    get_faction_info_fn=get_faction_info,
    build_summary_fn=None,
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

    def summarize(faction, max_chars):
        if build_summary_fn is not None:
            return build_summary_fn(faction, max_chars=max_chars)
        return ""

    ordered.sort(key=lambda faction: 0 if summarize(faction, 0) else 1)

    lore_lines = []
    for faction in ordered[:max_factions]:
        summary = summarize(faction, 260)
        if summary:
            lore_lines.append(f"- {faction}: {summary}")
        else:
            lore_lines.append(f"- {get_faction_info_fn(faction)}")

    return "RELEVANT FACTION LORE:\n" + "\n".join(lore_lines)


_GEOGRAPHY_CACHE = None
_GEOGRAPHY_LOCK = threading.Lock()


def get_effective_faction_context(
    faction_name, player_context, load_prompt_component, get_faction_info
):
    faction_name = (faction_name or "Unknown").strip()
    player_faction = (player_context or {}).get("faction", "Nameless")
    player_faction_desc = load_prompt_component("player_faction_description.txt", "").strip()
    player_bio = load_prompt_component("character_bio.txt", "").strip()

    is_player_faction = (
        faction_name == player_faction or faction_name == "Nameless" or "Player" in faction_name
    )
    if is_player_faction and player_faction_desc:
        result = f"{player_faction}: {player_faction_desc}"
        if player_bio:
            result += f" Current leader context: {player_bio}"
        return result
    return get_faction_info(faction_name)


def load_geography_data(path=GEOGRAPHY_PATH):
    global _GEOGRAPHY_CACHE
    if _GEOGRAPHY_CACHE is not None:
        return _GEOGRAPHY_CACHE

    with _GEOGRAPHY_LOCK:
        if _GEOGRAPHY_CACHE is not None:
            return _GEOGRAPHY_CACHE

        raw = read_json_file(path, default={"locations": []}, log_label="geography.json")
        if isinstance(raw, dict):
            _GEOGRAPHY_CACHE = raw
        elif isinstance(raw, list):
            _GEOGRAPHY_CACHE = {"locations": raw}
        else:
            _GEOGRAPHY_CACHE = {"locations": []}
    return _GEOGRAPHY_CACHE


def normalize_location_key(value):
    text = re.sub(r"[^a-z0-9 ]+", " ", str(value or "").lower())
    return re.sub(r"\s+", " ", text).strip()


def get_geography_entry(name, geography_data=None):
    geography_data = geography_data or load_geography_data()
    locations = geography_data.get("locations", []) if isinstance(geography_data, dict) else []
    needle = normalize_location_key(name)
    if not needle:
        return {}

    for location in locations:
        names = [location.get("name", "")]
        names.extend(location.get("aliases", []))
        names.append(location.get("region", ""))
        for item in names:
            if normalize_location_key(item) == needle:
                return location
    return {}


def find_geography_mentions(text, geography_data=None, limit=2):
    geography_data = geography_data or load_geography_data()
    locations = geography_data.get("locations", []) if isinstance(geography_data, dict) else []
    haystack = f" {normalize_location_key(text)} "
    matches = []
    seen = set()
    for location in locations:
        candidate_terms = [location.get("name", "")]
        candidate_terms.extend(location.get("aliases", []))
        candidate_terms.append(location.get("region", ""))
        for term in candidate_terms:
            normalized = normalize_location_key(term)
            if not normalized or normalized in seen:
                continue
            if f" {normalized} " in haystack:
                matches.append(location)
                seen.add(normalized)
                break
        if len(matches) >= limit:
            break
    return matches


def build_geography_summary(entry, detail="common"):
    if not entry:
        return ""

    name = entry.get("name", "Unknown place")
    location_type = str(entry.get("type", "location")).replace("_", " ")
    region = entry.get("region", "")
    faction = entry.get("controlling_faction", "")
    status = entry.get("status", "")
    hazards = entry.get("hazards", [])[:3]
    known_for = entry.get("known_for", [])[:3]
    notes = entry.get(f"notes_{detail}", "") or entry.get("notes_common", "")

    parts = [f"{name} is a {location_type}"]
    if region:
        parts.append(f"in {region}")
    if faction:
        parts.append(f"controlled by {faction}")
    if status:
        parts.append(f"currently {status}")
    summary = " ".join(parts).strip() + "."

    extras = []
    if notes:
        extras.append(notes.strip())
    if known_for:
        extras.append("Known for " + ", ".join(known_for) + ".")
    if hazards and detail in ("regional", "specialist"):
        extras.append("Hazards include " + ", ".join(hazards) + ".")

    return re.sub(r"\s+", " ", " ".join([summary] + extras)).strip()


def build_location_paragraph(player_context, geography_data=None):
    if not player_context:
        return (
            "You are somewhere in the wasteland. "
            "Public order is fragile and danger is always close."
        )

    town, biome = extract_environment_fields(player_context)
    env = (player_context or {}).get("environment", {}) if isinstance(player_context, dict) else {}
    building_name = env.get("building_name", "") if isinstance(env, dict) else ""
    indoors = bool(env.get("indoors")) if isinstance(env, dict) else False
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
    hazard_note = f" Local hazards include {', '.join(hazards)}." if hazards else ""
    biome_note = f" The surrounding region is {biome}." if biome and town else ""
    state_note = f" This settlement is {' and '.join(state_bits)}." if state_bits else ""

    return "You are currently " + ", ".join(details) + "." + state_note + biome_note + hazard_note


def build_geography_intel_block(player_context, current_topic="", geography_data=None):
    geography_data = geography_data or load_geography_data()
    mentions = find_geography_mentions(current_topic, geography_data, limit=2)
    if not mentions:
        return ""

    current_town, _ = extract_environment_fields(player_context)
    lines = []
    for entry in mentions:
        if current_town and entry.get("name", "").lower() == current_town.lower():
            continue
        lines.append(f"- {build_geography_summary(entry, detail='regional')}")
    if not lines:
        return ""
    return "SETTLEMENT INTEL:\n" + "\n".join(lines[:2])
