import os

from services.faction_service import get_faction_info
from services.file_service import read_text_lines
from services.lore_geography_service import load_geography_data
from services.mission_catalog_service import normalize_item_name
from services.prompt_action_service import (
    build_action_guidance,
    build_active_mission_runtime_notes,
)
from services.prompt_context_service import (
    _collect_relevant_factions,
    build_geography_intel_block,
    build_location_paragraph,
    build_relevant_events_block,
    build_relevant_faction_lore,
    format_player_inventory,
    format_player_status,
)
from services.world_state_service import build_world_state_prompt_block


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
        "player_bio": load_prompt_component_fn("character_bio.txt", "A mysterious drifter."),
        "player_faction_desc": load_prompt_component_fn("player_faction_description.txt", ""),
        "npc_base": load_prompt_component_fn(
            "npc_base.txt", "You are an NPC in the world of Kenshi. Stay in character."
        ),
        "world_lore": load_prompt_component_fn(
            "world_lore.txt", "The world is a brutal, sword-punk wasteland."
        ),
        "rules": load_prompt_component_fn("response_rules.txt", "Respond naturally to the player."),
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


def _build_language_instruction(settings):
    language = settings.get("language", "English")
    if language and language.lower() != "english":
        return (
            f"\nLANGUAGE: You MUST respond ONLY in {language}. "
            "Do not switch to English under any circumstances.\n"
        )
    return ""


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
        f"PLAYER FACTION ({player_faction}):\n{player_faction_desc}\n"
        if player_faction_desc.strip()
        else ""
    )
    return f"""PLAYER CONTEXT ({player_name}):
CURRENT LOCATION: {location_tag}
RACE: {player_race}
GENDER: {player_gender}
{player_bio}
{faction_block}CRITICAL ROLEPLAY RULE: 
- If the player is heavily armed (swords, crossbows WORN), comment on it if appropriate.
- If they are starving or injured, reflect that in your tone.
You can SEE the player's VISIBLE equipment, but you CANNOT see what is inside their BAG/PACK.
- Do NOT mention or react to items listed under 'CONCEALED' unless the player explicitly grants 
you permission in the dialogue (e.g., 'look in my bag', 'take a look at my loot').
- You MAY use a CONCEALED item for [ACTION: TAKE_ITEM:...] only if the player explicitly offers,
 sells, gifts, or turns in that item, or if you are openly robbing them.

{format_player_status(player_context)}
{player_inventory_block}
"""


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
        world_lore=assets["world_lore"],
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
        normalize_item_name_fn=normalize_item_name,
    )
    system_intro_block = f"""{assets["npc_base"]}

LOCAL CONTEXT:
{location_paragraph}"""
    player_context_block = _build_player_context_block(
        player_name,
        player_context,
        location_tag=location_tag,
        player_bio=assets["player_bio"],
        player_faction_desc=assets["player_faction_desc"],
        player_inventory_block=player_inventory_block,
    )
    prompt = f"""{system_intro_block}

{relevant_faction_block}

{world_state_block}

{geography_block}

{events_block}

{player_context_block}
"""
    if include_prompt_policy:
        prompt += f"""RESPONSE FORMAT RULES:
{assets["rules"]}

{assets["action_tags"]}
{_build_language_instruction(settings)}"""
    return prompt.strip()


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
    return dynamic_system_prompt, final_instruction, ""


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
    player_message,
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
            "Do not use TAKE_ITEM, GIVE_ITEM, TAKE_CATS, or GIVE_CATS right now. "
            "If the player tries to hand something over, "
            "tell them to come closer or confirm when they are nearby."
        )
    notes.append(
        build_active_mission_runtime_notes(
            primary_mission,
            player_message=player_message,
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
        + "Response should be 1-3 sentences maximum."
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
    if is_animal:
        return _build_animal_chat_policy(primary_npc, primary_race)

    action_guidance = build_action_guidance(
        mode,
        player_message=player_message,
        player_name=player_name,
        npc_name=primary_npc,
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
        compact=(mode in ("talk", "whisper")),
    )
    dynamic_system_prompt = build_system_prompt(
        player_name,
        server.load_prompt_component,
        server.load_settings,
        server.get_campaign_dir,
        server.EVENT_HISTORY,
        server.PLAYER_CONTEXT,
        geography_data=server.GEOGRAPHY_DATA,
        world_state=server.WORLD_STATE,
        mode=mode,
        current_topic=player_message,
        current_npc_names=npcs,
        relevant_factions=_collect_relevant_factions(
            server.PLAYER_CONTEXT, [char_datas.get(name) for name in npcs]
        ),
        action_tags_override=action_guidance,
    )
    dynamic_system_prompt += _build_mode_specific_chat_rules(
        mode, primary_npc, npcs, memory_sections
    )
    if not is_ambient:
        dynamic_system_prompt += _build_non_ambient_chat_rules(
            live_ctx,
            safe_handoff_distance,
            primary_mission,
            player_message,
            mission_created_this_turn,
        )
    if len(npcs) > 1 and mode == "yell":
        dynamic_system_prompt += (
            "\nCONTEXT: You are facilitating a group conversation. "
            "YOU SHOULD RESPOND AS SEVERAL DIFFERENT "
            "CHARACTERS to create a lively atmosphere. "
            "Each speaker MUST use the format: 'Name: Dialogue'."
        )
    return (
        dynamic_system_prompt,
        _build_chat_final_instruction(mode, primary_npc, npcs),
        action_guidance,
    )
