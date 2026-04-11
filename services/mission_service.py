import logging

from config import (
    CHAT_CONFIG,
    MISSION_GIVER_ALLOWED_KEYWORDS,
    MISSION_GIVER_DISALLOWED_KEYWORDS,
    MISSION_TRIGGER_ACTIONS,
    WORLD_STATE_BLOCKED_LIFECYCLES,
)
from services.action_registry import (
    dedupe_actions,
    format_action_tag,
    parse_action_tag,
    resolve_parse_alias,
)
from services.domain_records import normalize_faction_record
from services.faction_service import load_faction_state, save_faction_state
from services.mission_catalog_service import (
    catalog_items,
    catalog_named_set,
    estimate_item_unit_value,
    mission_item_family,
    mission_requested_value,
    normalize_requested_items,
)
from services.mission_store import (
    load_mission_state,
    save_mission_state,
)
from services.profile_identity_service import sanitize_storage_name
from services.utils import (
    build_seed_string,
    contains_any_keyword,
    extract_day_value,
    extract_environment_fields,
    get_character_role_type,
    get_list_field,
    get_text_field,
    is_within_distance,
)
from services.world_state_service import get_character_lifecycle_state

SAFE_HANDOFF_DISTANCE = CHAT_CONFIG["safe_handoff_distance"]
STRING_OF_CATS_ITEM = "String of Cats"
STRING_OF_CATS_VALUE = 10
MISSION_TYPE_ITEMS = "items"
MISSION_TYPE_CATS = "cats"
MISSION_STATUS_ACTIVE = "active"
MISSION_STATUS_COMPLETED = "completed"
MISSION_STATUS_CANCELLED = "cancelled"

_ROLE_REQUEST_SPECS = {
    "barkeep": {
        "count": 20,
        "limit": 2,
        "sources": [("set", "soldier_drinks"), ("category", "food")],
    },
    "trader": {"count": 30, "limit": 4, "sources": [("set", "request_bulk_materials")]},
    "medic": {
        "count": 4,
        "limit": 2,
        "sources": [("set", "field_supplies_priority"), ("set", "donation_template_candidates")],
    },
    "leader": {
        "count": 2,
        "limit": 2,
        "sources": [("set", "request_singleton_high"), ("set", "request_small_batch")],
    },
    "default": {"count": 3, "limit": 2, "sources": [("set", "default_template_candidates")]},
}

_ROLE_REWARD_POOLS = {
    "medic": ["medic_rewards_mid", "medic_rewards_low"],
    "trader": ["trader_rewards_mid", "trader_rewards_low"],
    "default": ["default_rewards_low"],
}

_FACTION_REWARD_POOLS = [
    ("holy", ["holy_rewards_mid", "holy_rewards_low"]),
    ("united cities", ["united_cities_rewards_mid", "united_cities_rewards_low"]),
    ("shek", ["shek_rewards_mid", "shek_rewards_low"]),
]


def profile_role_haystack(profile):
    profile = profile or {}
    parts = [
        get_text_field(profile, "Job"),
        get_text_field(profile, "job"),
        get_text_field(profile, "OriginalGenericRole"),
        get_text_field(profile, "original_generic_role"),
    ]
    return " ".join(str(part).strip().lower() for part in parts if str(part).strip())


def profile_inventory_names(profile):
    names = []
    for item in get_list_field(profile, "inventory"):
        if not isinstance(item, dict):
            continue
        name = get_text_field(item, "name")
        if name:
            names.append(name)
    return names


def _first_nonempty_items(*collections, limit=None):
    items = []
    for collection in collections:
        for item in collection or []:
            text = str(item).strip()
            if text and text not in items:
                items.append(text)
                if limit is not None and len(items) >= limit:
                    return items[:limit]
    return items[:limit] if limit is not None else items


def _canonical_mission_type(mission_type):
    text = str(mission_type or MISSION_TYPE_ITEMS).strip().lower()
    if text in {MISSION_TYPE_CATS, "payment"}:
        return MISSION_TYPE_CATS
    return MISSION_TYPE_ITEMS


