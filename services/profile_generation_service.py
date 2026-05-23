import json
import logging
import os
import time
from contextlib import contextmanager

from config import (
    NONE_VALUE,
    PROFILE_REGEN_MARKERS,
    RACE_INTEGRITY_HINTS,
    UNKNOWN,
)
from services.file_service import read_json_file
from services.llm_service import robust_json_parse
from services.lore_geography_service import get_effective_faction_context
from services.lore_knowledge_service import (
    build_default_hidden_knowledge_paragraph,
    build_default_knowledge_paragraph,
    build_profile_world_knowledge_context,
    normalize_knowledge_fields,
)
from services.memory_service import render_memory_summary
from services.profile_factory import (
    PROFILE_KNOWLEDGE_KEYS,
    build_fallback_generated_profile,
    build_player_squad_profile,
    build_profile_path,
    create_deterministic_profile,
    get_deterministic_profile_texts,
    pick_story_hook,
    resolve_id,
    resolve_static_profile,
    resolved_record_fields,
)
from services.profile_identity_service import (
    is_animal_entity,
    is_renamed_generic_profile,
    lookup_live_context,
    preserve_canonical_profile_identity,
    relation_from_context,
    resolve_job_source,
    resolve_original_generic_role,
    resolve_profile_context,
)
from services.profile_store import (
    prepare_existing_character_data,
    save_character_data,
)
from services.utils import (
    extract_environment_fields,
    first_meaningful_value,
    is_meaningful_value,
    load_prompt_component,
    log_id_tracking,
    normalize_profile_lookup,
)


def _knowledge_payload(source, defaults=None):
    defaults = defaults or {}
    return {key: source.get(key, defaults.get(key, "")) for key in PROFILE_KNOWLEDGE_KEYS}


def _build_profile_seed_summary(
    name,
    race,
    gender,
    faction,
    origin_faction,
    job,
    original_generic_role="",
    ctx_data=None,
):
    lines = [
        f"- {label}: {value}"
        for label, value in (
            ("Name", name),
            ("Race", race),
            ("Sex", gender),
            ("Faction", faction),
            ("OriginFaction", origin_faction),
            ("Job", job),
        )
    ]
    if (
        is_meaningful_value(original_generic_role)
        and str(original_generic_role).strip() != str(name).strip()
    ):
        lines.append(f"- OriginalGenericRole: {original_generic_role}")

    if ctx_data:
        town, biome = extract_environment_fields(ctx_data)
        location = " / ".join(part for part in (town, biome) if part)
        for label, value in (
            ("CurrentLocation", location),
            ("PlayerRelation", ctx_data.get("Relation", ctx_data.get("relation", None))),
            ("MemorySummary", render_memory_summary(ctx_data)),
        ):
            if is_meaningful_value(value):
                lines.append(f"- {label}: {value}")

        if ctx_data.get("NeedsProfileGeneration"):
            lines.append("- ProfileState: NeedsProfileGeneration")
        if is_meaningful_value(original_generic_role):
            lines.append(f"- StoryHook: {pick_story_hook(name, faction, original_generic_role)}")

        det_personality, det_backstory, det_quirks = get_deterministic_profile_texts(
            name, original_generic_role, race, faction, origin_faction, job
        )
        lines.extend(
            [
                f"- DeterministicPersonality: {det_personality}",
                f"- DeterministicBackstory: {det_backstory}",
                f"- DeterministicSpeechQuirks: {det_quirks}",
            ]
        )
    return "SEED PROFILE:\n" + "\n".join(lines)


def _build_species_integrity_block(race):
    race_text = str(race or "").strip().lower()
    lines = [
        "SPECIES INTEGRITY (STRICT):",
        "- Treat the species biology as hard canon.",
        "- Use the current race and faction/job as the anchor for the backstory.",
    ]
    for key, hints in RACE_INTEGRITY_HINTS.items():
        if key in race_text:
            lines.extend(hints)
            break
    else:
        lines.append("- Backstory should fit the current race and faction.")

    return "\n".join(lines)


