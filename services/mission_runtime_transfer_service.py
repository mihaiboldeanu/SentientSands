from services.mission_catalog_service import mission_item_family, normalize_item_name
from services.mission_rules import current_day
from services.mission_runtime_common import (
    STRING_OF_CATS_ITEM,
    STRING_OF_CATS_VALUE,
    add_delivered_bucket,
    apply_completion_reward_effects,
    context_inventory_totals,
    effective_status,
    ensure_faction_entry,
    family_total_from_totals,
    inventory_variant_entries,
    lookup_live_context,
    mission_completed,
    player_inventory_totals,
    remaining_item_requirement,
)
from services.mission_store import (
    load_faction_state,
    load_mission_state,
    save_faction_state,
    save_mission_state,
)


def build_item_transfer_rows(
    mission,
    item_name,
    requested_count,
    player_context,
    player_message,
    item_arg_has_explicit_count_fn,
    player_message_has_explicit_count_fn,
):
    remaining, objective = remaining_item_requirement(mission, item_name)
    if not objective:
        return [], None
    variants = inventory_variant_entries(player_context, item_name)
    player_inventory = player_inventory_totals(player_context)
    total_available = sum(
        max(0, int(player_inventory.get(normalize_item_name(entry["name"]), 0) or 0))
        for entry in variants
    )
    use_explicit_count = item_arg_has_explicit_count_fn(
        f"{item_name}:{requested_count}"
    ) and player_message_has_explicit_count_fn(player_message, item_name)
    target_count = min(
        (requested_count if use_explicit_count else remaining), total_available, remaining
    )
    if target_count <= 0:
        return [], objective
    rows = []
    pending = target_count
    for variant in variants:
        if pending <= 0:
            break
        variant_name = variant["name"]
        available = max(0, int(player_inventory.get(normalize_item_name(variant_name), 0) or 0))
        take_count = min(available, pending)
        if take_count > 0:
            rows.append(
                {
                    "variant_name": variant_name,
                    "count": take_count,
                    "objective_name": objective.get("name", item_name),
                }
            )
            pending -= take_count
    return rows, objective


def make_pending_transfer_entry(kind, player_context, npc_context=None, **kwargs):
    entry = {
        "kind": kind,
        "created_day": current_day(player_context),
        "before_player_money": max(0, int((player_context or {}).get("money", 0) or 0)),
        "before_player_inventory": player_inventory_totals(player_context),
        "before_npc_inventory": context_inventory_totals(npc_context),
    }
    entry.update(kwargs)
    return entry


def append_pending_item_transfer(mission, player_context, npc_context, row, item_name):
    mission.setdefault("pending_transfers", []).append(
        make_pending_transfer_entry(
            "objective_item",
            player_context,
            npc_context=npc_context,
            objective_name=row.get("objective_name", item_name),
            variant_name=row["variant_name"],
            count=max(0, int(row["count"] or 0)),
        )
    )


def append_pending_cats_transfer(mission, player_context, npc_context, cats):
    mission.setdefault("pending_transfers", []).append(
        make_pending_transfer_entry(
            "objective_cats",
            player_context,
            npc_context=npc_context,
            cats=max(0, int(cats or 0)),
        )
    )


def _confirm_item_transfer(entry, player_context, npc_context=None):
    current_player_inventory = player_inventory_totals(player_context)
    current_npc_inventory = context_inventory_totals(npc_context)
    variant_name = entry.get("variant_name", "")
    planned_count = max(0, int(entry.get("count", 0) or 0))
    before_player = max(
        0,
        int(
            (entry.get("before_player_inventory", {}) or {}).get(
                normalize_item_name(variant_name), 0
            )
            or 0
        ),
    )
    after_player = max(
        0, int(current_player_inventory.get(normalize_item_name(variant_name), 0) or 0)
    )
    before_npc_family = family_total_from_totals(
        entry.get("before_npc_inventory", {}) or {}, variant_name
    )
    after_npc_family = family_total_from_totals(current_npc_inventory, variant_name)
    player_delta = max(0, before_player - after_player)
    npc_delta = max(0, after_npc_family - before_npc_family)
    snapshot_changed = (
        before_player != after_player
        or before_npc_family != after_npc_family
        or bool(entry.get("before_npc_inventory", {}) or {}) != bool(current_npc_inventory)
    )
    if not snapshot_changed:
        return {
            "confirmed": 0,
            "awaiting": True,
            "player_delta": player_delta,
            "npc_delta": npc_delta,
        }
    confirmed = min(planned_count, player_delta if player_delta > 0 else npc_delta)
    return {
        "confirmed": confirmed,
        "awaiting": False,
        "player_delta": player_delta,
        "npc_delta": npc_delta,
    }


