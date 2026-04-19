import hashlib
import json
import logging
import os
import threading
import time
from collections import OrderedDict

from config import (
    NONE_VALUE,
    PROFILE_REGEN_MARKERS,
    RACE_INTEGRITY_HINTS,
    SQUAD_PROFILE_TEMPLATE,
    STATIC_PROFILES_PATH,
    UNKNOWN,
)
from services.file_service import read_json_file
from services.llm_service import robust_json_parse
from services.lore_geography_service import get_effective_faction_context
from services.lore_knowledge_service import (
    build_default_hidden_knowledge_paragraph,
    build_default_knowledge_fields,
    build_default_knowledge_paragraph,
    build_profile_world_knowledge_context,
    normalize_knowledge_fields,
)
from services.memory_service import render_memory_summary
from services.profile_factory import (
    build_profile_path,
    create_deterministic_profile,
    get_deterministic_profile_texts,
    pick_story_hook,
    resolve_id_for_file,
    resolved_record_fields,
)
from services.profile_identity_service import (
    is_animal_entity,
    relation_from_context,
    resolve_job_source,
    resolve_original_generic_role,
    resolve_profile_context,
)
from services.profile_store import (
    prepare_existing_character_data,
    profile_generation_guard,
    save_character_data,
    update_existing_character_metadata_from_context,
)
from services.utils import (
    extract_environment_fields,
    first_meaningful_value,
    is_meaningful_value,
    normalize_profile_lookup,
)

# LRU Cache: 100 entries, 5 minute TTL
_profile_cache = OrderedDict(maxsize=100)
_profile_cache_lock = threading.Lock()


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
        f"- Name: {name}",
        f"- Race: {race}",
        f"- Sex: {gender}",
        f"- Faction: {faction}",
        f"- OriginFaction: {origin_faction}",
        f"- Job: {job}",
    ]
    if (
        is_meaningful_value(original_generic_role)
        and str(original_generic_role).strip() != str(name).strip()
    ):
        lines.append(f"- OriginalGenericRole: {original_generic_role}")

    if ctx_data:
        town, biome = extract_environment_fields(ctx_data)
        if town and biome:
            lines.append(f"- CurrentLocation: {town} / {biome}")
        elif town:
            lines.append(f"- CurrentLocation: {town}")
        elif biome:
            lines.append(f"- CurrentLocation: {biome}")

        relation = ctx_data.get("Relation", ctx_data.get("relation", None))
        if is_meaningful_value(relation):
            lines.append(f"- PlayerRelation: {relation}")

        memory_summary = render_memory_summary(ctx_data)
        if memory_summary:
            lines.append(f"- MemorySummary: {memory_summary}")

        if ctx_data.get("NeedsProfileGeneration"):
            lines.append("- ProfileState: NeedsProfileGeneration")
        if is_meaningful_value(original_generic_role):
            story_hook = pick_story_hook(name, faction, original_generic_role)
            lines.append(f"- StoryHook: {story_hook}")

        det_personality, det_backstory, det_quirks = get_deterministic_profile_texts(
            name, original_generic_role, race, faction, origin_faction, job
        )
        lines.append(f"- DeterministicPersonality: {det_personality}")
        lines.append(f"- DeterministicBackstory: {det_backstory}")
        lines.append(f"- DeterministicSpeechQuirks: {det_quirks}")
    return "SEED PROFILE:\n" + "\n".join(lines)


def _build_species_integrity_block(race, name=""):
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

    lines = []
    personality = str(ctx_data.get("existing_personality", "")).strip()
    backstory = str(ctx_data.get("existing_backstory", "")).strip()
    speech_quirks = str(ctx_data.get("existing_speechquirks", "")).strip()
    memory_summary = str(ctx_data.get("existing_memorysummary", "")).strip()
    relation = ctx_data.get("existing_relation", None)

    if personality:
        lines.append(f"Personality Seed: {personality}")
    if backstory:
        lines.append(f"Backstory Seed: {backstory}")
    if speech_quirks:
        lines.append(f"SpeechQuirks Seed: {speech_quirks}")
    if memory_summary:
        lines.append(f"MemorySummary Seed: {memory_summary}")
    if relation not in (None, "", UNKNOWN):
        lines.append(f"PlayerRelation Seed: {relation}")
    if not lines:
        return ""
    return "EXISTING PROFILE SEED (refine this instead of reinventing it):\n" + "\n".join(
        f"- {line}" for line in lines
    )


