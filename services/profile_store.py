import json
import logging
import os
from typing import Any

from config import (
    MEMORY_LIMITS,
    NONE_VALUE,
    PLACEHOLDER_BACKSTORIES,
    PLACEHOLDER_PERSONALITIES,
    UNKNOWN,
)
from services.domain_records import normalize_character_record
from services.file_service import read_json_file, write_json_file
from services.lore_knowledge_service import (
    build_default_hidden_knowledge_paragraph,
    build_default_knowledge_paragraph,
    normalize_knowledge_fields,
)
from services.profile_factory import (
    build_profile_path,
    resolve_id,
)
from services.profile_identity_service import (
    is_animal_entity,
    preserve_canonical_profile_identity,
    relation_from_context,
)
from services.utils import first_meaningful_value

MAX_CONVERSATION_HISTORY = MEMORY_LIMITS["max_conversation_history"]


def save_character_data(characters_dir, id, data, debug_log=None):
    logging.info(f"SAVE_PROFILE: id={id}, name={data.get('Name') if data else 'N/A'}")
    path = build_profile_path(characters_dir, id)
    if data is None:
        return

    payload = normalize_character_record(data).to_dict()
    if isinstance(data, dict):
        data.clear()
        data.update(payload)
        payload = data

    _prepare_data_for_save(payload)

    try:
        success = write_json_file(
            path,
            payload,
            indent=2,
            ensure_ascii=False,
            log_label=f"character:{id}",
        )
        if success and debug_log:
            logging.debug("PROFILE SAVED: %s", id)
    except Exception:
        logging.exception("Error saving character %s", id)


def get_profile_file_status(characters_dir: str, name: Any, id: Any = None) -> dict[str, Any]:
    storage_id = resolve_id(name, id)
    path = build_profile_path(characters_dir, storage_id)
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


def should_save_profile(name, data):
    if not name or name in (UNKNOWN, "Someone"):
        return False
    if is_animal_entity(name, (data or {}).get("Race", "")):
        return False

    profile_tier = str((data or {}).get("ProfileTier", "")).strip().lower()
    if profile_tier in {"seed", "llm", "extended", "canon"}:
        return True

    personality = str(data.get("Personality", "")).lower()
    is_generic_content = any(
        token in personality
        for token in ("unknown", "generic npc", "weary wanderer", "weary traveler")
    )
    has_history = bool(data.get("ConversationHistory", []))
    return not (is_generic_content and not has_history)


def _prepare_data_for_save(data: dict[str, Any]) -> None:
    history = data.get("ConversationHistory", [])
    if isinstance(history, list) and len(history) > MAX_CONVERSATION_HISTORY:
        data["ConversationHistory"] = history[-MAX_CONVERSATION_HISTORY:]

    for field in ("FactionRules", "CommonKnowledge", "RegionalKnowledge", "FactionKnowledge"):
        data.setdefault(field, "")
    data.setdefault("RoleKnowledge", "")
    data.setdefault(
        "Knowledge",
        build_default_knowledge_paragraph(
            data.get("Race", UNKNOWN),
            data.get("Faction", UNKNOWN),
            data.get("Job", NONE_VALUE),
        ),
    )
    data.setdefault(
        "HiddenKnowledge",
        build_default_hidden_knowledge_paragraph(
            data.get("Race", UNKNOWN),
            data.get("Faction", UNKNOWN),
            data.get("Job", NONE_VALUE),
        ),
    )


def _profile_needs_canonical_patch(data, name):
    placeholder_personality = (
        str(data.get("Personality", "")).strip().lower() in PLACEHOLDER_PERSONALITIES
    )
    placeholder_backstory = (
        str(data.get("Backstory", "")).strip().lower() in PLACEHOLDER_BACKSTORIES
    )
    broken_job = str(data.get("Job", NONE_VALUE)).strip() in ("", NONE_VALUE, UNKNOWN, name)
    broken_identity = any(
        str(data.get(key, UNKNOWN)).strip() in ("", UNKNOWN, NONE_VALUE)
        for key in ("Race", "Faction", "OriginFaction")
    )
    return placeholder_personality or placeholder_backstory or broken_job or broken_identity