def _canonical_mission_status(status):
    text = str(status or MISSION_STATUS_ACTIVE).strip().lower()
    if text == MISSION_STATUS_COMPLETED:
        return MISSION_STATUS_COMPLETED
    if text in {"cancelled", "failed"}:
        return MISSION_STATUS_CANCELLED
    return MISSION_STATUS_ACTIVE


def _describe_requested_items(requested_items, *, limit=4):
    bits = []
    for entry in (requested_items or [])[:limit]:
        name = str(entry.get("name", "")).strip()
        count = max(0, int(entry.get("required", 0) or 0))
        if name and count > 0:
            bits.append(f"{count}x {name}")
    return ", ".join(bits)


def default_title(giver_profile, mission_type):
    faction = str((giver_profile or {}).get("Faction", "Faction")).strip() or "Faction"
    if _canonical_mission_type(mission_type) == MISSION_TYPE_CATS:
        return f"{faction} Payment Contract"
    return f"{faction} Supply Contract"


def default_description(
    giver_name,
    giver_profile,
    mission_type,
    requested_items,
    requested_cats,
    *,
    player_context=None,
    world_state_note="",
):
    town, _biome = extract_environment_fields(player_context)
    place = f" around {town}" if town else ""
    if _canonical_mission_type(mission_type) == MISSION_TYPE_CATS:
        text = f"{giver_name} expects {requested_cats} cats{place}."
    else:
        item_desc = _describe_requested_items(requested_items) or "supplies"
        text = f"{giver_name} wants {item_desc}{place}."
    if world_state_note:
        text = f"{text} {world_state_note}"
    return text.strip()


def reward_summary(mission):
    rewards = (mission or {}).get("rewards", {}) or {}
    parts = []
    cats = max(0, int(rewards.get("cats", 0) or 0))
    if cats > 0:
        parts.append(f"{cats} cats")
    reward_items = rewards.get("items", []) or []
    if reward_items:
        item_bits = []
        for item in reward_items[:4]:
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            count = max(1, int(item.get("count", 1) or 1))
            item_bits.append(f"{count}x {name}" if count != 1 else name)
        if item_bits:
            parts.append("items: " + ", ".join(item_bits))
    personal_delta = int(rewards.get("personal_relation", 0) or 0)
    if personal_delta:
        parts.append(f"+{personal_delta} personal favor")
    faction_delta = int(rewards.get("faction_relation", 0) or 0)
    if faction_delta:
        parts.append(f"+{faction_delta} faction favor")
    return ", ".join(parts) if parts else "No reward configured."


def format_mission_brief(mission, heading="CURRENT MISSION STATE"):
    if not mission:
        return ""

    lines = [
        f"[{heading}]",
        f"Mission: {mission.get('title', mission.get('id', 'Unknown Mission'))}",
        f"Status: {str(mission.get('status', 'unknown')).capitalize()}",
    ]
    description = str(mission.get("description", "")).strip()
    if description:
        lines.append(f"Details: {description}")

    for entry in mission.get("requested_items", []) or []:
        required = max(0, int(entry.get("required", 0) or 0))
        delivered = max(0, int(entry.get("delivered", 0) or 0))
        remaining = max(0, required - delivered)
        lines.append(
            f"- Item: {entry.get('name', 'Unknown')} | "
            f"Delivered: {delivered}/{required} | Remaining: {remaining}"
        )

    requested_cats = max(0, int(mission.get("requested_cats", 0) or 0))
    if requested_cats > 0:
        paid = max(0, int(mission.get("paid_cats", 0) or 0))
        lines.append(
            f"- Cats: Paid {paid}/{requested_cats} | Remaining: {max(0, requested_cats - paid)}"
        )

    lines.extend(
        [
            "MISSION UPDATE:",
            "- Use [ACTION: UPDATE_MISSION] when turning in or discussing this mission.",
            "- The server will inspect the player's inventory and money, apply any valid hand-in,"
            " and emit the real transfer and reward actions.",
            f"Reward Summary: {reward_summary(mission)}",
        ]
    )
    return "\n".join(lines)