def _confirm_cats_transfer(entry, player_context, npc_context=None):
    current_money = max(0, int((player_context or {}).get("money", 0) or 0))
    planned_cats = max(0, int(entry.get("cats", 0) or 0))
    before_money = max(0, int(entry.get("before_player_money", 0) or 0))
    player_delta = max(0, before_money - current_money)
    current_npc_inventory = context_inventory_totals(npc_context)
    before_npc_inventory = entry.get("before_npc_inventory", {}) or {}
    before_string = max(
        0, int(before_npc_inventory.get(normalize_item_name(STRING_OF_CATS_ITEM), 0) or 0)
    )
    after_string = max(
        0, int(current_npc_inventory.get(normalize_item_name(STRING_OF_CATS_ITEM), 0) or 0)
    )
    npc_delta = max(0, after_string - before_string) * STRING_OF_CATS_VALUE
    snapshot_changed = (
        before_money != current_money
        or before_string != after_string
        or bool(before_npc_inventory) != bool(current_npc_inventory)
    )
    if not snapshot_changed:
        return {
            "confirmed": 0,
            "awaiting": True,
            "player_delta": player_delta,
            "npc_delta": npc_delta,
        }
    confirmed = min(planned_cats, player_delta if player_delta > 0 else npc_delta)
    return {
        "confirmed": confirmed,
        "awaiting": False,
        "player_delta": player_delta,
        "npc_delta": npc_delta,
    }


def _reconcile_pending_entries(pending, player_context, npc_context=None):
    confirmed_items = {}
    confirmed_cats = 0
    still_pending = []
    debug_rows = []
    for entry in pending:
        if entry.get("kind") == "objective_item":
            confirmation = _confirm_item_transfer(entry, player_context, npc_context=npc_context)
            if confirmation["awaiting"]:
                still_pending.append(entry)
                continue
            confirmed = max(0, int(confirmation["confirmed"] or 0))
            if confirmed > 0:
                family = mission_item_family(entry.get("objective_name", ""))
                confirmed_items[family] = confirmed_items.get(family, 0) + confirmed
            debug_rows.append(
                {
                    "kind": "objective_item",
                    "item": entry.get("variant_name", ""),
                    "planned": int(entry.get("count", 0) or 0),
                    "confirmed": confirmed,
                    "player_delta": confirmation["player_delta"],
                    "npc_delta": confirmation["npc_delta"],
                }
            )
            continue
        if entry.get("kind") == "objective_cats":
            confirmation = _confirm_cats_transfer(entry, player_context, npc_context=npc_context)
            if confirmation["awaiting"]:
                still_pending.append(entry)
                continue
            confirmed = max(0, int(confirmation["confirmed"] or 0))
            confirmed_cats += confirmed
            debug_rows.append(
                {
                    "kind": "objective_cats",
                    "planned": int(entry.get("cats", 0) or 0),
                    "confirmed": confirmed,
                    "player_delta": confirmation["player_delta"],
                    "npc_delta": confirmation["npc_delta"],
                }
            )
            continue
        still_pending.append(entry)
    return confirmed_items, confirmed_cats, still_pending, debug_rows


