import logging
import os
from dataclasses import dataclass

from config import CHAT_CONFIG
from services.chat_participant_service import merge_mission_giver_profile
from services.context_render_service import (
    build_detailed_context_string,
    build_memory_prompt_sections,
    get_context_render_options,
)
from services.conversation_support import build_mode_action
from services.debug_log_service import build_prompt_budget_summary, debug_logs_enabled
from services.prompt_service import budget_prompt_sections, build_chat_prompt_policy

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
RECENT_HISTORY_MAX_CHARS = CHAT_CONFIG["recent_history_max_chars"]
RECENT_HISTORY_MIN_CHARS = CHAT_CONFIG["recent_history_min_chars"]


@dataclass
class PromptBundle:
    primary_data: dict
    primary_mission: dict | None
    mission_created_this_turn: bool
    memory_sections: dict[str, str]
    npc_profiles: str
    action_guidance: str
    prompt_summary: str
    rich_prompt: str
    mode_action: str
    messages: list[dict[str, str]]
    debug_log: str
    debug_short_log: str
    debug_enabled: bool


def _build_npc_profiles_block(server, npcs, char_datas, context_render_options):
    npc_profiles = ""
    for name in npcs:
        data_obj = char_datas[name] if name in char_datas else {}
        mission = server.get_active_mission_for_npc(name)
        npc_profiles += f"\nCHARACTER: {name}\n"
        npc_profiles += f"RACE: {str(data_obj.get('Race', 'Unknown'))}\n"
        origin_faction = str(data_obj.get("OriginFaction") or data_obj.get("Faction") or "Unknown")
        current_faction = str(data_obj.get("Faction") or "Unknown")
        if origin_faction == current_faction:
            npc_profiles += f"FACTION: {current_faction}\n"
        else:
            npc_profiles += f"ORIGIN FACTION: {origin_faction}\n"
            npc_profiles += f"CURRENT FACTION: {current_faction}\n"
        npc_profiles += f"JOB: {str(data_obj.get('Job', 'None'))}\n"
        npc_profiles += f"PERSONALITY: {str(data_obj.get('Personality') or 'A generic NPC.')}\n"
        npc_profiles += f"BACKSTORY: {str(data_obj.get('Backstory') or 'Unknown')}\n"
        if data_obj.get("SpeechQuirks"):
            npc_profiles += f"SPEECH QUIRKS: {data_obj.get('SpeechQuirks')}\n"
        if mission:
            npc_profiles += server.format_mission_brief(mission) + "\n"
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
        relation_str = str(data_obj.get("Relation", 0))
        npc_profiles += f"PERSONAL RELATION TO PLAYER: {relation_str} (Scale: -100 to 100)\n"
        live_context = build_detailed_context_string(
            name,
            server.LIVE_CONTEXTS,
            server.PLAYER_CONTEXT,
            char_data=data_obj,
            render_options=context_render_options,
        )
        if live_context:
            npc_profiles += f"{live_context}\n"
    return npc_profiles


def _prepare_primary_prompt_context(server, request, participants):
    primary_data = participants.char_datas[request.primary_npc]
    primary_live_ctx = server.LIVE_CONTEXTS.get(request.primary_npc, {})
    primary_race = primary_data.get("Race", "Unknown")
    is_animal = any(keyword.lower() in primary_race.lower() for keyword in server.ANIMAL_RACES)
    mission_giver_profile = merge_mission_giver_profile(
        primary_data,
        primary_live_ctx,
        getattr(server, "GENERIC_CONFIG", None),
    )
    if mission_giver_profile.get("Job") not in ("None", "Unknown") and primary_data.get("Job") in (
        "None",
        "Unknown",
    ):
        primary_data["Job"] = mission_giver_profile["Job"]

    primary_mission_before = server.get_active_mission_for_npc(request.primary_npc)
    mission_created_this_turn = False
    if not is_animal and not request.is_ambient and request.mode in ("talk", "whisper"):
        auto_mission = server.maybe_create_mission_from_request(
            request.primary_npc,
            mission_giver_profile,
            request.player_message,
            relation_score=int(primary_data.get("Relation", 0) or 0),
            faction_stance=int(primary_live_ctx.get("relation", 0) or 0),
        )
        if auto_mission:
            mission_created_this_turn = primary_mission_before is None
            logging.info(
                "[%s] MISSION: %s mission available -> %s (%s)",
                request.request_id,
                request.primary_npc,
                auto_mission.get("id"),
                auto_mission.get("status"),
            )

    primary_mission = server.get_active_mission_for_npc(request.primary_npc)
    return primary_data, primary_live_ctx, primary_mission, mission_created_this_turn, is_animal