def _build_existing_profile_reference(ctx_data):
    if not isinstance(ctx_data, dict):
        return ""

    lines = [
        f"{label} Seed: {value}"
        for label, value in (
            ("Personality", str(ctx_data.get("existing_personality", "")).strip()),
            ("Backstory", str(ctx_data.get("existing_backstory", "")).strip()),
            ("SpeechQuirks", str(ctx_data.get("existing_speechquirks", "")).strip()),
            ("MemorySummary", str(ctx_data.get("existing_memorysummary", "")).strip()),
        )
        if value
    ]
    relation = ctx_data.get("existing_relation", None)
    if relation not in (None, "", UNKNOWN):
        lines.append(f"PlayerRelation Seed: {relation}")
    if not lines:
        return ""
    return "EXISTING PROFILE SEED (refine this instead of reinventing it):\n" + "\n".join(
        f"- {line}" for line in lines
    )


def _log_profile_response(response_label, name, response, request_id=None):
    prefix = f"[{request_id}] " if request_id else ""
    payload = (
        json.dumps(response, indent=2, ensure_ascii=False, sort_keys=True)
        if isinstance(response, (dict, list))
        else str(response or "")
    )
    logging.debug("%s%s [%s] (Length: %s)\n%s", prefix, response_label, name, len(payload), payload)


def _build_local_context(ctx_data):
    if not ctx_data:
        return "Unknown local context."
    town, biome = extract_environment_fields(ctx_data)
    if town and biome:
        return f"This NPC is currently around {town} in {biome}."
    if town:
        return f"This NPC is currently around {town}."
    if biome:
        return f"This NPC is currently in the {biome} region."
    return "Unknown local context."


def _build_single_profile_prompt(
    name,
    resolved,
    ctx_data,
    player_context,
    load_prompt_component,
    get_faction_info,
    load_settings,
    canon_characters=None,
    existing_profile=None,
):
    template = load_prompt_component("prompt_profile_generation.txt", "")
    faction_context = {
        "faction": get_effective_faction_context(
            resolved["faction"], player_context, load_prompt_component, get_faction_info
        ),
        "origin_faction": get_effective_faction_context(
            resolved["origin_faction"], player_context, load_prompt_component, get_faction_info
        ),
    }
    prompt = template.format(
        name=name,
        gender=resolved["gender"],
        race=resolved["race"],
        faction=faction_context["faction"],
        origin_faction=faction_context["origin_faction"],
        job=resolved["job"],
        seed_summary=_build_profile_seed_summary(
            name,
            resolved["race"],
            resolved["gender"],
            resolved["faction"],
            resolved["origin_faction"],
            resolved["job"],
            ctx_data.get("original_generic_role", ""),
            ctx_data=ctx_data,
        ),
        species_integrity_block=_build_species_integrity_block(resolved["race"]),
        existing_profile_reference=_build_existing_profile_reference(existing_profile or ctx_data),
        world_knowledge=build_profile_world_knowledge_context(
            resolved["faction"],
            race=resolved["race"],
            job=resolved["job"],
            context=ctx_data,
            canon_characters=canon_characters,
        ),
        local_context=_build_local_context(ctx_data),
    )
    settings = load_settings()
    language = settings.get("language", "English")
    if language and language.lower() != "english":
        prompt += "\nLANGUAGE: The JSON values ('Personality', 'Backstory', 'SpeechQuirks') "
        prompt += f"MUST be written entirely in {language}. Do not use English.\n"
    prompt += "\nREQUIRED JSON KEYS: Personality, Backstory, SpeechQuirks.\n"
    return prompt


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
    existing_profile=None,
    request_id=None,
):
    lower_name = str(name).lower()
    profile_context = resolve_profile_context(
        name,
        context,
        live_contexts,
        generic_config=generic_config,
        canon_characters=canon_characters,
    )
    resolved = resolve_profile_inputs(profile_context)
    if "your squad" in lower_name or lower_name == "squad":
        return build_player_squad_profile(player_context)
    if lower_name in canon_characters:
        logging.info("[%s] Found canon match for %s", request_id or "profile", name)
        return build_canon_profile(name, canon_characters[lower_name], resolved, profile_context)
    if name in (UNKNOWN, "Someone", "Unknown Entity"):
        logging.info("[%s] Skipping profile: Name is %s.", request_id or "profile", name)
        return None

    normalized = generate_llm_profile_result(
        name,
        resolved,
        profile_context,
        player_context=player_context,
        load_prompt_component=load_prompt_component,
        load_settings=load_settings,
        call_llm=call_llm,
        get_faction_info=get_faction_info,
        canon_characters=canon_characters,
        existing_profile=existing_profile,
        request_id=request_id,
    )
    if normalized is not None:
        return normalized

    return build_fallback_generated_profile(resolved, profile_context, name=name)


