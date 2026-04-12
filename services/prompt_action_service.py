from services.action_intent_service import (
    build_action_intent_context,
    extract_recent_direct_conversation,
)
from services.action_registry import get_actions_for_categories

ACTION_GUIDANCE_LINES = {
    "ATTACK": "- [ACTION: ATTACK] only if the conversation turns openly "
    + "violent or combat is beginning now.",
    "JOIN_PARTY": "- [ACTION: JOIN_PARTY] only if you explicitly "
    + "agree to permanently join the player's squad.",
    "FOLLOW_PLAYER": "- [ACTION: FOLLOW_PLAYER] only if you agree "
    + "to accompany the player without fully joining.",
    "LEAVE": "- [ACTION: LEAVE] only if you are dismissing "
    + "yourself or ending a following arrangement.",
    "IDLE": "- [TASK: IDLE] only if you explicitly agree to "
    + "wait, stand by, or do nothing for now.",
    "PATROL_TOWN": "- [ACTION: PATROL_TOWN] only if you are "
    + "explicitly taking up patrol duty in the current town.",
    "MOVE_ON_FREE_WILL": "- [ACTION: MOVE_ON_FREE_WILL] only "
    + "if you are calmly moving on under your own initiative.",
    "MOVE_ON_FREE_WILL_FAST": "- [ACTION: MOVE_ON_FREE_WILL_FAST] "
    + "only if you are urgently running or rushing away.",
    "GO_HOMEBUILDING": "- [ACTION: GO_HOMEBUILDING] only if you "
    + "are returning to your home or assigned building.",
    "TRAVEL_TO_TARGET_TOWN": "- [ACTION: TRAVEL_TO_TARGET_TOWN] "
    + "only if you clearly agree to travel somewhere specific.",
    "JOB_MEDIC": "- [ACTION: JOB_MEDIC] only if you are actively "
    + "agreeing to treat wounds or provide medical aid.",
    "JOB_REPAIR_ROBOT": "- [ACTION: JOB_REPAIR_ROBOT] only if you "
    + "are actively agreeing to repair a robot or skeleton body.",
    "FIND_AND_RESCUE": "- [ACTION: FIND_AND_RESCUE] only if you "
    + "are agreeing to search for and rescue someone.",
    "FREE_PLAYER": "- [ACTION: FREE_PLAYER] or [ACTION: RELEASE_PLAYER] "
    + "only if you are explicitly freeing the player from captivity.",
    "RELEASE_PLAYER": "- [ACTION: FREE_PLAYER] or [ACTION: RELEASE_PLAYER] "
    + "only if you are explicitly freeing the player from captivity.",
    "BREAKOUT_PLAYER": "- [ACTION: BREAKOUT_PLAYER] only "
    + "if you are helping the player escape confinement unlawfully.",
    "RELEASE_PRISONER": "- [ACTION: RELEASE_PRISONER] or [ACTION: BREAKOUT_PRISONER] "
    + "only if you are freeing another captive.",
    "BREAKOUT_PRISONER": "- [ACTION: RELEASE_PRISONER] or [ACTION: BREAKOUT_PRISONER] "
    + "only if you are freeing another captive.",
    "NOTIFY": "- [ACTION: NOTIFY] only if you are explicitly "
    + "warning, informing, or sending word to someone else.",
    "RAID_TOWN": "- [ACTION: RAID_TOWN] only if you are "
    + "explicitly committing to raid a town or settlement.",
    "ATTACK_TOWN": "- [ACTION: ATTACK_TOWN] only if you "
    + "are explicitly ordering or joining a direct town assault.",
    "GIVE_ITEM": "- [ACTION: GIVE_ITEM:Item Name:Count] "
    + "only after you clearly agree to hand over, reward, gift, or sell an item.",
    "TAKE_ITEM": "- [ACTION: TAKE_ITEM:Item Name:Count] "
    + "only if the player explicitly agreed to give or sell the item, "
    + "or if you are openly robbing them.",
    "GIVE_CATS": "- [ACTION: GIVE_CATS:Amount] only when "
    + "you are paying the player after a clear agreement.",
    "TAKE_CATS": "- [ACTION: TAKE_CATS:Amount] only when "
    + "the player explicitly agreed to the price.",
    "DROP_ITEM": "- [ACTION: DROP_ITEM:Item Name] only if "
    + "you are discarding, throwing away, or dropping something on purpose.",
    "SPAWN_ITEM": "- [ACTION: SPAWN_ITEM:Item Name:Count] "
    + "only for explicit quest rewards, gifts, or scripted items you do not physically carry.",
    "GRANT_MISSION": "- [ACTION: GRANT_MISSION] only when "
    + "you are personally offering a concrete mission right now.",
    "UPDATE_MISSION": "- [ACTION: UPDATE_MISSION] only when "
    + "an active mission is being handed in, checked, or advanced right now.",
    "FACTION_RELATIONS": "- [ACTION: FACTION_RELATIONS:Faction:Delta] "
    + "only if the conversation is explicitly about changing faction "
    + "standing, diplomacy, favor, or political consequences.",
    "STAND_AT_SHOPKEEPER_NODE": "- [ACTION: STAND_AT_SHOPKEEPER_NODE] "
    + "only if you are returning to shopkeeper duty.",
}

