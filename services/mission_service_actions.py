import logging

from config import (
    CHAT_CONFIG,
    MISSION_TRIGGER_ACTIONS,
)
from services.dialogue import format_action_tag, parse_action_tag, resolve_parse_alias
from services.domain_records import normalize_faction_record
from services.file_service import file_transaction
from services.identity_resolver_service import merge_live_context_profile
from services.live_context_service import lookup_live_context
from services.mission_data import load_mission_state, mission_item_family, save_mission_state
from services.mission_service import find_active_mission, grant_mission_for_npc
from services.utils import (
    dedupe_actions,
    extract_day_value,
    is_within_distance,
)
from services.world_places import load_faction_state, save_faction_state

MISSION_TYPE_ITEMS = "items"
MISSION_TYPE_CATS = "cats"
MISSION_STATUS_ACTIVE = "active"
MISSION_STATUS_COMPLETED = "completed"
MISSION_STATUS_CANCELLED = "cancelled"


SAFE_HANDOFF_DISTANCE = CHAT_CONFIG["safe_handoff_distance"]
STRING_OF_CATS_ITEM = "String of Cats"
STRING_OF_CATS_VALUE = 10


def mission_completed(mission):
    item_done = all(
        int(entry.get("delivered", 0) or 0) >= int(entry.get("required", 0) or 0)
        for entry in mission.get("requested_items", [])
    )
    cats_done = int(mission.get("paid_cats", 0) or 0) >= int(mission.get("requested_cats", 0) or 0)
    return item_done and cats_done


def clamp_relation(current, delta):
    return max(-100, min(100, int(current or 0) + int(delta or 0)))


def ensure_faction_entry(faction_state, faction_name):
    factions = faction_state.setdefault("factions", {})
    entry = factions.get(faction_name or "Unknown")
    entry = normalize_faction_record(entry, name=faction_name or "Unknown").to_dict()
    factions[faction_name or "Unknown"] = entry
    return entry


def _resolve_action_state(actions):
    filtered_actions = []
    action_keywords = set()
    for action in dedupe_actions(actions):
        keyword, _args = parse_action_tag(action)
        canonical = resolve_parse_alias(keyword) or keyword
        action_keywords.add(canonical)
        if canonical not in MISSION_TRIGGER_ACTIONS:
            filtered_actions.append(action)
    return filtered_actions, action_keywords


def _take_requested_items(mission, player_context):
    progress_actions = []
    progress_rows = []
    inventory = (player_context or {}).get("inventory", []) or []
    # One working allocation for the whole update: each objective spends from
    # what earlier objectives left, so one stack can never satisfy two goals.
    stock = []
    takes = {}
    for item in inventory:
        item_name = str((item or {}).get("name", "")).strip()
        count = max(0, int((item or {}).get("count", 0) or 0))
        if item_name and count > 0:
            stock.append([item_name, count])

    for objective in mission.get("requested_items", []) or []:
        required = max(0, int(objective.get("required", 0) or 0))
        delivered = max(0, int(objective.get("delivered", 0) or 0))
        remaining = max(0, required - delivered)
        if remaining <= 0:
            continue

        taken_total = 0
        for entry in stock:
            item_name, available = entry
            if not item_name or mission_item_family(item_name) != mission_item_family(
                objective.get("name", "")
            ):
                continue
            take_count = min(remaining - taken_total, available)
            if take_count <= 0:
                continue
            takes[item_name] = takes.get(item_name, 0) + take_count
            progress_rows.append(
                {
                    "kind": "objective_item",
                    "item": item_name,
                    "planned": take_count,
                    "confirmed": take_count,
                }
            )
            entry[1] = available - take_count
            taken_total += take_count
            if taken_total >= remaining:
                break

        if taken_total > 0:
            objective["delivered"] = delivered + taken_total

    # One transfer command per item name with the aggregated quantity: emitting
    # one action per allocation lets later exact-string deduplication collapse
    # two real units into one transfer while the mission credits both.
    for item_name, take_count in takes.items():
        progress_actions.append(format_action_tag("TAKE_ITEM", f"{item_name}:{take_count}"))

    return progress_actions, progress_rows


