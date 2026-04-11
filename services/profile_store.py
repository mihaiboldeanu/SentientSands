import json
import logging
import os
import time
from contextlib import contextmanager
from typing import Any

from config import (
    CHARACTER_PROFILE_CONFIG,
    MEMORY_LIMITS,
    NONE_VALUE,
    UNKNOWN,
)
from services.context_render_service import summarize_conversation_history
from services.domain_records import normalize_character_record
from services.file_service import read_json_file, write_json_file
from services.lore_knowledge_service import (
    build_default_hidden_knowledge_paragraph,
    build_default_knowledge_paragraph,
    normalize_knowledge_fields,
)
from services.profile_identity_service import (
    PLACEHOLDER_BACKSTORIES,
    PLACEHOLDER_PERSONALITIES,
    build_character_profile_path,
    is_renamed_generic_profile,
    is_animal_entity,
    relation_from_context,
    resolve_effective_job,
    resolve_existing_storage_id,
    resolve_original_generic_role,
    resolve_job_source,
    sanitize_storage_name,
)
from services.utils import first_meaningful_value, is_meaningful_value

MAX_CONVERSATION_HISTORY = MEMORY_LIMITS["max_conversation_history"]
PROFILE_GENERATION_TIMEOUT = CHARACTER_PROFILE_CONFIG["profile_generation_timeout_seconds"]


def save_character_data(characters_dir, storage_id, data, debug_log=None):
    path = build_character_profile_path(characters_dir, storage_id)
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
            log_label=f"character:{storage_id}",
        )
        if success and debug_log:
            logging.debug("PROFILE SAVED: %s", storage_id)
    except Exception:
        logging.exception("Error saving character %s", storage_id)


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


def should_save_profile(name, storage_id, data):
    del storage_id  # API kept for compatibility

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

    data.setdefault("MemorySummary", "")
    if not str(data.get("MemorySummary", "")).strip():
        data["MemorySummary"] = summarize_conversation_history(
            data.get("ConversationHistory", []),
            max_points=4,
        )
    data.setdefault("FactionRules", "")
    data.setdefault("CommonKnowledge", "")
    data.setdefault("RegionalKnowledge", "")
    data.setdefault("FactionKnowledge", "")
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

    for key in ("Job", "Personality", "Backstory", "SpeechQuirks"):
        if canonical.get(key):
            data[key] = canonical[key]


def prepare_existing_character_data(data, name, storage_id, ctx_data, canon_characters):
    del storage_id  # kept for signature symmetry

    lower_name = name.lower()
    canon_profile = canon_characters.get(lower_name) if canon_characters else None
    needs_save = False

    if canon_profile and _profile_needs_canonical_patch(data, name):
        _apply_canonical_patch(data, dict(canon_profile), ctx_data, name)
        needs_save = True

    data.setdefault("ConversationHistory", [])
    data.setdefault("MemorySummary", "")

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

    is_renamed_generic = is_renamed_generic_profile(data)
    canonical_role = resolve_original_generic_role(
        name,
        data.get("OriginalGenericRole", ""),
        is_renamed_generic=is_renamed_generic,
    )
    if canonical_role and canonical_role != data.get("OriginalGenericRole", ""):
        data["OriginalGenericRole"] = canonical_role
        needs_save = True

    recovered_job = resolve_effective_job(
        name,
        data.get("Job", NONE_VALUE),
        data.get("OriginalGenericRole", ""),
        is_renamed_generic=is_renamed_generic,
    )
    if recovered_job != data.get("Job", NONE_VALUE):
        data["Job"] = recovered_job
        needs_save = True

    after = {
        "Knowledge": str(data.get("Knowledge", "")),
        "FactionRules": str(data.get("FactionRules", "")),
        "HiddenKnowledge": str(data.get("HiddenKnowledge", "")),
    }
    return data, needs_save or before != after


