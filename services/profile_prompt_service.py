import json
import logging
import random

from services.lore_geography_service import get_effective_faction_context
from services.lore_knowledge_service import (
    build_profile_world_knowledge_context,
)
from services.profile_identity_service import (
    UNKNOWN,
    _first_meaningful_value,
    _is_meaningful,
)
from services.prompt_context_service import _clip_sentence

STORY_HOOKS = [
    "An orphaned refugee taken in by a faction that does not know their true origins, trying to survive while hiding their past.",
    "A survivor of a lost cause, clinging to the remnants of their past identity while learning to live with what remains.",
    "A wanderer who has taken on a new name to escape a troubled past, trying to find their place in the world while keeping old secrets buried.",
    "A loyal member of their faction, trying to prove themselves while hiding the scars of their past.",
    "A hardened mercenary using a new name to leave behind a history of violence.",
    "A former noble, stripped of their title and identity, trying to survive in the harsh world of Kenshi while keeping their past hidden.",
    "A former slave who escaped the mines, now obsessed with never being chained again, even if it means becoming cruel to others.",
    "A scavenger who once uncovered something valuable in the ruins, but refuses to speak of what they saw there.",
    "A drifter haunted by a failed caravan job where only they survived, carrying both guilt and suspicion from others.",
    "A deserter from a powerful faction, constantly looking over their shoulder, unsure who has been sent to find them.",
    "A self-taught medic who learned their trade in battlefields and slave camps, trying to save others to make up for those they could not.",
    "A smuggler who knows too much about the trade routes and secrets of multiple factions, making them both useful and dangerous.",
    "A former cannibal tribe member trying to suppress old instincts while living among people who would kill them if they knew.",
    "A tech hunter who found a piece of ancient machinery they cannot understand, but believe is worth protecting at all costs.",
    "A bounty hunter who once brought in the wrong target, and now questions every job they take.",
    "A wanderer who claims to hear voices from the old world, unsure if it is madness or something left behind in the ruins.",
    "A bodyguard who failed to protect someone important, now taking increasingly risky contracts to prove their worth.",
    "A trader ruined by bandits, trying to rebuild their life while slowly turning more ruthless with each deal.",
    "A former religious zealot who lost faith after witnessing something that shattered their beliefs, now drifting without purpose.",
    "A scout who spent too long alone in the wastes, struggling to reconnect with people and trust anyone again.",
    "A thief who stole from the wrong faction and now survives by constantly moving, never staying in one place for long.",
    "A laborer who discovered they are unusually resistant to pain, drawing unwanted attention from those who see them as a tool.",
    "A former gladiator who was betrayed by their master, now trying to survive while seeking revenge against those who wronged them.",
    "A wanderer who found a lost child in the ruins and took them in, trying to protect them while hiding from those who would exploit the child.",
    "A former member of a secretive faction who knows too much, trying to stay under the radar while dealing with the paranoia of being hunted.",
]


def _pick_story_hook(name, faction, original_name="", original_generic_role=""):
    seed_parts = [
        str(name or "").strip().lower(),
        str(faction or "").strip().lower(),
        str(original_name or "").strip().lower(),
        str(original_generic_role or "").strip().lower(),
    ]
    seed = "|".join(part for part in seed_parts if part)
    if not seed:
        return random.choice(STORY_HOOKS)
    return random.Random(seed).choice(STORY_HOOKS)


