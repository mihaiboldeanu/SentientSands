import json
import os
import random
from typing import Any

from config import ANIMAL_RACES, CHARACTER_PROFILE_CONFIG, GENERIC_NAMES, KENSHI_NAME_POOL
from services.file_service import read_json_file

UNKNOWN = "Unknown"
NONE_VALUE = "None"
ANIMALS_FACTION = "Animals"


DEFAULT_GENERIC_KEYWORDS = [
    "Bandit",
    "Guard",
    "Citizen",
    "Soldier",
    "Samurai",
    "Sergeant",
    "Warrior",
    "Heavy",
    "Captain",
    "Sentinel",
    "Servant",
    "Trader",
    "Merchant",
    "Shopkeeper",
    "Medic",
    "Hunter",
    "Scout",
    "Wanderer",
    "Peasant",
    "Settler",
    "Thug",
    "Barman",
    "Pacifier",
]

PLACEHOLDER_PERSONALITIES = CHARACTER_PROFILE_CONFIG["placeholder_personalities"]
PLACEHOLDER_BACKSTORIES = CHARACTER_PROFILE_CONFIG["placeholder_backstories"]


def sanitize_storage_name(value: Any) -> str:
    return "".join(char for char in str(value) if char.isalnum() or char in (" ", "_", "-")).strip()


def _strip_name_id(name: Any) -> str:
    return str(name or "").split("|")[0].strip()


def _normalized_text(value: Any, default="") -> str:
    text = str(value or "").strip()
    return text or default


