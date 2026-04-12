import hashlib
import json
import logging
import os

from config import NONE_VALUE, STORY_HOOKS_PATH, UNKNOWN
from services.debug_log_service import debug_logs_enabled, write_llm_debug_log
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
from services.profile_identity_service import (
    build_animal_profile,
    build_character_profile_path,
    is_animal_entity,
    relation_from_context,
    resolve_effective_job,
    resolve_existing_storage_id,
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
    build_seed_string,
    clip_text,
    deterministic_choice,
    extract_environment_fields,
    first_meaningful_value,
    is_meaningful_value,
    normalize_profile_lookup,
)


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


def _pick_story_hook(name, faction, original_generic_role=""):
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

    display_role = str(job or "").strip() or str(original_generic_role or "").strip() or "traveler"
    faction_text = str(faction or "").strip() or "the borderlands"
    origin_text = str(origin_faction or "").strip() or faction_text
    race_text = str(race or "").strip() or "person"
    original_label = str(original_generic_role or "").strip() or "their old name"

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

        memory_summary = str(ctx_data.get("MemorySummary", "")).strip()
        if memory_summary:
            lines.append(f"- MemorySummary: {memory_summary}")

        if ctx_data.get("NeedsProfileGeneration"):
            lines.append("- ProfileState: NeedsProfileGeneration")
        if is_meaningful_value(original_generic_role):
            story_hook = _pick_story_hook(name, faction, original_generic_role)
            lines.append(f"- StoryHook: {story_hook}")
    return "SEED PROFILE:\n" + "\n".join(lines)


def _build_species_integrity_block(race, name=""):
    race_text = str(race or "").strip().lower()
    name_text = str(name or "").strip()
    lines = [
        "SPECIES INTEGRITY (STRICT):",
        "- Treat the species biology as hard canon.",
        "- Use the current race and faction/job as the anchor for the backstory.",
    ]
    if "shek" in race_text:
        lines.extend(
            [
                "SHEK: Are a warrior race they inhabit the desert and hate the Holy Nation.",
                "Prefer honor, clan, battle scars, mercenary service, oathkeeping,",
                " hard discipline, and warrior culture.",
            ]
        )
    elif "hive" in race_text:
        lines.extend(
            [
                "- HIVER: Are a insect like species that inhabit many dangerous areas, ",
                "they are immune to many diseases adn to acid rain.",
                "Prefer hive connection, brood, queen, worker/drone/prince roles, ",
                "separation from the hive, duty, and instinct.",
                "They talk about in the third person and don't see themseflvves as individuals.",
            ]
        )
    elif "schorchlander" in race_text:
        lines.extend(
            [
                "- SCORCHLANDER: Are humans adapted to extreme desert environments."
                "Dark skinned, with a cultural emphasis on survival, and resourcefulness.",
                "Prefer desert survival, resourcefulness, scavenging, and adaptability.",
            ]
        )
    elif "greenlander" in race_text:
        lines.extend(
            [
                "- GREENLANDER: Are humans the most basic of creatures.",
                "Prefer farming, fishing, and simple village life.",
                "Good at research and prefer living in towsn and cities",
            ]
        )
    elif "skeleton" in race_text:
        lines.extend(
            [
                "- SKELETON: Use ancient machine memory, the First Empire, and endurance.",
                "Do not give skeletons human family origins. They are robots.",
                "Prefer ancient technology, endurance, and machine logic.",
                "They do not have human emotions or motivations, "
                "but may have a sense of duty or purpose tied to their function or past.",
            ]
        )
    else:
        lines.append("- Backstory should fit the current race and faction.")

    if name_text:
        lines.append(
            f"- If weak seed text for {name_text} looks like placeholder filler, "
            "treat it as a loose starting point and overwrite it with race-accurate Kenshi detail."
        )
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
    if resolved["is_animal"]:
        return build_animal_profile(
            name=name,
            race=resolved["race"],
            gender=resolved["gender"],
            faction=resolved["faction"],
            relation=profile_context.get("relation", profile_context.get("Relation", 0)),
        )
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