def _take_requested_cats(mission, player_context):
    requested = max(0, int(mission.get("requested_cats", 0) or 0))
    paid = max(0, int(mission.get("paid_cats", 0) or 0))
    remaining = max(0, requested - paid)
    if remaining <= 0:
        return [], [], 0

    player_money = max(0, int((player_context or {}).get("money", 0) or 0))
    final_amount = min(remaining, player_money)
    if final_amount <= 0:
        return [], [], 0

    mission["paid_cats"] = paid + final_amount
    actions = [format_action_tag("TAKE_CATS", str(final_amount))]
    spawn_count = final_amount // STRING_OF_CATS_VALUE
    if spawn_count > 0:
        actions.append(format_action_tag("SPAWN_ITEM", f"{STRING_OF_CATS_ITEM}:{spawn_count}"))
    rows = [{"kind": "objective_cats", "planned": final_amount, "confirmed": final_amount}]
    return actions, rows, final_amount


def _emit_reward_actions(mission, primary_data, faction_state):
    reward_actions = []
    reward_rows = []
    rewards = (mission or {}).get("rewards", {}) or {}

    cats = max(0, int(rewards.get("cats", 0) or 0))
    if cats > 0:
        reward_actions.append(format_action_tag("GIVE_CATS", str(cats)))
        reward_rows.append({"kind": "reward_cats", "planned": cats, "confirmed": cats})

    for reward_item in rewards.get("items", []) or []:
        name = str(reward_item.get("name", "")).strip()
        if not name:
            continue
        count = max(1, int(reward_item.get("count", 1) or 1))
        reward_actions.append(format_action_tag("GIVE_ITEM", f"{name}:{count}"))
        reward_rows.append(
            {"kind": "reward_item", "item": name, "planned": count, "confirmed": count}
        )

    personal_delta = int(rewards.get("personal_relation", 0) or 0)
    if personal_delta and isinstance(primary_data, dict):
        current_relation = int(primary_data.get("Relation", 0) or 0)
        primary_data["Relation"] = clamp_relation(current_relation, personal_delta)
        reward_rows.append(
            {
                "kind": "reward_personal",
                "item": mission.get("giver_name", ""),
                "planned": personal_delta,
                "confirmed": personal_delta,
            }
        )

    faction_delta = int(rewards.get("faction_relation", 0) or 0)
    giver_faction = mission.get("giver_faction", "Unknown")
    if faction_delta and giver_faction not in ("", "Unknown", "None", "Nameless"):
        faction_entry = ensure_faction_entry(faction_state, giver_faction)
        faction_entry["player_favor"] = (
            int(faction_entry.get("player_favor", 0) or 0) + faction_delta
        )
        flag = f"mission_reward:{mission.get('id')}"
        if flag not in faction_entry["favor_flags"]:
            faction_entry["favor_flags"].append(flag)
        reward_actions.append(
            format_action_tag("FACTION_RELATIONS", f"{giver_faction}:{faction_delta}")
        )
        reward_rows.append(
            {
                "kind": "reward_faction",
                "item": giver_faction,
                "planned": faction_delta,
                "confirmed": faction_delta,
            }
        )

    mission["reward_claimed"] = True
    return dedupe_actions(reward_actions), reward_rows, personal_delta, faction_delta


def _build_result(
    mission,
    *,
    granted=False,
    rewards_granted=False,
    confirmed_rows=None,
    personal_delta=None,
    faction_delta=None,
):
    result = {
        "mission_id": mission.get("id"),
        "status": mission.get("status"),
        "completed": mission.get("status") == "completed",
        "granted": bool(granted),
        "rewards_granted": rewards_granted,
        "confirmed_rows": confirmed_rows or [],
    }
    if personal_delta:
        result["personal_relation_delta"] = personal_delta
    if faction_delta:
        result["faction_relation_delta"] = faction_delta
    return result


def _can_transfer_now(primary_npc, live_contexts, npc_id=None):
    live_ctx = lookup_live_context(live_contexts or {}, primary_npc, id=npc_id)
    try:
        player_dist = float(live_ctx.get("player_dist"))
    except Exception:
        return True
    return is_within_distance(player_dist, SAFE_HANDOFF_DISTANCE)


def _update_mission_notes(mission, progress_made):
    if progress_made and mission.get("status") != "completed":
        mission.setdefault("notes", []).append("Mission progress updated.")
    if mission.get("status") == "completed":
        notes = mission.setdefault("notes", [])
        if "Mission completed." not in notes:
            notes.append("Mission completed.")


def _record_mission_event(record_event_fn, mission, actor, player_context, request_id, verb):
    if callable(record_event_fn):
        record_event_fn(
            "MISSION",
            actor,
            (player_context or {}).get("name", "Player"),
            f"{verb} mission '{mission.get('title', mission.get('id', 'Unknown'))}'",
            actor_faction=mission.get("giver_faction", "None"),
            target_faction=(player_context or {}).get("faction", "None"),
            request_id=request_id,
        )


