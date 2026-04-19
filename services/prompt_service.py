import logging
import os
from dataclasses import dataclass

from config import CHAT_CONFIG
from services.context_render_service import (
    build_detailed_context_string,
    build_geography_intel_block,
    build_location_paragraph,
    build_memory_prompt_sections,
    build_recent_history_messages,
    build_relevant_events_block,
    build_relevant_faction_lore,
    format_player_inventory,
    format_player_status,
    get_context_render_options,
)
from services.debug_log_service import build_prompt_budget_summary, debug_logs_enabled
from services.faction_service import get_faction_info
from services.file_service import read_text_file, read_text_lines
from services.lore_geography_service import load_geography_data
from services.mission_service import can_npc_offer_missions
from services.prompt_action_service import (
    build_action_guidance,
    build_active_mission_runtime_notes,
)
from services.utils import normalize_key
from services.world_state_service import build_world_state_prompt_block

SAFE_HANDOFF_DISTANCE = CHAT_CONFIG["safe_handoff_distance"]
PROMPT_BUDGET_TALK = CHAT_CONFIG["prompt_budget_talk"]
PROMPT_BUDGET_YELL = CHAT_CONFIG["prompt_budget_yell"]
PROMPT_BUDGET_ANIMAL = CHAT_CONFIG["prompt_budget_animal"]
NPC_PROFILE_HISTORY_LINES = CHAT_CONFIG["npc_profile_history_lines"]
SYSTEM_PROMPT_MAX_CHARS = CHAT_CONFIG["system_prompt_max_chars"]
SYSTEM_PROMPT_MIN_CHARS = CHAT_CONFIG["system_prompt_min_chars"]
NPC_PROFILES_MAX_CHARS_SINGLE = CHAT_CONFIG["npc_profiles_max_chars_single"]
NPC_PROFILES_MAX_CHARS_MULTI = CHAT_CONFIG["npc_profiles_max_chars_multi"]
NPC_PROFILES_MIN_CHARS_SINGLE = CHAT_CONFIG["npc_profiles_min_chars_single"]
NPC_PROFILES_MIN_CHARS_MULTI = CHAT_CONFIG["npc_profiles_min_chars_multi"]
MEMORY_SUMMARY_MAX_CHARS = CHAT_CONFIG["memory_summary_max_chars"]
MEMORY_SUMMARY_MIN_CHARS = CHAT_CONFIG["memory_summary_min_chars"]


@dataclass
class PromptBundle:
    primary_data: dict
    primary_mission: dict | None
    mission_created_this_turn: bool
    memory_sections: dict[str, str]
    npc_profiles: str
    prompt_summary: str
    rich_prompt: str
    mode_action: str
    history_message_count: int
    messages: list[dict[str, str]]
    debug_log: str
    debug_enabled: bool


def _resolve_display_name(raw_name, data_obj):
    return str((data_obj or {}).get("Name") or raw_name or "").strip() or str(raw_name or "")


def _merge_mission_giver_profile(data_obj, live_ctx, generic_config=None):
    from services.profile_identity_service import resolve_job_source

    profile = dict(data_obj or {})
    live_ctx = live_ctx or {}
    for src_key, dst_key in (
        ("faction", "Faction"),
        ("origin_faction", "OriginFaction"),
        ("original_generic_role", "OriginalGenericRole"),
        ("is_renamed_generic", "IsRenamedGeneric"),
    ):
        value = live_ctx.get(src_key)
        if dst_key in {"OriginalGenericRole", "IsRenamedGeneric"}:
            existing = profile.get(dst_key)
            if existing not in (None, "", [], False):
                continue
        if value not in (None, "", []):
            profile[dst_key] = value

    # For renamed generics, OriginalGenericRole protects against poisoned live context
    is_renamed = profile.get("IsRenamedGeneric")
    profile_original_role = profile.get("OriginalGenericRole", "")
    if is_renamed and profile_original_role:
        profile["Job"] = profile_original_role
    else:
        live_job = resolve_job_source(
            live_ctx.get("job", "None"),
            live_ctx.get("role", "None"),
            live_ctx.get("title", "None"),
        )
        profile["Job"] = (
            live_job
            if str(live_job or "").strip() not in ("", "None", "Unknown")
            else profile.get("Job", "None")
        )
    if isinstance(live_ctx.get("inventory"), list):
        profile["inventory"] = live_ctx.get("inventory")
    return profile