def _build_profile_context_summary(name, resolved, ctx_data):
    ctx_data = ctx_data or {}
    town, biome = extract_environment_fields(ctx_data)
    indoors = bool(ctx_data.get("indoors"))
    in_shop = bool(ctx_data.get("in_shop"))
    relation = ctx_data.get("relation", ctx_data.get("Relation", ""))

    location_bits = []
    if town:
        location_bits.append(town)
    if biome and biome != town:
        location_bits.append(biome)
    if indoors:
        location_bits.append("indoors")
    if in_shop:
        location_bits.append("in shop")

    lines = [
        f"- Name: {name}",
        f"- Race: {resolved.get('race', UNKNOWN)}",
        f"- Sex: {resolved.get('gender', UNKNOWN)}",
        f"- Faction: {resolved.get('faction', UNKNOWN)}",
        f"- OriginFaction: {resolved.get('origin_faction', UNKNOWN)}",
        f"- Job: {resolved.get('job', UNKNOWN)}",
    ]
    if location_bits:
        lines.append(f"- Location: {' / '.join(location_bits)}")
    if is_meaningful_value(relation):
        lines.append(f"- Relation: {relation}")

    original_generic_role = first_meaningful_value(
        ctx_data.get("original_generic_role", ""),
        ctx_data.get("OriginalGenericRole", ""),
        default="",
    )
    if is_meaningful_value(original_generic_role):
        lines.append(f"- OriginalGenericRole: {original_generic_role}")
    if ctx_data.get("is_trader"):
        lines.append("- RoleFlag: trader")
    if ctx_data.get("is_leader"):
        lines.append("- RoleFlag: leader")
    if ctx_data.get("is_incapacitated"):
        lines.append("- RoleFlag: incapacitated")
    if ctx_data.get("is_animal"):
        lines.append("- RoleFlag: animal")

    memory_summary = str(ctx_data.get("MemorySummary", "")).strip()
    if memory_summary:
        lines.append(f"- MemorySummary: {clip_text(memory_summary, 220)}")
    return "PROFILE CONTEXT:\n" + "\n".join(lines)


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
    layers = {
        "CommonKnowledge": "They know the harsh broad truths of the world and "
        "the daily realities facing the player's faction.",
        "RegionalKnowledge": "They know the roads, hazards, and local "
        "pressures affecting the squad's current territory.",
        "FactionKnowledge": "They know the current needs, loyalties, grudges, "
        "and practical survival habits of the player's faction and speak from shared experience.",
        "RoleKnowledge": "They understand the squad's priorities, expectations, "
        "and the practical burdens of serving under the player's leadership.",
    }
    return {
        "Personality": "A collective of your loyal companions, each with their own views "
        "but united in purpose. They are loyal to you and the squad's goals.",
        "Backstory": f"You have traveled together as members of the {player_faction} through "
        "the harsh lands of Kenshi, surviving against all odds.",
        "Knowledge": layers["FactionKnowledge"],
        **layers,
        "FactionRules": "They follow the player's faction customs, chain of authority, "
        "and internal expectations.",
        "HiddenKnowledge": "They keep the faction's weak points, private fears, "
        "and internal disputes quiet unless they fully trust the listener.",
        "SpeechQuirks": "Speaks as a representative of the group, "
        "sometimes mentioning others in the squad.",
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
    debug_log=None,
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
        debug_log=debug_log,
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


def create_deterministic_profile(name, ctx_data, *, generic_config=None):
    ctx_data = dict(ctx_data or {})
    is_renamed_generic = bool(
        ctx_data.get("is_renamed_generic") or ctx_data.get("IsRenamedGeneric")
    )
    original_generic_role = resolve_original_generic_role(
        name,
        ctx_data.get("original_generic_role", "") or ctx_data.get("OriginalGenericRole", ""),
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )
    resolved = resolve_profile_inputs(
        name=name, profile_context=ctx_data, generic_config=generic_config or {}
    )
    fallback_job = resolve_effective_job(
        name,
        ctx_data.get("job", NONE_VALUE),
        original_generic_role,
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )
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
        **_resolved_record_fields(resolved, job=fallback_job),
        "OriginalGenericRole": original_generic_role,
        "IsRenamedGeneric": is_renamed_generic,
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
        "Relation": relation_from_context(ctx_data),
        "IsAnimal": bool(ctx_data.get("is_animal")),
        "NeedsProfileGeneration": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": False,
    }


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