def _apply_canonical_patch(data, canonical, ctx_data, name):
    data["Name"] = canonical.get("Name", data.get("Name", name))
    data["Race"] = first_meaningful_value(
        ctx_data.get("race"), data.get("Race"), canonical.get("Race")
    )
    data["Sex"] = first_meaningful_value(
        ctx_data.get("gender"), data.get("Sex"), canonical.get("Sex")
    )
    data["Faction"] = first_meaningful_value(
        ctx_data.get("faction"), data.get("Faction"), canonical.get("Faction")
    )
    data["OriginFaction"] = first_meaningful_value(
        ctx_data.get("origin_faction"),
        data.get("OriginFaction"),
        canonical.get("OriginFaction"),
        data["Faction"],
    )

    # Canonical Job becomes OriginalGenericRole for canon characters
    if not data.get("OriginalGenericRole") and canonical.get("Job"):
        data["OriginalGenericRole"] = canonical.get("Job")

    for key in ("Personality", "Backstory", "SpeechQuirks"):
        if canonical.get(key):
            data[key] = canonical[key]


def prepare_existing_character_data(
    data,
    name,
    ctx_data,
    canon_characters,
    *,
    generic_config=None,
):
    lower_name = name.lower()
    canon_profile = canon_characters.get(lower_name) if canon_characters else None
    needs_save = False

    if canon_profile and _profile_needs_canonical_patch(data, name):
        _apply_canonical_patch(data, dict(canon_profile), ctx_data, name)
        needs_save = True

    data.setdefault("ConversationHistory", [])

    before = {
        "Knowledge": str(data.get("Knowledge", "")),
        "FactionRules": str(data.get("FactionRules", "")),
        "HiddenKnowledge": str(data.get("HiddenKnowledge", "")),
    }

    normalize_knowledge_fields(
        data,
        data.get("Race", UNKNOWN),
        data.get("Faction", UNKNOWN),
        data.get("Job", NONE_VALUE),
        ctx_data,
    )

    data.setdefault("Relation", relation_from_context(ctx_data))
    data.setdefault("Race", UNKNOWN)
    data.setdefault("Sex", UNKNOWN)
    data.setdefault("Faction", UNKNOWN)
    data.setdefault("OriginFaction", UNKNOWN)
    data.setdefault("Job", NONE_VALUE)
    data.setdefault("OriginalGenericRole", "")
    data.setdefault("IsRenamedGeneric", False)

    repaired = preserve_canonical_profile_identity(data, ctx_data, generic_config=generic_config)
    for field in ("OriginalGenericRole", "IsRenamedGeneric", "Job"):
        if repaired.get(field) != data.get(field):
            data[field] = repaired.get(field)
            needs_save = True

    for field, missing_values, incoming in (
        ("Race", {UNKNOWN}, ctx_data.get("race", UNKNOWN)),
        ("Sex", {UNKNOWN, None}, ctx_data.get("gender", UNKNOWN)),
        ("Faction", {UNKNOWN}, ctx_data.get("faction", UNKNOWN)),
        ("OriginFaction", {UNKNOWN}, ctx_data.get("origin_faction", UNKNOWN)),
    ):
        if data.get(field) not in missing_values or incoming in missing_values:
            continue
        data[field] = incoming
        needs_save = True

    needs_save |= _merge_memories(data, ctx_data.get("memories"))

    after = {
        "Knowledge": str(data.get("Knowledge", "")),
        "FactionRules": str(data.get("FactionRules", "")),
        "HiddenKnowledge": str(data.get("HiddenKnowledge", "")),
    }
    return data, needs_save or before != after


def _merge_memories(data, current_memories):
    if not isinstance(current_memories, dict) or not current_memories:
        return False

    existing_memories = data.get("memories")
    if not isinstance(existing_memories, dict):
        existing_memories = {}

    merged_memories = dict(existing_memories)
    memory_changed = False

    for key in ("short_term", "long_term"):
        incoming = current_memories.get(key, [])
        if not isinstance(incoming, list):
            continue

        existing_values = merged_memories.get(key, [])
        if not isinstance(existing_values, list):
            existing_values = []

        merged_values = []
        seen = set()
        for value in existing_values + incoming:
            if value in (None, "", []):
                continue
            marker = json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value
            if marker in seen:
                continue
            seen.add(marker)
            merged_values.append(value)

        if merged_values != existing_values:
            merged_memories[key] = merged_values
            memory_changed = True

    if memory_changed:
        data["memories"] = merged_memories

    return memory_changed