def _world_state_note(giver_name, world_state=None):
    world_state = world_state or {}
    giver_state = (
        str(get_character_lifecycle_state(world_state, giver_name).get("state", "")).strip().lower()
    )
    parts = []
    if giver_state and giver_state != "alive":
        parts.append(f"Giver lifecycle is {giver_state}.")
    faction_leaders = world_state.get("faction_leaders", {}) or {}
    character_lifecycles = world_state.get("character_lifecycles", {}) or {}
    for faction_name, leader_name in faction_leaders.items():
        leader_key = str(leader_name).strip().lower()
        leader_info = character_lifecycles.get(leader_key, {})
        leader_state = str(leader_info.get("state", "")).strip().lower()
        if leader_state and leader_state != "alive":
            parts.append(f"{leader_name} ({faction_name}) is {leader_state}.")
    if parts:
        return "WORLD STATE: " + " ".join(parts)
    return ""


def _world_state_blocks_offer(giver_name, world_state=None):
    giver_state = (
        str(get_character_lifecycle_state(world_state or {}, giver_name).get("state", ""))
        .strip()
        .lower()
    )
    return giver_state in WORLD_STATE_BLOCKED_LIFECYCLES


def _has_drink_inventory(giver_profile):
    carried_families = {
        mission_item_family(name) for name in profile_inventory_names(giver_profile)
    }
    wanted_families = {mission_item_family(name) for name in catalog_named_set("soldier_drinks")}
    return bool(carried_families.intersection(wanted_families))


def _catalog_source_items(source_type, name):
    if source_type == "category":
        return catalog_items(name)
    return catalog_named_set(name)


def _pick_catalog_items(sources, *, limit):
    return _first_nonempty_items(
        *[_catalog_source_items(source_type, name) for source_type, name in sources],
        limit=limit,
    )


def _build_requested_item_entries(item_names, count):
    return [
        {
            "name": item_name,
            "required": count,
            "unit_value": max(1, estimate_item_unit_value(item_name)),
        }
        for item_name in item_names
    ]


def _default_reward_items(giver_profile):
    faction_name = get_text_field(giver_profile, "Faction").strip()
    role_type = get_character_role_type(giver_profile)
    reward_pool_names = list(_ROLE_REWARD_POOLS.get(role_type, _ROLE_REWARD_POOLS["default"]))
    for faction_token, pool_names in _FACTION_REWARD_POOLS:
        if faction_token in faction_name.lower():
            reward_pool_names = pool_names
            break
    reward_names = _first_nonempty_items(
        *[catalog_named_set(name) for name in reward_pool_names],
        limit=1,
    )
    if not reward_names:
        return []
    reward_name = reward_names[0]
    return [{"name": reward_name, "count": 2 if reward_name == "Gohan" else 1}]


def can_npc_offer_missions(giver_name, giver_profile, canon_characters=None, world_state=None):
    canon_characters = canon_characters or {}
    name_key = str(giver_name or "").strip().lower()
    if not name_key or _world_state_blocks_offer(giver_name, world_state=world_state):
        return False
    if name_key in canon_characters:
        return True

    name_text = get_text_field(giver_profile, "Name", giver_name).strip().lower()
    job_text = profile_role_haystack(giver_profile)
    if contains_any_keyword(name_text, MISSION_GIVER_DISALLOWED_KEYWORDS) or contains_any_keyword(
        job_text, MISSION_GIVER_DISALLOWED_KEYWORDS
    ):
        return False
    return contains_any_keyword(job_text, MISSION_GIVER_ALLOWED_KEYWORDS)


def find_active_mission(mission_state, giver_name):
    giver_key = str(giver_name or "").strip().lower()
    if not giver_key:
        return None
    for mission in reversed((mission_state or {}).get("missions", [])):
        if mission.get("giver_name", "").strip().lower() != giver_key:
            continue
        if mission.get("status") == MISSION_STATUS_ACTIVE:
            return mission
    return None


def get_active_mission_for_npc(get_campaign_dir, giver_name):
    return find_active_mission(load_mission_state(get_campaign_dir), giver_name)


