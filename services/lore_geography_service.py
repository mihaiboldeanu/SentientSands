import re
import threading

from config import GEOGRAPHY_PATH
from services.file_service import read_json_file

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


__all__ = [
    "build_geography_summary",
    "find_geography_mentions",
    "get_effective_faction_context",
    "get_geography_entry",
    "load_geography_data",
]
