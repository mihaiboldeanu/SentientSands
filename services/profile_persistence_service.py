import json
import logging
import os
from contextlib import contextmanager
from typing import Any

from services.context_render_service import summarize_conversation_history
from services.domain_records import normalize_character_record
from services.file_service import write_json_file
from services.lore_knowledge_service import (
    build_default_hidden_knowledge_paragraph,
    build_default_knowledge_paragraph,
    normalize_knowledge_fields,
)
from services.profile_identity_service import (
    NONE_VALUE,
    PLACEHOLDER_BACKSTORIES,
    PLACEHOLDER_PERSONALITIES,
    UNKNOWN,
    _first_meaningful_value,
    _is_meaningful,
    _recover_previous_identity,
    _relation_from_context,
    _resolve_job_source,
    build_character_profile_path,
    is_animal_entity,
    resolve_effective_job,
    sanitize_storage_name,
)

MAX_CONVERSATION_HISTORY = 250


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


def extract_id_from_context(context_json):
    if not context_json:
        return None

    try:
        if isinstance(context_json, str) and context_json.strip().startswith("{"):
            context_json = json.loads(context_json)
        if isinstance(context_json, dict):
            return context_json.get("storage_id") or context_json.get("id")
    except Exception:
        logging.exception("Failed to extract id from context")

    return None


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


def _build_generation_context_for_existing_profile(
    data: dict[str, Any], ctx_data: dict[str, Any]
) -> dict[str, Any]:
    merged = dict(ctx_data or {})
    field_map = {
        "name": "Name",
        "race": "Race",
        "gender": "Sex",
        "faction": "Faction",
        "origin_faction": "OriginFaction",
        "job": "Job",
        "previous_identity": "PreviousIdentity",
        "original_generic_role": "OriginalGenericRole",
        "original_name": "OriginalName",
    }

    for ctx_key, data_key in field_map.items():
        if not _is_meaningful(merged.get(ctx_key)):
            value = data.get(data_key)
            if _is_meaningful(value):
                merged[ctx_key] = value

    if not _is_meaningful(merged.get("role")) and _is_meaningful(merged.get("job")):
        merged["role"] = merged["job"]
    if not _is_meaningful(merged.get("title")) and _is_meaningful(merged.get("job")):
        merged["title"] = merged["job"]

    for key in ("Personality", "Backstory", "SpeechQuirks", "MemorySummary", "Relation"):
        value = data.get(key)
        if _is_meaningful(value) or (key == "Relation" and value not in (None, "")):
            merged[f"existing_{key.lower()}"] = value

    return merged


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
    data["Race"] = _first_meaningful_value(
        ctx_data.get("race"), data.get("Race"), canonical.get("Race")
    )
    data["Sex"] = _first_meaningful_value(
        ctx_data.get("gender"), data.get("Sex"), canonical.get("Sex")
    )
    data["Faction"] = _first_meaningful_value(
        ctx_data.get("faction"), data.get("Faction"), canonical.get("Faction")
    )
    data["OriginFaction"] = _first_meaningful_value(
        ctx_data.get("origin_faction"),
        data.get("OriginFaction"),
        canonical.get("OriginFaction"),
        data["Faction"],
    )

    for key in ("Job", "Personality", "Backstory", "SpeechQuirks"):
        if canonical.get(key):
            data[key] = canonical[key]


