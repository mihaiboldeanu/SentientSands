import logging
import re

from services.action_registry import dedupe_actions, format_action_tag, parse_action_tag
from services.mission_catalog_service import mission_item_family
from services.mission_rules import (
    _mission_is_unresolved,
    _mission_selection_key,
    current_day,
)
from services.mission_runtime_common import clamp_relation
from services.mission_runtime_transfer_service import (
    append_pending_cats_transfer,
    append_pending_item_transfer,
    build_item_transfer_rows,
)
from services.mission_runtime_transfer_service import (
    reconcile_pending_mission_transfers as _real_reconcile_pending_transfers,
)
from services.mission_store import (
    load_faction_state,
    load_mission_state,
    save_faction_state,
    save_mission_state,
)

STRING_OF_CATS_ITEM = "String of Cats"
STRING_OF_CATS_VALUE = 10
MISSION_TRIGGER_ACTIONS = {
    "MISSION_UPDATE",
    "TAKE_ITEM",
    "TAKE_CATS",
    "GIVE_ITEM",
    "GIVE_CATS",
    "FACTION_RELATIONS",
}


def apply_mission_personal_relation(
    get_character_data_fn,
    save_character_data_fn,
    live_contexts,
    giver_name,
    giver_storage_id,
    delta,
    generic_config=None,
    mission=None,
):
    del generic_config, mission
    if not delta:
        return None

    live_ctx = _lookup_live_context(live_contexts or {}, giver_name)
    storage_id = giver_storage_id or giver_name
    char_data = get_character_data_fn(giver_name, live_ctx, char_id=storage_id, skip_generate=True)
    if not isinstance(char_data, dict):
        return None

    try:
        current_relation = int(char_data.get("Relation", 0) or 0)
    except Exception:
        current_relation = 0
    new_relation = clamp_relation(current_relation, delta)
    char_data["Relation"] = new_relation
    save_character_data_fn(storage_id, char_data)

    if isinstance(live_contexts, dict) and giver_name in live_contexts:
        live_contexts[giver_name]["personal_relation"] = new_relation
    return {"old": current_relation, "new": new_relation}


def reconcile_pending_mission_transfers(
    get_campaign_dir,
    player_context,
    live_contexts=None,
    canon_characters=None,
    apply_personal_relation_fn=None,
):
    return _real_reconcile_pending_transfers(
        get_campaign_dir,
        player_context,
        live_contexts=live_contexts,
        canon_characters=canon_characters,
        apply_personal_relation_fn=apply_personal_relation_fn,
    )


def _find_active_mission(mission_state, primary_npc):
    npc_key = str(primary_npc or "").strip().lower()
    candidates = []
    for mission in mission_state.get("missions", []):
        if mission.get("giver_name", "").strip().lower() != npc_key:
            continue
        if _mission_is_unresolved(mission):
            candidates.append(mission)
    if not candidates:
        return None
    candidates.sort(key=_mission_selection_key)
    return candidates[0]


def _lookup_live_context(live_contexts, giver_name):
    if not isinstance(live_contexts, dict) or not giver_name:
        return {}
    direct = live_contexts.get(giver_name)
    if isinstance(direct, dict):
        return direct
    giver_key = str(giver_name).strip().lower()
    for key, value in live_contexts.items():
        clean = str(key or "").split("|")[0].strip().lower()
        if clean == giver_key and isinstance(value, dict):
            return value
    return {}


def _parse_item_args(args):
    if not args:
        return "", 1
    parts = [part.strip() for part in str(args or "").split(":")]
    if len(parts) >= 2 and re.fullmatch(r"-?\d+", parts[-1]):
        return ":".join(parts[:-1]).strip(), max(1, int(parts[-1]))
    return str(args or "").strip(), 1


def _parse_numeric_arg(args):
    matches = re.findall(r"-?\d+", str(args or ""))
    return max(0, int(matches[0])) if matches else 0


def _item_matches_objective(item_name, objective_name):
    return mission_item_family(item_name) == mission_item_family(objective_name)


def _reward_item_matches(item_name, reward_items):
    wanted = mission_item_family(item_name)
    return any(mission_item_family(entry.get("name", "")) == wanted for entry in reward_items or [])


