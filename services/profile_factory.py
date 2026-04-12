import hashlib
import logging
import os
from typing import Any

from config import NONE_VALUE, STORY_HOOKS_PATH
from services.file_service import read_json_file, write_json_file
from services.lore_knowledge_service import build_default_knowledge_fields
from services.utils import (
    build_seed_string,
    clean_string,
    deterministic_choice,
    is_meaningful_value,
)

__all__ = [
    "sanitize_storage_name",
    "meaningful_storage_id",
    "build_character_profile_path",
    "resolve_storage_id",
    "resolved_record_fields",
    "resolve_existing_storage_id",
    "try_migrate_renamed_profile_file",
    "pick_story_hook",
    "get_deterministic_profile_texts",
    "create_deterministic_profile",
]


def _load_backstory_data():
    data = read_json_file(STORY_HOOKS_PATH, default={}, log_label="story_hooks.json")
    return {
        "story_hooks": data.get("story_hooks", []),
        "personalities": data.get("personalities", []),
        "speech_quirks": data.get("speech_quirks", []),
        "backstory_templates": data.get("backstory_templates", []),
    }


_backstory_data = _load_backstory_data()
STORY_HOOKS = _backstory_data["story_hooks"]
PERSONALITIES = _backstory_data["personalities"]
SPEECH_QUIRKS = _backstory_data["speech_quirks"]
BACKSTORY_TEMPLATES = _backstory_data["backstory_templates"]


def sanitize_storage_name(value: Any) -> str:
    return "".join(char for char in str(value) if char.isalnum() or char in (" ", "_", "-")).strip()


def meaningful_storage_id(value: Any) -> str:
    cleaned = clean_string(value)
    if not is_meaningful_value(cleaned):
        return ""
    if cleaned.lower() in {"none", "null", "nil", "unknown"}:
        return ""
    return sanitize_storage_name(cleaned)


def build_character_profile_path(characters_dir: str, storage_id: Any) -> str:
    safe_filename = sanitize_storage_name(storage_id)
    return os.path.join(characters_dir, f"{safe_filename}.json")


def resolve_storage_id(name: Any, char_id: Any = None) -> str:
    from services.utils import normalize_profile_lookup

    preferred_id = meaningful_storage_id(char_id)
    if preferred_id:
        return preferred_id
    return normalize_profile_lookup(name)[0]


def _profile_selection_score(data: Any) -> tuple[int, int, int, int]:
    if not isinstance(data, dict):
        return (0, 0, 0, 0)

    history_len = len(data.get("ConversationHistory", []) or [])
    personality = clean_string(data.get("Personality", "")).lower()
    generic_penalty = int(
        any(
            token in personality
            for token in ("generic npc", "quiet traveler", "weary wanderer", "weary traveler")
        )
    )
    lore_quality = int(
        is_meaningful_value(data.get("Personality", ""))
        and is_meaningful_value(data.get("Backstory", ""))
    )
    job_quality = int(is_meaningful_value(data.get("Job", NONE_VALUE)))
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


def try_migrate_renamed_profile_file(old_name, new_name, old_id, char_data, characters_dir):
    old_safe = sanitize_storage_name(old_name)
    if not (str(old_id).startswith(old_safe) or "_" in str(old_id)):
        return None

    new_id = new_name
    old_path = build_character_profile_path(characters_dir, old_id)
    new_path = build_character_profile_path(characters_dir, new_id)

    if not os.path.exists(old_path) or os.path.exists(new_path):
        return None

    try:
        char_data["ID"] = new_id
        if not write_json_file(
            new_path,
            char_data,
            indent=2,
            ensure_ascii=False,
            log_label=f"profile:{new_id}",
        ):
            raise OSError("Failed to write migrated profile")
        os.remove(old_path)
        logging.info("RENAME: Migrated profile file %s -> %s", old_id, new_id)
        return {"status": "ok", "new_id": new_id}, 200
    except Exception as exc:
        logging.error("RENAME: Failed to migrate profile file: %s", exc)
        return {"status": "error", "message": str(exc)}, 500


def pick_story_hook(name, faction, original_generic_role=""):
    seed = build_seed_string(name, faction, original_generic_role)
    return deterministic_choice(seed, STORY_HOOKS)