COMPACT_SIGNAL_KEYS = (
    "trade_intent",
    "is_trader",
    "in_shop",
    "recruit_intent",
    "movement_intent",
    "violent_intent",
    "raid_intent",
    "aid_intent",
    "rescue_intent",
    "diplomacy_intent",
)

INTENT_FLAG_KEYS = (
    "trade_intent",
    "recruit_intent",
    "violent_intent",
    "rescue_intent",
    "aid_intent",
    "movement_intent",
    "raid_intent",
    "notify_intent",
    "diplomacy_intent",
    "theft_intent",
)


def _build_action_catalog_lines(selected_actions, compact=False):
    lines = ["AVAILABLE ACTIONS (optional):"]
    if compact:
        lines.extend(
            [
                "- Use action tags only for concrete acts happening now. "
                + "If nothing actually happens, use no action tag.",
                "- Prefer a single obvious matching tag after clear agreement or a concrete act.",
                "- Do not invent payment, rewards, transfers, or "
                + "movement changes that were not actually agreed or performed.",
            ]
        )
    else:
        lines.extend(
            [
                "- Use action tags only for concrete acts happening now. "
                + "If nothing actually happens, use no action tag.",
                "- You may use multiple action tags at the end of one reply only "
                + "when they describe one coherent, completed interaction.",
                "- Valid chains: agreed sale -> [ACTION: GIVE_ITEM:...] [ACTION: TAKE_CATS:...],"
                + " agreed purchase -> [ACTION: TAKE_ITEM:...] [ACTION: GIVE_CATS:...], "
                + "mission offer -> [ACTION: GRANT_MISSION],"
                + " mission hand-in -> [ACTION: UPDATE_MISSION].",
                "- Do not chain unrelated actions together, and do not invent payment, rewards,"
                + " or transfers that were not agreed or justified by the current situation.",
            ]
        )
    seen = set()
    for canonical in selected_actions:
        if canonical in seen:
            continue
        seen.add(canonical)
        line = ACTION_GUIDANCE_LINES.get(canonical)
        if line:
            lines.append(line)
    return lines