def load_prompt_component(filename, default_text, get_campaign_dir, active_campaign, templates_dir):
    path = os.path.join(get_campaign_dir(), filename)
    source = f"campaign:{active_campaign}"

    content = read_text_file(path, default="", strip=True, log_label=f"{source}:{filename}")
    if content:
        logging.info("PROMPT: Loaded %s from %s", filename, source)
        return content

    template_path = os.path.join(templates_dir, filename)
    content = read_text_file(
        template_path, default="", strip=True, log_label=f"templates:{filename}"
    )
    if content:
        logging.info("PROMPT: Loaded %s from templates (read-only)", filename)
        return content

    logging.warning("PROMPT: Template %s not found in campaign or templates", filename)
    return default_text or ""


def _truncate_text(text, max_chars, keep="start"):
    text = text or ""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]

    if keep == "end":
        return "..." + text[-(max_chars - 3) :]
    return text[: max_chars - 3] + "..."


def budget_prompt_sections(sections, total_budget):
    prepared = []
    for section in sections:
        text = section.get("text", "") or ""
        max_chars = int(section.get("max_chars", len(text)))
        min_chars = max(0, int(section.get("min_chars", 0)))
        keep = section.get("keep", "start")
        clipped = _truncate_text(text, max_chars, keep=keep)
        prepared.append(
            {
                **section,
                "keep": keep,
                "min_chars": min_chars,
                "text": clipped,
            }
        )

    current_total = sum(len(section["text"]) for section in prepared)
    if current_total <= total_budget:
        return {section["name"]: section["text"] for section in prepared}

    trim_order = sorted(
        prepared, key=lambda section: section.get("trim_priority", 100), reverse=True
    )
    overflow = current_total - total_budget
    for section in trim_order:
        if overflow <= 0:
            break
        current_len = len(section["text"])
        reducible = current_len - section["min_chars"]
        if reducible <= 0:
            continue
        cut = min(reducible, overflow)
        section["text"] = _truncate_text(section["text"], current_len - cut, keep=section["keep"])
        overflow -= cut

    return {section["name"]: section["text"] for section in prepared}


def _load_system_prompt_assets(
    load_prompt_component_fn, include_action_tags, action_tags_override=None
):
    assets = {
        "player_bio": load_prompt_component_fn("character_bio.txt", ""),
        "player_faction_desc": load_prompt_component_fn("player_faction_description.txt", ""),
        "npc_base": load_prompt_component_fn("npc_base.txt", ""),
        "rules": load_prompt_component_fn("response_rules.txt", ""),
        "action_tags": "",
    }
    if include_action_tags:
        assets["action_tags"] = (
            action_tags_override
            if action_tags_override is not None
            else load_prompt_component_fn("prompt_action_tags.txt", "")
        )
    return assets