def _prepare_existing_character_data(
    data, name, storage_id, ctx_data, canon_characters, world_lore
):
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
        world_lore=world_lore,
    )

    data.setdefault("Relation", _relation_from_context(ctx_data))
    data.setdefault("Race", UNKNOWN)
    data.setdefault("Sex", UNKNOWN)
    data.setdefault("Faction", UNKNOWN)
    data.setdefault("OriginFaction", UNKNOWN)
    data.setdefault("Job", NONE_VALUE)
    data.setdefault("PreviousIdentity", "")

    recovered_previous_identity = _recover_previous_identity(
        name,
        data.get("PreviousIdentity", ""),
        data.get("OriginalGenericRole", ""),
        data.get("OriginalName", ""),
    )
    if recovered_previous_identity != data.get("PreviousIdentity", ""):
        data["PreviousIdentity"] = recovered_previous_identity
        needs_save = True

    recovered_job = resolve_effective_job(
        name,
        data.get("Job", NONE_VALUE),
        data.get("PreviousIdentity", ""),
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


def _update_existing_character_metadata_from_context(data, name, ctx_data):
    if not ctx_data:
        return False

    try:
        current_race = ctx_data.get("race", UNKNOWN)
        current_sex = ctx_data.get("gender", UNKNOWN)
        current_faction = ctx_data.get("faction", UNKNOWN)
        current_origin = ctx_data.get("origin_faction", UNKNOWN)
        current_job = _resolve_job_source(
            ctx_data.get("job", NONE_VALUE),
            ctx_data.get("role", NONE_VALUE),
            ctx_data.get("title", NONE_VALUE),
        )
        current_previous_identity = _recover_previous_identity(
            name,
            ctx_data.get("previous_identity", ""),
            ctx_data.get("original_generic_role", ""),
            ctx_data.get("original_name", ""),
        )

        needs_save = False

        if data.get("Race") == UNKNOWN and current_race != UNKNOWN:
            data["Race"] = current_race
            needs_save = True
        if data.get("Sex") in (UNKNOWN, None) and current_sex not in (UNKNOWN, None):
            data["Sex"] = current_sex
            needs_save = True
        if data.get("Faction") == UNKNOWN and current_faction != UNKNOWN:
            data["Faction"] = current_faction
            needs_save = True
        if data.get("OriginFaction") == UNKNOWN and current_origin != UNKNOWN:
            data["OriginFaction"] = current_origin
            needs_save = True
        if not str(data.get("PreviousIdentity", "")).strip() and current_previous_identity:
            data["PreviousIdentity"] = current_previous_identity
            needs_save = True

        if data.get("Job") in (NONE_VALUE, UNKNOWN) and current_job not in (NONE_VALUE, UNKNOWN):
            data["Job"] = current_job
            needs_save = True
        elif data.get("Job") in (NONE_VALUE, UNKNOWN):
            resolved_job = resolve_effective_job(
                name, current_job, data.get("PreviousIdentity", "")
            )
            if resolved_job not in (NONE_VALUE, UNKNOWN) and resolved_job != data.get("Job"):
                data["Job"] = resolved_job
                needs_save = True

        current_memories = ctx_data.get("memories")
        if isinstance(current_memories, dict) and current_memories:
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
                    marker = (
                        json.dumps(value, sort_keys=True)
                        if isinstance(value, (dict, list))
                        else value
                    )
                    if marker in seen:
                        continue
                    seen.add(marker)
                    merged_values.append(value)

                if merged_values != existing_values:
                    merged_memories[key] = merged_values
                    memory_changed = True

            if memory_changed:
                data["memories"] = merged_memories
                needs_save = True

        return needs_save
    except Exception:
        logging.exception("Error updating character metadata from context for %s", name)
        return False


@contextmanager
def _profile_generation_guard(storage_id, progress_lock, profiles_in_progress):
    with progress_lock:
        if storage_id in profiles_in_progress:
            yield False
            return
        profiles_in_progress.add(storage_id)

    try:
        yield True
    finally:
        with progress_lock:
            profiles_in_progress.discard(storage_id)


def _build_generated_character_record(storage_id, name, profile, ctx_data, seed_profile=None):
    race = profile.get("Race", UNKNOWN)
    faction = profile.get("Faction", UNKNOWN)
    job = profile.get("Job", NONE_VALUE)
    previous_identity = _first_meaningful_value(
        profile.get("PreviousIdentity", ""),
        (seed_profile or {}).get("PreviousIdentity", ""),
        ctx_data.get("previous_identity", ""),
        ctx_data.get("PreviousIdentity", ""),
        default="",
    )

    return {
        "ID": storage_id,
        "Name": name,
        "Race": race,
        "Sex": profile.get("Sex", UNKNOWN),
        "Faction": faction,
        "OriginFaction": profile.get("OriginFaction", UNKNOWN),
        "Job": resolve_effective_job(name, job, previous_identity),
        "PreviousIdentity": previous_identity,
        "Personality": profile.get("Personality", UNKNOWN),
        "Backstory": profile.get("Backstory", UNKNOWN),
        "CommonKnowledge": profile.get("CommonKnowledge", ""),
        "RegionalKnowledge": profile.get("RegionalKnowledge", ""),
        "FactionKnowledge": profile.get("FactionKnowledge", ""),
        "RoleKnowledge": profile.get("RoleKnowledge", ""),
        "Knowledge": profile.get(
            "Knowledge",
            build_default_knowledge_paragraph(race, faction, job, ctx_data),
        ),
        "FactionRules": profile.get("FactionRules", ""),
        "HiddenKnowledge": profile.get(
            "HiddenKnowledge",
            build_default_hidden_knowledge_paragraph(race, faction, job, ctx_data),
        ),
        "SpeechQuirks": profile.get("SpeechQuirks", ""),
        "ConversationHistory": [],
        "MemorySummary": "",
        "memories": dict(
            _first_meaningful_value(
                profile.get("memories", {}),
                (seed_profile or {}).get("memories", {}),
                ctx_data.get("memories", {}),
                default={},
            )
            or {}
        ),
        "Relation": _relation_from_context(ctx_data),
        "HasLLMProfile": True,
        "ProfileTier": "llm",
        "IsAnimal": bool(ctx_data.get("is_animal")),
    }


def _try_migrate_renamed_profile_file(old_name, new_name, old_id, char_data, characters_dir):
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
    "MAX_CONVERSATION_HISTORY",
    "_apply_canonical_patch",
    "_build_generated_character_record",
    "_build_generation_context_for_existing_profile",
    "_prepare_data_for_save",
    "_prepare_existing_character_data",
    "_profile_generation_guard",
    "_profile_needs_canonical_patch",
    "_try_migrate_renamed_profile_file",
    "_update_existing_character_metadata_from_context",
    "extract_id_from_context",
    "save_character_data",
    "should_save_profile",
]
