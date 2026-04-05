import logging
import os

from services.file_service import read_json_file
from services.profile_generation_service import (
    _build_canon_profile,
    _build_fallback_generated_profile,
    _build_player_squad_profile,
    _build_profile_context,
    _is_player_squad_name,
    _profile_needs_direct_generation,
    _resolve_profile_inputs,
    create_deterministic_profile,
    generate_llm_profile_result,
)
from services.profile_identity_service import (
    DEFAULT_WORLD_LORE,
    NONE_VALUE,
    UNKNOWN,
    _recover_previous_identity,
    _relation_from_context,
    build_animal_profile,
    build_character_profile_path,
    is_animal_entity,
    is_canon_character_name,
    is_npc_name_generic,
    resolve_effective_job,
    resolve_existing_storage_id,
    sanitize_storage_name,
)
from services.profile_persistence_service import (
    _build_generated_character_record,
    _build_generation_context_for_existing_profile,
    _prepare_existing_character_data,
    _profile_generation_guard,
    _try_migrate_renamed_profile_file,
    _update_existing_character_metadata_from_context,
)


def _normalize_profile_lookup(name, char_id):
    name = str(name).strip()
    if "|" not in name:
        return name, char_id
    parts = [part.strip() for part in name.split("|")]
    if char_id in (None, "") and len(parts) > 1:
        char_id = parts[1]
    return parts[0], char_id


def _resolve_profile_generation_inputs(
    name,
    context,
    live_contexts,
    generic_config,
    load_prompt_component,
):
    profile_context = _build_profile_context(name, context, live_contexts, {})
    resolved = _resolve_profile_inputs(
        name=name,
        profile_context=profile_context,
        generic_config=generic_config,
    )
    world_lore = load_prompt_component("world_lore.txt", DEFAULT_WORLD_LORE)
    return profile_context, resolved, world_lore


def _special_generated_profile(
    name,
    lower_name,
    profile_context,
    resolved,
    player_context,
    canon_characters,
    world_lore,
    generic_config,
    request_id=None,
):
    if _is_player_squad_name(lower_name):
        return _build_player_squad_profile(player_context)
    if resolved["is_animal"]:
        return build_animal_profile(
            name=name,
            race=resolved["race"],
            gender=resolved["gender"],
            faction=resolved["faction"],
            relation=profile_context.get("relation", profile_context.get("Relation", 0)),
        )
    if name in (UNKNOWN, "Someone", "Unknown Entity"):
        logging.info("[%s] Skipping profile: Name is %s.", request_id or "profile", name)
        return None
    if lower_name in canon_characters:
        logging.info("[%s] Found canon match for %s", request_id or "profile", name)
        return _build_canon_profile(
            name=name,
            canonical=canon_characters[lower_name],
            resolved=resolved,
            ctx_data=profile_context,
            world_lore=world_lore,
            generic_config=generic_config,
        )
    return ...


def generate_character_profile(
    name,
    context,
    live_contexts,
    canon_characters,
    player_context,
    load_prompt_component,
    load_settings,
    call_llm,
    get_faction_info,
    generic_config,
    debug_log=None,
    existing_profile=None,
    request_id=None,
):
    lower_name = str(name).lower()
    profile_context, resolved, world_lore = _resolve_profile_generation_inputs(
        name,
        context,
        live_contexts,
        generic_config,
        load_prompt_component,
    )
    special_profile = _special_generated_profile(
        name,
        lower_name,
        profile_context,
        resolved,
        player_context,
        canon_characters,
        world_lore,
        generic_config,
        request_id=request_id,
    )
    if special_profile is not ...:
        return special_profile

    normalized = generate_llm_profile_result(
        name,
        resolved,
        profile_context,
        player_context=player_context,
        load_prompt_component=load_prompt_component,
        load_settings=load_settings,
        call_llm=call_llm,
        get_faction_info=get_faction_info,
        world_lore=world_lore,
        canon_characters=canon_characters,
        existing_profile=existing_profile,
        debug_log=debug_log,
        request_id=request_id,
    )
    if normalized is not None:
        return normalized

    return _build_fallback_generated_profile(
        race=resolved["race"],
        faction=resolved["faction"],
        origin_faction=resolved["origin_faction"],
        job=resolved["job"],
        previous_identity=resolved["previous_identity"],
        gender=resolved["gender"],
        ctx_data=profile_context,
        world_lore=world_lore,
    )


def llm_enhance_profile(
    generate_character_profile_fn,
    name,
    context,
    *,
    existing_profile=None,
    request_id=None,
):
    try:
        return generate_character_profile_fn(
            name,
            context,
            existing_profile=existing_profile,
            request_id=request_id,
        )
    except TypeError:
        try:
            return generate_character_profile_fn(
                name,
                context,
                existing_profile=existing_profile,
            )
        except TypeError:
            try:
                return generate_character_profile_fn(name, context, request_id=request_id)
            except TypeError:
                return generate_character_profile_fn(name, context)