def _grant_requested_mission(
    get_campaign_dir,
    primary_npc,
    primary_data,
    player_context,
    canon_characters,
    live_contexts,
    record_event_fn,
    request_id,
    mission,
):
    granted = grant_mission_for_npc(
        get_campaign_dir,
        primary_npc,
        merge_live_context_profile(
            {"Name": primary_npc, **(primary_data or {})},
            lookup_live_context(live_contexts or {}, primary_npc, id=primary_data.get("ID")),
        ),
        player_context=player_context,
        canon_characters=canon_characters,
        world_state=None,
    )
    if granted and not mission:
        _record_mission_event(
            record_event_fn, granted, primary_npc, player_context, request_id, "Granted"
        )
    return granted


def _apply_mission_progress(mission, player_context, primary_data, faction_state):
    progress_actions, progress_rows = _take_requested_items(mission, player_context)
    cats_actions, cats_rows, cats_taken = _take_requested_cats(mission, player_context)
    progress_actions.extend(cats_actions)
    progress_rows.extend(cats_rows)
    progress_made = bool(progress_actions)

    reward_actions = []
    reward_rows = []
    personal_delta = None
    faction_delta = None
    rewards_granted = False
    if progress_made:
        mission["updated_day"] = extract_day_value(player_context)
        mission["status"] = "completed" if mission_completed(mission) else "active"
        if mission["status"] == "completed":
            mission["completed_day"] = extract_day_value(player_context)

    if mission.get("status") == "completed":
        reward_actions, reward_rows, personal_delta, faction_delta = _emit_reward_actions(
            mission, primary_data, faction_state
        )
        rewards_granted = bool(reward_actions or reward_rows)

    return {
        "progress_actions": progress_actions,
        "progress_rows": progress_rows,
        "progress_made": progress_made,
        "reward_actions": reward_actions,
        "reward_rows": reward_rows,
        "rewards_granted": rewards_granted,
        "personal_delta": personal_delta,
        "faction_delta": faction_delta,
        "cats_taken": cats_taken,
    }


@file_transaction
def apply_mission_actions(
    get_campaign_dir,
    primary_npc,
    primary_data,
    actions,
    player_context,
    player_message=None,
    canon_characters=None,
    record_event_fn=None,
    get_current_time_prefix=None,
    live_contexts=None,
    request_id=None,
):
    del get_current_time_prefix, player_message
    filtered_actions, action_keywords = _resolve_action_state(actions)
    mission_state = load_mission_state(get_campaign_dir)
    mission = find_active_mission(mission_state, primary_npc, primary_data.get("ID"))
    has_grant = "GRANT_MISSION" in action_keywords
    has_update = "UPDATE_MISSION" in action_keywords

    if has_grant:
        granted = _grant_requested_mission(
            get_campaign_dir,
            primary_npc,
            primary_data,
            player_context,
            canon_characters,
            live_contexts,
            record_event_fn,
            request_id,
            mission,
        )
        if granted:
            return filtered_actions, _build_result(granted, granted=not bool(mission))
        return filtered_actions, None

    if not mission or not has_update:
        return filtered_actions, None

    if not _can_transfer_now(primary_npc, live_contexts, primary_data.get("ID")):
        logging.info(
            "[%s] MISSION: %s mission update ignored because player is outside handoff range",
            request_id,
            primary_npc,
        )
        return filtered_actions, None

    faction_state = load_faction_state(get_campaign_dir)
    result_state = _apply_mission_progress(mission, player_context, primary_data, faction_state)

    if result_state["progress_made"]:
        _record_mission_event(
            record_event_fn,
            mission,
            mission.get("giver_name", ""),
            player_context,
            request_id,
            "Updated",
        )

    if not result_state["progress_made"] and not result_state["rewards_granted"]:
        return filtered_actions, None

    _update_mission_notes(mission, result_state["progress_made"])
    save_mission_state(get_campaign_dir, mission_state, player_context)
    save_faction_state(get_campaign_dir, faction_state)

    final_actions = dedupe_actions(
        filtered_actions + result_state["progress_actions"] + result_state["reward_actions"]
    )
    result = _build_result(
        mission,
        rewards_granted=result_state["rewards_granted"],
        confirmed_rows=result_state["progress_rows"] + result_state["reward_rows"],
        personal_delta=result_state["personal_delta"],
        faction_delta=result_state["faction_delta"],
    )

    if result_state["cats_taken"] > 0:
        logging.info(
            "[%s] MISSION: %s accepted %s cats via action-driven mission update",
            request_id,
            primary_npc,
            result_state["cats_taken"],
        )
    return final_actions, result