def resolve_profile_inputs(profile_context):
    return {
        "race": profile_context.get("race", UNKNOWN),
        "gender": profile_context.get("gender", UNKNOWN),
        "faction": profile_context.get("faction", UNKNOWN),
        "origin_faction": profile_context.get("origin_faction", UNKNOWN),
        "job": profile_context.get("job", NONE_VALUE),
        "original_generic_role": profile_context.get("original_generic_role", ""),
        "is_renamed_generic": bool(profile_context.get("is_renamed_generic")),
        "is_animal": bool(profile_context.get("is_animal")),
    }


def build_canon_profile(name, canonical, resolved, ctx_data):
    profile = dict(canonical)
    profile.setdefault("Name", name)
    profile["Race"] = profile.get("Race", resolved["race"])
    profile["Sex"] = profile.get("Sex", resolved["gender"])
    profile["Faction"] = profile.get("Faction", resolved["faction"])
    profile["OriginFaction"] = profile.get("OriginFaction", profile["Faction"])
    profile["Job"] = resolve_job_source(
        profile.get("Job", resolved["job"]),
        profile.get("OriginalGenericRole", resolved.get("original_generic_role", "")),
    )
    normalize_knowledge_fields(
        profile,
        profile.get("Race", resolved["race"]),
        profile.get("Faction", resolved["faction"]),
        profile.get("Job", resolved["job"]),
        ctx_data,
    )
    profile.setdefault("SpeechQuirks", "Speaks with clear conviction and remembers who they are.")
    profile["IsAnimal"] = is_animal_entity(name, profile.get("Race", resolved["race"]))
    profile["HasLLMProfile"] = True
    profile["ProfileTier"] = "canon"
    return profile


def build_generation_context_for_existing_profile(data: dict, ctx_data: dict) -> dict:
    merged = dict(ctx_data or {})
    field_map = {
        "name": "Name",
        "race": "Race",
        "gender": "Sex",
        "faction": "Faction",
        "origin_faction": "OriginFaction",
        "job": "Job",
        "original_generic_role": "OriginalGenericRole",
        "is_renamed_generic": "IsRenamedGeneric",
    }

    canonical_ctx_keys = {"job", "original_generic_role", "is_renamed_generic"}
    for ctx_key, data_key in field_map.items():
        value = data.get(data_key)
        if ctx_key in canonical_ctx_keys:
            if is_meaningful_value(value) or (ctx_key == "is_renamed_generic" and bool(value)):
                merged[ctx_key] = value
            continue
        if not is_meaningful_value(merged.get(ctx_key)) and is_meaningful_value(value):
            merged[ctx_key] = value

    for key in ("Personality", "Backstory", "SpeechQuirks", "Relation"):
        value = data.get(key)
        if is_meaningful_value(value) or (key == "Relation" and value not in (None, "")):
            merged[f"existing_{key.lower()}"] = value
    existing_mem = render_memory_summary(data)
    if existing_mem:
        merged["existing_memorysummary"] = existing_mem

    return merged