def _apply_confirmed_progress(mission, confirmed_items, confirmed_cats):
    mission_changed = False
    delivered_buckets = {}
    for entry in mission.get("requested_items", []) or []:
        family = mission_item_family(entry.get("name", ""))
        confirmed = confirmed_items.get(family, 0)
        if confirmed <= 0:
            continue
        current_delivered = max(0, int(entry.get("delivered", 0) or 0))
        required = max(0, int(entry.get("required", 0) or 0))
        applied = min(confirmed, max(0, required - current_delivered))
        if applied <= 0:
            continue
        entry["delivered"] = current_delivered + applied
        add_delivered_bucket(delivered_buckets, entry.get("name", ""), applied)
        mission_changed = True
    if confirmed_cats > 0:
        current_paid = max(0, int(mission.get("paid_cats", 0) or 0))
        requested_cats = max(0, int(mission.get("requested_cats", 0) or 0))
        applied_cats = min(confirmed_cats, max(0, requested_cats - current_paid))
        if applied_cats > 0:
            mission["paid_cats"] = current_paid + applied_cats
            mission_changed = True
    return mission_changed, delivered_buckets


def _finalize_reconciled_mission(
    mission,
    player_context,
    faction_state,
    delivered_buckets,
    mission_changed,
    still_pending,
    debug_rows,
    apply_personal_relation_fn=None,
):
    previous_status = effective_status(mission)
    mission["pending_transfers"] = still_pending
    mission["last_transfer_debug"] = {"rows": debug_rows}
    if mission_changed:
        mission["updated_day"] = current_day(player_context)
        if mission_completed(mission):
            mission["status"] = "completed"
            mission["completed_day"] = current_day(player_context)
            if previous_status != "completed":
                mission["notes"] = mission.get("notes", []) + ["Mission completed."]
                reward_effects = apply_completion_reward_effects(
                    mission,
                    faction_state,
                    apply_personal_relation_fn=apply_personal_relation_fn,
                )
                if reward_effects:
                    mission["notes"] = mission.get("notes", []) + [
                        f"Reward effects applied: {reward_effects}"
                    ]
                faction_entry = ensure_faction_entry(
                    faction_state, mission.get("giver_faction", "Unknown")
                )
                faction_entry["completed_contracts"] = (
                    int(faction_entry.get("completed_contracts", 0) or 0) + 1
                )
        else:
            mission["status"] = "partial"
        faction_entry = ensure_faction_entry(faction_state, mission.get("giver_faction", "Unknown"))
        for bucket, amount in delivered_buckets.items():
            faction_entry["supply_stats"][bucket] = (
                int(faction_entry["supply_stats"].get(bucket, 0) or 0) + amount
            )
    elif mission.get("pending_transfers") != still_pending:
        mission["updated_day"] = current_day(player_context)


def reconcile_pending_mission_transfers(
    get_campaign_dir,
    player_context,
    live_contexts=None,
    canon_characters=None,
    apply_personal_relation_fn=None,
):
    del canon_characters
    mission_state = load_mission_state(get_campaign_dir)
    faction_state = load_faction_state(get_campaign_dir)
    any_changed = False
    summaries = {}

    for mission in mission_state.get("missions", []):
        pending = mission.get("pending_transfers", []) or []
        if not pending:
            continue
        npc_context = lookup_live_context(live_contexts or {}, mission.get("giver_name", ""))
        confirmed_items, confirmed_cats, still_pending, debug_rows = _reconcile_pending_entries(
            pending,
            player_context,
            npc_context=npc_context,
        )
        mission_changed, delivered_buckets = _apply_confirmed_progress(
            mission,
            confirmed_items,
            confirmed_cats,
        )
        _finalize_reconciled_mission(
            mission,
            player_context,
            faction_state,
            delivered_buckets,
            mission_changed,
            still_pending,
            debug_rows,
            apply_personal_relation_fn=apply_personal_relation_fn,
        )
        if mission_changed or len(still_pending) != len(pending):
            any_changed = True
        summaries[mission.get("giver_name", "")] = {
            "mission_id": mission.get("id"),
            "status": mission.get("status"),
            "pending_transfer_count": len(mission.get("pending_transfers", []) or []),
            "confirmed_rows": debug_rows,
        }

    if any_changed:
        save_mission_state(get_campaign_dir, mission_state)
        save_faction_state(get_campaign_dir, faction_state)
    return summaries


__all__ = [
    "append_pending_cats_transfer",
    "append_pending_item_transfer",
    "build_item_transfer_rows",
    "make_pending_transfer_entry",
    "reconcile_pending_mission_transfers",
]
