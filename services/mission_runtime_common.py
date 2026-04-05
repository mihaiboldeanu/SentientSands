import re

from services.domain_records import FactionRecord
from services.mission_catalog_service import (
    classify_supply_bucket,
    mission_item_family,
    normalize_item_name,
)

STRING_OF_CATS_ITEM = "String of Cats"
STRING_OF_CATS_VALUE = 10


def clamp_relation(current, delta):
    return max(-100, min(100, int(current or 0) + int(delta)))


def find_mission_for_npc(mission_state, primary_npc, statuses):
    npc_key = str(primary_npc or "").strip().lower()
    candidates = []
    status_priority = {
        "active": 0,
        "partial": 1,
        "offered": 2,
        "completed": 3,
        "cancelled": 4,
        "failed": 5,
    }
    for entry in mission_state.get("missions", []):
        if entry.get("giver_name", "").strip().lower() != npc_key:
            continue
        status = str(entry.get("status", "")).strip().lower()
        if status not in statuses:
            continue
        try:
            updated_day = int(entry.get("updated_day", -1) or -1)
        except Exception:
            updated_day = -1
        try:
            created_day = int(entry.get("created_day", -1) or -1)
        except Exception:
            created_day = -1
        candidates.append(
            (
                status_priority.get(status, 99),
                0 if (entry.get("pending_transfers", []) or []) else 1,
                0 if status == "completed" and not bool(entry.get("reward_claimed")) else 1,
                -updated_day,
                -created_day,
                entry,
            )
        )
    if candidates:
        candidates.sort(key=lambda item: item[:-1])
        return candidates[0][-1]
    return None


def totals_from_inventory_items(items):
    totals = {}
    for item in items or []:
        key = normalize_item_name(item.get("name", ""))
        if key:
            totals[key] = totals.get(key, 0) + int(item.get("count", 1) or 1)
    return totals


def context_inventory_totals(ctx):
    return totals_from_inventory_items((ctx or {}).get("inventory", []) or [])


def family_total_from_totals(totals, item_name):
    wanted_family = mission_item_family(item_name)
    return sum(
        max(0, int(count or 0))
        for key, count in (totals or {}).items()
        if mission_item_family(key) == wanted_family
    )


def lookup_live_context(live_contexts, giver_name):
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


def player_inventory_totals(player_context):
    return totals_from_inventory_items((player_context or {}).get("inventory", []) or [])


def pending_transfer_debug_summary(mission):
    pending = mission.get("pending_transfers", []) or []
    rows = (mission.get("last_transfer_debug", {}) or {}).get("rows", []) or []
    return {
        "status": mission.get("status"),
        "pending_transfer_count": len(pending),
        "pending_transfers": [
            {
                "kind": entry.get("kind"),
                "item": entry.get("variant_name") or entry.get("objective_name"),
                "count": entry.get("count"),
                "cats": entry.get("cats"),
            }
            for entry in pending
        ],
        "confirmed_rows": rows,
    }


def inventory_variant_entries(player_context, item_name):
    inventory = (player_context or {}).get("inventory", []) or []
    wanted_family = mission_item_family(item_name)
    exact_key = normalize_item_name(item_name)
    exact_matches = []
    family_matches = []
    for item in inventory:
        name = str(item.get("name", "")).strip()
        count = max(0, int(item.get("count", 1) or 1))
        if not name or count <= 0:
            continue
        normalized = normalize_item_name(name)
        if normalized == exact_key:
            exact_matches.append({"name": name, "count": count})
        elif mission_item_family(name) == wanted_family:
            family_matches.append({"name": name, "count": count})
    return exact_matches + family_matches


def parse_item_args(args):
    if not args:
        return "", 1
    parts = [part.strip() for part in args.split(":")]
    if len(parts) >= 2 and re.fullmatch(r"-?\d+", parts[-1]):
        return ":".join(parts[:-1]).strip(), max(1, int(parts[-1]))
    return args.strip(), 1


def parse_numeric_arg(args):
    matches = re.findall(r"-?\d+", str(args or ""))
    return max(0, int(matches[0])) if matches else 0


def item_arg_has_explicit_count(args):
    text = str(args or "").strip()
    if not text:
        return False
    parts = [part.strip() for part in text.split(":")]
    if len(parts) >= 2 and re.fullmatch(r"-?\d+", parts[-1]):
        return True
    return bool(re.match(r"^(.*?)(?:\s+|:\s*)x?(\d+)$", text, flags=re.IGNORECASE))


def ensure_faction_entry(faction_state, faction_name):
    factions = faction_state.setdefault("factions", {})
    entry = factions.get(faction_name or "Unknown")
    entry = FactionRecord.from_dict(entry, name=faction_name or "Unknown").to_dict()
    factions[faction_name or "Unknown"] = entry
    entry.setdefault(
        "supply_stats", {"food": 0, "medicine": 0, "weapons": 0, "armor": 0, "materials": 0}
    )
    entry.setdefault("favor_flags", [])
    entry.setdefault("completed_contracts", 0)
    entry.setdefault("player_favor", 0)
    return entry