def _special_generated_profile(
    name,
    lower_name,
    profile_context,
    resolved,
    player_context,
    canon_characters,
    generic_config,
    request_id=None,
):
    if is_player_squad_name(lower_name):
        return build_player_squad_profile(player_context)
    if lower_name in canon_characters:
        logging.info("[%s] Found canon match for %s", request_id or "profile", name)
        return build_canon_profile(
            name,
            canon_characters[lower_name],
            resolved,
            profile_context,
            generic_config,
        )
    if name in (UNKNOWN, "Someone", "Unknown Entity"):
        logging.info("[%s] Skipping profile: Name is %s.", request_id or "profile", name)
        return None
    return ...


def _log_profile_prompt(prompt_label, name, prompt, request_id=None):
    prefix = f"[{request_id}] " if request_id else ""
    logging.debug(
        "%s%s [%s] (Length: %s)\n%s", prefix, prompt_label, name, len(prompt or ""), prompt or ""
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


def _resolve_faction_prompt_context(
    resolved,
    player_context,
    load_prompt_component,
    get_faction_info,
):
    return {
        "faction": get_effective_faction_context(
            resolved["faction"], player_context, load_prompt_component, get_faction_info
        ),
        "origin_faction": get_effective_faction_context(
            resolved["origin_faction"], player_context, load_prompt_component, get_faction_info
        ),
    }


def _resolve_profile_prompt_sections(name, resolved, ctx_data, canon_characters, existing_profile):
    return {
        "seed_summary": _build_profile_seed_summary(
            name,
            resolved["race"],
            resolved["gender"],
            resolved["faction"],
            resolved["origin_faction"],
            resolved["job"],
            ctx_data.get("original_generic_role", ""),
            ctx_data=ctx_data,
        ),
        "species_integrity_block": _build_species_integrity_block(resolved["race"], name=name),
        "existing_profile_reference": _build_existing_profile_reference(
            existing_profile or ctx_data
        ),
        "world_knowledge": build_profile_world_knowledge_context(
            resolved["faction"],
            race=resolved["race"],
            job=resolved["job"],
            context=ctx_data,
            canon_characters=canon_characters,
        ),
        "local_context": _build_local_context(ctx_data),
    }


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
    template = load_prompt_component(
        "prompt_profile_generation.txt",
        "",
    )
    faction_context = _resolve_faction_prompt_context(
        resolved,
        player_context,
        load_prompt_component,
        get_faction_info,
    )
    prompt = template.format(
        name=name,
        gender=resolved["gender"],
        race=resolved["race"],
        faction=faction_context["faction"],
        origin_faction=faction_context["origin_faction"],
        job=resolved["job"],
        **_resolve_profile_prompt_sections(
            name,
            resolved,
            ctx_data,
            canon_characters,
            existing_profile,
        ),
    )
    settings = load_settings()
    language = settings.get("language", "English")
    if language and language.lower() != "english":
        prompt += "\nLANGUAGE: The JSON values ('Personality', 'Backstory', 'SpeechQuirks') "
        prompt += f"MUST be written entirely in {language}. Do not use English.\n"
    prompt += "\nREQUIRED JSON KEYS: Personality, Backstory, SpeechQuirks.\n"
    return prompt


def is_player_squad_name(lower_name: str) -> bool:
    return "your squad" in lower_name or lower_name == "squad"


def build_player_squad_profile(player_context):
    player_faction = player_context.get("faction", "Nameless")
    return {
        "Personality": SQUAD_PROFILE_TEMPLATE["Personality"],
        "Backstory": SQUAD_PROFILE_TEMPLATE["Backstory"].format(player_faction=player_faction),
        "Knowledge": SQUAD_PROFILE_TEMPLATE["layers"]["FactionKnowledge"],
        **SQUAD_PROFILE_TEMPLATE["layers"],
        "FactionRules": SQUAD_PROFILE_TEMPLATE["FactionRules"],
        "HiddenKnowledge": SQUAD_PROFILE_TEMPLATE["HiddenKnowledge"],
        "SpeechQuirks": SQUAD_PROFILE_TEMPLATE["SpeechQuirks"],
        "Race": "Mixed",
        "Faction": player_faction,
        "Sex": "Mixed",
    }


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
    resolved = resolve_profile_inputs(
        name=name,
        profile_context=profile_context,
        generic_config=generic_config,
    )
    special_profile = _special_generated_profile(
        name,
        lower_name,
        profile_context,
        resolved,
        player_context,
        canon_characters,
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
        canon_characters=canon_characters,
        existing_profile=existing_profile,
        request_id=request_id,
    )
    if normalized is not None:
        return normalized

    return build_fallback_generated_profile(
        race=resolved["race"],
        faction=resolved["faction"],
        origin_faction=resolved["origin_faction"],
        job=resolved["job"],
        original_generic_role=resolved["original_generic_role"],
        gender=resolved["gender"],
        ctx_data=profile_context,
        name=name,
    )


def resolve_profile_inputs(name, profile_context, generic_config):
    resolved_context = resolve_profile_context(
        name,
        profile_context,
        {},
        generic_config=generic_config,
    )

    return {
        "race": resolved_context.get("race", UNKNOWN),
        "gender": resolved_context.get("gender", UNKNOWN),
        "faction": resolved_context.get("faction", UNKNOWN),
        "origin_faction": resolved_context.get("origin_faction", UNKNOWN),
        "job": resolved_context.get("job", NONE_VALUE),
        "original_generic_role": resolved_context.get("original_generic_role", ""),
        "is_renamed_generic": bool(resolved_context.get("is_renamed_generic")),
        "is_animal": bool(resolved_context.get("is_animal")),
    }


def build_canon_profile(name, canonical, resolved, ctx_data, generic_config):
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


def normalize_generated_profile_result(profile, resolved, ctx_data):
    normalized = normalize_knowledge_fields(
        dict(profile),
        resolved["race"],
        resolved["faction"],
        resolved["job"],
        ctx_data,
    )
    normalized.update(resolved_record_fields(resolved))
    return normalized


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


def build_generated_character_record(storage_id, name, profile, ctx_data, seed_profile=None):
    race = profile.get("Race", UNKNOWN)
    faction = profile.get("Faction", UNKNOWN)
    seed = seed_profile or {}

    # Preserve OriginalGenericRole and Job from seed - never from LLM
    original_generic_role = seed.get("OriginalGenericRole", "")
    job = seed.get("Job", NONE_VALUE)
    is_renamed_generic = bool(
        seed.get("IsRenamedGeneric")
        or ctx_data.get("is_renamed_generic")
        or ctx_data.get("IsRenamedGeneric")
    )

    return {
        "ID": storage_id,
        "Name": name,
        **resolved_record_fields(
            {
                "race": race,
                "gender": profile.get("Sex", UNKNOWN),
                "faction": faction,
                "origin_faction": profile.get("OriginFaction", UNKNOWN),
                "job": job,
                "original_generic_role": original_generic_role,
                "is_renamed_generic": is_renamed_generic,
                "is_animal": bool(ctx_data.get("is_animal")),
            }
        ),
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
        "memories": dict(
            first_meaningful_value(
                profile.get("memories", {}),
                (seed_profile or {}).get("memories", {}),
                ctx_data.get("memories", {}),
                default={},
            )
            or {}
        ),
        "Relation": relation_from_context(ctx_data),
        "HasLLMProfile": True,
        "ProfileTier": "llm",
    }


def _apply_generated_profile(
    storage_id,
    name,
    generated_profile,
    profile_context,
    *,
    seed_profile=None,
    preserve_existing=False,
):
    data = build_generated_character_record(
        storage_id=storage_id,
        name=name,
        profile=generated_profile,
        ctx_data=profile_context,
        seed_profile=seed_profile,
    )
    if preserve_existing and isinstance(seed_profile, dict):
        data["ConversationHistory"] = list(seed_profile.get("ConversationHistory", []))
        data["Relation"] = seed_profile.get("Relation", relation_from_context(profile_context))
        data["Job"] = seed_profile.get("Job", NONE_VALUE)
        data["OriginalGenericRole"] = seed_profile.get("OriginalGenericRole", "")
        data.pop("NeedsProfileGeneration", None)
    return data


def _apply_generation_result(
    *,
    storage_id,
    name,
    generated_profile,
    profile_context,
    seed_profile=None,
    preserve_existing=False,
    request_id=None,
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
        storage_id=storage_id,
        name=name,
        generated_profile=generated_profile,
        profile_context=profile_context,
        seed_profile=seed_profile,
        preserve_existing=preserve_existing,
    ), True


def resolve_static_profile(name, race, profile_context):
    """Check if the character matches a static template and return it if so."""
    static_data = read_json_file(STATIC_PROFILES_PATH, default={}, log_label="static_profiles")
    if not static_data:
        return None

    templates = static_data.get("templates", {})
    mappings = static_data.get("mappings", {})

    # 1. Keyword match (Highest priority - covers generic names)
    keyword_mappings = mappings.get("keywords", {})
    for kw, template_id in keyword_mappings.items():
        if kw.lower() in name.lower():
            return templates.get(template_id)

    # 2. Race match (Lower priority - covers race-wide static profiles)
    race_mappings = mappings.get("races", {})
    if race and race in race_mappings:
        # Only apply race template if the name is not "Unique"
        # For now, we consider it unique if it's not in the keywords list
        # and doesn't match a common generic pattern.
        # To keep it simple: if it matched a race but not a keyword,
        # and it's not in the generic names pool, it's unique.
        # But let's just use the race mapping as a fallback.
        return templates.get(race_mappings[race])

    return None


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
):
    # DEBUG: Log incoming id
    logging.info(
        f"GET_CHAR_DATA: name={name}, id={id}, type={type(id)}, skip_generate={skip_generate}"
    )

    name, id = normalize_profile_lookup(name, id)

    # ID TRACKING: Log when loading profile
    from services.utils import log_id_tracking

    log_id_tracking(name, id, "PROFILE_LOAD", context=request_id or "")

    storage_id = resolve_id_for_file(characters_dir, name, id)
    profile_context = resolve_profile_context(
        name,
        context,
        live_contexts,
        id=id,
        characters_dir=characters_dir,
        canon_characters=canon_characters,
    )

    # STATIC PROFILE RESOLUTION: Bypass LLM for animals, hive, etc.
    static_template = resolve_static_profile(
        name=profile_context.get("name", UNKNOWN),
        race=profile_context.get("race", UNKNOWN),
        profile_context=profile_context,
    )
    if static_template:
        # Use id as ID if available, otherwise use name
        static_id = id if id and str(id).isdigit() else name
        # Merge template with context for final profile
        return {
            **static_template,
            "ID": static_id,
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

    raw_id = profile_context.get("id")
    if raw_id:
        from services.utils import meaningful_id

        storage_id = meaningful_id(raw_id)
        if not storage_id:
            storage_id = resolve_id_for_file(characters_dir, name, id)
    else:
        storage_id = resolve_id_for_file(characters_dir, name, id)
    path = build_profile_path(characters_dir, storage_id)
    data = (
        read_json_file(path, default=None, log_label=f"character:{storage_id}")
        if os.path.exists(path)
        else None
    )

    # No name-based fallback — profiles are stored by ID only

    if data:
        data, needs_save = prepare_existing_character_data(
            id=storage_id,
            data=data,
            name=name,
            ctx_data=profile_context,
            canon_characters=canon_characters,
        )
        metadata_changed = update_existing_character_metadata_from_context(
            data=data,
            name=name,
            ctx_data=profile_context,
        )
        if not skip_generate and profile_needs_direct_generation(data):
            data["NeedsProfileGeneration"] = True
            logging.info(
                f"PROFILE_GEN: {name} needs generation (storage_id={storage_id}, "
                f"ProfileTier={data.get('ProfileTier')})"
            )

        enhanced = False
        if not skip_generate and data.get("NeedsProfileGeneration"):
            logging.info(f"PROFILE_GEN: Starting generation for {name} (storage_id={storage_id})")
            generation_context = build_generation_context_for_existing_profile(
                data, profile_context
            )
            generated_profile = generate_character_profile_fn(
                name,
                generation_context,
                existing_profile=data,
                request_id=request_id,
            )
            logging.info(
                f"PROFILE_GEN: Got generated profile for {name}: {generated_profile is not None}"
            )
            data, enhanced = _apply_generation_result(
                storage_id=storage_id,
                name=name,
                generated_profile=generated_profile,
                profile_context=profile_context,
                seed_profile=data,
                preserve_existing=True,
                request_id=request_id,
            )
            logging.info(f"PROFILE_GEN: Applied result for {name}, enhanced={enhanced}")

        if needs_save or metadata_changed or enhanced:
            save_character_data_fn(storage_id, data)
            _saved_this_call = True
        else:
            _saved_this_call = False
        # Always cache the repaired data
        with _profile_cache_lock:
            _profile_cache[storage_id] = {"data": data.copy(), "timestamp": time.time()}
            while len(_profile_cache) > 100:
                _profile_cache.popitem(last=False)
    else:
        resolved = resolve_profile_inputs(name, profile_context, generic_config=None)
        original_generic_role = resolve_original_generic_role(
            name,
            profile_context.get("original_generic_role", ""),
            generic_config=None,
            is_renamed_generic=resolved["is_renamed_generic"],
        )
        fallback_job = resolve_job_source(
            profile_context.get("job", NONE_VALUE),
            original_generic_role,
        )
        relation = relation_from_context(profile_context)

        data = create_deterministic_profile(
            name,
            {**profile_context, "id": storage_id},
            resolved=resolved,
            original_generic_role=original_generic_role,
            fallback_job=fallback_job,
            relation=relation,
        )
        if skip_generate:
            save_character_data_fn(storage_id, data)
            _saved_this_call = True
        else:
            with profile_generation_guard(
                storage_id, progress_lock, profiles_in_progress
            ) as should_generate:
                if should_generate:
                    save_character_data_fn(storage_id, data)
                    _saved_this_call = True
                else:
                    _saved_this_call = False
                    generation_context = build_generation_context_for_existing_profile(
                        data, profile_context
                    )
                    generated_profile = generate_character_profile_fn(
                        name,
                        generation_context,
                        existing_profile=data,
                        request_id=request_id,
                    )
                    data, _ = _apply_generation_result(
                        storage_id=storage_id,
                        name=name,
                        generated_profile=generated_profile,
                        profile_context=profile_context,
                        seed_profile=data,
                        request_id=request_id,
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
    _log_profile_prompt("PROFILE PROMPT", name, prompt, request_id=request_id)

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
    normalized = normalize_generated_profile_result(result, resolved, profile_context)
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
    live_ctx = server.LIVE_CONTEXTS.get(char_data.get("Name", sid), {}) or {}
    # Preserve OriginalGenericRole - set and forget
    original_generic_role = char_data.get("OriginalGenericRole", "")
    # Job from live_ctx or OriginalGenericRole
    resolved_job = resolve_job_source(
        live_ctx.get("job", NONE_VALUE),
        original_generic_role,
    )
    if resolved_job not in (NONE_VALUE, UNKNOWN):
        char_data["Job"] = resolved_job


def _build_regen_messages(server, char_data, history, sid):
    load_prompt_component = getattr(server, "load_prompt_component", None)
    name = char_data.get("Name", sid)
    logging.info(
        "REGEN: Evolving profile for %s based on %s lines of memory...",
        name,
        len(history),
    )
    if callable(load_prompt_component):
        system_msg = load_prompt_component("prompt_profile_regen_system.txt", "")
        user_template = load_prompt_component("prompt_profile_regen_user.txt", "")
    else:
        system_msg = ""
        user_template = ""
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


def build_fallback_generated_profile(
    race,
    faction,
    origin_faction,
    job,
    original_generic_role,
    gender,
    ctx_data,
    name=UNKNOWN,
):
    knowledge_seed = int(hashlib.sha256(str(name).encode()).hexdigest(), 16) if name else None
    fallback_knowledge = build_default_knowledge_fields(
        race,
        faction,
        job,
        ctx_data,
        seed=knowledge_seed,
    )
    personality, backstory, speech_quirks = get_deterministic_profile_texts(
        ctx_data.get("name", UNKNOWN),
        original_generic_role,
        race,
        faction,
        origin_faction,
        job,
    )
    return {
        "_profile_source": "fallback",
        "Personality": personality,
        "Backstory": backstory,
        "CommonKnowledge": fallback_knowledge.get("CommonKnowledge", ""),
        "RegionalKnowledge": fallback_knowledge.get("RegionalKnowledge", ""),
        "FactionKnowledge": fallback_knowledge.get("FactionKnowledge", ""),
        "RoleKnowledge": fallback_knowledge.get("RoleKnowledge", ""),
        "Knowledge": fallback_knowledge.get("Knowledge", ""),
        "FactionRules": fallback_knowledge.get("FactionRules", ""),
        "HiddenKnowledge": fallback_knowledge.get("HiddenKnowledge", ""),
        "SpeechQuirks": speech_quirks,
        "Race": race,
        "Faction": faction,
        "OriginFaction": origin_faction,
        "Job": job,
        "OriginalGenericRole": first_meaningful_value(
            ctx_data.get("original_generic_role", ""),
            ctx_data.get("OriginalGenericRole", ""),
            default="",
        ),
        "IsRenamedGeneric": bool(
            ctx_data.get("is_renamed_generic") or ctx_data.get("IsRenamedGeneric")
        ),
        "IsAnimal": bool(ctx_data.get("is_animal")),
        "Sex": gender,
    }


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


__all__ = [
    "build_canon_profile",
    "build_fallback_generated_profile",
    "build_generated_character_record",
    "build_generation_context_for_existing_profile",
    "build_player_squad_profile",
    "generate_character_profile",
    "generate_llm_profile_result",
    "get_character_data",
    "is_player_squad_name",
    "normalize_generated_profile_result",
    "profile_needs_direct_generation",
    "regenerate_profile",
    "resolve_profile_inputs",
]
