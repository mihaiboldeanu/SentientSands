from services.mission_catalog_service import (
    catalog_items,
    catalog_named_set,
    estimate_item_unit_value,
    mission_item_family,
    mission_requested_value,
    normalize_item_name,
    normalize_requested_items,
)
from services.mission_store import ACTIVE_MISSION_STATUSES, load_mission_state, save_mission_state
from services.mission_text_service import (
    default_description,
    default_title,
)
from services.mission_text_service import (
    format_mission_brief as render_mission_brief,
)
from services.world_state_service import get_character_lifecycle_state

WORLD_STATE_BLOCKED_LIFECYCLES = {"dead", "missing", "imprisoned", "enslaved"}

MISSION_REQUEST_PATTERNS = (
    "any work",
    "got work",
    "need work",
    "looking for work",
    "need a job",
    "a job",
    "give me a job",
    "job for me",
    "any job",
    "task",
    "any task",
    "give me a task",
    "got a task",
    "mission",
    "contract",
    "bounty",
    "errand",
    "goal for me",
    "how can i help",
    "can i help",
    "want help",
    "need help",
    "anything i can do",
    "how do i help",
)

MISSION_GIVER_DISALLOWED_KEYWORDS = (
    "bandit",
    "citizen",
    "peasant",
    "drifter",
    "wanderer",
    "vagrant",
    "slave",
    "worker",
    "farmer",
    "thug",
    "outlaw",
    "cannibal",
    "fogman",
    "animal",
)

MISSION_GIVER_ALLOWED_KEYWORDS = (
    "guard",
    "soldier",
    "samurai",
    "captain",
    "commander",
    "officer",
    "warden",
    "trader",
    "merchant",
    "shopkeeper",
    "guild",
    "quartermaster",
    "barman",
    "bartender",
    "barkeep",
    "innkeeper",
    "medic",
    "doctor",
    "surgeon",
    "paladin",
    "inquisitor",
    "priest",
    "leader",
    "lord",
    "lady",
    "queen",
    "king",
    "emperor",
)


def _safe_filename(value):
    return "".join(
        char for char in str(value or "") if char.isalnum() or char in (" ", "_", "-")
    ).strip()


def current_day(player_context):
    try:
        return int((player_context or {}).get("day", 0) or 0)
    except Exception:
        return 0


def _job_haystack(giver_profile):
    profile = giver_profile or {}
    parts = [
        profile.get("Job", ""),
        profile.get("job", ""),
        profile.get("Role", ""),
        profile.get("role", ""),
        profile.get("Title", ""),
        profile.get("title", ""),
        profile.get("OriginalGenericRole", ""),
        profile.get("original_generic_role", ""),
        profile.get("Name", ""),
    ]
    return " ".join(str(part or "").strip().lower() for part in parts if str(part or "").strip())


def _inventory_names(giver_profile):
    names = []
    for item in (giver_profile or {}).get("inventory", []) or []:
        name = str((item or {}).get("name", "")).strip()
        if name:
            names.append(name)
    return names


def _town_name(player_context):
    env = (player_context or {}).get("environment", {}) or {}
    return str(env.get("town_name", "")).strip()


def _has_any_keyword(text, keywords):
    return any(keyword in text for keyword in keywords)


def _looks_like_mission_request(player_message):
    text = normalize_item_name(player_message)
    return bool(text) and any(pattern in text for pattern in MISSION_REQUEST_PATTERNS)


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


def _is_barkeep(giver_profile):
    return _has_any_keyword(
        _job_haystack(giver_profile),
        ("barman", "bartender", "barkeep", "bar keep", "bar-keep", "innkeeper", "tavern"),
    )


def _is_trader(giver_profile):
    faction = str((giver_profile or {}).get("Faction", "")).lower()
    return "traders guild" in faction or _has_any_keyword(
        _job_haystack(giver_profile),
        ("trader", "merchant", "shopkeeper", "guild", "quartermaster"),
    )


def _is_guard_like(giver_profile):
    return _has_any_keyword(
        _job_haystack(giver_profile),
        ("guard", "soldier", "samurai", "captain", "commander", "officer", "warden"),
    )


def _is_leader(giver_profile):
    return _has_any_keyword(
        _job_haystack(giver_profile),
        ("emperor", "leader", "lord", "phoenix", "king", "queen", "high paladin"),
    )


def _has_drink_inventory(giver_profile):
    from services.mission_catalog_service import mission_item_family

    carried_families = {mission_item_family(name) for name in _inventory_names(giver_profile)}
    wanted_families = {mission_item_family(name) for name in catalog_named_set("soldier_drinks")}
    return bool(carried_families.intersection(wanted_families))


