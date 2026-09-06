from config import (
    MISSION_GIVER_ALLOWED_KEYWORDS,
    MISSION_GIVER_DISALLOWED_KEYWORDS,
    WORLD_STATE_BLOCKED_LIFECYCLES,
)
from services.domain_records import normalize_mission_status, normalize_mission_type
from services.file_service import file_transaction
from services.mission_data import (
    _generate_mission_id,
    catalog_items,
    catalog_named_set,
    estimate_item_unit_value,
    load_mission_state,
    mission_item_family,
    mission_requested_value,
    normalize_requested_items,
    save_mission_state,
)
from services.utils import (
    build_seed_string,
    contains_any_keyword,
    extract_day_value,
    extract_environment_fields,
    get_character_role_type,
    get_list_field,
    get_text_field,
    normalize_profile_lookup,
    numeric_id,
)
from services.world_state_service import get_lifecycle

MISSION_TYPE_ITEMS = "items"
MISSION_TYPE_CATS = "cats"
MISSION_STATUS_ACTIVE = "active"
MISSION_STATUS_COMPLETED = "completed"
MISSION_STATUS_CANCELLED = "cancelled"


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
    if normalize_mission_type(mission_type) == MISSION_TYPE_CATS:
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
    del giver_profile
    town, _biome = extract_environment_fields(player_context)
    place = f" around {town}" if town else ""
    if normalize_mission_type(mission_type) == MISSION_TYPE_CATS:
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


def _world_state_note(giver_name, world_state=None):
    world_state = world_state or {}
    giver_state = str(get_lifecycle(world_state, giver_name).get("state", "")).strip().lower()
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
    giver_state = str(get_lifecycle(world_state or {}, giver_name).get("state", "")).strip().lower()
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


def find_active_mission(mission_state, giver_name, giver_id=None):
    name, token = normalize_profile_lookup(giver_name, giver_id)
    sid = numeric_id(token)
    active = [m for m in (mission_state or {}).get("missions", []) if m.get("status") == "active"]
    if sid:
        matches = [m for m in active if numeric_id(m.get("giver_storage_id")) == sid]
        if matches:
            return matches[-1]
    matches = [
        m
        for m in active
        if normalize_profile_lookup(m.get("giver_name", ""))[0].casefold() == name.casefold()
    ]
    if len(matches) != 1:
        return None
    mission = matches[0]
    if sid:
        return None
    return mission


def get_active_mission_for_npc(get_campaign_dir, giver_name, giver_id=None):
    return find_active_mission(load_mission_state(get_campaign_dir), giver_name, giver_id)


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
    mission_type = normalize_mission_type(mission_type)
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
    if role_type == "guard" and town and _has_drink_inventory(giver_profile):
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
    mission_type = normalize_mission_type(mission_type)
    return {
        "id": mission_id,
        "type": mission_type,
        "status": normalize_mission_status(status),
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


@file_transaction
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
    giver_name = normalize_profile_lookup(giver_name)[0]
    if not giver_name:
        raise ValueError("Missing giver_name")
    if not can_npc_offer_missions(
        giver_name, giver_profile, canon_characters=canon_characters, world_state=world_state
    ):
        raise ValueError(f"{giver_name} is not eligible to offer missions")
    if get_active_mission_for_npc(get_campaign_dir, giver_name, giver_profile.get("ID")):
        raise ValueError(f"{giver_name} already has an active mission")

    mission_type = normalize_mission_type(mission_type)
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
    save_mission_state(get_campaign_dir, state, player_context)
    return mission


@file_transaction
def grant_mission_for_npc(
    get_campaign_dir,
    giver_name,
    giver_profile,
    *,
    player_context=None,
    canon_characters=None,
    world_state=None,
):
    giver_name = normalize_profile_lookup(giver_name)[0]
    existing = get_active_mission_for_npc(get_campaign_dir, giver_name, giver_profile.get("ID"))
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
