import logging

from services.debug_log_service import debug_logs_enabled, write_llm_debug_log
from services.lore_knowledge_service import (
    build_default_knowledge_fields,
    normalize_knowledge_fields,
)
from services.llm_service import robust_json_parse
from services.profile_identity_service import (
    NONE_VALUE,
    UNKNOWN,
    _normalized_text,
    _parse_context_data,
    _recover_previous_identity,
    _relation_from_context,
    _resolve_job_source,
    is_animal_entity,
    resolve_effective_job,
)
from services.profile_prompt_service import (
    _build_profile_context_summary,
    _build_single_profile_prompt,
    _log_profile_prompt,
    _log_profile_response,
)


def _is_player_squad_name(lower_name: str) -> bool:
    return "your squad" in lower_name or lower_name == "squad"


def _build_player_squad_profile(player_context):
    player_faction = player_context.get("faction", "Nameless")
    layers = {
        "CommonKnowledge": "They know the harsh broad truths of Kenshi and the daily realities facing the player's faction.",
        "RegionalKnowledge": "They know the roads, hazards, and local pressures affecting the squad's current territory.",
        "FactionKnowledge": "They know the current needs, loyalties, grudges, and practical survival habits of the player's faction and speak from shared experience.",
        "RoleKnowledge": "They understand the squad's priorities, expectations, and the practical burdens of serving under the player's leadership.",
    }
    return {
        "Personality": "A collective of your loyal companions, each with their own views but united in purpose. They are loyal to you and the squad's goals.",
        "Backstory": f"You have traveled together as members of the {player_faction} through the harsh lands of Kenshi, surviving against all odds.",
        "Knowledge": layers["FactionKnowledge"],
        **layers,
        "FactionRules": "They follow the player's faction customs, chain of authority, and internal expectations.",
        "HiddenKnowledge": "They keep the faction's weak points, private fears, and internal disputes quiet unless they fully trust the listener.",
        "SpeechQuirks": "Speaks as a representative of the group, sometimes mentioning others in the squad.",
        "Race": "Mixed",
        "Faction": player_faction,
        "Sex": "Mixed",
    }


def _build_deterministic_generic_texts(name, previous_identity, race, faction, origin_faction, job):
    display_role = _normalized_text(job, default=NONE_VALUE)
    if display_role in (NONE_VALUE, UNKNOWN):
        display_role = _normalized_text(previous_identity, default="traveler")
    lower_role = display_role.lower()
    faction_text = _normalized_text(faction, default="the borderlands")
    origin_text = _normalized_text(origin_faction, default=faction_text)
    race_text = _normalized_text(race, default="person")
    original_label = _normalized_text(previous_identity, default="their old name")

    personality = f"A guarded {lower_role} from {faction_text}, careful about strangers and protective of what little status they have after leaving {original_label} behind. They speak like someone who has spent too long in bad company and learned that every favor has a price."
    backstory = f"Once known as {original_label}, this {race_text} now serves {faction_text} from {origin_text}. They survived by taking a new name, keeping their head down, and learning which debts to pay and which loyalties to hide."
    speech_quirks = "Answers briefly, avoids oversharing, speaks like every word costs cats, and never volunteers their old name."
    return personality, backstory, speech_quirks


def create_deterministic_profile(
    name, ctx_data, *, generic_config=None, world_lore="", previous_identity=""
):
    ctx_data = dict(ctx_data or {})
    fallback_previous_identity = _recover_previous_identity(
        name,
        previous_identity
        or ctx_data.get("previous_identity", "")
        or ctx_data.get("PreviousIdentity", ""),
        ctx_data.get("original_generic_role", ""),
        ctx_data.get("original_name", ""),
        generic_config,
    )
    resolved = _resolve_profile_inputs(
        name=name, profile_context=ctx_data, generic_config=generic_config or {}
    )
    fallback_job = resolve_effective_job(
        name,
        _resolve_job_source(
            ctx_data.get("job", NONE_VALUE),
            ctx_data.get("role", NONE_VALUE),
            ctx_data.get("title", NONE_VALUE),
        ),
        fallback_previous_identity,
        generic_config,
    )
    fallback_fields = build_default_knowledge_fields(
        resolved["race"],
        resolved["faction"],
        fallback_job,
        ctx_data,
        world_lore=world_lore,
    )
    personality, backstory, speech_quirks = _build_deterministic_generic_texts(
        name,
        fallback_previous_identity,
        resolved["race"],
        resolved["faction"],
        resolved["origin_faction"],
        fallback_job,
    )
    return {
        "ID": ctx_data.get("storage_id", name),
        "Name": name,
        "Race": resolved["race"],
        "Sex": resolved["gender"],
        "Faction": resolved["faction"],
        "OriginFaction": resolved["origin_faction"],
        "Job": fallback_job,
        "PreviousIdentity": fallback_previous_identity,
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
        "Relation": _relation_from_context(ctx_data),
        "IsAnimal": bool(ctx_data.get("is_animal")),
        "NeedsProfileGeneration": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": False,
    }


def _build_profile_context(name, context, live_contexts, generic_config):
    ctx_data = _parse_context_data(context)
    live_ctx = live_contexts.get(name) or {}
    merged = dict(live_ctx)
    merged.update(ctx_data)
    merged["is_animal"] = is_animal_entity(name, merged.get("race", UNKNOWN))
    merged["previous_identity"] = _recover_previous_identity(
        name,
        merged.get("previous_identity", "") or merged.get("PreviousIdentity", ""),
        merged.get("original_generic_role", ""),
        merged.get("original_name", ""),
        generic_config,
    )
    return merged