def _action_targets_active_mission(action, mission):
    keyword, args = parse_action_tag(action)
    if keyword == "MISSION_UPDATE":
        return True
    if keyword == "TAKE_ITEM":
        item_name, _count = _parse_item_args(args)
        return any(
            _item_matches_objective(item_name, entry.get("name", ""))
            for entry in mission.get("requested_items", []) or []
        )
    if keyword == "GIVE_ITEM":
        item_name, _count = _parse_item_args(args)
        if any(
            _item_matches_objective(item_name, entry.get("name", ""))
            for entry in mission.get("requested_items", []) or []
        ):
            return True
        return _reward_item_matches(item_name, (mission.get("rewards", {}) or {}).get("items", []))
    if keyword == "TAKE_CATS":
        return int(mission.get("requested_cats", 0) or 0) > 0 and _parse_numeric_arg(args) >= 0
    if keyword == "GIVE_CATS":
        return int((mission.get("rewards", {}) or {}).get("cats", 0) or 0) > 0
    if keyword == "FACTION_RELATIONS":
        faction_name = str(mission.get("giver_faction", "") or "")
        return faction_name and faction_name in str(args or "")
    return False


def _mission_update_requested(actions, mission):
    for action in actions or []:
        keyword, _args = parse_action_tag(action)
        if keyword not in MISSION_TRIGGER_ACTIONS:
            continue
        if _action_targets_active_mission(action, mission):
            return True
    return False


def _strip_mission_control_actions(actions, mission):
    kept = []
    for action in actions or []:
        keyword, _args = parse_action_tag(action)
        if keyword in MISSION_TRIGGER_ACTIONS and _action_targets_active_mission(action, mission):
            continue
        kept.append(action)
    return kept


def _take_requested_items(mission, player_context):
    progress_actions = []
    progress_rows = []
    inventory = (player_context or {}).get("inventory", []) or []

    for objective in mission.get("requested_items", []) or []:
        required = max(0, int(objective.get("required", 0) or 0))
        delivered = max(0, int(objective.get("delivered", 0) or 0))
        remaining = max(0, required - delivered)
        if remaining <= 0:
            continue

        taken_total = 0
        for item in inventory:
            item_name = str((item or {}).get("name", "")).strip()
            if not item_name or not _item_matches_objective(item_name, objective.get("name", "")):
                continue
            available = max(0, int((item or {}).get("count", 0) or 0))
            take_count = min(remaining - taken_total, available)
            if take_count <= 0:
                continue
            progress_actions.append(format_action_tag("TAKE_ITEM", f"{item_name}:{take_count}"))
            progress_rows.append(
                {
                    "kind": "objective_item",
                    "item": item_name,
                    "planned": take_count,
                    "confirmed": take_count,
                }
            )
            taken_total += take_count
            if taken_total >= remaining:
                break

        if taken_total > 0:
            objective["delivered"] = delivered + taken_total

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
    rows = [
        {
            "kind": "objective_cats",
            "planned": final_amount,
            "confirmed": final_amount,
        }
    ]
    return actions, rows, final_amount


def _mission_completed(mission):
    item_done = all(
        int(entry.get("delivered", 0) or 0) >= int(entry.get("required", 0) or 0)
        for entry in mission.get("requested_items", []) or []
    )
    cats_done = int(mission.get("paid_cats", 0) or 0) >= int(mission.get("requested_cats", 0) or 0)
    return item_done and cats_done


def _apply_faction_reward(mission, faction_state):
    rewards = (mission or {}).get("rewards", {}) or {}
    delta = int(rewards.get("faction_relation", 0) or 0)
    faction_name = str(mission.get("giver_faction", "") or "")
    if not delta or faction_name in {"", "Unknown", "None", "Nameless"}:
        return None

    factions = faction_state.setdefault("factions", {})
    entry = factions.setdefault(
        faction_name,
        {
            "name": faction_name,
            "supply_stats": {
                "food": 0,
                "medicine": 0,
                "weapons": 0,
                "armor": 0,
                "materials": 0,
            },
            "favor_flags": [],
            "completed_contracts": 0,
            "player_favor": 0,
        },
    )
    if not mission.setdefault("reward_effects_applied", {}).get("faction_relation"):
        entry["player_favor"] = int(entry.get("player_favor", 0) or 0) + delta
        mission["reward_effects_applied"]["faction_relation"] = True
        return delta
    return None


def _apply_personal_reward(mission, primary_data):
    rewards = (mission or {}).get("rewards", {}) or {}
    delta = int(rewards.get("personal_relation", 0) or 0)
    if not delta:
        return None
    effect_state = mission.setdefault("reward_effects_applied", {})
    if effect_state.get("personal_relation"):
        return None

    if isinstance(primary_data, dict):
        try:
            current_relation = int(primary_data.get("Relation", 0) or 0)
        except Exception:
            current_relation = 0
        primary_data["Relation"] = clamp_relation(current_relation, delta)
    effect_state["personal_relation"] = True
    return delta