def _build_profile_seed_summary(
    name,
    race,
    gender,
    faction,
    origin_faction,
    job,
    previous_identity="",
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
    if _is_meaningful(previous_identity) and str(previous_identity).strip() != str(name).strip():
        lines.append(f"- PreviousIdentity: {previous_identity}")

    ctx_data = ctx_data or {}
    env = ctx_data.get("environment", {}) if isinstance(ctx_data, dict) else {}
    if not isinstance(env, dict):
        env = {}

    town = str(env.get("town_name", "")).strip()
    biome = str(env.get("biome", "")).strip()
    if town and biome:
        lines.append(f"- CurrentLocation: {town} / {biome}")
    elif town:
        lines.append(f"- CurrentLocation: {town}")
    elif biome:
        lines.append(f"- CurrentLocation: {biome}")

    relation = ctx_data.get("Relation", ctx_data.get("relation", None))
    if relation not in (None, "", UNKNOWN):
        lines.append(f"- PlayerRelation: {relation}")

    memory_summary = str(ctx_data.get("MemorySummary", "")).strip()
    if memory_summary:
        lines.append(f"- MemorySummary: {memory_summary}")

    if ctx_data.get("NeedsProfileGeneration"):
        lines.append("- ProfileState: NeedsProfileGeneration")
    if _is_meaningful(previous_identity):
        lines.append(
            f"- StoryHook: {_pick_story_hook(name, faction, previous_identity, previous_identity)}"
        )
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
                "- SCORCHLANDER: Are humans adapted to extreme desert environments.Dark skinned, with a cultural emphasis on survival, and resourcefulness.",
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
                "They do not have human emotions or motivations, but may have a sense of duty or purpose tied to their function or past.",
            ]
        )
    else:
        lines.append("- Backstory should fit the current race and faction.")

    if name_text:
        lines.append(
            f"- If weak seed text for {name_text} looks like placeholder filler, treat it as a loose starting point and overwrite it with race-accurate Kenshi detail."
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
    if not isinstance(ctx_data, dict) or not ctx_data:
        return "Unknown local context."
    env = ctx_data.get("environment", {})
    if not isinstance(env, dict):
        return "Unknown local context."
    town = env.get("town_name", "")
    biome = env.get("biome", "")
    if town and biome:
        return f"This NPC is currently around {town} in {biome}."
    if town:
        return f"This NPC is currently around {town}."
    if biome:
        return f"This NPC is currently in the {biome} region."
    return "Unknown local context."


def _build_profile_context_summary(name, resolved, ctx_data):
    ctx_data = ctx_data or {}
    env = ctx_data.get("environment", {}) if isinstance(ctx_data, dict) else {}
    if not isinstance(env, dict):
        env = {}

    town = str(env.get("town_name", "")).strip()
    biome = str(env.get("biome", "")).strip()
    indoors = bool(env.get("indoors"))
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
    if relation not in (None, "", UNKNOWN):
        lines.append(f"- Relation: {relation}")

    previous_identity = _first_meaningful_value(
        ctx_data.get("previous_identity", ""),
        ctx_data.get("PreviousIdentity", ""),
        default="",
    )
    if _is_meaningful(previous_identity):
        lines.append(f"- PreviousIdentity: {previous_identity}")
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
        lines.append(f"- MemorySummary: {_clip_sentence(memory_summary, 220)}")
    return "PROFILE CONTEXT:\n" + "\n".join(lines)


def _build_single_profile_prompt(
    name,
    resolved,
    ctx_data,
    player_context,
    load_prompt_component,
    get_faction_info,
    world_lore,
    load_settings,
    canon_characters=None,
    existing_profile=None,
):
    template = load_prompt_component(
        "prompt_profile_generation.txt",
        """You are an expert on Kenshi lore.
Task: Generate a character profile for the NPC named "{name}".
SEX: {gender}
RACE: {race}
ORIGIN FACTION: {origin_faction}
CURRENT FACTION: {faction}
JOB: {job}
{seed_summary}
{species_integrity_block}
{existing_profile_reference}
WORLD KNOWLEDGE CONTEXT (COMPACT, FACTION-SCOPED):
{world_knowledge}

LOCAL CONTEXT:
{local_context}

CRITICAL RULES:

1. Use the world and local context to decide what this NPC would realistically know, fear, 
respect, and talk about.
2. PERSONALITY: The character MUST speak and behave according 
to their sex ({gender}) and race ({race}).
3. Knowledge, faction rules, and hidden lore are built deterministically 
elsewhere from the compact faction-scoped world knowledge, faction, job, and location.
4. OUTPUT: JSON only with keys: "Personality", "Backstory", "SpeechQuirks".
5. NEVER contradict the provided race, sex, faction, or job.
""",
    )

    faction_info = get_effective_faction_context(
        resolved["faction"], player_context, load_prompt_component, get_faction_info
    )
    origin_faction_info = get_effective_faction_context(
        resolved["origin_faction"], player_context, load_prompt_component, get_faction_info
    )
    seed_summary = _build_profile_seed_summary(
        name,
        resolved["race"],
        resolved["gender"],
        resolved["faction"],
        resolved["origin_faction"],
        resolved["job"],
        ctx_data.get("previous_identity", ""),
        ctx_data=ctx_data,
    )
    compact_world_knowledge = build_profile_world_knowledge_context(
        world_lore,
        resolved["faction"],
        race=resolved["race"],
        job=resolved["job"],
        context=ctx_data,
        canon_characters=canon_characters,
    )

    prompt = template.format(
        name=name,
        gender=resolved["gender"],
        race=resolved["race"],
        faction=faction_info,
        origin_faction=origin_faction_info,
        job=resolved["job"],
        seed_summary=seed_summary,
        species_integrity_block=_build_species_integrity_block(resolved["race"], name=name),
        existing_profile_reference=_build_existing_profile_reference(existing_profile or ctx_data),
        world_knowledge=compact_world_knowledge,
        local_context=_build_local_context(ctx_data),
    )

    settings = load_settings()
    language = settings.get("language", "English")
    if language and language.lower() != "english":
        prompt += f"\nLANGUAGE: The JSON values ('Personality', 'Backstory', 'SpeechQuirks') MUST be written entirely in {language}. Do not use English.\n"
    prompt += "\nREQUIRED JSON KEYS: Personality, Backstory, SpeechQuirks.\n"
    return prompt


__all__ = [
    "_build_existing_profile_reference",
    "_build_local_context",
    "_build_profile_context_summary",
    "_build_profile_seed_summary",
    "_build_single_profile_prompt",
    "_build_species_integrity_block",
    "_log_profile_prompt",
    "_log_profile_response",
]
