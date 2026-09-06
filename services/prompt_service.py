import logging
import os
from dataclasses import dataclass

from config import CHAT_CONFIG
from services.chat_history_service import (
    build_memory_prompt_sections,
    build_recent_history_messages,
)
from services.context_render_service import (
    build_detailed_context_string,
    build_relevant_events_block,
    format_player_inventory,
    format_player_status,
    get_context_render_options,
)
from services.file_service import read_text_file, read_text_lines
from services.identity_resolver_service import merge_live_context_profile
from services.live_context_service import lookup_live_context
from services.llm_service import debug_logs_enabled
from services.lore_knowledge_service import build_faction_lore_summary
from services.mission_service import can_npc_offer_missions
from services.prompt_policy import (
    SPEECH_STYLE_CONSTRAINTS,
    _build_animal_chat_policy,
    _build_chat_final_instruction,
    _build_chat_messages,
    _build_mode_specific_chat_rules,
    _build_non_ambient_chat_rules,
    budget_prompt_sections,
    build_action_guidance,
    build_prompt_budget_summary,
)
from services.utils import extract_environment_fields, normalize_key
from services.world_places import (
    build_geography_intel_block,
    build_location_paragraph,
    build_relevant_faction_lore,
    collect_relevant_factions,
    get_faction_info,
    load_geography_data,
)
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
    rich_prompt: str
    mode_action: str
    messages: list[dict[str, str]]
    debug_log: str
    debug_enabled: bool


def _resolve_display_name(raw_name, data_obj):
    return str((data_obj or {}).get("Name") or raw_name or "").strip() or str(raw_name or "")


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
    town, biome = extract_environment_fields(player_context)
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