def _simple_requested_items(giver_profile, player_context):
    role_type = get_character_role_type(giver_profile)
    town, _biome = extract_environment_fields(player_context)
    if role_type == "guard" and town:
        return _build_requested_item_entries(["Cactus Rum"], 1)

    spec = _ROLE_REQUEST_SPECS.get(role_type, _ROLE_REQUEST_SPECS["default"])
    chosen = _pick_catalog_items(spec["sources"], limit=spec["limit"])
    return _build_requested_item_entries(chosen, spec["count"])


def _simple_requested_cats(giver_name, giver_profile):
    seed = build_seed_string(
        giver_name, get_text_field(giver_profile, "Job"), get_text_field(giver_profile, "Faction")
    )
    seed_value = sum(ord(ch) for ch in seed)
    return 500 + (seed_value % 6) * 100


def _simple_reward_package(
    giver_name, giver_profile, mission_type, requested_items, requested_cats, rewards=None
):
    rewards = rewards or {}
    mission_type = _canonical_mission_type(mission_type)
    mission_value = mission_requested_value(requested_items, requested_cats)
    if mission_type == "cats":
        default_cats = 0
        default_items = []
        seed = build_seed_string(giver_name)
        default_personal = 5 + (sum(ord(ch) for ch in seed) % 6)
        default_faction = 0
    else:
        default_cats = max(150, int(mission_value * 1.5))
        default_personal = 4
        faction_name = get_text_field(giver_profile, "Faction").strip()
        default_faction = (
            1 if faction_name and faction_name not in {"Unknown", "None", "Nameless"} else 0
        )
        default_items = _default_reward_items(giver_profile)

    reward_items = rewards.get("items")
    if reward_items is None:
        reward_items = default_items

    return {
        "cats": max(0, int(rewards.get("cats", default_cats) or 0)),
        "items": [
            {
                "name": str(item.get("name", "")).strip(),
                "count": max(1, int(item.get("count", 1) or 1)),
            }
            for item in (reward_items or [])
            if str(item.get("name", "")).strip()
        ],
        "personal_relation": int(rewards.get("personal_relation", default_personal) or 0),
        "faction_relation": int(rewards.get("faction_relation", default_faction) or 0),
    }


def _infer_mission_type(giver_profile, player_context):
    role_type = get_character_role_type(giver_profile)
    town, _biome = extract_environment_fields(player_context)
    if (
        role_type == "guard"
        and town
        and _has_drink_inventory(giver_profile)
    ):
        return MISSION_TYPE_CATS
    return MISSION_TYPE_ITEMS


def _prepare_requested_items(requested_items, *, limit=None):
    normalized = normalize_requested_items(requested_items)
    for entry in normalized:
        if int(entry.get("unit_value", 0) or 0) <= 0:
            entry["unit_value"] = max(1, estimate_item_unit_value(entry.get("name", "")))
        entry["delivered"] = max(0, int(entry.get("delivered", 0) or 0))
    if limit is not None:
        normalized = normalized[:limit]
    return normalized


def _build_mission_record(
    giver_name,
    giver_profile,
    mission_type,
    requested_items,
    requested_cats,
    rewards,
    mission_id,
    *,
    player_context=None,
    title=None,
    description=None,
    repeatable=False,
    status="active",
    world_state_note="",
):
    mission_type = _canonical_mission_type(mission_type)
    return {
        "id": mission_id,
        "type": mission_type,
        "status": _canonical_mission_status(status),
        "repeatable": bool(repeatable),
        "giver_name": giver_name,
        "giver_storage_id": get_text_field(giver_profile, "ID", giver_name),
        "giver_faction": get_text_field(giver_profile, "Faction", "Unknown"),
        "giver_job": get_text_field(giver_profile, "Job", "None"),
        "title": title or default_title(giver_profile, mission_type),
        "description": description
        or default_description(
            giver_name,
            giver_profile,
            mission_type,
            requested_items,
            requested_cats,
            player_context=player_context,
            world_state_note=world_state_note,
        ),
        "requested_items": requested_items,
        "requested_cats": max(0, int(requested_cats or 0)),
        "paid_cats": 0,
        "rewards": rewards,
        "created_day": extract_day_value(player_context),
        "updated_day": extract_day_value(player_context),
        "completed_day": None,
        "reward_claimed": False,
        "notes": [],
        "world_state_note": world_state_note,
    }