def _build_compact_action_guidance_lines(intent_context, mission=None):
    compact_actions = list(get_actions_for_categories(("basic",)))
    if mission:
        compact_actions.append("UPDATE_MISSION")
    elif intent_context.get("can_offer_mission"):
        compact_actions.append("GRANT_MISSION")

    lines = _build_action_catalog_lines(compact_actions, compact=True)

    lines.extend(
        _build_mission_guidance_lines(
            mission=mission,
            can_offer_mission=bool(intent_context.get("can_offer_mission")),
        )
    )

    if any(intent_context.get(key) for key in COMPACT_SIGNAL_KEYS):
        lines.append(
            "- If the exchange clearly becomes trade, travel, combat, aid, recruitment, "
            "or diplomacy, use only the most obvious matching tags after "
            "clear agreement or a concrete act. It could be one or more ex:"
            " - [ACTION: GIVE_ITEM:...] [ACTION: TAKE_CATS:...] for a sale,"
            " - [ACTION: TAKE_ITEM:...] [ACTION: GIVE_CATS:...] for a purchase,"
            " - [ACTION: TAKE_CATS:...] [ACTION: JOIN_PARTY] for paid recruitment,"
            " - [ACTION: TAKE_CATS:...] [ACTION: FOLLOW_PLAYER] for paid temporary recruitment,"
        )
    return lines


def _build_mission_guidance_lines(
    *,
    mission=None,
    can_offer_mission=False,
    runtime_notes=False,
    mission_created_this_turn=False,
):
    lines = []
    if mission:
        prefix = "MISSION NOTE: " if runtime_notes else ""
        lines.extend(
            [
                prefix + "ACTIVE MISSION: Follow the shown requirements exactly.",
                prefix
                + "Use [ACTION: UPDATE_MISSION] to let the server inspect the "
                + "player's inventory and money and resolve mission progress deterministically.",
                prefix
                + "Do not emit TAKE_ITEM, TAKE_CATS, GIVE_ITEM, "
                + "GIVE_CATS, SPAWN_ITEM, or FACTION_RELATIONS for "
                + "mission hand-ins or mission rewards.",
                prefix
                + "Explain the mission naturally in character, "
                + "but let the server handle the actual mission transfers and rewards.",
            ]
        )
        if runtime_notes and mission_created_this_turn:
            lines.append(
                "NEW MISSION OFFERED THIS TURN: Present this mission clearly in your own voice. "
                "State the listed requirements and reward in character, "
                "but do not alter the required goods, counts, or reward. "
                "Do not emit [ACTION: UPDATE_MISSION] unless you are actually "
                "checking mission progress in this reply."
            )
    elif can_offer_mission:
        lines.append(
            "- If no mission is active and you genuinely "
            "want to offer one, use [ACTION: GRANT_MISSION]."
        )
    return lines


def build_active_mission_runtime_notes(mission, mission_created_this_turn=False):
    if not mission:
        return ""

    notes = [
        "MISSION STATE IS AUTHORITATIVE: If a current mission is shown in the character profile,"
        " you must follow those requirements exactly. "
        "When mission progress should be checked, emit [ACTION: UPDATE_MISSION] and "
        "let the server resolve the real transfer and reward actions. "
        "Do not invent extra requirements, and do not claim the mission is "
        "complete unless the provided mission state supports it."
    ]
    notes.extend(
        _build_mission_guidance_lines(
            mission=mission,
            runtime_notes=True,
            mission_created_this_turn=mission_created_this_turn,
        )
    )
    return "".join(f"\n{note}" for note in notes)


def _resolve_recent_conversation_lines(
    conversation_history,
    recent_conversation_lines,
    *,
    player_name="",
    npc_name="",
    current_time_prefix="",
):
    recent_lines = list(recent_conversation_lines or [])
    if recent_lines or not (
        conversation_history and player_name and npc_name and current_time_prefix
    ):
        return recent_lines
    return extract_recent_direct_conversation(
        conversation_history,
        player_name=player_name,
        npc_name=npc_name,
        current_time_prefix=current_time_prefix,
    )


def _intent_flags_present(intent_context):
    return any(intent_context.get(key) for key in INTENT_FLAG_KEYS)