def _emit_reward_actions(mission, primary_data, faction_state):
    reward_actions = []
    rewards = (mission or {}).get("rewards", {}) or {}
    rows = []

    cats = max(0, int(rewards.get("cats", 0) or 0))
    if cats > 0:
        reward_actions.append(format_action_tag("GIVE_CATS", str(cats)))
        rows.append({"kind": "reward_cats", "planned": cats, "confirmed": cats})

    for reward_item in rewards.get("items", []) or []:
        name = str(reward_item.get("name", "")).strip()
        if not name:
            continue
        count = max(1, int(reward_item.get("count", 1) or 1))
        reward_actions.append(format_action_tag("GIVE_ITEM", f"{name}:{count}"))
        rows.append({"kind": "reward_item", "item": name, "planned": count, "confirmed": count})

    faction_delta = _apply_faction_reward(mission, faction_state)
    if faction_delta:
        reward_actions.append(
            format_action_tag(
                "FACTION_RELATIONS", f"{mission.get('giver_faction', '')}:{faction_delta}"
            )
        )
        rows.append(
            {
                "kind": "reward_faction",
                "item": mission.get("giver_faction", ""),
                "planned": faction_delta,
                "confirmed": faction_delta,
            }
        )

    personal_delta = _apply_personal_reward(mission, primary_data)
    if personal_delta is not None:
        rows.append(
            {
                "kind": "reward_personal",
                "item": mission.get("giver_name", ""),
                "planned": personal_delta,
                "confirmed": personal_delta,
            }
        )

    mission["reward_claimed"] = True
    return dedupe_actions(reward_actions), rows, personal_delta, faction_delta


def _build_result(
    mission, *, rewards_granted=False, confirmed_rows=None, personal_delta=None, faction_delta=None
):
    result = {
        "mission_id": mission.get("id"),
        "status": mission.get("status"),
        "completed": mission.get("status") == "completed",
        "rewards_granted": rewards_granted,
        "transfer_debug": {
            "pending_transfer_count": 0,
            "pending_transfers": [],
            "confirmed_rows": confirmed_rows or [],
        },
        "reconciliation": {},
    }
    if personal_delta is not None:
        result["personal_relation_delta"] = personal_delta
    if faction_delta is not None:
        result["faction_relation_delta"] = faction_delta
    return result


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
    del canon_characters, get_current_time_prefix
    is_snapshot_mode = isinstance(live_contexts, dict) and len(live_contexts) > 0
    deduped_actions = dedupe_actions(actions)
    mission_state = load_mission_state(get_campaign_dir)
    mission = _find_active_mission(mission_state, primary_npc)
    if not mission or not _mission_update_requested(deduped_actions, mission):
        return deduped_actions, None

    faction_state = load_faction_state(get_campaign_dir)
    filtered_actions = _strip_mission_control_actions(deduped_actions, mission)

    if is_snapshot_mode:
        progress_actions, progress_rows, cats_taken = _plan_snapshot_transfers(
            mission,
            player_context,
            live_contexts,
            player_message,
        )
        progress_made = bool(progress_actions)
        if not progress_made:
            return filtered_actions, None
        mission["updated_day"] = current_day(player_context)
        mission["last_transfer_debug"] = {
            "pending_transfer_count": len(mission.get("pending_transfers", []) or []),
        }
        if callable(record_event_fn):
            record_event_fn(
                "MISSION",
                primary_npc,
                (player_context or {}).get("name", "Player"),
                f"Planned snapshot transfer for mission '{mission.get('title', mission.get('id', 'Unknown'))}'",
                actor_faction=mission.get("giver_faction", "None"),
                target_faction=(player_context or {}).get("faction", "None"),
                request_id=request_id,
            )
        mission.setdefault("notes", []).append("Transfer planned; awaiting snapshot confirmation.")
        save_mission_state(get_campaign_dir, mission_state)
        save_faction_state(get_campaign_dir, faction_state)
        final_actions = dedupe_actions(filtered_actions + progress_actions)
        result = _build_result(
            mission,
            rewards_granted=False,
            confirmed_rows=progress_rows,
            personal_delta=None,
            faction_delta=None,
        )
        result["transfer_debug"]["pending_transfer_count"] = len(
            mission.get("pending_transfers", []) or []
        )
        result["transfer_debug"]["pending_transfers"] = list(
            mission.get("pending_transfers", []) or []
        )
        return final_actions, result

    progress_actions, progress_rows = _take_requested_items(mission, player_context)
    cats_actions, cats_rows, cats_taken = _take_requested_cats(mission, player_context)
    progress_actions.extend(cats_actions)
    progress_rows.extend(cats_rows)
    progress_made = bool(progress_actions)

    if progress_made:
        mission["updated_day"] = current_day(player_context)
        mission["status"] = "completed" if _mission_completed(mission) else "partial"
        if mission["status"] == "completed":
            mission["completed_day"] = current_day(player_context)
        if callable(record_event_fn):
            record_event_fn(
                "MISSION",
                primary_npc,
                (player_context or {}).get("name", "Player"),
                f"Updated mission '{mission.get('title', mission.get('id', 'Unknown'))}'",
                actor_faction=mission.get("giver_faction", "None"),
                target_faction=(player_context or {}).get("faction", "None"),
                request_id=request_id,
            )

    rewards_granted = False
    personal_delta = None
    faction_delta = None
    reward_rows = []
    reward_actions = []
    if mission.get("status") == "completed" and not mission.get("reward_claimed"):
        reward_actions, reward_rows, personal_delta, faction_delta = _emit_reward_actions(
            mission,
            primary_data,
            faction_state,
        )
        rewards_granted = bool(reward_actions or reward_rows)

    if not progress_made and not rewards_granted:
        return filtered_actions, None

    if progress_made and mission.get("status") != "completed":
        mission.setdefault("notes", []).append("Mission progress updated.")
    if mission.get("status") == "completed":
        notes = mission.setdefault("notes", [])
        if "Mission completed." not in notes:
            notes.append("Mission completed.")

    save_mission_state(get_campaign_dir, mission_state)
    save_faction_state(get_campaign_dir, faction_state)

    final_actions = dedupe_actions(filtered_actions + progress_actions + reward_actions)
    result = _build_result(
        mission,
        rewards_granted=rewards_granted,
        confirmed_rows=progress_rows + reward_rows,
        personal_delta=personal_delta,
        faction_delta=faction_delta,
    )
    if cats_taken > 0:
        logging.info(
            "[%s] MISSION: %s accepted %s cats via deterministic mission update",
            request_id,
            primary_npc,
            cats_taken,
        )
    return final_actions, result