def _generate_mission_id(state, giver_name, mission_type):
    serial = (
        sum(
            1
            for mission in state.get("missions", [])
            if mission.get("giver_name", "").strip().lower() == giver_name.lower()
        )
        + 1
    )
    return (
        f"{sanitize_storage_name(giver_name).replace(' ', '_').lower()}_{mission_type}_{serial:03d}"
    )


def create_mission(
    get_campaign_dir,
    giver_name,
    giver_profile,
    mission_type="items",
    requested_items=None,
    requested_cats=0,
    rewards=None,
    title=None,
    description=None,
    repeatable=False,
    status="active",
    player_context=None,
    canon_characters=None,
    world_state=None,
):
    giver_name = str(giver_name or "").strip()
    if not giver_name:
        raise ValueError("Missing giver_name")
    if not can_npc_offer_missions(
        giver_name, giver_profile, canon_characters=canon_characters, world_state=world_state
    ):
        raise ValueError(f"{giver_name} is not eligible to offer missions")
    if get_active_mission_for_npc(get_campaign_dir, giver_name):
        raise ValueError(f"{giver_name} already has an active mission")

    mission_type = _canonical_mission_type(mission_type)
    prepared_items = _prepare_requested_items(
        requested_items,
        limit=None if get_character_role_type(giver_profile) == "trader" else 2,
    )
    requested_cats = max(0, int(requested_cats or 0))
    if mission_type == MISSION_TYPE_CATS:
        prepared_items = []
    else:
        requested_cats = 0
    if not prepared_items and requested_cats <= 0:
        raise ValueError("Mission must request items or cats")

    state = load_mission_state(get_campaign_dir)
    mission_id = _generate_mission_id(state, giver_name, mission_type)

    world_state_note = _world_state_note(giver_name, world_state=world_state)
    reward_package = _simple_reward_package(
        giver_name,
        giver_profile,
        mission_type,
        prepared_items,
        requested_cats,
        rewards=rewards,
    )
    mission = _build_mission_record(
        giver_name,
        giver_profile,
        mission_type,
        prepared_items,
        requested_cats,
        reward_package,
        mission_id,
        player_context=player_context,
        title=title,
        description=description,
        repeatable=bool(repeatable),
        status=status,
        world_state_note=world_state_note,
    )
    state.setdefault("missions", []).append(mission)
    save_mission_state(get_campaign_dir, state)
    return mission