def _resolved_record_fields(resolved, *, job=None):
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


def build_canon_profile(name, canonical, resolved, ctx_data, generic_config):
    profile = dict(canonical)
    profile.setdefault("Name", name)
    profile["Race"] = profile.get("Race", resolved["race"])
    profile["Sex"] = profile.get("Sex", resolved["gender"])
    profile["Faction"] = profile.get("Faction", resolved["faction"])
    profile["OriginFaction"] = profile.get("OriginFaction", profile["Faction"])
    profile["Job"] = resolve_effective_job(
        profile.get("Name", name),
        profile.get("Job", resolved["job"]),
        profile.get("OriginalGenericRole", resolved.get("original_generic_role", "")),
        generic_config,
        is_renamed_generic=bool(
            profile.get("IsRenamedGeneric", resolved.get("is_renamed_generic"))
        ),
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
    normalized.update(_resolved_record_fields(resolved))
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

    for key in ("Personality", "Backstory", "SpeechQuirks", "MemorySummary", "Relation"):
        value = data.get(key)
        if is_meaningful_value(value) or (key == "Relation" and value not in (None, "")):
            merged[f"existing_{key.lower()}"] = value

    return merged


def build_generated_character_record(storage_id, name, profile, ctx_data, seed_profile=None):
    race = profile.get("Race", UNKNOWN)
    faction = profile.get("Faction", UNKNOWN)
    job = profile.get("Job", NONE_VALUE)
    original_generic_role = first_meaningful_value(
        profile.get("OriginalGenericRole", ""),
        (seed_profile or {}).get("OriginalGenericRole", ""),
        ctx_data.get("original_generic_role", ""),
        ctx_data.get("OriginalGenericRole", ""),
        default="",
    )
    is_renamed_generic = bool(
        profile.get("IsRenamedGeneric")
        or (seed_profile or {}).get("IsRenamedGeneric")
        or ctx_data.get("is_renamed_generic")
        or ctx_data.get("IsRenamedGeneric")
    )

    return {
        "ID": storage_id,
        "Name": name,
        **_resolved_record_fields(
            {
                "race": race,
                "gender": profile.get("Sex", UNKNOWN),
                "faction": faction,
                "origin_faction": profile.get("OriginFaction", UNKNOWN),
                "job": resolve_effective_job(
                    name,
                    job,
                    original_generic_role,
                    is_renamed_generic=is_renamed_generic,
                ),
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
        "MemorySummary": "",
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
        data["MemorySummary"] = seed_profile.get("MemorySummary", "")
        data["Relation"] = seed_profile.get("Relation", relation_from_context(profile_context))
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
    request_id=None,
):
    name, char_id = normalize_profile_lookup(name, char_id)
    profile_context = resolve_profile_context(
        name,
        context,
        live_contexts,
        char_id=char_id,
        characters_dir=characters_dir,
        canon_characters=canon_characters,
    )

    if profile_context.get("is_animal"):
        return build_animal_profile(
            name=profile_context.get("name", UNKNOWN),
            race=profile_context.get("race", UNKNOWN),
            gender=profile_context.get("gender", UNKNOWN),
            faction=profile_context.get("faction", "Animals"),
            relation=profile_context.get("relation", profile_context.get("Relation", 0)),
        )

    storage_id = profile_context.get("storage_id") or resolve_existing_storage_id(
        characters_dir, name, char_id
    )
    path = build_character_profile_path(characters_dir, storage_id)
    data = (
        read_json_file(path, default=None, log_label=f"character:{storage_id}")
        if os.path.exists(path)
        else None
    )

    if data:
        data, needs_save = prepare_existing_character_data(
            storage_id=storage_id,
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

        enhanced = False
        if not skip_generate and data.get("NeedsProfileGeneration"):
            generation_context = build_generation_context_for_existing_profile(
                data, profile_context
            )
            generated_profile = generate_character_profile_fn(
                name,
                generation_context,
                existing_profile=data,
                request_id=request_id,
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

        if needs_save or metadata_changed or enhanced:
            save_character_data_fn(storage_id, data)
    else:
        data = create_deterministic_profile(
            name,
            {**profile_context, "storage_id": storage_id},
            generic_config=None,
        )
        if skip_generate:
            save_character_data_fn(storage_id, data)
        else:
            with profile_generation_guard(
                storage_id, progress_lock, profiles_in_progress
            ) as should_generate:
                if should_generate:
                    save_character_data_fn(storage_id, data)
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
    if should_save_profile_fn(name, storage_id, data):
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
    debug_log=None,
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
    debug_enabled = debug_logs_enabled(load_settings_fn=load_settings)
    context_summary = _build_profile_context_summary(name, resolved, profile_context)
    _log_profile_prompt("PROFILE PROMPT", name, prompt, request_id=request_id)
    if debug_log:
        write_llm_debug_log(
            debug_log,
            name,
            "npc_profile",
            prompt,
            context_summary,
            player_message_label="PROFILE CONTEXT",
            request_id=request_id,
            enabled=debug_enabled,
        )

    response_text = call_llm([{"role": "user", "content": prompt}], request_type="npc_profile")
    _log_profile_response("PROFILE RAW RESPONSE", name, response_text, request_id=request_id)
    if debug_log:
        write_llm_debug_log(
            debug_log,
            name,
            "npc_profile",
            prompt,
            context_summary,
            content=response_text,
            player_message_label="PROFILE CONTEXT",
            request_id=request_id,
            enabled=debug_enabled,
        )
    if not response_text:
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
    original_generic_role = resolve_original_generic_role(
        char_data.get("Name", sid),
        char_data.get("OriginalGenericRole") or live_ctx.get("original_generic_role") or "",
        getattr(server, "GENERIC_CONFIG", None),
        is_renamed_generic=bool(char_data.get("IsRenamedGeneric")),
    )

    resolved_job = resolve_effective_job(
        char_data.get("Name", sid),
        live_ctx.get("job", char_data.get("Job", NONE_VALUE)),
        original_generic_role,
        generic_config=getattr(server, "GENERIC_CONFIG", None),
        is_renamed_generic=bool(char_data.get("IsRenamedGeneric")),
    )
    if resolved_job not in (NONE_VALUE, UNKNOWN):
        char_data["Job"] = resolved_job
    if original_generic_role:
        char_data["OriginalGenericRole"] = original_generic_role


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

    path = build_character_profile_path(server.CHARACTERS_DIR, sid)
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

    original_markers = bool(str(data.get("OriginalGenericRole", "")).strip())
    if not original_markers:
        return False
    history = data.get("ConversationHistory", []) or []
    if history:
        return False

    personality = str(data.get("Personality", "")).strip().lower()
    backstory = str(data.get("Backstory", "")).strip().lower()
    return (
        personality.startswith("a guarded ")
        or "after leaving" in personality
        or backstory.startswith("once known as ")
        or "taking a new name" in backstory
    )


__all__ = [
    "build_canon_profile",
    "build_fallback_generated_profile",
    "build_generated_character_record",
    "build_generation_context_for_existing_profile",
    "build_player_squad_profile",
    "create_deterministic_profile",
    "generate_character_profile",
    "generate_llm_profile_result",
    "get_character_data",
    "is_player_squad_name",
    "normalize_generated_profile_result",
    "profile_needs_direct_generation",
    "regenerate_profile",
    "resolve_profile_inputs",
]