def _apply_generated_profile(
    storage_id,
    name,
    generated_profile,
    profile_context,
    *,
    seed_profile=None,
    preserve_existing=False,
):
    race = generated_profile.get("Race", UNKNOWN)
    faction = generated_profile.get("Faction", UNKNOWN)
    seed = seed_profile or {}
    job = seed.get("Job", NONE_VALUE)
    knowledge_defaults = {
        "Knowledge": build_default_knowledge_paragraph(race, faction, job, profile_context),
        "HiddenKnowledge": build_default_hidden_knowledge_paragraph(
            race, faction, job, profile_context
        ),
    }
    data = {
        "ID": storage_id,
        "Name": name,
        **resolved_record_fields(
            {
                "race": race,
                "gender": generated_profile.get("Sex", UNKNOWN),
                "faction": faction,
                "origin_faction": generated_profile.get("OriginFaction", UNKNOWN),
                "job": job,
                "original_generic_role": seed.get("OriginalGenericRole", ""),
                "is_renamed_generic": bool(
                    seed.get("IsRenamedGeneric")
                    or profile_context.get("is_renamed_generic")
                    or profile_context.get("IsRenamedGeneric")
                ),
                "is_animal": bool(profile_context.get("is_animal")),
            }
        ),
        "Personality": generated_profile.get("Personality", UNKNOWN),
        "Backstory": generated_profile.get("Backstory", UNKNOWN),
        **_knowledge_payload(generated_profile, knowledge_defaults),
        "SpeechQuirks": generated_profile.get("SpeechQuirks", ""),
        "ConversationHistory": [],
        "memories": dict(
            first_meaningful_value(
                generated_profile.get("memories", {}),
                seed.get("memories", {}),
                profile_context.get("memories", {}),
                default={},
            )
            or {}
        ),
        "Relation": relation_from_context(profile_context),
        "HasLLMProfile": True,
        "ProfileTier": "llm",
    }
    if preserve_existing and isinstance(seed_profile, dict):
        data["ConversationHistory"] = list(seed_profile.get("ConversationHistory", []))
        data["Relation"] = seed_profile.get("Relation", relation_from_context(profile_context))
        data["Job"] = seed_profile.get("Job", NONE_VALUE)
        data["OriginalGenericRole"] = seed_profile.get("OriginalGenericRole", "")
        data.pop("NeedsProfileGeneration", None)
    return data


def _apply_generation_result(
    storage_id, name, generated_profile, profile_context,
    seed_profile=None, preserve_existing=False, request_id=None
):
    if generated_profile is None:
        return seed_profile, False
    if str(generated_profile.get("_profile_source", "")).strip().lower() == "fallback":
        logging.debug(
            "[%s] PROFILE FALLBACK: %s (keeping existing profile and retrying later)",
            request_id or "profile",
            name,
        )
        return seed_profile, False
    return _apply_generated_profile(
        storage_id,
        name,
        generated_profile,
        profile_context,
        seed_profile=seed_profile,
        preserve_existing=preserve_existing,
    ), True


def _generate_profile_update(
    storage_id, name, seed_profile, profile_context, generate_character_profile_fn,
    preserve_existing=False, request_id=None
):
    generated_profile = generate_character_profile_fn(
        name,
        build_generation_context_for_existing_profile(seed_profile, profile_context),
        existing_profile=seed_profile,
        request_id=request_id,
    )
    return _apply_generation_result(
        storage_id, name, generated_profile, profile_context, seed_profile,
        preserve_existing, request_id
    )


@contextmanager
def profile_generation_guard(id, progress_lock, profiles_in_progress):
    current_time = time.time()
    with progress_lock:
        for profile_id, started_at in list(profiles_in_progress.items()):
            if current_time - started_at > 300:
                profiles_in_progress.pop(profile_id, None)

        if id in profiles_in_progress:
            yield False
            return
        profiles_in_progress[id] = current_time

    try:
        yield True
    finally:
        with progress_lock:
            profiles_in_progress.pop(id, None)