def can_npc_offer_missions(giver_name, giver_profile, canon_characters=None, world_state=None):
    canon_characters = canon_characters or {}
    name_key = str(giver_name or "").strip().lower()
    if not name_key or _world_state_blocks_offer(giver_name, world_state=world_state):
        return False
    if name_key in canon_characters:
        return True

    name_text = str((giver_profile or {}).get("Name", giver_name) or "").strip().lower()
    job_text = _job_haystack(giver_profile)
    if _has_any_keyword(name_text, MISSION_GIVER_DISALLOWED_KEYWORDS) or _has_any_keyword(
        job_text, MISSION_GIVER_DISALLOWED_KEYWORDS
    ):
        return False
    return _has_any_keyword(job_text, MISSION_GIVER_ALLOWED_KEYWORDS)


def _mission_is_unresolved(mission):
    if not mission:
        return False
    status = str(mission.get("status", "")).strip().lower()
    return status in ACTIVE_MISSION_STATUSES or (
        status == "completed" and not bool(mission.get("reward_claimed"))
    )


def _mission_selection_key(mission):
    status = str((mission or {}).get("status", "")).strip().lower()
    status_priority = {
        "active": 0,
        "partial": 1,
        "offered": 2,
        "completed": 3,
        "cancelled": 4,
        "failed": 5,
    }
    try:
        updated_day = int((mission or {}).get("updated_day", -1) or -1)
    except Exception:
        updated_day = -1
    try:
        created_day = int((mission or {}).get("created_day", -1) or -1)
    except Exception:
        created_day = -1
    return (
        status_priority.get(status, 99),
        0 if status == "completed" and not bool((mission or {}).get("reward_claimed")) else 1,
        -updated_day,
        -created_day,
    )


def mission_cash_rewards_enabled():
    return True


def list_missions(get_campaign_dir, status=None):
    state = load_mission_state(get_campaign_dir)
    missions = state.get("missions", [])
    if status:
        wanted = {status} if isinstance(status, str) else set(status)
        missions = [mission for mission in missions if mission.get("status") in wanted]
    return missions


def get_active_mission_for_npc(get_campaign_dir, giver_name):
    giver_key = str(giver_name or "").strip().lower()
    if not giver_key:
        return None
    candidates = []
    for mission in load_mission_state(get_campaign_dir).get("missions", []):
        if mission.get("giver_name", "").strip().lower() != giver_key:
            continue
        if _mission_is_unresolved(mission):
            candidates.append(mission)
    if not candidates:
        return None
    candidates.sort(key=_mission_selection_key)
    return candidates[0]


def format_mission_brief(mission, heading="CURRENT MISSION STATE"):
    return render_mission_brief(
        mission,
        heading=heading,
        cash_rewards_enabled=mission_cash_rewards_enabled(),
    )


def _simple_requested_items(giver_profile, player_context, mission_type):
    if mission_type == "payment":
        return []
    if _is_barkeep(giver_profile):
        candidates = list(catalog_named_set("soldier_drinks")) + list(catalog_items("food"))
        wanted = ["Cactus Rum", "Grog", "Sake", "Gohan", "Foodcube", "Bread", "Dried Meat"]
        chosen = [name for name in wanted if name in candidates][:2]
        count = 20
    elif _is_trader(giver_profile):
        wanted = [
            "Building Materials",
            "Iron Plates",
            "Electrical Components",
            "Steel Bars",
            "Fabric",
            "Copper Alloy Plates",
        ]
        candidates = [name for name in wanted if name in catalog_items("materials")]
        chosen = candidates[:4]
        count = 30
    elif _is_guard_like(giver_profile) and _town_name(player_context):
        chosen = ["Cactus Rum"]
        count = 1
    elif _has_any_keyword(_job_haystack(giver_profile), ("medic", "doctor", "surgeon")):
        chosen = ["First Aid Kit", "Bandages and Disinfectants", "Gohan"][:2]
        count = 4
    elif _is_leader(giver_profile):
        chosen = ["Luxury Goods", "Ancient Science Book", "Engineering Research", "Jitte"][:2]
        count = 2
    else:
        chosen = ["First Aid Kit", "Gohan"][:2]
        count = 3

    return [
        {
            "name": item_name,
            "required": count,
            "unit_value": max(1, estimate_item_unit_value(item_name)),
        }
        for item_name in chosen
    ]


def _simple_requested_cats(giver_name, giver_profile):
    seed_text = f"{giver_name}|{(giver_profile or {}).get('Job', '')}|{(giver_profile or {}).get('Faction', '')}"
    seed = sum(ord(ch) for ch in str(seed_text))
    return 500 + (seed % 6) * 100


def _simple_reward_package(
    giver_name, giver_profile, mission_type, requested_items, requested_cats, rewards=None
):
    rewards = rewards or {}
    mission_value = mission_requested_value(requested_items, requested_cats)
    if mission_type == "payment":
        default_cats = 0
        default_items = []
        default_personal = 5 + (sum(ord(ch) for ch in str(giver_name or "")) % 6)
        default_faction = 0
    else:
        default_cats = max(150, int(mission_value * 1.5))
        default_items = [{"name": "Gohan", "count": 2}]
        default_personal = 4
        faction_name = str((giver_profile or {}).get("Faction", "")).strip()
        default_faction = (
            1 if faction_name and faction_name not in {"Unknown", "None", "Nameless"} else 0
        )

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
    if (
        _is_guard_like(giver_profile)
        and _town_name(player_context)
        and _has_drink_inventory(giver_profile)
    ):
        return "payment"
    if _is_trader(giver_profile):
        return "purchase_order"
    return "delivery"