def _build_budgeted_sections(
    dynamic_system_prompt,
    npc_profiles,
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
            "name": "memory_summary",
            "text": memory_sections.get("summary", ""),
            "max_chars": MEMORY_SUMMARY_MAX_CHARS,
            "min_chars": MEMORY_SUMMARY_MIN_CHARS,
            "trim_priority": 3,
            "keep": "start",
        },
        {
            "name": "recent_history",
            "text": memory_sections.get("recent", ""),
            "max_chars": RECENT_HISTORY_MAX_CHARS,
            "min_chars": RECENT_HISTORY_MIN_CHARS,
            "trim_priority": 5,
            "keep": "end",
        },
    ]
    budgeted_sections = budget_prompt_sections(section_defs, total_budget=total_budget)
    prompt_summary = build_prompt_budget_summary(section_defs, budgeted_sections, total_budget)
    return budgeted_sections, prompt_summary


def _render_chat_prompt(server, request, budgeted_sections, final_instruction, user_lang):
    template = server.load_prompt_component(
        "prompt_chat_template.txt",
        """
[Format INSTRUCTION]
{final_instruction}
Keep it immersive, short, and grounded in the world of Kenshi.
You MUST write your final response exclusively in {language_str}.

[SYSTEM CORE]
{system_prompt}

[CURRENT CHARACTER: {primary_npc}]
{npc_profiles}

[CONVERSATION HISTORY]
{history_str}
""",
    )

    rich_prompt = template.format(
        system_prompt=budgeted_sections["system_prompt"],
        primary_npc=request.primary_npc,
        npc_profiles=budgeted_sections["npc_profiles"],
        history_str="\n\n".join(
            block
            for block in [
                budgeted_sections.get("memory_summary", ""),
                budgeted_sections.get("recent_history", ""),
            ]
            if block
        ),
        final_instruction=final_instruction,
        language_str=user_lang,
    )

    action_guidance_block = budgeted_sections.get("action_guidance", "").strip()
    if action_guidance_block:
        marker = "\n[FINAL INSTRUCTION]\n"
        if marker in rich_prompt:
            rich_prompt = rich_prompt.replace(marker, f"\n\n{action_guidance_block}{marker}", 1)
        else:
            rich_prompt = f"{rich_prompt}\n\n{action_guidance_block}"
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
        mission_created_this_turn,
        is_animal,
    ) = _prepare_primary_prompt_context(server, request, participants)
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
    dynamic_system_prompt, final_instruction, action_guidance = build_chat_prompt_policy(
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
        memory_sections=memory_sections,
        total_budget=_resolve_prompt_budget(request.mode, is_animal),
        participant_count=len(participants.npcs),
    )
    rich_prompt = _render_chat_prompt(
        server,
        request,
        budgeted_sections,
        final_instruction,
        settings.get("language", "English"),
    )
    mode_action = build_mode_action(
        request.mode,
        request.primary_npc,
        memory_sections.get("recent", ""),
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
        action_guidance=action_guidance,
        prompt_summary=prompt_summary,
        rich_prompt=rich_prompt,
        mode_action=mode_action,
        messages=[
            {"role": "system", "content": rich_prompt},
            {"role": "user", "content": full_player_entry},
        ],
        debug_log=os.path.join(server.KENSHI_SERVER_DIR, "logs", "llm_debug.log"),
        debug_short_log=os.path.join(server.KENSHI_SERVER_DIR, "logs", "llm_debug_short.log"),
        debug_enabled=debug_enabled,
    )


__all__ = ["build_chat_prompt_bundle"]