def _build_static_profile_response(name, id, profile_context, static_template):
    return {
        **static_template,
        "ID": id if id and str(id).isdigit() else name,
        "Name": profile_context.get("name", UNKNOWN),
        "Race": profile_context.get("race", UNKNOWN),
        "Sex": profile_context.get("gender", UNKNOWN),
        "Faction": profile_context.get("faction", "Animals"),
        "Job": "Animal" if static_template.get("SpeechStyle") == "ANIMAL_NOISE" else None,
        "Knowledge": "",
        "HiddenKnowledge": "",
        "FactionRules": "",
        "Relation": relation_from_context({"relation": profile_context.get("Relation", 0)}),
        "IsAnimal": static_template.get("SpeechStyle") == "ANIMAL_NOISE",
        "_transient": True,
    }


def _handle_existing_profile(
    data, name, storage_id, profile_context, skip_generate, canon_characters, generic_config,
    generate_character_profile_fn, request_id
):
    data, needs_save = prepare_existing_character_data(
        data=data,
        name=name,
        ctx_data=profile_context,
        canon_characters=canon_characters,
        generic_config=generic_config,
    )
    if not skip_generate and profile_needs_direct_generation(data):
        data["NeedsProfileGeneration"] = True
        logging.info(
            "PROFILE_GEN: %s needs generation (storage_id=%s, ProfileTier=%s)",
            name,
            storage_id,
            data.get("ProfileTier"),
        )

    enhanced = False
    if not skip_generate and data.get("NeedsProfileGeneration"):
        logging.info("PROFILE_GEN: Starting generation for %s (storage_id=%s)", name, storage_id)
        data, enhanced = _generate_profile_update(
            storage_id, name, data, profile_context, generate_character_profile_fn,
            preserve_existing=True,
            request_id=request_id,
        )
        logging.info("PROFILE_GEN: Applied result for %s, enhanced=%s", name, enhanced)
    return data, bool(needs_save or enhanced)


def _create_seed_profile(name, storage_id, profile_context, generic_config):
    resolved = resolve_profile_inputs(profile_context)
    original_generic_role = resolve_original_generic_role(
        name,
        profile_context.get("original_generic_role", ""),
        generic_config=generic_config,
        is_renamed_generic=resolved["is_renamed_generic"],
    )
    resolved["original_generic_role"] = original_generic_role
    fallback_job = resolve_job_source(profile_context.get("job", NONE_VALUE), original_generic_role)
    return create_deterministic_profile(
        name,
        {**profile_context, "id": storage_id},
        resolved=resolved,
        fallback_job=fallback_job,
        relation=relation_from_context(profile_context),
    )


def _handle_new_profile(
    name, storage_id, profile_context, skip_generate, generic_config, progress_lock,
    profiles_in_progress, generate_character_profile_fn, save_character_data_fn, request_id
):
    data = _create_seed_profile(name, storage_id, profile_context, generic_config)
    if skip_generate:
        save_character_data_fn(storage_id, data)
        return data, True

    with profile_generation_guard(
        storage_id, progress_lock, profiles_in_progress
    ) as should_generate:
        if should_generate:
            save_character_data_fn(storage_id, data)
            return data, True
        data, _ = _generate_profile_update(
            storage_id, name, data, profile_context, generate_character_profile_fn,
            request_id=request_id,
        )
    return data, False