def _prepare_requested_items(requested_items, *, limit=None):
    normalized = normalize_requested_items(requested_items)
    for entry in normalized:
        if int(entry.get("unit_value", 0) or 0) <= 0:
            entry["unit_value"] = max(1, estimate_item_unit_value(entry.get("name", "")))
        entry.setdefault("delivered", 0)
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
    return {
        "id": mission_id,
        "type": mission_type,
        "status": status,
        "repeatable": bool(repeatable),
        "giver_name": giver_name,
        "giver_storage_id": (giver_profile or {}).get("ID", giver_name),
        "giver_faction": (giver_profile or {}).get("Faction", "Unknown"),
        "giver_job": (giver_profile or {}).get("Job", "None"),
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
        "created_day": current_day(player_context),
        "updated_day": current_day(player_context),
        "completed_day": None,
        "reward_claimed": False,
        "reward_effects_applied": {"personal_relation": False, "faction_relation": False},
        "pending_transfers": [],
        "last_transfer_debug": {},
        "notes": [],
        "world_state_note": world_state_note,
    }


def create_mission(
    get_campaign_dir,
    giver_name,
    giver_profile,
    mission_type="delivery",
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

    mission_type = str(mission_type or "delivery").strip().lower()
    if mission_type not in {"delivery", "purchase_order", "payment", "donation"}:
        raise ValueError(f"Unsupported mission type: {mission_type}")

    prepared_items = _prepare_requested_items(
        requested_items, limit=None if _is_trader(giver_profile) else 2
    )
    requested_cats = max(0, int(requested_cats or 0))
    if mission_type == "payment":
        prepared_items = []
    if not prepared_items and requested_cats <= 0:
        raise ValueError("Mission must request items or cats")

    state = load_mission_state(get_campaign_dir)
    serial = (
        sum(
            1
            for mission in state.get("missions", [])
            if mission.get("giver_name", "").strip().lower() == giver_name.lower()
        )
        + 1
    )
    mission_id = (
        f"{_safe_filename(giver_name).replace(' ', '_').lower()}_{mission_type}_{serial:03d}"
    )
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
        repeatable=repeatable,
        status=status,
        world_state_note=world_state_note,
    )
    state.setdefault("missions", []).append(mission)
    save_mission_state(get_campaign_dir, state)
    return mission


def maybe_create_mission_from_request(
    get_campaign_dir,
    giver_name,
    giver_profile,
    player_message,
    player_context=None,
    relation_score=0,
    faction_stance=0,
    canon_characters=None,
    world_state=None,
):
    del canon_characters
    if not _looks_like_mission_request(player_message):
        return None

    existing = get_active_mission_for_npc(get_campaign_dir, giver_name)
    if existing:
        if _is_leader(giver_profile) and existing.get("status") == "offered":
            existing_items = existing.get("requested_items", []) or []
            max_value = max(
                (int(entry.get("unit_value", 0) or 0) for entry in existing_items),
                default=0,
            )
            if max_value < 1000:
                state = load_mission_state(get_campaign_dir)
                state["missions"] = [
                    m for m in state.get("missions", []) if m.get("id") != existing.get("id")
                ]
                save_mission_state(get_campaign_dir, state)
            else:
                return existing
        else:
            return existing
    if min(int(relation_score or 0), int(faction_stance or 0)) <= -35:
        return None
    if not can_npc_offer_missions(giver_name, giver_profile, world_state=world_state):
        return None

    mission_type = _infer_mission_type(giver_profile, player_context)
    requested_cats = (
        _simple_requested_cats(giver_name, giver_profile) if mission_type == "payment" else 0
    )
    requested_items = _simple_requested_items(giver_profile, player_context, mission_type)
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
        repeatable=(mission_type == "payment"),
        status="offered",
        player_context=player_context,
        world_state=world_state,
    )


def cancel_mission(get_campaign_dir, mission_id, reason="cancelled"):
    state = load_mission_state(get_campaign_dir)
    for mission in state.get("missions", []):
        if mission.get("id") != mission_id:
            continue
        mission["status"] = "failed" if reason == "failed" else "cancelled"
        mission["notes"] = mission.get("notes", []) + [str(reason)]
        save_mission_state(get_campaign_dir, state)
        return mission
    return None


__all__ = [
    "WORLD_STATE_BLOCKED_LIFECYCLES",
    "can_npc_offer_missions",
    "cancel_mission",
    "create_mission",
    "current_day",
    "format_mission_brief",
    "get_active_mission_for_npc",
    "list_missions",
    "maybe_create_mission_from_request",
    "mission_cash_rewards_enabled",
    "mission_item_family",
    "normalize_item_name",
]