def _resolve_profile_inputs(name, profile_context, generic_config):
    profile_context = profile_context or {}
    race = profile_context.get("race", UNKNOWN)
    gender = profile_context.get("gender", UNKNOWN)
    faction = profile_context.get("faction", UNKNOWN)
    origin_faction = profile_context.get("origin_faction", UNKNOWN)
    job = _resolve_job_source(
        profile_context.get("job", NONE_VALUE),
        profile_context.get("role", NONE_VALUE),
        profile_context.get("title", NONE_VALUE),
    )
    previous_identity = _recover_previous_identity(
        name,
        profile_context.get("previous_identity", "") or profile_context.get("PreviousIdentity", ""),
        profile_context.get("original_generic_role", ""),
        profile_context.get("original_name", ""),
        generic_config,
    )

    if faction == UNKNOWN:
        faction = profile_context.get("factionID", UNKNOWN)
    if job == NONE_VALUE:
        job = _resolve_job_source(
            profile_context.get("job", NONE_VALUE),
            profile_context.get("role", NONE_VALUE),
            profile_context.get("title", NONE_VALUE),
        )
    resolved_job = resolve_effective_job(name, job, previous_identity, generic_config)

    return {
        "race": race,
        "gender": gender,
        "faction": faction,
        "origin_faction": origin_faction,
        "job": resolved_job,
        "previous_identity": previous_identity,
        "is_animal": bool(profile_context.get("is_animal")),
    }


def _build_canon_profile(name, canonical, resolved, ctx_data, world_lore, generic_config):
    profile = dict(canonical)
    profile.setdefault("Name", name)
    profile["Race"] = profile.get("Race", resolved["race"])
    profile["Sex"] = profile.get("Sex", resolved["gender"])
    profile["Faction"] = profile.get("Faction", resolved["faction"])
    profile["OriginFaction"] = profile.get("OriginFaction", profile["Faction"])
    profile["Job"] = resolve_effective_job(
        profile.get("Name", name),
        profile.get("Job", resolved["job"]),
        profile.get("PreviousIdentity", ""),
        generic_config,
    )
    normalize_knowledge_fields(
        profile,
        profile.get("Race", resolved["race"]),
        profile.get("Faction", resolved["faction"]),
        profile.get("Job", resolved["job"]),
        ctx_data,
        world_lore=world_lore,
    )
    profile.setdefault("SpeechQuirks", "Speaks with clear conviction and remembers who they are.")
    profile["IsAnimal"] = is_animal_entity(name, profile.get("Race", resolved["race"]))
    profile["HasLLMProfile"] = True
    profile["ProfileTier"] = "canon"
    return profile


def _normalize_generated_profile_result(profile, resolved, ctx_data, world_lore):
    normalized = normalize_knowledge_fields(
        dict(profile),
        resolved["race"],
        resolved["faction"],
        resolved["job"],
        ctx_data,
        world_lore=world_lore,
    )
    normalized["Race"] = resolved["race"]
    normalized["Faction"] = resolved["faction"]
    normalized["OriginFaction"] = resolved["origin_faction"]
    normalized["Job"] = resolved["job"]
    normalized["PreviousIdentity"] = resolved["previous_identity"]
    normalized["IsAnimal"] = bool(resolved.get("is_animal"))
    normalized["Sex"] = resolved["gender"]
    return normalized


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
    world_lore,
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
        world_lore=world_lore,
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
    normalized = _normalize_generated_profile_result(
        result, resolved, profile_context, world_lore
    )
    normalized["_profile_source"] = "llm"
    normalized["HasLLMProfile"] = True
    normalized["ProfileTier"] = "llm"
    _log_profile_response("PROFILE NORMALIZED", name, normalized, request_id=request_id)
    return normalized


def _build_fallback_generated_profile(
    race,
    faction,
    origin_faction,
    job,
    previous_identity,
    gender,
    ctx_data,
    world_lore,
):
    fallback_knowledge = build_default_knowledge_fields(
        race,
        faction,
        job,
        ctx_data,
        world_lore=world_lore,
    )
    personality, backstory, speech_quirks = _build_deterministic_generic_texts(
        ctx_data.get("name", UNKNOWN),
        previous_identity,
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
        "PreviousIdentity": previous_identity,
        "IsAnimal": bool(ctx_data.get("is_animal")),
        "Sex": gender,
    }


def _profile_needs_direct_generation(data):
    if not isinstance(data, dict):
        return False
    profile_tier = str(data.get("ProfileTier", "")).strip().lower()
    if data.get("HasLLMProfile") or profile_tier in {"llm", "extended", "canon"}:
        return False
    if data.get("NeedsProfileGeneration") or data.get("_transient"):
        return True

    original_markers = bool(
        str(data.get("PreviousIdentity", "")).strip()
        or str(data.get("OriginalGenericRole", "")).strip()
        or str(data.get("OriginalName", "")).strip()
    )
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
    "_build_canon_profile",
    "_build_deterministic_generic_texts",
    "_build_fallback_generated_profile",
    "_build_profile_context",
    "_build_player_squad_profile",
    "_is_player_squad_name",
    "_normalize_generated_profile_result",
    "_profile_needs_direct_generation",
    "_resolve_profile_inputs",
    "create_deterministic_profile",
]