def _retitle_block(block, title):
    text = str(block or "").strip()
    if not text:
        return ""
    _, _, remainder = text.partition("\n")
    body = remainder if remainder else text
    return f"[{title}]\n{body.strip()}"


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
        include_action_tags and mode != "ambient",
        action_tags_override=action_tags_override,
    )
    settings = load_settings_fn()
    ge_count = settings.get("global_events_count", 5)
    mode = (mode or "talk").lower()
    geography_data = geography_data or load_geography_data()
    events_list = _build_events_list(event_history, get_campaign_dir_fn, ge_count)
    player_faction = player_context.get("faction", "Nameless") if player_context else "Nameless"
    town, biome = extract_environment_fields(player_context)
    events_block = build_relevant_events_block(
        events_list,
        mode,
        current_topic=current_topic,
        npc_names=current_npc_names,
        relevant_factions=relevant_factions,
        player_faction=player_faction,
        location_terms=[town, biome],
    )
    relevant_faction_block = build_relevant_faction_lore(
        relevant_factions or [],
        player_faction_desc=assets["player_faction_desc"],
        get_faction_info_fn=get_faction_info_fn,
        build_summary_fn=build_faction_lore_summary,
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
        prompt_parts.append("\n\n".join(part for part in response_parts if part))
    if relevant_faction_block:
        prompt_parts.append(_retitle_block(relevant_faction_block, "NPC FACTION LORE"))
    if world_state_block:
        prompt_parts.append(_retitle_block(world_state_block, "NPC FACTION WORLD STATE"))

    prompt_parts.append(f"[LOCAL CONTEXT]\n{location_paragraph}")
    prompt_parts.append(f"[PLAYER CONTEXT]\n{player_context_block.strip()}")
    supplemental_bottom = "\n\n".join(
        block
        for block in (
            _retitle_block(geography_block, "SETTLEMENT INTEL"),
            _retitle_block(events_block, "WORLD RUMORS"),
        )
        if block
    )
    return "\n\n".join(part for part in prompt_parts if part).strip(), supplemental_bottom


def _can_offer_mission(mode, npc_name, primary_data, primary_live_ctx, primary_mission, server):
    mission_profile = merge_live_context_profile(
        primary_data,
        primary_live_ctx,
        generic_config=getattr(server, "GENERIC_CONFIG", None),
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
    request,
    participants,
    primary_data,
    primary_live_ctx,
    primary_mission,
    memory_sections,
    is_animal,
):
    primary_race = primary_data.get("Race", "Unknown")
    primary_display_name = _resolve_display_name(request.primary_npc, primary_data)
    if is_animal:
        return _build_animal_chat_policy(primary_display_name, primary_race)

    static_constraints = SPEECH_STYLE_CONSTRAINTS.get(primary_data.get("SpeechStyle"), "")

    can_offer_mission = _can_offer_mission(
        request.mode,
        request.primary_npc,
        primary_data,
        primary_live_ctx,
        primary_mission,
        server,
    )
    action_guidance = build_action_guidance(
        "ambient" if request.is_ambient else request.mode,
        mission=primary_mission,
        can_offer_mission=can_offer_mission,
    )
    final_instruction = _build_chat_final_instruction(
        request.mode, primary_display_name, participants.npcs
    )
    response_notes = _build_mode_specific_chat_rules(
        request.mode, primary_display_name, participants.npcs, memory_sections
    )
    if not request.is_ambient:
        response_notes += _build_non_ambient_chat_rules(
            participants.live_ctx,
            SAFE_HANDOFF_DISTANCE,
            primary_mission,
        )

    if static_constraints:
        response_notes += static_constraints

    npc_prompt_factions = collect_relevant_factions(
        server.PLAYER_CONTEXT,
        [participants.char_datas.get(name) for name in participants.npcs],
        include_player=False,
    )
    dynamic_system_prompt, supplemental_context = build_system_prompt(
        player_name=request.player_name,
        load_prompt_component_fn=server.load_prompt_component,
        load_settings_fn=server.load_settings,
        get_campaign_dir_fn=server.get_campaign_dir,
        event_history=server.EVENT_HISTORY,
        player_context=server.PLAYER_CONTEXT,
        geography_data=server.GEOGRAPHY_DATA,
        world_state=server.WORLD_STATE,
        mode=request.mode,
        current_topic=request.player_message,
        current_npc_names=participants.npcs,
        relevant_factions=npc_prompt_factions,
        action_tags_override=action_guidance,
        final_instruction=final_instruction,
        response_notes=response_notes,
    )

    return dynamic_system_prompt, supplemental_context, final_instruction


def _build_npc_profiles_block(server, npcs, char_datas, context_render_options):
    blocks = []
    for key in npcs:
        data = char_datas.get(key, {})
        name = _resolve_display_name(key, data)
        speaker = key if "|" in key else name
        lines = ["[IDENTITY]", f"CHARACTER: {speaker}"]
        for label, field in (
            ("RACE", "Race"),
            ("FACTION", "Faction"),
            ("JOB", "Job"),
            ("PERSONALITY", "Personality"),
            ("BACKSTORY", "Backstory"),
            ("SPEECH QUIRKS", "SpeechQuirks"),
        ):
            if data.get(field):
                lines.append(f"{label}: {data[field]}")
        lines.append(f"PERSONAL RELATION TO PLAYER: {data.get('Relation', 0)} (-100 to 100)")
        if data.get("OriginFaction") and data.get("OriginFaction") != data.get("Faction"):
            lines.append(f"ORIGIN FACTION: {data['OriginFaction']}")
        lines.append(
            build_detailed_context_string(
                key,
                server.LIVE_CONTEXTS,
                server.PLAYER_CONTEXT,
                char_data=data,
                render_options=context_render_options,
            )
        )
        mission = server.get_active_mission_for_npc(
            f"{key.partition('|')[0]}|{data.get('ID', key)}"
        )
        if mission:
            lines.append(server.format_mission_brief(mission))
        for label, field in (
            ("OPEN KNOWLEDGE", "Knowledge"),
            ("FACTION RULES", "FactionRules"),
            ("PRIVATE KNOWLEDGE", "HiddenKnowledge"),
        ):
            if data.get(field):
                lines.append(f"{label}: {data[field]}")
        blocks.append("\n".join(line for line in lines if line))
    return "\n\n".join(blocks)


def _prepare_primary_prompt_context(server, request, participants):
    primary_data = participants.char_datas[request.primary_npc]
    primary_live_ctx = lookup_live_context(
        server.LIVE_CONTEXTS, request.primary_npc, id=primary_data.get("ID")
    )
    primary_race = primary_data.get("Race", "Unknown")
    is_animal = any(keyword.lower() in primary_race.lower() for keyword in server.ANIMAL_RACES)
    mission_giver_profile = merge_live_context_profile(
        primary_data,
        primary_live_ctx,
        generic_config=getattr(server, "GENERIC_CONFIG", None),
    )
    if mission_giver_profile.get("Job") not in ("None", "Unknown") and primary_data.get("Job") in (
        "None",
        "Unknown",
    ):
        primary_data["Job"] = mission_giver_profile["Job"]

    primary_mission = server.get_active_mission_for_npc(
        f"{request.primary_npc.partition('|')[0]}|{primary_data.get('ID', '')}"
    )
    return primary_data, primary_live_ctx, primary_mission, is_animal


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
            "name": name,
            "text": text,
            "max_chars": maximum,
            "min_chars": minimum,
            "trim_priority": priority,
            "keep": "start",
        }
        for name, text, maximum, minimum, priority in (
            (
                "system_prompt",
                dynamic_system_prompt,
                SYSTEM_PROMPT_MAX_CHARS,
                SYSTEM_PROMPT_MIN_CHARS,
                2,
            ),
            (
                "npc_profiles",
                npc_profiles,
                NPC_PROFILES_MAX_CHARS_SINGLE
                if participant_count <= 1
                else NPC_PROFILES_MAX_CHARS_MULTI,
                NPC_PROFILES_MIN_CHARS_SINGLE,
                1,
            ),
            ("supplemental_context", supplemental_context, 2400, 0, 4),
            ("memory_summary", memory_sections.get("summary", ""), MEMORY_SUMMARY_MAX_CHARS, 0, 3),
        )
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
        request,
        participants,
        primary_data,
        primary_live_ctx,
        primary_mission,
        memory_sections,
        is_animal,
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
        primary_npc=(request.primary_npc, primary_display_name),
        mode=request.mode,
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
    messages = _build_chat_messages(rich_prompt, history_messages, full_player_entry)
    return PromptBundle(
        primary_data=primary_data,
        rich_prompt=messages[0]["content"],
        mode_action=mode_action,
        messages=messages,
        debug_log=os.path.join(server.KENSHI_SERVER_DIR, "logs", "llm_debug.log"),
        debug_enabled=debug_enabled,
    )