def _load_existing_character_data(path, storage_id):
    if not os.path.exists(path):
        return None
    return read_json_file(path, default=None, log_label=f"character:{storage_id}")


def _prepare_loaded_character_data(
    data,
    *,
    name,
    storage_id,
    profile_context,
    canon_characters,
    world_lore,
    skip_generate,
):
    data, needs_save = _prepare_existing_character_data(
        data=data,
        name=name,
        storage_id=storage_id,
        ctx_data=profile_context,
        canon_characters=canon_characters,
        world_lore=world_lore,
    )
    metadata_changed = _update_existing_character_metadata_from_context(
        data=data,
        name=name,
        ctx_data=profile_context,
    )
    if not skip_generate and _profile_needs_direct_generation(data):
        data["NeedsProfileGeneration"] = True
    return data, needs_save, metadata_changed


def _maybe_enhance_existing_character_data(
    data,
    *,
    name,
    storage_id,
    profile_context,
    skip_generate,
    generate_character_profile_fn,
    request_id=None,
):
    if not data.get("NeedsProfileGeneration") or skip_generate:
        return data, False
    generation_context = _build_generation_context_for_existing_profile(data, profile_context)
    generated_profile = llm_enhance_profile(
        generate_character_profile_fn,
        name,
        generation_context,
        existing_profile=data,
        request_id=request_id,
    )
    if generated_profile is None:
        return data, False
    if str(generated_profile.get("_profile_source", "")).strip().lower() == "fallback":
        logging.debug(
            "[%s] PROFILE FALLBACK: %s (keeping existing profile and retrying later)",
            request_id or "profile",
            name,
        )
        return data, False
    refreshed = _build_generated_character_record(
        storage_id=storage_id,
        name=name,
        profile=generated_profile,
        ctx_data=profile_context,
        seed_profile=data,
    )
    refreshed["ConversationHistory"] = list(data.get("ConversationHistory", []))
    refreshed["MemorySummary"] = data.get("MemorySummary", "")
    refreshed["Relation"] = data.get("Relation", _relation_from_context(profile_context))
    refreshed.pop("NeedsProfileGeneration", None)
    return refreshed, True


def _generate_missing_character_data(
    name,
    context,
    *,
    storage_id,
    profile_context,
    world_lore,
    skip_generate,
    generate_character_profile_fn,
    save_character_data_fn,
    progress_lock,
    profiles_in_progress,
    request_id=None,
):
    fallback_previous_identity = _recover_previous_identity(
        name,
        profile_context.get("previous_identity", ""),
        profile_context.get("original_generic_role", ""),
        profile_context.get("original_name", ""),
    )
    deterministic_profile = create_deterministic_profile(
        name,
        {**profile_context, "storage_id": storage_id},
        generic_config=None,
        world_lore=world_lore,
        previous_identity=fallback_previous_identity,
    )
    if skip_generate:
        save_character_data_fn(storage_id, deterministic_profile)
        return deterministic_profile
    with _profile_generation_guard(storage_id, progress_lock, profiles_in_progress) as should_generate:
        if not should_generate:
            return deterministic_profile
        save_character_data_fn(storage_id, deterministic_profile)
        profile = llm_enhance_profile(
            generate_character_profile_fn,
            name,
            context,
            existing_profile=deterministic_profile,
            request_id=request_id,
        )
        if profile is None:
            return deterministic_profile
        return _build_generated_character_record(
            storage_id=storage_id,
            name=name,
            profile=profile,
            ctx_data=profile_context,
            seed_profile=deterministic_profile,
        )


def get_character_data(
    name,
    context,
    char_id,
    skip_generate,
    canon_characters,
    live_contexts,
    characters_dir,
    progress_lock,
    profiles_in_progress,
    world_index,
    generate_character_profile_fn,
    save_character_data_fn,
    should_save_profile_fn,
    load_prompt_component_fn,
    request_id=None,
):
    name, char_id = _normalize_profile_lookup(name, char_id)
    profile_context = _build_profile_context(name, context, live_contexts, {})
    if profile_context.get("is_animal"):
        return build_animal_profile(
            name=name,
            race=profile_context.get("race", UNKNOWN),
            gender=profile_context.get("gender", UNKNOWN),
            faction=profile_context.get("faction", "Animals"),
            relation=profile_context.get("relation", 0),
        )

    storage_id = resolve_existing_storage_id(characters_dir, name, char_id)
    path = build_character_profile_path(characters_dir, storage_id)
    world_lore = load_prompt_component_fn("world_lore.txt", DEFAULT_WORLD_LORE)
    data = _load_existing_character_data(path, storage_id)

    if data:
        data, needs_save, metadata_changed = _prepare_loaded_character_data(
            data,
            name=name,
            storage_id=storage_id,
            profile_context=profile_context,
            canon_characters=canon_characters,
            world_lore=world_lore,
            skip_generate=skip_generate,
        )
        data, enhanced = _maybe_enhance_existing_character_data(
            data,
            name=name,
            storage_id=storage_id,
            profile_context=profile_context,
            skip_generate=skip_generate,
            generate_character_profile_fn=generate_character_profile_fn,
            request_id=request_id,
        )
        needs_save = needs_save or enhanced
        if needs_save or metadata_changed:
            save_character_data_fn(storage_id, data)

    if not data:
        data = _generate_missing_character_data(
            name,
            context,
            storage_id=storage_id,
            profile_context=profile_context,
            world_lore=world_lore,
            skip_generate=skip_generate,
            generate_character_profile_fn=generate_character_profile_fn,
            save_character_data_fn=save_character_data_fn,
            progress_lock=progress_lock,
            profiles_in_progress=profiles_in_progress,
            request_id=request_id,
        )

    if name in world_index:
        data["SourcePlatoons"] = world_index[name]
    if should_save_profile_fn(name, storage_id, data):
        save_character_data_fn(storage_id, data)
    return data