def get_character_data(
    name,
    context,
    id,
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
    request_id=None,
    generic_config=None,
):
    name, id = normalize_profile_lookup(name, id)
    log_id_tracking(name, id, "PROFILE_LOAD", context=request_id or "")
    profile_context = resolve_profile_context(
        name,
        context,
        live_contexts,
        id=id,
        generic_config=generic_config,
        canon_characters=canon_characters,
    )

    static_template = resolve_static_profile(
        name=profile_context.get("name", UNKNOWN),
        race=profile_context.get("race", UNKNOWN),
    )
    if static_template:
        return _build_static_profile_response(name, id, profile_context, static_template)

    storage_id = resolve_id(name, profile_context.get("id") or id)
    path = build_profile_path(characters_dir, storage_id)
    data = (
        read_json_file(path, default=None, log_label=f"character:{storage_id}")
        if os.path.exists(path)
        else None
    )
    if data:
        data, _saved_this_call = _handle_existing_profile(
            data, name, storage_id, profile_context, skip_generate, canon_characters,
            generic_config, generate_character_profile_fn, request_id
        )
        if _saved_this_call:
            save_character_data_fn(storage_id, data)
    else:
        data, _saved_this_call = _handle_new_profile(
            name, storage_id, profile_context, skip_generate, generic_config, progress_lock,
            profiles_in_progress, generate_character_profile_fn, save_character_data_fn, request_id
        )

    if name in world_index:
        data["SourcePlatoons"] = world_index[name]
    if not _saved_this_call and should_save_profile_fn(name, storage_id, data):
        save_character_data_fn(storage_id, data)
    return data


def generate_llm_profile_result(
    name,
    resolved,
    profile_context,
    *,
    player_context,
    load_prompt_component,
    load_settings,
    call_llm,
    get_faction_info,
    canon_characters,
    existing_profile=None,
    request_id=None,
):
    prompt = _build_single_profile_prompt(
        name=name,
        resolved=resolved,
        ctx_data=profile_context,
        player_context=player_context,
        load_prompt_component=load_prompt_component,
        get_faction_info=get_faction_info,
        load_settings=load_settings,
        canon_characters=canon_characters,
        existing_profile=existing_profile,
    )
    _log_profile_response("PROFILE PROMPT", name, prompt, request_id=request_id)

    logging.info(
        "[%s] PROFILE LLM CALL: name=%s, request_type=npc_profile, prompt_len=%d",
        request_id or "profile",
        name,
        len(prompt),
    )
    response_text = call_llm([{"role": "user", "content": prompt}], request_type="npc_profile")
    _log_profile_response("PROFILE RAW RESPONSE", name, response_text, request_id=request_id)
    if not response_text:
        logging.warning(
            "[%s] PROFILE LLM RETURNED EMPTY for %s — seed profile kept",
            request_id or "profile",
            name,
        )
        return None
    try:
        result = robust_json_parse(response_text)
    except Exception:
        logging.exception("Failed to parse generated profile for %s", name)
        return None
    if not result:
        return None
    normalized = normalize_knowledge_fields(
        dict(result),
        resolved["race"],
        resolved["faction"],
        resolved["job"],
        profile_context,
    )
    normalized.update(resolved_record_fields(resolved))
    normalized["_profile_source"] = "llm"
    normalized["HasLLMProfile"] = True
    normalized["ProfileTier"] = "llm"
    _log_profile_response("PROFILE NORMALIZED", name, normalized, request_id=request_id)
    return normalized


def _load_profile_for_regen(path, sid):
    char_data = read_json_file(path, default=None, log_label=f"profile:{sid}")
    if not isinstance(char_data, dict):
        raise ValueError("Profile not found or invalid")
    return char_data


def _refresh_profile_identity_for_regen(server, char_data, sid):
    live_ctx = lookup_live_context(server.LIVE_CONTEXTS, char_data.get("Name", sid), id=sid) or {}
    repaired = preserve_canonical_profile_identity(char_data, live_ctx)
    if is_renamed_generic_profile(repaired) and repaired.get("OriginalGenericRole"):
        char_data["OriginalGenericRole"] = repaired["OriginalGenericRole"]
        char_data["IsRenamedGeneric"] = True
    if repaired.get("Job") not in (None, "", NONE_VALUE, UNKNOWN):
        char_data["Job"] = repaired["Job"]