def _extend_full_action_guidance(lines, intent_context, mission=None):
    if any(intent_context["recent_conversation_lines"]):
        lines.append(
            "- Recent direct agreements or requests from the last few "
            + "in-game hours matter more than stale old conversation."
        )
    if (
        any(intent_context.get(key) for key in ("trade_intent", "aid_intent", "theft_intent"))
        or mission
    ):
        lines.extend(
            [
                "- Transaction and transfer tags must follow a clear spoken agreement, "
                + "robbery, or another concrete act happening now.",
                "- You may take items from CONCEALED inventory only when "
                + "the player explicitly offers, sells, gifts, or turns "
                + "in those items, or when you are openly robbing them.",
            ]
        )
    if intent_context["recruit_intent"] or intent_context["movement_intent"]:
        lines.append(
            "- Joining, following, waiting, patrolling, or travel tags should"
            + " only appear after you clearly commit to that change in behavior."
        )
    if intent_context["rescue_intent"] or intent_context["aid_intent"]:
        lines.append(
            "- Rescue, medic, repair, and prisoner-release tags should only "
            + "appear when you are genuinely taking responsibility for that help."
        )
    if intent_context["notify_intent"]:
        lines.append(
            "- Use [ACTION: NOTIFY] for warnings or messages,"
            + " not as a substitute for normal dialogue."
        )
    if intent_context["raid_intent"] or intent_context["violent_intent"]:
        lines.append(
            "- Town-scale violence tags are for deliberate assaults,"
            + " not ordinary threats or insults."
        )
    if intent_context["diplomacy_intent"]:
        lines.append(
            "- Use faction-relation changes sparingly and only when"
            + " the interaction truly affects standing, loyalty, or political consequences."
        )
    if intent_context["generous"]:
        lines.append(
            "- Gifts, discounts, healing help, and free aid are"
            + " plausible if you personally trust the player or are genuinely compassionate."
        )
    if intent_context["guarded"]:
        lines.append(
            "- If you are suspicious, hostile, or not close to the player,"
            + " avoid freebies and prefer payment, refusal, or distance."
        )
    if mission:
        lines.extend(_build_mission_guidance_lines(mission=mission))
    if intent_context["faction_name"]:
        lines.append(
            f"- Let faction loyalty and obligations to {intent_context['faction_name']} shape"
            + " whether you help, join, refuse, or demand payment."
        )
    if not _intent_flags_present(intent_context):
        lines.append(
            "- For ordinary conversation, prefer no action tag unless"
            + " something concrete is actually happening."
        )
    return lines


def build_action_guidance(
    mode,
    player_message="",
    player_name="",
    npc_name="",
    conversation_history=None,
    current_time_prefix="",
    recent_conversation_lines=None,
    is_trader=False,
    in_shop=False,
    relation_score=0,
    faction_stance=0,
    personality_text="",
    faction_name="",
    mission=None,
    can_offer_mission=False,
    compact=False,
):
    recent_lines = _resolve_recent_conversation_lines(
        conversation_history,
        recent_conversation_lines,
        player_name=player_name,
        npc_name=npc_name,
        current_time_prefix=current_time_prefix,
    )

    intent_context = build_action_intent_context(
        mode=mode,
        player_message=player_message,
        mission=mission,
        recent_conversation_lines=recent_lines,
        relation_score=relation_score,
        faction_stance=faction_stance,
        personality_text=personality_text,
        faction_name=faction_name,
        is_trader=is_trader,
        in_shop=in_shop,
        can_offer_mission=can_offer_mission,
    )
    selected_actions = get_actions_for_categories(intent_context["categories"])

    if compact:
        lines = _build_compact_action_guidance_lines(
            intent_context,
            mission=mission,
        )
    else:
        lines = _extend_full_action_guidance(
            _build_action_catalog_lines(selected_actions),
            intent_context,
            mission=mission,
        )
    return "\n".join(lines)


__all__ = [
    "build_action_guidance",
    "build_active_mission_runtime_notes",
]