def _is_meaningful(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(text and text not in (UNKNOWN, NONE_VALUE))


def _gender_key(gender: Any) -> str:
    lower = str(gender).lower()
    if lower == "male":
        return "Male"
    if lower == "female":
        return "Female"
    return "Neutral"


def _relation_from_context(ctx_data: dict[str, Any]) -> int:
    try:
        return int(float(ctx_data.get("relation", 0)) / 2)
    except (TypeError, ValueError):
        return 0


def _parse_context_data(context) -> dict[str, Any]:
    if isinstance(context, dict):
        return context

    if isinstance(context, str) and context.strip().startswith("{"):
        try:
            parsed = json.loads(context)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    return {}


def resolve_storage_id(name: Any, char_id: Any = None) -> str:
    if char_id not in (None, ""):
        return str(char_id).strip()
    return _strip_name_id(name)


def build_character_profile_path(characters_dir: str, storage_id: Any) -> str:
    safe_filename = sanitize_storage_name(storage_id)
    return os.path.join(characters_dir, f"{safe_filename}.json")


def _profile_selection_score(data: Any) -> tuple[int, int, int, int]:
    if not isinstance(data, dict):
        return (0, 0, 0, 0)

    history_len = len(data.get("ConversationHistory", []) or [])
    personality = str(data.get("Personality", "")).strip().lower()
    generic_penalty = int(
        any(
            token in personality
            for token in ("generic npc", "quiet traveler", "weary wanderer", "weary traveler")
        )
    )
    lore_quality = int(
        str(data.get("Personality", "")).strip() not in ("", UNKNOWN)
        and str(data.get("Backstory", "")).strip() not in ("", UNKNOWN)
    )
    job_quality = int(str(data.get("Job", NONE_VALUE)).strip() not in ("", NONE_VALUE, UNKNOWN))
    return (history_len, lore_quality, job_quality, -generic_penalty)


def resolve_existing_storage_id(characters_dir: str, name: Any, char_id: Any = None) -> str:
    preferred_id = resolve_storage_id(name, char_id)
    preferred_path = build_character_profile_path(characters_dir, preferred_id)

    name_id = resolve_storage_id(name, None)
    name_path = build_character_profile_path(characters_dir, name_id)
    preferred_exists = os.path.exists(preferred_path)
    name_exists = os.path.exists(name_path)

    if preferred_exists and name_exists and preferred_id != name_id:
        preferred_data = read_json_file(
            preferred_path, default=None, log_label=f"profile-select:{preferred_id}"
        )
        name_data = read_json_file(name_path, default=None, log_label=f"profile-select:{name_id}")
        if _profile_selection_score(name_data) > _profile_selection_score(preferred_data):
            return name_id
        return preferred_id

    if preferred_exists:
        return preferred_id
    if name_exists:
        return name_id

    return preferred_id


def get_profile_file_status(characters_dir: str, name: Any, char_id: Any = None) -> dict[str, Any]:
    storage_id = resolve_existing_storage_id(characters_dir, name, char_id)
    path = build_character_profile_path(characters_dir, storage_id)
    data = (
        read_json_file(path, default=None, log_label=f"profile-status:{storage_id}")
        if os.path.exists(path)
        else None
    )
    return {
        "storage_id": storage_id,
        "path": path,
        "exists": bool(data),
        "needs_generation": bool(data and data.get("NeedsProfileGeneration")),
        "data": data,
    }


def is_npc_name_generic(name, generic_config):
    if not name:
        return True

    clean_name = _strip_name_id(name)
    if any(keyword.lower() in str(name).lower() for keyword in ANIMAL_RACES):
        return False

    if clean_name in GENERIC_NAMES:
        return True

    generic_config = generic_config or {}
    prefixes = generic_config.get("prefixes", [])
    keywords = generic_config.get("keywords", [])
    lower_clean = clean_name.lower()

    if any(prefix.lower() in lower_clean for prefix in prefixes):
        return True
    if any(keyword.lower() in lower_clean for keyword in keywords):
        return True
    if not keywords and any(keyword.lower() in lower_clean for keyword in DEFAULT_GENERIC_KEYWORDS):
        return True
    return False


def is_canon_character_name(name, canon_characters):
    if not name or not isinstance(canon_characters, dict):
        return False
    clean_name = _strip_name_id(name).lower()
    return bool(clean_name and clean_name in canon_characters)


def resolve_effective_job(name, explicit_job="None", original_generic_role="", generic_config=None):
    explicit_job = _normalized_text(explicit_job, default=NONE_VALUE)
    if explicit_job.lower() == "animal":
        explicit_job = NONE_VALUE
    if explicit_job not in (NONE_VALUE, UNKNOWN):
        return explicit_job

    original_generic_role = str(original_generic_role or "").strip()
    if original_generic_role:
        return original_generic_role

    clean_name = _strip_name_id(name)
    if clean_name and is_npc_name_generic(clean_name, generic_config or {}):
        return clean_name
    return NONE_VALUE


def _resolve_job_source(*sources):
    for source in sources:
        text = _normalized_text(source, default=NONE_VALUE)
        if text not in (NONE_VALUE, UNKNOWN):
            return text
    return NONE_VALUE


def _recover_previous_identity(
    name, previous_identity="", original_generic_role="", original_name="", generic_config=None
):
    recovered = str(previous_identity or "").strip()
    if recovered:
        return recovered

    recovered = str(original_generic_role or "").strip()
    if recovered:
        return recovered

    fallback_name = str(original_name or "").strip()
    if fallback_name and is_npc_name_generic(fallback_name, generic_config or {}):
        return fallback_name

    clean_name = _strip_name_id(name)
    if clean_name and is_npc_name_generic(clean_name, generic_config or {}):
        return clean_name
    return ""


def _first_meaningful_value(*values, default=UNKNOWN):
    for value in values:
        text = str(value or "").strip()
        if text and text not in (UNKNOWN, NONE_VALUE):
            return value
    return default


def is_animal_entity(name="", race=""):
    haystacks = [str(name or "").lower(), str(race or "").lower()]
    for keyword in ANIMAL_RACES:
        needle = keyword.lower()
        if any(needle in haystack for haystack in haystacks):
            return True
    return False


def build_animal_profile(name, race=UNKNOWN, gender=UNKNOWN, faction=ANIMALS_FACTION, relation=0):
    resolved_race = race if _is_meaningful(race) else name
    resolved_faction = faction if _is_meaningful(faction) else ANIMALS_FACTION
    return {
        "ID": name,
        "Name": name,
        "Race": resolved_race,
        "Sex": gender if _is_meaningful(gender) else UNKNOWN,
        "Faction": resolved_faction,
        "OriginFaction": resolved_faction,
        "Job": "Animal",
        "PreviousIdentity": "",
        "Personality": "An animal driven by instinct, territory, fear, hunger, and curiosity.",
        "Backstory": "A creature of Kenshi that reacts through posture, noise, and motion rather than speech.",
        "CommonKnowledge": "",
        "RegionalKnowledge": "",
        "FactionKnowledge": "",
        "RoleKnowledge": "",
        "Knowledge": "",
        "FactionRules": "",
        "HiddenKnowledge": "",
        "SpeechQuirks": "Growls, snarls, chirps, hisses, bleats, or other animal noises only.",
        "ConversationHistory": [],
        "MemorySummary": "",
        "Relation": _relation_from_context({"relation": relation}),
        "IsAnimal": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": True,
    }


def get_used_names(characters_dir):
    if not os.path.exists(characters_dir):
        return set()

    names = set()
    for filename in os.listdir(characters_dir):
        if not filename.endswith(".json"):
            continue
        base = filename[:-5]
        names.add(base.split("_")[0].lower() if "_" in base else base.lower())
    return names


def _resolve_name_pool(gender, names_config, race=""):
    gender_key = _gender_key(gender)
    gender_pool = names_config.get(gender_key, {})
    if not gender_pool:
        gender_pool = names_config.get("Neutral", {})
    if not gender_pool:
        return KENSHI_NAME_POOL
    if isinstance(gender_pool, list):
        return gender_pool
    if isinstance(gender_pool, dict):
        if race and race in gender_pool:
            race_pool = gender_pool[race]
            if isinstance(race_pool, list):
                return race_pool
            if isinstance(race_pool, dict):
                merged = []
                for sub_list in race_pool.values():
                    if isinstance(sub_list, list):
                        merged.extend(sub_list)
                if merged:
                    return merged
        merged = []
        for sub_pool in gender_pool.values():
            if isinstance(sub_pool, list):
                merged.extend(sub_pool)
            elif isinstance(sub_pool, dict):
                for sub_list in sub_pool.values():
                    if isinstance(sub_list, list):
                        merged.extend(sub_list)
        if merged:
            return merged
    return KENSHI_NAME_POOL


def generate_unique_lore_name(gender, names_config, characters_dir, canon_characters=None, race=""):
    pool = _resolve_name_pool(gender, names_config, race)
    used = get_used_names(characters_dir)
    canon_used = set()
    if isinstance(canon_characters, dict):
        canon_used = {str(name).strip().lower() for name in canon_characters.keys()}

    available = [
        name for name in pool if name.lower() not in used and name.lower() not in canon_used
    ]
    if available:
        return random.choice(available)

    base = random.choice(pool if pool else KENSHI_NAME_POOL)
    for index in range(1, 1000):
        candidate = f"{base} {index}"
        if candidate.lower() not in used and candidate.lower() not in canon_used:
            return candidate

    return f"{base}_{random.randint(1000, 9999)}"


__all__ = [
    "ANIMALS_FACTION",
    "DEFAULT_GENERIC_KEYWORDS",
    "NONE_VALUE",
    "PLACEHOLDER_BACKSTORIES",
    "PLACEHOLDER_PERSONALITIES",
    "UNKNOWN",
    "_first_meaningful_value",
    "_gender_key",
    "_is_meaningful",
    "_normalized_text",
    "_parse_context_data",
    "_recover_previous_identity",
    "_relation_from_context",
    "_resolve_job_source",
    "_strip_name_id",
    "build_animal_profile",
    "build_character_profile_path",
    "generate_unique_lore_name",
    "get_profile_file_status",
    "get_used_names",
    "is_animal_entity",
    "is_canon_character_name",
    "is_npc_name_generic",
    "resolve_effective_job",
    "resolve_existing_storage_id",
    "resolve_storage_id",
    "sanitize_storage_name",
]