def _pick_personality(seed):
    return deterministic_choice(seed, PERSONALITIES) or ""


def _pick_speech_quirks(seed):
    return deterministic_choice(seed, SPEECH_QUIRKS) or ""


def _pick_backstory_template(seed):
    return deterministic_choice(seed, BACKSTORY_TEMPLATES) or ""


def get_deterministic_profile_texts(
    name, original_generic_role, race, faction, origin_faction, job
):
    seed = build_seed_string(name, original_generic_role, race, faction, origin_faction, job)

    # Ensure we don't use "None" or "Unknown" as actual roles/names
    def _get_meaningful(val, fallback):
        cleaned = str(val or "").strip()
        if not cleaned or cleaned.lower() in {"none", "unknown", "null"}:
            return fallback
        return cleaned

    display_role = _get_meaningful(job, _get_meaningful(original_generic_role, "traveler"))
    faction_text = _get_meaningful(faction, "the borderlands")
    origin_text = _get_meaningful(origin_faction, faction_text)
    race_text = _get_meaningful(race, "person")
    original_label = _get_meaningful(original_generic_role, "a mysterious figure")

    personality_template = _pick_personality(seed)
    if personality_template:
        personality = personality_template.format(role=display_role, faction=faction_text)
    else:
        personality = f"A guarded {display_role} from {faction_text}, careful about strangers."

    backstory_template = _pick_backstory_template(seed)
    if backstory_template:
        backstory = backstory_template.format(
            original_name=original_label,
            race=race_text,
            faction=faction_text,
            origin_faction=origin_text,
        )
    else:
        backstory = (
            f"Once known as {original_label}, this {race_text} now serves "
            f"{faction_text} from {origin_text}."
        )

    speech_quirks = _pick_speech_quirks(seed)
    return personality, backstory, speech_quirks


def resolved_record_fields(resolved, *, job=None):
    return {
        "Race": resolved["race"],
        "Sex": resolved["gender"],
        "Faction": resolved["faction"],
        "OriginFaction": resolved["origin_faction"],
        "Job": resolved["job"] if job is None else job,
        "OriginalGenericRole": resolved.get("original_generic_role", ""),
        "IsRenamedGeneric": bool(resolved.get("is_renamed_generic")),
        "IsAnimal": bool(resolved.get("is_animal")),
    }


def create_deterministic_profile(
    name, ctx_data, resolved, original_generic_role, fallback_job, relation=0
):
    ctx_data = dict(ctx_data or {})

    knowledge_seed = int(hashlib.sha256(str(name).encode()).hexdigest(), 16)
    fallback_fields = build_default_knowledge_fields(
        resolved["race"],
        resolved["faction"],
        fallback_job,
        ctx_data,
        seed=knowledge_seed,
    )
    personality, backstory, speech_quirks = get_deterministic_profile_texts(
        name,
        original_generic_role,
        resolved["race"],
        resolved["faction"],
        resolved["origin_faction"],
        fallback_job,
    )
    return {
        "ID": ctx_data.get("storage_id", name),
        "Name": name,
        **resolved_record_fields(resolved, job=fallback_job),
        "OriginalGenericRole": original_generic_role,
        "IsRenamedGeneric": bool(resolved.get("is_renamed_generic")),
        "Personality": personality,
        "Backstory": backstory,
        "CommonKnowledge": fallback_fields.get("CommonKnowledge", ""),
        "RegionalKnowledge": fallback_fields.get("RegionalKnowledge", ""),
        "FactionKnowledge": fallback_fields.get("FactionKnowledge", ""),
        "RoleKnowledge": fallback_fields.get("RoleKnowledge", ""),
        "Knowledge": fallback_fields.get("Knowledge", ""),
        "FactionRules": fallback_fields.get("FactionRules", ""),
        "HiddenKnowledge": fallback_fields.get("HiddenKnowledge", ""),
        "SpeechQuirks": speech_quirks,
        "ConversationHistory": [],
        "MemorySummary": "",
        "memories": dict(ctx_data.get("memories", {}) or {}),
        "Relation": relation,
        "IsAnimal": bool(resolved.get("is_animal")),
        "NeedsProfileGeneration": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": False,
    }