def _build_regen_messages(server, char_data, history, sid):
    name = char_data.get("Name", sid)
    logging.info(
        "REGEN: Evolving profile for %s based on %s lines of memory...",
        name,
        len(history),
    )
    system_msg = load_prompt_component(server, "prompt_profile_regen_system.txt", "")
    user_template = load_prompt_component(server, "prompt_profile_regen_user.txt", "")
    user_msg = user_template.format(
        name=name,
        personality=char_data.get("Personality", UNKNOWN),
        backstory=char_data.get("Backstory", UNKNOWN),
        race=char_data.get("Race", UNKNOWN),
        faction=char_data.get("Faction", UNKNOWN),
        job=char_data.get("Job", NONE_VALUE),
        history_text="\n".join(history),
    )
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def _apply_regen_result(char_data, result):
    char_data["Personality"] = result.get("Personality", char_data.get("Personality", UNKNOWN))
    char_data["Backstory"] = result.get("Backstory", char_data.get("Backstory", UNKNOWN))
    char_data["SpeechQuirks"] = result.get(
        "SpeechQuirks",
        char_data.get("SpeechQuirks", ""),
    )


def regenerate_profile(server, data):
    sid = (data or {}).get("sid")
    if not sid:
        return {"status": "error", "message": "Missing NPC ID (sid)"}, 400

    path = build_profile_path(server.CHARACTERS_DIR, sid)
    if not os.path.exists(path):
        logging.error("REGEN: Profile not found at %s", path)
        return {"status": "error", "message": "Profile not found"}, 404

    try:
        char_data = _load_profile_for_regen(path, sid)
        _refresh_profile_identity_for_regen(server, char_data, sid)
        history = char_data.get("ConversationHistory", [])
        if not history:
            logging.warning("REGEN: No history for %s", sid)
            return {
                "status": "error",
                "message": "No conversation history to build from. Talk to the NPC first!",
            }, 400

        response_text = server.call_llm(
            _build_regen_messages(server, char_data, history, sid),
            request_type="npc_profile_regen",
        )
        if not response_text or "Empty Response" in response_text:
            logging.error("REGEN: LLM returned empty/null response for %s.", sid)
            return {
                "status": "error",
                "message": (
                    "LLM returned an empty response. The model may have run out of "
                    "tokens. Try again or use an NPC with fewer memories."
                ),
            }, 500

        result = robust_json_parse(response_text)
        if not result:
            logging.error(
                "REGEN: JSON parse failed for %s. Raw response: %s", sid, response_text[:300]
            )
            return {
                "status": "error",
                "message": "LLM response was not valid JSON. Try again.",
            }, 500

        _apply_regen_result(char_data, result)
        save_character_data(server.CHARACTERS_DIR, sid, char_data)
        logging.info("REGEN: Successfully evolved profile for %s.", char_data.get("Name", sid))
        return {
            "status": "ok",
            "message": f"Successfully evolved {char_data.get('Name', sid)}'s profile.",
        }, 200
    except Exception as exc:
        logging.error("REGEN: Failed for %s: %s", sid, exc)
        return {"status": "error", "message": str(exc)}, 500


def profile_needs_direct_generation(data):
    if not isinstance(data, dict):
        return False
    profile_tier = str(data.get("ProfileTier", "")).strip().lower()
    if data.get("HasLLMProfile") or profile_tier in {"llm", "extended", "canon"}:
        return False
    if data.get("NeedsProfileGeneration") or data.get("_transient"):
        return True

    # If profile is still "seed" tier, it needs generation even with history
    if profile_tier == "seed":
        return True

    original_markers = bool(str(data.get("OriginalGenericRole", "")).strip())
    if not original_markers:
        return False
    history = data.get("ConversationHistory", []) or []
    if history:
        return False

    personality = str(data.get("Personality", "")).strip().lower()
    backstory = str(data.get("Backstory", "")).strip().lower()
    return any(marker in personality for marker in PROFILE_REGEN_MARKERS["personality"]) or any(
        marker in backstory for marker in PROFILE_REGEN_MARKERS["backstory"]
    )