def rename_character_profile(
    old_name,
    new_name,
    *,
    race=UNKNOWN,
    context="",
    get_character_data_fn,
    save_character_data_fn,
    generic_config,
    characters_dir,
    canon_characters=None,
):
    if not old_name or not new_name:
        return {"status": "error", "message": "Missing names"}, 400

    if is_animal_entity(old_name, race):
        return {"status": "ok", "message": "Animals keep generic identities"}, 200
    if is_canon_character_name(old_name, canon_characters):
        return {"status": "ok", "name": old_name, "canon": True}, 200

    char_data = get_character_data_fn(old_name, context, skip_generate=True)
    if char_data.get("_transient"):
        return _handle_transient_rename(
            old_name=old_name,
            new_name=new_name,
            char_data=char_data,
            generic_config=generic_config,
            save_character_data_fn=save_character_data_fn,
        )

    old_id = char_data.get("ID")
    if not old_id:
        return {"status": "error", "message": "Profile ID resolution failed"}, 500

    if is_npc_name_generic(old_name, generic_config):
        char_data.setdefault("PreviousIdentity", old_name)
        if char_data.get("Job") in (NONE_VALUE, UNKNOWN, None, ""):
            char_data["Job"] = old_name

    char_data["Name"] = new_name
    migrated = _try_migrate_renamed_profile_file(
        old_name=old_name,
        new_name=new_name,
        old_id=old_id,
        char_data=char_data,
        characters_dir=characters_dir,
    )
    if migrated is not None:
        return migrated

    save_character_data_fn(old_id, char_data)
    return {"status": "ok"}, 200


def seed_renamed_generic_profile(
    new_name,
    original_name,
    *,
    profile_context=None,
    save_character_data_fn,
    generic_config=None,
    canon_characters=None,
):
    if not new_name or not original_name:
        return None
    if is_canon_character_name(original_name, canon_characters):
        logging.info("IDENTITY: %s is canon; skipping generic rename seed", original_name)
        return None
    if not is_npc_name_generic(original_name, generic_config or {}):
        return None

    ctx_data = dict(profile_context or {})
    ctx_data["previous_identity"] = original_name
    race = ctx_data.get("race", UNKNOWN)
    faction = ctx_data.get("faction", UNKNOWN)
    origin_faction = ctx_data.get("origin_faction", faction)
    job = resolve_effective_job(
        new_name,
        ctx_data.get("job", NONE_VALUE),
        original_name,
        generic_config,
    )
    profile = create_deterministic_profile(
        new_name,
        {
            **ctx_data,
            "race": race,
            "gender": ctx_data.get("gender", UNKNOWN),
            "faction": faction,
            "origin_faction": origin_faction,
            "job": job,
            "storage_id": new_name,
        },
        generic_config=generic_config,
        world_lore="",
        previous_identity=original_name,
    )
    save_character_data_fn(new_name, profile)
    logging.info(
        "IDENTITY: Seeded renamed generic profile '%s' -> '%s' with job '%s'",
        original_name,
        new_name,
        job,
    )
    return profile


def _handle_transient_rename(
    old_name,
    new_name,
    char_data,
    generic_config,
    save_character_data_fn,
):
    if is_npc_name_generic(old_name, generic_config):
        profile = create_deterministic_profile(
            new_name,
            {
                **(char_data or {}),
                "Name": new_name,
                "ID": new_name,
                "storage_id": new_name,
                "previous_identity": old_name,
            },
            generic_config=generic_config,
            world_lore="",
            previous_identity=old_name,
        )
        save_character_data_fn(new_name, profile)
        logging.info(
            "RENAME: Seeded placeholder profile for renamed generic NPC '%s' -> '%s'",
            old_name,
            new_name,
        )
        return {"status": "ok", "new_id": new_name}, 200

    logging.info(
        "RENAME: No persistent profile for %s, renaming aborted (will create new on next chat)",
        old_name,
    )
    return {"status": "ok", "message": "No profile to rename"}, 200


__all__ = [
    "generate_character_profile",
    "get_character_data",
    "llm_enhance_profile",
    "rename_character_profile",
    "seed_renamed_generic_profile",
]