def mission_completed(mission):
    item_done = all(
        int(entry.get("delivered", 0) or 0) >= int(entry.get("required", 0) or 0)
        for entry in mission.get("requested_items", [])
    )
    cats_done = int(mission.get("paid_cats", 0) or 0) >= int(mission.get("requested_cats", 0) or 0)
    return item_done and cats_done


def reward_effect_state(mission):
    state = (mission or {}).setdefault("reward_effects_applied", {})
    state.setdefault("personal_relation", False)
    state.setdefault("faction_relation", False)
    return state


def apply_completion_reward_effects(
    mission,
    faction_state,
    primary_data=None,
    apply_personal_relation_fn=None,
):
    rewards = (mission or {}).get("rewards", {}) or {}
    applied = reward_effect_state(mission)
    results = {}

    personal_delta = int(rewards.get("personal_relation", 0) or 0)
    if personal_delta and not applied.get("personal_relation"):
        if callable(apply_personal_relation_fn):
            apply_personal_relation_fn(
                mission.get("giver_name", ""),
                mission.get("giver_storage_id", ""),
                personal_delta,
                mission,
            )
        elif isinstance(primary_data, dict):
            try:
                current_relation = int(primary_data.get("Relation", 0) or 0)
            except Exception:
                current_relation = 0
            primary_data["Relation"] = clamp_relation(current_relation, personal_delta)
        applied["personal_relation"] = True
        results["personal_relation_delta"] = personal_delta

    faction_delta = int(rewards.get("faction_relation", 0) or 0)
    giver_faction = mission.get("giver_faction", "Unknown")
    if (
        faction_delta
        and giver_faction not in ("", "Unknown", "None", "Nameless")
        and not applied.get("faction_relation")
    ):
        faction_entry = ensure_faction_entry(faction_state, giver_faction)
        faction_entry["player_favor"] = (
            int(faction_entry.get("player_favor", 0) or 0) + faction_delta
        )
        flag = f"mission_reward:{mission.get('id')}"
        if flag not in faction_entry["favor_flags"]:
            faction_entry["favor_flags"].append(flag)
        applied["faction_relation"] = True
        results["faction_relation_delta"] = faction_delta
    return results


def remaining_item_requirement(mission, item_name):
    normalized = mission_item_family(item_name)
    for entry in mission.get("requested_items", []):
        if mission_item_family(entry.get("name", "")) == normalized:
            required = int(entry.get("required", 0) or 0)
            delivered = int(entry.get("delivered", 0) or 0)
            return max(0, required - delivered), entry
    return 0, None


def match_reward_item(reward_items, item_name, claimed_names=None):
    claimed_names = claimed_names or set()
    wanted_family = mission_item_family(item_name)
    exact_key = normalize_item_name(item_name)
    exact_matches = []
    family_matches = []
    for reward_item in reward_items or []:
        name = str(reward_item.get("name", "")).strip()
        if not name:
            continue
        normalized = normalize_item_name(name)
        if normalized in claimed_names:
            continue
        candidate = {"name": name, "count": max(1, int(reward_item.get("count", 1) or 1))}
        if normalized == exact_key:
            exact_matches.append(candidate)
        elif mission_item_family(name) == wanted_family:
            family_matches.append(candidate)
    return (exact_matches + family_matches)[0] if (exact_matches or family_matches) else None


def effective_status(mission):
    status = str((mission or {}).get("status", "")).lower()
    return (
        status
        if status in {"offered", "active", "partial", "completed", "cancelled", "failed"}
        else "offered"
    )


def build_mission_result_payload(mission, primary_npc, reconciliation):
    return {
        "mission_id": mission.get("id"),
        "status": mission.get("status"),
        "completed": mission.get("status") == "completed",
        "rewards_granted": False,
        "transfer_debug": pending_transfer_debug_summary(mission),
        "reconciliation": reconciliation.get(primary_npc, {}),
    }


def spawn_string_of_cats_count(cats_amount):
    return max(0, int(cats_amount or 0)) // STRING_OF_CATS_VALUE


def add_delivered_bucket(delivered_buckets, item_name, amount):
    bucket = classify_supply_bucket(item_name)
    delivered_buckets[bucket] = delivered_buckets.get(bucket, 0) + amount


__all__ = [
    "STRING_OF_CATS_ITEM",
    "STRING_OF_CATS_VALUE",
    "add_delivered_bucket",
    "apply_completion_reward_effects",
    "build_mission_result_payload",
    "clamp_relation",
    "context_inventory_totals",
    "effective_status",
    "ensure_faction_entry",
    "family_total_from_totals",
    "find_mission_for_npc",
    "inventory_variant_entries",
    "item_arg_has_explicit_count",
    "lookup_live_context",
    "match_reward_item",
    "mission_completed",
    "parse_item_args",
    "parse_numeric_arg",
    "pending_transfer_debug_summary",
    "player_inventory_totals",
    "remaining_item_requirement",
    "spawn_string_of_cats_count",
]