def _build_events_list(event_history, get_campaign_dir_fn, ge_count):
    events_list = []
    world_events_path = os.path.join(get_campaign_dir_fn(), "world_events.txt")
    if os.path.exists(world_events_path):
        rumors = [
            line.strip()
            for line in read_text_lines(world_events_path, default=[], log_label="world_events.txt")
            if line.strip().startswith("- [")
        ]
        events_list.extend(rumors[-max(1, ge_count // 2) :])
    for event in (event_history or [])[-max(1, ge_count - len(events_list)) :]:
        events_list.append(f"- {event}")
    return events_list


def _build_player_location_tag(player_context):
    if not player_context:
        return "The Wasteland"
    env = player_context.get("environment", {})
    if not isinstance(env, dict):
        return "The Wasteland"
    town = env.get("town_name", "")
    biome = env.get("biome", "")
    if town and biome:
        return f"{town} (within {biome})"
    return town or biome or "The Wasteland"


def _build_mode_action(mode, primary_npc, conversation_history):
    if mode == "whisper":
        return f" [ACTION: WHISPERS TO {primary_npc}]"
    if mode == "yell":
        return " [ACTION: ADDRESSES GROUP]"
    if any("[ACTION: ADDRESSES GROUP]" in str(line or "") for line in (conversation_history or [])):
        return " [ACTION: TALKS NORMALLY]"
    return ""


def _build_language_instruction(settings):
    language = settings.get("language", "English")
    return f"You MUST write your final response exclusively in {language}."


def _build_player_context_block(
    player_name,
    player_context,
    *,
    location_tag,
    player_bio,
    player_faction_desc,
    player_inventory_block,
):
    player_faction = player_context.get("faction", "Nameless") if player_context else "Nameless"
    player_race = player_context.get("race", "Unknown") if player_context else "Unknown"
    player_gender = player_context.get("gender", "male") if player_context else "male"
    faction_block = (
        f"[PLAYER FACTION CONTEXT: {player_faction}]\n{player_faction_desc}\n"
        if player_faction_desc.strip()
        else ""
    )
    return f"""PLAYER: {player_name}
CURRENT LOCATION: {location_tag}
RACE: {player_race}
GENDER: {player_gender}
{player_bio}
{faction_block}

{format_player_status(player_context)}
{player_inventory_block}
"""


def _build_critical_roleplay_rules_block():
    return """- If the player is heavily armed (weapons WORN, armours WORN), 
    comment on it if appropriate.
- If they are starving or injured, reflect that in your tone.
You can SEE the player's VISIBLE equipment, but you CANNOT see what is inside their BAG/PACK.
- Do NOT mention or react to items listed under 'CONCEALED' unless the player explicitly grants
you permission in the dialogue (e.g., 'look in my bag', 'take a look at my loot').
- You MAY use a CONCEALED item for [ACTION: TAKE_ITEM:...] only if the player explicitly offers,
 sells, gifts, or turns in that item, or if you are openly robbing them."""


def _collect_npc_prompt_factions(player_context, participants):
    player_faction = str((player_context or {}).get("faction", "") or "").strip().lower()
    ordered = []
    seen = set()
    for participant in participants or []:
        if not participant:
            continue
        for key in ("Faction", "OriginFaction", "faction", "origin_faction"):
            faction = str(participant.get(key, "") or "").strip()
            if not faction or faction.lower() == "unknown":
                continue
            lower = faction.lower()
            if lower in {"nameless", "player", "player's squad"}:
                continue
            if player_faction and lower == player_faction:
                continue
            if lower in seen:
                continue
            seen.add(lower)
            ordered.append(faction)
    return ordered


def _retitle_block(block, title):
    text = str(block or "").strip()
    if not text:
        return ""
    _, _, remainder = text.partition("\n")
    body = remainder if remainder else text
    return f"[{title}]\n{body.strip()}"


def _build_supplemental_context_block(
    relevant_faction_block,
    world_state_block,
    geography_block,
    events_block,
):
    bottom_blocks = []
    if geography_block:
        bottom_blocks.append(_retitle_block(geography_block, "SETTLEMENT INTEL"))
    if events_block:
        bottom_blocks.append(_retitle_block(events_block, "WORLD RUMORS"))

    bottom = "\n\n".join(bottom_blocks)
    return bottom


def build_system_prompt(
    player_name,
    load_prompt_component_fn,
    load_settings_fn,
    get_campaign_dir_fn,
    event_history,
    player_context,
    geography_data=None,
    world_state=None,
    mode="talk",
    current_topic="",
    current_npc_names=None,
    action_tags_override=None,
    relevant_factions=None,
    get_faction_info_fn=get_faction_info,
    include_action_tags=True,
    include_prompt_policy=True,
    final_instruction="",
    response_notes="",
):
    assets = _load_system_prompt_assets(
        load_prompt_component_fn,
        include_action_tags,
        action_tags_override=action_tags_override,
    )
    settings = load_settings_fn()
    ge_count = settings.get("global_events_count", 5)
    mode = (mode or "talk").lower()
    geography_data = geography_data or load_geography_data()
    events_list = _build_events_list(event_history, get_campaign_dir_fn, ge_count)
    player_faction = player_context.get("faction", "Nameless") if player_context else "Nameless"
    env = player_context.get("environment", {}) if player_context else {}
    if not isinstance(env, dict):
        env = {}
    location_terms = [env.get("town_name", ""), env.get("biome", "")]
    events_block = build_relevant_events_block(
        events_list,
        mode,
        current_topic=current_topic,
        npc_names=current_npc_names,
        relevant_factions=relevant_factions,
        player_faction=player_faction,
        location_terms=location_terms,
    )
    relevant_faction_block = build_relevant_faction_lore(
        relevant_factions or [],
        player_faction_desc=assets["player_faction_desc"],
        get_faction_info_fn=get_faction_info_fn,
    )
    world_state_block = build_world_state_prompt_block(world_state, relevant_factions or [])
    geography_block = build_geography_intel_block(
        player_context, current_topic=current_topic, geography_data=geography_data
    )
    location_tag = _build_player_location_tag(player_context)
    location_paragraph = build_location_paragraph(player_context, geography_data=geography_data)
    player_inventory_block = format_player_inventory(
        player_context,
        include_concealed=(mode != "yell"),
        normalize_item_name_fn=normalize_key,
    )
    system_core_parts = [
        "[SYSTEM CORE]",
        assets["npc_base"].strip(),
    ]
    if str(final_instruction or "").strip():
        system_core_parts.append(str(final_instruction).strip())
    system_core_parts.append(_build_language_instruction(settings))
    player_context_block = _build_player_context_block(
        player_name,
        player_context,
        location_tag=location_tag,
        player_bio=assets["player_bio"],
        player_faction_desc=assets["player_faction_desc"],
        player_inventory_block=player_inventory_block,
    )
    prompt_parts = ["\n\n".join(part for part in system_core_parts if part)]
    if include_prompt_policy:
        response_parts = ["[RESPONSE RULES]", assets["rules"].strip()]
        action_block = str(assets["action_tags"] or "").strip()
        if action_block:
            response_parts.append(action_block)
        note_block = str(response_notes or "").strip()
        if note_block:
            response_parts.append(note_block)
        response_parts.append(_build_critical_roleplay_rules_block().strip())
        prompt_parts.append("\n\n".join(part for part in response_parts if part))
    if relevant_faction_block:
        prompt_parts.append(_retitle_block(relevant_faction_block, "NPC FACTION LORE"))
    if world_state_block:
        prompt_parts.append(_retitle_block(world_state_block, "NPC FACTION WORLD STATE"))

    prompt_parts.append(f"[LOCAL CONTEXT]\n{location_paragraph}")
    prompt_parts.append(f"[PLAYER CONTEXT]\n{player_context_block.strip()}")
    prompt = "\n\n".join(part for part in prompt_parts if part)
    supplemental_bottom = _build_supplemental_context_block(
        relevant_faction_block,
        world_state_block,
        geography_block,
        events_block,
    )
    return prompt.strip(), supplemental_bottom


def _build_animal_chat_policy(primary_npc, primary_race):
    dynamic_system_prompt = (
        f"CRITICAL: {primary_npc} is an ANIMAL ({primary_race}). "
        "Animals in Kenshi CANNOT speak human languages. "
        "They do not use words, symbols, or telegram-style speech. "
        "They ONLY react with brief physical actions, sounds, or "
        "gestures described within asterisks."
    )
    final_instruction = (
        f"Respond as {primary_npc} (the animal). "
        "Provide a single, BRIEF action description or sound in asterisks "
        "(e.g. *Growls*, *Tilts head*, *Nuzzles hand*). "
        "DO NOT USE WORDS OR SPEECH. Keep it under 6 words."
    )
    return dynamic_system_prompt, "", final_instruction, ""


def _build_mode_specific_chat_rules(mode, primary_npc, npcs, memory_sections):
    if mode == "yell":
        volume_status = "The player is addressing everyone nearby at a clear, projected volume."
        return (
            f"\nCRITICAL: {volume_status} This can be heard by "
            f"everyone nearby ({', '.join(npcs)}). "
            "This is a public address or talking to a crowd; "
            "it is NOT yelling or shouting aggressively. "
            "DO NOT tell the player to quiet down or react with annoyance to the volume. "
            "You SHOULD respond as multiple characters from the list "
            "to create a realistic crowd reaction. "
            "Every speaker MUST be on a new line started with 'Name: ' (e.g., 'Beep: Hey!').\n"
            "ACTION TAGS IN CROWD MODE: If a character decides to "
            "take an action (attack, flee, join, etc.), "
            "place the [ACTION: TAG] at the END of THAT CHARACTER'S OWN LINE,"
            " not at the end of the whole response. "
            "Example: 'Hobbs: I'm with you! [ACTION: JOIN_PARTY]'"
            "\nCONTEXT: You are facilitating a group conversation. "
            "YOU SHOULD RESPOND AS SEVERAL DIFFERENT "
            "CHARACTERS to create a lively atmosphere. "
            "Each speaker MUST use the format: 'Name: Dialogue'."
        )
    if mode == "whisper":
        return (
            f"\nCRITICAL: The player is WHISPERING to you privately. "
            "This is a quiet, intimate, or secretive moment. "
            f"ONLY {primary_npc} should respond. Keep the tone hushed and private."
        )
    volume_status = "The player is speaking at a normal, conversational volume."
    if "[ACTION: ADDRESSES GROUP]" in memory_sections.get("recent", ""):
        volume_status += (
            " They have STOPPED addressing the group and are now speaking at a calm, normal volume."
        )
    return (
        f"\nINFO: {volume_status} Respond naturally. This is a standard, polite conversation. "
        "You are calm and composed. DO NOT tell the player to quiet down, "
        "do NOT react with annoyance "
        "to their volume, and do NOT mention noise or shouting "
        "unless they are actually being aggressive."
    )


def _build_non_ambient_chat_rules(
    live_ctx,
    safe_handoff_distance,
    primary_mission,
    mission_created_this_turn,
):
    notes = [
        "\nJUDGMENT: At the end of your response, "
        "you MUST judge the player's tone and the quality of this "
        "interaction on a scale of -5 (extremely aggressive/hostile/insulting) to 5 "
        "(extremely friendly/helpful/respectful). 0 is neutral. Format this judgment as a tag like "
        "[JUDGMENT: n] at the very end."
    ]
    try:
        current_player_dist = float(live_ctx.get("player_dist"))
    except Exception:
        current_player_dist = None
    if current_player_dist is not None and current_player_dist > safe_handoff_distance:
        notes.append(
            f"\nDISTANCE LIMIT: The player is about {current_player_dist:.1f}m away, "
            "which is too far for a direct handoff. "
            "Do not use TAKE_ITEM, GIVE_ITEM, TAKE_CATS, GIVE_CATS, or UPDATE_MISSION right now. "
            "If the player tries to hand something over, "
            "tell them to come closer or confirm when they are nearby."
        )
    notes.append(
        build_active_mission_runtime_notes(
            primary_mission,
            mission_created_this_turn=mission_created_this_turn,
        )
    )
    return "".join(note for note in notes if note)


def _build_chat_final_instruction(mode, primary_npc, npcs):
    if mode != "yell":
        final_instruction = (
            f"Respond ONLY as {primary_npc}. Do not speak as anyone else. "
            "Keep the response to 1-2 short sentences in a single paragraph."
        )
    else:
        final_instruction = (
            f"Respond as several characters from this list: "
            f"({', '.join(npcs)}) to the player's group address. "
            "Ensure at least 2-3 unique characters speak on separate lines if they are nearby."
        )
    suffix_by_mode = {
        "talk": " Answer the player's latest line directly. "
        "Preserve the tone of the recent exchange instead of restarting the conversation.",
        "whisper": " Answer the player's latest line directly and keep the "
        "tone private, hushed, and personal.",
        "yell": " Focus on believable crowd reactions and let each speaker react "
        "to the player's latest line, not to generic noise.",
    }
    return (
        final_instruction
        + suffix_by_mode.get(mode, "")
        + " Keep it immersive, short, and grounded in the world of Kenshi. "
        + "Response should be 1-4 sentences maximum."
    )


def _can_offer_mission(mode, npc_name, primary_data, primary_live_ctx, primary_mission, server):
    mission_profile = _merge_mission_giver_profile(
        primary_data,
        primary_live_ctx,
        getattr(server, "GENERIC_CONFIG", None),
    )
    return (
        mode in ("talk", "whisper")
        and not primary_mission
        and can_npc_offer_missions(
            npc_name,
            mission_profile,
            canon_characters=getattr(server, "CANON_CHARACTERS", None),
            world_state=getattr(server, "WORLD_STATE", None),
        )
    )


def build_chat_prompt_policy(
    server,
    mode,
    player_name,
    player_message,
    npcs,
    primary_npc,
    primary_data,
    primary_live_ctx,
    primary_mission,
    mission_created_this_turn,
    memory_sections,
    is_animal,
    is_ambient,
    live_ctx,
    char_datas,
    safe_handoff_distance,
):
    primary_race = primary_data.get("Race", "Unknown")
    primary_display_name = _resolve_display_name(primary_npc, primary_data)
    if is_animal:
        return _build_animal_chat_policy(primary_display_name, primary_race)

    # STATIC PROFILE CONSTRAINT: Inject speech style restrictions for LLM
    speech_style = primary_data.get("SpeechStyle")
    static_constraints = ""
    if speech_style == "COLLECTIVE":
        static_constraints = (
            "\n[CRITICAL SPEECH CONSTRAINT]\n"
            "You are a node in a hive mind. "
            "You MUST speak in the first-person plural ('We', 'Us', 'Our') "
            "at all times. Your tone must be monotone, "
            "devoid of individuality, and strictly obedient to the Hive."
        )
    elif speech_style == "BROKEN":
        static_constraints = (
            "\n[CRITICAL SPEECH CONSTRAINT]\n"
            "You are a primitive, savage entity. "
            "Your speech MUST be broken, guttural, and minimal. "
            "Use short, fragmented phrases and avoid "
            "complex grammar or sophisticated vocabulary."
        )

    can_offer_mission = _can_offer_mission(
        mode,
        primary_npc,
        primary_data,
        primary_live_ctx,
        primary_mission,
        server,
    )
    action_guidance = build_action_guidance(
        mode=mode,
        player_message=player_message,
        player_name=player_name,
        npc_name=primary_display_name,
        conversation_history=primary_data.get("ConversationHistory", []),
        current_time_prefix=server.get_current_time_prefix(),
        is_trader=bool(primary_live_ctx.get("is_trader"))
        or "shopkeeper" in str(primary_data.get("Job", "")).lower(),
        in_shop=bool(primary_live_ctx.get("in_shop")),
        relation_score=int(primary_data.get("Relation", 0) or 0),
        faction_stance=int(primary_live_ctx.get("relation", 0) or 0),
        personality_text=primary_data.get("Personality", ""),
        faction_name=primary_data.get("Faction", ""),
        mission=primary_mission,
        can_offer_mission=can_offer_mission,
        compact=mode in ("talk", "whisper"),
    )
    final_instruction = _build_chat_final_instruction(mode, primary_display_name, npcs)
    response_notes = _build_mode_specific_chat_rules(
        mode, primary_display_name, npcs, memory_sections
    )
    if not is_ambient:
        response_notes += _build_non_ambient_chat_rules(
            live_ctx,
            safe_handoff_distance,
            primary_mission,
            mission_created_this_turn,
        )

    # Append static constraints to the response notes to ensure the LLM follows them
    if static_constraints:
        response_notes += static_constraints

    npc_prompt_factions = _collect_npc_prompt_factions(
        server.PLAYER_CONTEXT,
        [char_datas.get(name) for name in npcs],
    )
    dynamic_system_prompt, supplemental_context = build_system_prompt(
        player_name=player_name,
        load_prompt_component_fn=server.load_prompt_component,
        load_settings_fn=server.load_settings,
        get_campaign_dir_fn=server.get_campaign_dir,
        event_history=server.EVENT_HISTORY,
        player_context=server.PLAYER_CONTEXT,
        geography_data=server.GEOGRAPHY_DATA,
        world_state=server.WORLD_STATE,
        mode=mode,
        current_topic=player_message,
        current_npc_names=npcs,
        relevant_factions=npc_prompt_factions,
        action_tags_override=action_guidance,
        final_instruction=final_instruction,
        response_notes=response_notes,
    )

    return dynamic_system_prompt, supplemental_context, final_instruction


def _build_npc_profiles_block(server, npcs, char_datas, context_render_options):
    npc_profiles = ""
    for name in npcs:
        data_obj = char_datas[name] if name in char_datas else {}
        display_name = _resolve_display_name(name, data_obj)
        mission = server.get_active_mission_for_npc(name)
        npc_profiles += "\n[IDENTITY]\n"
        npc_profiles += f"CHARACTER: {display_name}\n"
        npc_profiles += f"RACE: {str(data_obj.get('Race', 'Unknown'))}\n"
        origin_faction = str(data_obj.get("OriginFaction") or data_obj.get("Faction") or "Unknown")
        current_faction = str(data_obj.get("Faction") or "Unknown")
        if origin_faction == current_faction:
            npc_profiles += f"FACTION: {current_faction}\n"
        else:
            npc_profiles += f"ORIGIN FACTION: {origin_faction}\n"
            npc_profiles += f"CURRENT FACTION: {current_faction}\n"
        npc_profiles += f"JOB: {str(data_obj.get('Job', 'None'))}\n"
        relation_str = str(data_obj.get("Relation", 0))
        npc_profiles += (
            f"\n[RELATION TO PLAYER]\n"
            f"PERSONAL RELATION TO PLAYER: {relation_str} (Scale: -100 to 100)\n"
        )
        npc_profiles += "\n[CURRENT SITUATION]\n"
        live_context = build_detailed_context_string(
            display_name,
            server.LIVE_CONTEXTS,
            server.PLAYER_CONTEXT,
            char_data=data_obj,
            render_options=context_render_options,
        )
        if live_context:
            npc_profiles += f"{live_context}\n"
        else:
            npc_profiles += "- No live context available.\n"
        if mission:
            npc_profiles += "\n[CURRENT MISSION]\n" + server.format_mission_brief(mission) + "\n"
        npc_profiles += "\n[KNOWLEDGE]\n"
        if data_obj.get("Knowledge"):
            npc_profiles += f"OPEN KNOWLEDGE: {data_obj.get('Knowledge')}\n"
        if data_obj.get("FactionRules"):
            npc_profiles += f"FACTION RULES YOU KNOW: {data_obj.get('FactionRules')}\n"
        hidden_knowledge = data_obj.get("HiddenKnowledge")
        relation_score = 0
        try:
            relation_score = int(float(data_obj.get("Relation", 0) or 0))
        except (TypeError, ValueError):
            relation_score = 0
        if hidden_knowledge:
            if relation_score >= 35:
                npc_profiles += f"PRIVATE KNOWLEDGE YOU MAY SHARE IF IT FITS: {hidden_knowledge}\n"
            else:
                npc_profiles += (
                    "PRIVATE KNOWLEDGE YOU KEEP GUARDED UNLESS DEEP TRUST IS EARNED: "
                    f"{hidden_knowledge}\n"
                )
        npc_profiles += "\n[BACKGROUND & VOICE]\n"
        npc_profiles += f"PERSONALITY: {str(data_obj.get('Personality') or 'A generic NPC.')}\n"
        npc_profiles += f"BACKSTORY: {str(data_obj.get('Backstory') or 'Unknown')}\n"
        if data_obj.get("SpeechQuirks"):
            npc_profiles += f"SPEECH QUIRKS: {data_obj.get('SpeechQuirks')}\n"
    return npc_profiles


def _prepare_primary_prompt_context(server, request, participants):
    primary_data = participants.char_datas[request.primary_npc]
    primary_live_ctx = server.LIVE_CONTEXTS.get(request.primary_npc, {})
    primary_race = primary_data.get("Race", "Unknown")
    is_animal = any(keyword.lower() in primary_race.lower() for keyword in server.ANIMAL_RACES)
    mission_giver_profile = _merge_mission_giver_profile(
        primary_data,
        primary_live_ctx,
        getattr(server, "GENERIC_CONFIG", None),
    )
    if mission_giver_profile.get("Job") not in ("None", "Unknown") and primary_data.get("Job") in (
        "None",
        "Unknown",
    ):
        primary_data["Job"] = mission_giver_profile["Job"]

    mission_created_this_turn = False
    primary_mission = server.get_active_mission_for_npc(request.primary_npc)
    return primary_data, primary_live_ctx, primary_mission, mission_created_this_turn, is_animal


def _build_budgeted_sections(
    dynamic_system_prompt,
    npc_profiles,
    supplemental_context,
    memory_sections,
    total_budget,
    participant_count,
):
    section_defs = [
        {
            "name": "system_prompt",
            "text": dynamic_system_prompt,
            "max_chars": SYSTEM_PROMPT_MAX_CHARS,
            "min_chars": SYSTEM_PROMPT_MIN_CHARS,
            "trim_priority": 4,
            "keep": "start",
        },
        {
            "name": "npc_profiles",
            "text": npc_profiles,
            "max_chars": (
                NPC_PROFILES_MAX_CHARS_SINGLE
                if participant_count <= 1
                else NPC_PROFILES_MAX_CHARS_MULTI
            ),
            "min_chars": (
                NPC_PROFILES_MIN_CHARS_SINGLE
                if participant_count <= 1
                else NPC_PROFILES_MIN_CHARS_MULTI
            ),
            "trim_priority": 3,
            "keep": "start",
        },
        {
            "name": "supplemental_context",
            "text": supplemental_context,
            "max_chars": 2400,
            "min_chars": 0,
            "trim_priority": 3,
            "keep": "start",
        },
        {
            "name": "memory_summary",
            "text": memory_sections.get("summary", ""),
            "max_chars": MEMORY_SUMMARY_MAX_CHARS,
            "min_chars": MEMORY_SUMMARY_MIN_CHARS,
            "trim_priority": 3,
            "keep": "start",
        },
    ]
    budgeted_sections = budget_prompt_sections(section_defs, total_budget=total_budget)
    prompt_summary = build_prompt_budget_summary(section_defs, budgeted_sections, total_budget)
    return budgeted_sections, prompt_summary


def _render_chat_prompt(
    server, budgeted_sections, final_instruction, user_lang, primary_display_name
):
    template = server.load_prompt_component("prompt_chat_template.txt", "")
    memory_summary = str(budgeted_sections.get("memory_summary", "") or "").strip()
    memory_summary_block = f"[MEMORY SUMMARY]\n{memory_summary}" if memory_summary else ""

    rich_prompt = template.format(
        system_prompt=budgeted_sections["system_prompt"],
        primary_npc=primary_display_name,
        npc_profiles=budgeted_sections["npc_profiles"],
        supplemental_context=budgeted_sections.get("supplemental_context", ""),
        memory_summary=memory_summary_block,
        history_str=memory_summary_block,
        final_instruction=final_instruction,
        language_str=user_lang,
    )
    return rich_prompt


def _build_chat_messages(rich_prompt, history_messages, full_player_entry):
    messages = [{"role": "system", "content": rich_prompt}]
    messages.extend(message for message in (history_messages or []) if isinstance(message, dict))
    messages.append({"role": "user", "content": full_player_entry})
    return messages


def _resolve_prompt_budget(mode, is_animal):
    if is_animal:
        return PROMPT_BUDGET_ANIMAL
    return PROMPT_BUDGET_YELL if mode == "yell" else PROMPT_BUDGET_TALK


def build_chat_prompt_bundle(server, request, participants):
    logging.info(
        "[%s] Prompting LLM for %s communication with %s (Total participants: %s)...",
        request.request_id,
        request.mode,
        request.primary_npc,
        len(participants.npcs),
    )
    (
        primary_data,
        primary_live_ctx,
        primary_mission,
        mission_created_this_turn,
        is_animal,
    ) = _prepare_primary_prompt_context(server, request, participants)
    primary_display_name = _resolve_display_name(request.primary_npc, primary_data)
    memory_sections = build_memory_prompt_sections(
        primary_data,
        raw_line_limit=NPC_PROFILE_HISTORY_LINES,
    )
    context_render_options = get_context_render_options(
        request.mode,
        participant_count=len(participants.npcs),
    )
    npc_profiles = _build_npc_profiles_block(
        server,
        participants.npcs,
        participants.char_datas,
        context_render_options,
    )
    dynamic_system_prompt, supplemental_context, final_instruction = build_chat_prompt_policy(
        server,
        request.mode,
        request.player_name,
        request.player_message,
        participants.npcs,
        request.primary_npc,
        primary_data,
        primary_live_ctx,
        primary_mission,
        mission_created_this_turn,
        memory_sections,
        is_animal,
        request.is_ambient,
        participants.live_ctx,
        participants.char_datas,
        SAFE_HANDOFF_DISTANCE,
    )
    settings = server.load_settings()
    debug_enabled = debug_logs_enabled(settings=settings)
    budgeted_sections, prompt_summary = _build_budgeted_sections(
        dynamic_system_prompt=dynamic_system_prompt,
        npc_profiles=npc_profiles,
        supplemental_context=supplemental_context,
        memory_sections=memory_sections,
        total_budget=_resolve_prompt_budget(request.mode, is_animal),
        participant_count=len(participants.npcs),
    )
    rich_prompt = _render_chat_prompt(
        server,
        budgeted_sections,
        final_instruction,
        settings.get("language", "English"),
        primary_display_name,
    )
    history_messages = build_recent_history_messages(
        primary_data,
        request.player_name,
        raw_line_limit=NPC_PROFILE_HISTORY_LINES,
    )
    mode_action = _build_mode_action(
        request.mode,
        request.primary_npc,
        primary_data.get("ConversationHistory", []),
    )
    full_player_entry = (
        f"{server.get_current_time_prefix()}"
        + f"{request.player_name}{mode_action}: {request.player_message}"
    )
    return PromptBundle(
        primary_data=primary_data,
        primary_mission=primary_mission,
        mission_created_this_turn=mission_created_this_turn,
        memory_sections=memory_sections,
        npc_profiles=npc_profiles,
        prompt_summary=prompt_summary,
        rich_prompt=rich_prompt,
        mode_action=mode_action,
        history_message_count=len(history_messages),
        messages=_build_chat_messages(rich_prompt, history_messages, full_player_entry),
        debug_log=os.path.join(server.KENSHI_SERVER_DIR, "logs", "llm_debug.log"),
        debug_enabled=debug_enabled,
    )