def _plan_snapshot_transfers(mission, player_context, live_contexts, player_message):
    progress_actions = []
    progress_rows = []
    npc_context = _lookup_live_context(live_contexts, mission.get("giver_name", ""))

    for objective in mission.get("requested_items", []) or []:
        required = max(0, int(objective.get("required", 0) or 0))
        delivered = max(0, int(objective.get("delivered", 0) or 0))
        remaining = max(0, required - delivered)
        if remaining <= 0:
            continue
        item_name = objective.get("name", "")
        rows, _obj = build_item_transfer_rows(
            mission,
            item_name,
            remaining,
            player_context,
            player_message,
            item_arg_has_explicit_count_fn=lambda a: ":" in str(a or ""),
            player_message_has_explicit_count_fn=lambda pm, it: it.lower() in str(pm or "").lower(),
        )
        for row in rows:
            append_pending_item_transfer(
                mission,
                player_context,
                npc_context,
                row,
                item_name,
            )
            progress_actions.append(
                format_action_tag("TAKE_ITEM", f"{row['variant_name']}:{row['count']}")
            )
            progress_rows.append(
                {
                    "kind": "objective_item",
                    "item": row["variant_name"],
                    "planned": row["count"],
                    "confirmed": 0,
                }
            )

    requested_cats = max(0, int(mission.get("requested_cats", 0) or 0))
    paid_cats = max(0, int(mission.get("paid_cats", 0) or 0))
    remaining_cats = max(0, requested_cats - paid_cats)
    if remaining_cats > 0:
        player_money = max(0, int((player_context or {}).get("money", 0) or 0))
        cats_to_plan = min(remaining_cats, player_money)
        if cats_to_plan > 0:
            append_pending_cats_transfer(mission, player_context, npc_context, cats_to_plan)
            progress_actions.append(format_action_tag("TAKE_CATS", str(cats_to_plan)))
            spawn_count = cats_to_plan // STRING_OF_CATS_VALUE
            if spawn_count > 0:
                progress_actions.append(
                    format_action_tag("SPAWN_ITEM", f"{STRING_OF_CATS_ITEM}:{spawn_count}")
                )
            progress_rows.append(
                {
                    "kind": "objective_cats",
                    "planned": cats_to_plan,
                    "confirmed": 0,
                }
            )

    return progress_actions, progress_rows, 0


__all__ = [
    "apply_mission_actions",
    "apply_mission_personal_relation",
    "reconcile_pending_mission_transfers",
]