def _extract_metadata_from_context(ctx_data, name):
    return {
        "race": ctx_data.get("race", UNKNOWN),
        "sex": ctx_data.get("gender", UNKNOWN),
        "faction": ctx_data.get("faction", UNKNOWN),
        "origin": ctx_data.get("origin_faction", UNKNOWN),
        "job": resolve_job_source(ctx_data.get("job", NONE_VALUE)),
        "original_generic_role": resolve_original_generic_role(
            name,
            ctx_data.get("original_generic_role", ""),
            is_renamed_generic=bool(
                ctx_data.get("is_renamed_generic") or ctx_data.get("IsRenamedGeneric")
            ),
        ),
        "is_renamed_generic": bool(
            ctx_data.get("is_renamed_generic") or ctx_data.get("IsRenamedGeneric")
        ),
    }


def _update_basic_metadata_fields(data, current):
    needs_save = False

    if data.get("Race") == UNKNOWN and current["race"] != UNKNOWN:
        data["Race"] = current["race"]
        needs_save = True
    if data.get("Sex") in (UNKNOWN, None) and current["sex"] not in (UNKNOWN, None):
        data["Sex"] = current["sex"]
        needs_save = True
    if data.get("Faction") == UNKNOWN and current["faction"] != UNKNOWN:
        data["Faction"] = current["faction"]
        needs_save = True
    if data.get("OriginFaction") == UNKNOWN and current["origin"] != UNKNOWN:
        data["OriginFaction"] = current["origin"]
        needs_save = True
    if not str(data.get("OriginalGenericRole", "")).strip() and current["original_generic_role"]:
        data["OriginalGenericRole"] = current["original_generic_role"]
        needs_save = True
    if not data.get("IsRenamedGeneric") and current["is_renamed_generic"]:
        data["IsRenamedGeneric"] = True
        needs_save = True

    return needs_save


def _update_job_field(data, name, current):
    needs_save = False
    current_job = current["job"]

    if data.get("Job") in (NONE_VALUE, UNKNOWN) and current_job not in (NONE_VALUE, UNKNOWN):
        data["Job"] = current_job
        needs_save = True
    resolved_job = resolve_effective_job(
        name,
        data.get("Job", current_job),
        data.get("OriginalGenericRole", current["original_generic_role"]),
        is_renamed_generic=bool(data.get("IsRenamedGeneric") or current["is_renamed_generic"]),
    )
    if resolved_job not in (NONE_VALUE, UNKNOWN) and resolved_job != data.get("Job"):
        data["Job"] = resolved_job
        needs_save = True

    return needs_save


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


def update_existing_character_metadata_from_context(data, name, ctx_data):
    if not ctx_data:
        return False

    try:
        current = _extract_metadata_from_context(ctx_data, name)

        needs_save = _update_basic_metadata_fields(data, current)
        needs_save |= _update_job_field(data, name, current)
        needs_save |= _merge_memories(data, ctx_data.get("memories"))

        return needs_save
    except Exception:
        logging.exception("Error updating character metadata from context for %s", name)
        return False


@contextmanager
def profile_generation_guard(storage_id, progress_lock, profiles_in_progress):
    current_time = time.time()

    with progress_lock:
        stale_names = [
            name
            for name, ts in profiles_in_progress.items()
            if current_time - ts >= PROFILE_GENERATION_TIMEOUT
        ]
        for stale_name in stale_names:
            profiles_in_progress.pop(stale_name, None)

        if storage_id in profiles_in_progress:
            yield False
            return
        profiles_in_progress[storage_id] = current_time

    try:
        yield True
    finally:
        with progress_lock:
            profiles_in_progress.pop(storage_id, None)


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


__all__ = [
    "get_profile_file_status",
    "MAX_CONVERSATION_HISTORY",
    "profile_generation_guard",
    "prepare_existing_character_data",
    "save_character_data",
    "should_save_profile",
    "try_migrate_renamed_profile_file",
    "update_existing_character_metadata_from_context",
]
