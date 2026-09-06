import json
import logging

from config import (
    NONE_VALUE,
    RACE_INTEGRITY_HINTS,
    UNKNOWN,
)
from services.chat_history_service import render_memory_summary
from services.domain_records import resolve_identity_fields, resolve_job_source
from services.file_service import FILE_IO_LOCK, read_json_file
from services.identity_resolver_service import (
    is_animal_entity,
    relation_from_context,
    resolve_original_generic_role,
    resolve_profile_context,
)
from services.llm_service import robust_json_parse
from services.lore_knowledge_service import (
    build_profile_world_knowledge_context,
    normalize_knowledge_fields,
)
from services.profile_store import (
    build_fallback_generated_profile,
    build_player_squad_profile,
    commit_generated_profile,
    create_deterministic_profile,
    get_deterministic_profile_texts,
    pick_story_hook,
    prepare_existing_character_data,
    resolve_static_profile,
    resolved_record_fields,
)
from services.utils import (
    build_profile_path,
    extract_environment_fields,
    is_meaningful_value,
    normalize_profile_lookup,
    resolve_id,
)
from services.world_places import get_effective_faction_context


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
    return resolve_identity_fields(profile_context)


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
    """Load one profile; generation updates only its voice, never its saved identity/history."""
    name, id = normalize_profile_lookup(name, id)
    profile_context = resolve_profile_context(
        name,
        context,
        live_contexts,
        id=id,
        generic_config=generic_config,
        canon_characters=canon_characters,
    )
    static = resolve_static_profile(name=name, race=profile_context.get("race", UNKNOWN))
    if static:
        return _build_static_profile_response(name, id, profile_context, static)
    storage_id = resolve_id(name, profile_context.get("id") or id)
    path = build_profile_path(characters_dir, storage_id)
    # A short transaction protects seed creation. Never hold a file lock during inference.
    with FILE_IO_LOCK:
        data = read_json_file(
            path, default=None, log_label=f"character:{storage_id}", expected_type=dict
        )
        if data:
            data, changed = prepare_existing_character_data(
                data,
                name,
                profile_context,
                canon_characters,
                generic_config=generic_config,
            )
        elif name.lower() in canon_characters:
            data = build_canon_profile(
                name,
                canon_characters[name.lower()],
                resolve_profile_inputs(profile_context),
                profile_context,
            )
            data["ID"] = storage_id
            changed = True
        else:
            data = _create_seed_profile(name, storage_id, profile_context, generic_config)
            changed = True
        if name in world_index:
            data["SourcePlatoons"] = world_index[name]
        if changed and should_save_profile_fn(name, storage_id, data):
            save_character_data_fn(storage_id, data)
    if skip_generate or not profile_needs_direct_generation(data):
        return data
    with progress_lock:
        if storage_id in profiles_in_progress:
            return data
        profiles_in_progress[storage_id] = True
    try:
        generated = generate_character_profile_fn(
            name,
            build_generation_context_for_existing_profile(data, profile_context),
            existing_profile=data,
            request_id=request_id,
        )
        if not generated or generated.get("_profile_source") == "fallback":
            return data
        return commit_generated_profile(
            characters_dir, storage_id, generated, data, save_character_data_fn
        )

    finally:
        with progress_lock:
            profiles_in_progress.pop(storage_id, None)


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


def profile_needs_direct_generation(data):
    return bool(
        data
        and data.get("AllowLLM", True)
        and data.get("ProfileTier") != "static"
        and (data.get("ProfileTier") == "seed" or data.get("NeedsProfileGeneration"))
    )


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