def grant_mission_for_npc(
    get_campaign_dir,
    giver_name,
    giver_profile,
    *,
    player_context=None,
    canon_characters=None,
    world_state=None,
):
    existing = get_active_mission_for_npc(get_campaign_dir, giver_name)
    if existing:
        return existing
    if not can_npc_offer_missions(
        giver_name,
        giver_profile,
        canon_characters=canon_characters,
        world_state=world_state,
    ):
        return None

    mission_type = _infer_mission_type(giver_profile, player_context)
    if mission_type == MISSION_TYPE_CATS:
        requested_items = []
        requested_cats = _simple_requested_cats(giver_name, giver_profile)
    else:
        requested_items = _simple_requested_items(giver_profile, player_context)
        requested_cats = 0

    if not requested_items and requested_cats <= 0:
        return None

    return create_mission(
        get_campaign_dir,
        giver_name,
        giver_profile,
        mission_type=mission_type,
        requested_items=requested_items,
        requested_cats=requested_cats,
        title=default_title(giver_profile, mission_type),
        description=default_description(
            giver_name,
            giver_profile,
            mission_type,
            requested_items,
            requested_cats,
            player_context=player_context,
            world_state_note=_world_state_note(giver_name, world_state=world_state),
        ),
        repeatable=False,
        status="active",
        player_context=player_context,
        canon_characters=canon_characters,
        world_state=world_state,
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
    entry.setdefault(
        "supply_stats", {"food": 0, "medicine": 0, "weapons": 0, "armor": 0, "materials": 0}
    )
    entry.setdefault("favor_flags", [])
    entry.setdefault("completed_contracts", 0)
    entry.setdefault("player_favor", 0)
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


def _build_giver_profile(primary_npc, primary_data, live_contexts):
    live_ctx = lookup_live_context(live_contexts or {}, primary_npc)
    profile = dict(primary_data or {})
    profile.setdefault("Name", primary_npc)
    if live_ctx.get("faction"):
        profile["Faction"] = live_ctx.get("faction")
    if live_ctx.get("origin_faction"):
        profile["OriginFaction"] = live_ctx.get("origin_faction")
    if live_ctx.get("job"):
        profile["Job"] = live_ctx.get("job")
    if isinstance(live_ctx.get("inventory"), list):
        profile["inventory"] = live_ctx.get("inventory")
    return profile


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
            if not item_name or mission_item_family(item_name) != mission_item_family(
                objective.get("name", "")
            ):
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
        reward_actions.append(format_action_tag("FACTION_RELATIONS", f"{giver_faction}:{faction_delta}"))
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


def _can_transfer_now(primary_npc, live_contexts):
    live_ctx = lookup_live_context(live_contexts or {}, primary_npc)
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
    mission = find_active_mission(mission_state, primary_npc)
    has_grant = "GRANT_MISSION" in action_keywords
    has_update = "UPDATE_MISSION" in action_keywords

    if has_grant:
        granted = grant_mission_for_npc(
            get_campaign_dir,
            primary_npc,
            _build_giver_profile(primary_npc, primary_data, live_contexts),
            player_context=player_context,
            canon_characters=canon_characters,
            world_state=None,
        )
        if granted:
            if callable(record_event_fn) and not mission:
                record_event_fn(
                    "MISSION",
                    primary_npc,
                    (player_context or {}).get("name", "Player"),
                    f"Granted mission '{granted.get('title', granted.get('id', 'Unknown'))}'",
                    actor_faction=granted.get("giver_faction", "None"),
                    target_faction=(player_context or {}).get("faction", "None"),
                    request_id=request_id,
                )
            return filtered_actions, _build_result(granted, granted=not bool(mission))
        return filtered_actions, None

    if not mission:
        return filtered_actions, None

    if not has_update:
        return filtered_actions, None

    if not _can_transfer_now(primary_npc, live_contexts):
        logging.info(
            "[%s] MISSION: %s mission update ignored because player is outside handoff range",
            request_id,
            primary_npc,
        )
        return filtered_actions, None

    faction_state = load_faction_state(get_campaign_dir)
    progress_actions, progress_rows = _take_requested_items(mission, player_context)
    cats_actions, cats_rows, cats_taken = _take_requested_cats(mission, player_context)
    progress_actions.extend(cats_actions)
    progress_rows.extend(cats_rows)
    progress_made = bool(progress_actions)

    if progress_made:
        mission["updated_day"] = extract_day_value(player_context)
        mission["status"] = "completed" if mission_completed(mission) else "active"
        if mission["status"] == "completed":
            mission["completed_day"] = extract_day_value(player_context)
        if callable(record_event_fn):
            record_event_fn(
                "MISSION",
                mission.get("giver_name", ""),
                (player_context or {}).get("name", "Player"),
                f"Updated mission '{mission.get('title', mission.get('id', 'Unknown'))}'",
                actor_faction=mission.get("giver_faction", "None"),
                target_faction=(player_context or {}).get("faction", "None"),
                request_id=request_id,
            )

    reward_actions = []
    reward_rows = []
    personal_delta = None
    faction_delta = None
    rewards_granted = False
    if mission.get("status") == "completed":
        reward_actions, reward_rows, personal_delta, faction_delta = _emit_reward_actions(
            mission,
            primary_data,
            faction_state,
        )
        rewards_granted = bool(reward_actions or reward_rows)

    if not progress_made and not rewards_granted:
        return filtered_actions, None

    _update_mission_notes(mission, progress_made)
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
            "[%s] MISSION: %s accepted %s cats via action-driven mission update",
            request_id,
            primary_npc,
            cats_taken,
        )
    return final_actions, result


__all__ = [
    "apply_mission_actions",
    "can_npc_offer_missions",
    "create_mission",
    "find_active_mission",
    "format_mission_brief",
    "get_active_mission_for_npc",
    "grant_mission_for_npc",
]
