import hashlib
import logging
import os
from typing import Any

from config import STORY_HOOKS_PATH
from services.file_service import read_json_file
from services.lore_knowledge_service import build_default_knowledge_fields
from services.utils import (
    build_seed_string,
    deterministic_choice,
    meaningful_id,
    normalize_profile_lookup,
    sanitize_name,
)

__all__ = [
    "build_profile_path",
    "resolve_id",
    "resolved_record_fields",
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


def build_profile_path(characters_dir: str, id: Any) -> str:
    safe_filename = sanitize_name(id)
    return os.path.join(characters_dir, f"{safe_filename}.json")


def resolve_id(name: Any, id: Any = None) -> str:
    clean_id = meaningful_id(id)
    if clean_id:
        return clean_id
    return normalize_profile_lookup(name)[0]


def resolve_id_for_file(characters_dir: str, name: Any, id: Any = None) -> str:
    return resolve_id(name, id)


def try_migrate_renamed_profile_file(old_name, new_name, old_id, char_data, characters_dir):
    # Profiles are stored by numeric ID only — no file migration needed
    # The Name field is updated in-place and saved to the same ID file
    return None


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
    # Always prefer numeric ID over name
    raw_id = ctx_data.get("id")
    clean_id = meaningful_id(raw_id) if raw_id else ""
    if clean_id and str(clean_id).lstrip("-").isdigit():
        profile_id = clean_id
    else:
        profile_id = name
        logging.warning(f"CREATE_PROFILE: {name} using name as ID (no numeric ID available)")
    logging.info(f"CREATE_PROFILE: {name} -> ID={profile_id}, id in ctx_data={raw_id}")
    return {
        "ID": profile_id,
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
        "memories": dict(ctx_data.get("memories", {}) or {}),
        "Relation": relation,
        "IsAnimal": bool(resolved.get("is_animal")),
        "NeedsProfileGeneration": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": False,
    }
