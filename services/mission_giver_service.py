from services.world_state_service import (
    get_character_lifecycle_state,
    get_faction_primary_leader,
)

WORLD_STATE_BLOCKED_LIFECYCLES = {"dead", "missing", "imprisoned", "enslaved"}

MISSION_GIVER_DISALLOWED_KEYWORDS = (
    "bandit",
    "citizen",
    "peasant",
    "drifter",
    "wanderer",
    "vagrant",
    "slave",
    "servant",
    "worker",
    "farmer",
    "thug",
    "outlaw",
    "cannibal",
    "fogman",
    "animal",
)

MISSION_GIVER_ALLOWED_JOB_KEYWORDS = (
    "soldier",
    "samurai",
    "sentinel",
    "guardian",
    "servant",
    "overseer",
    "leader",
    "chosen",
    "guard",
    "captain",
    "commander",
    "paladin",
    "inquisitor",
    "priest",
    "barman",
    "bartender",
    "barkeep",
    "innkeeper",
    "tavernkeeper",
    "trader",
    "merchant",
    "shopkeeper",
    "guild",
    "medic",
    "doctor",
    "officer",
    "general",
    "queen",
    "lord",
    "lady",
    "king",
    "emperor",
    "warden",
    "quartermaster",
    "seneschal",
    "jonin",
)

MISSION_GIVER_ALLOWED_FACTION_KEYWORDS = (
    "traders guild",
    "holy nation",
    "united cities",
    "shek kingdom",
    "anti-slavers",
    "flotsam ninjas",
    "tech hunters",
)

MISSION_GIVER_ALLOWED_NAME_KEYWORDS = (
    "guard",
    "samurai",
    "paladin",
    "priest",
    "trader",
    "merchant",
    "captain",
    "commander",
)


def mission_world_state_context(giver_name, giver_profile, world_state=None, canon_characters=None):
    del canon_characters
    world_state = world_state or {}
    giver_profile = giver_profile or {}
    giver_name = str(giver_name or "").strip()
    faction = str(giver_profile.get("Faction", "")).strip()
    giver_state = (
        str(get_character_lifecycle_state(world_state, giver_name).get("state", "")).strip().lower()
    )
    leader_name = get_faction_primary_leader(world_state, faction) if faction else ""
    leader_state = ""
    if leader_name:
        leader_state = (
            str(get_character_lifecycle_state(world_state, leader_name).get("state", ""))
            .strip()
            .lower()
        )

    note_bits = []
    if leader_name and leader_state:
        note_bits.append(f"Faction leader {leader_name} is {leader_state}.")
    if giver_state:
        note_bits.append(f"Giver lifecycle is {giver_state}.")

    return {
        "giver_state": giver_state,
        "leader_name": leader_name,
        "leader_state": leader_state,
        "blocks_offer": giver_state in WORLD_STATE_BLOCKED_LIFECYCLES,
        "note": " ".join(note_bits).strip(),
    }


def profile_role_haystack(giver_profile):
    profile = giver_profile or {}
    fields = [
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
    return " ".join(
        str(field or "").strip().lower() for field in fields if str(field or "").strip()
    )


def is_ruler_tier_profile(giver_name, giver_profile):
    name_key = str(giver_name or "").strip().lower()
    job = profile_role_haystack(giver_profile)
    return any(
        token in job for token in ("emperor", "phoenix", "queen", "king", "lord", "lady", "noble")
    ) or any(
        token in name_key for token in ("emperor", "phoenix", "queen", "king", "lord ", "lady ")
    )


def giver_importance(giver_name, giver_profile, canon_characters=None):
    canon_characters = canon_characters or {}
    name_key = str(giver_name or "").lower()
    job = profile_role_haystack(giver_profile)
    faction = str((giver_profile or {}).get("Faction", "")).lower()
    important_job_keywords = (
        "captain",
        "commander",
        "paladin",
        "inquisitor",
        "priest",
        "warden",
        "general",
        "queen",
        "lord",
        "lady",
    )
    leader_job_keywords = ("leader", "king", "queen", "emperor", "phoenix", "golem", "boss")
    if name_key in canon_characters:
        if any(keyword in job for keyword in leader_job_keywords) or any(
            token in name_key
            for token in (
                "lord ",
                "lady ",
                "emperor",
                "phoenix",
                "queen",
                "stone golem",
                "cat-lon",
                "tinfist",
                "moll",
                "longen",
            )
        ):
            return 3
        return 2
    if any(keyword in job for keyword in leader_job_keywords) or is_ruler_tier_profile(
        giver_name, giver_profile
    ):
        return 3
    if any(keyword in job for keyword in important_job_keywords):
        return 2
    if any(
        keyword in faction
        for keyword in (
            "holy nation",
            "united cities",
            "shek kingdom",
            "traders guild",
            "anti-slavers",
        )
    ):
        return 1
    return 1


def profile_inventory_names(giver_profile):
    names = []
    for item in (giver_profile or {}).get("inventory", []) or []:
        name = str((item or {}).get("name", "")).strip()
        if name:
            names.append(name)
    return names


def current_town_name(player_context):
    env = (player_context or {}).get("environment", {}) or {}
    return str(env.get("town_name", "")).strip()


def is_low_stakes_town_giver(giver_profile, player_context=None, canon_characters=None):
    canon_characters = canon_characters or {}
    name_key = str((giver_profile or {}).get("Name", "")).strip().lower()
    if name_key in canon_characters:
        return False
    if not current_town_name(player_context):
        return False
    return (
        giver_importance(
            (giver_profile or {}).get("Name", ""),
            giver_profile,
            canon_characters=canon_characters,
        )
        == 1
    )


def is_rank_and_file_soldier(giver_profile, canon_characters=None):
    canon_characters = canon_characters or {}
    name_key = str((giver_profile or {}).get("Name", "")).strip().lower()
    if name_key in canon_characters:
        return False
    if (
        giver_importance(
            (giver_profile or {}).get("Name", ""),
            giver_profile,
            canon_characters=canon_characters,
        )
        != 1
    ):
        return False
    job = profile_role_haystack(giver_profile)
    if not any(token in job for token in ("samurai", "guard", "soldier", "sentinel")):
        return False
    if any(
        token in job
        for token in (
            "captain",
            "commander",
            "officer",
            "leader",
            "general",
            "paladin",
            "inquisitor",
            "warden",
        )
    ):
        return False
    return True


def is_barkeep_archetype(giver_profile):
    job = profile_role_haystack(giver_profile)
    return any(
        token in job
        for token in (
            "barman",
            "bartender",
            "barkeep",
            "bar keep",
            "bar-keep",
            "innkeeper",
            "tavernkeeper",
            "tavern keeper",
            "barmaid",
        )
    )


def is_trader_archetype(giver_profile):
    job = profile_role_haystack(giver_profile)
    faction = str((giver_profile or {}).get("Faction", "")).lower()
    return "traders guild" in faction or any(
        token in job for token in ("trader", "merchant", "shopkeeper", "guild", "quartermaster")
    )


def bulk_supply_role(giver_profile):
    if is_barkeep_archetype(giver_profile):
        return "barkeep"
    if is_trader_archetype(giver_profile):
        return "trader"
    return ""


def reward_archetype(giver_profile, importance=1):
    job = profile_role_haystack(giver_profile)
    faction = str((giver_profile or {}).get("Faction", "")).lower()
    if importance >= 3 or any(
        token in job
        for token in (
            "emperor",
            "noble",
            "lord",
            "lady",
            "queen",
            "king",
            "phoenix",
            "commander",
            "captain",
            "inquisitor",
            "high paladin",
        )
    ):
        return "leader"
    if "traders guild" in faction or any(
        token in job for token in ("trader", "merchant", "shopkeeper", "guild", "quartermaster")
    ):
        return "trader"
    if any(
        token in job for token in ("samurai", "guard", "soldier", "paladin", "sentinel", "officer")
    ):
        return "soldier"
    return "poor"


def mission_request_tier(player_context, relation_score=0, faction_stance=0, importance=1):
    money = max(0, int((player_context or {}).get("money", 0) or 0))
    med = (player_context or {}).get("medical", {}) or {}
    hungry = int(med.get("hunger", 300) or 300) < 200
    injured = float(med.get("blood_rate", 0.0) or 0.0) > 0.01
    if max(relation_score, faction_stance) >= 60 or money >= 15000 or importance >= 3:
        tier = 3
    elif max(relation_score, faction_stance) >= 25 or money >= 3000 or importance >= 2:
        tier = 2
    else:
        tier = 1
    if hungry or injured:
        tier = max(1, tier - 1)
    return tier


def mission_target_value(giver_profile, importance, tier, mission_type):
    job = profile_role_haystack(giver_profile)
    faction = str((giver_profile or {}).get("Faction", "")).lower()
    if is_rank_and_file_soldier(giver_profile):
        return {1: 350, 2: 500, 3: 700}[tier]
    if mission_type == "payment":
        return {1: 3000, 2: 20000, 3: 100000}[importance]
    if any(
        token in job for token in ("emperor", "phoenix", "queen", "king", "lord", "lady", "noble")
    ):
        return (
            {1: 20000, 2: 50000, 3: 100000}[tier]
            if "united cities" in faction
            else {
                1: 15000,
                2: 40000,
                3: 80000,
            }[tier]
        )
    if importance >= 3:
        return {1: 10000, 2: 25000, 3: 50000}[tier]
    if importance == 2:
        return {1: 5000, 2: 10000, 3: 20000}[tier]
    return {1: 1200, 2: 3000, 3: 6000}[tier]


def _has_any_keyword(text, keywords):
    return any(keyword in text for keyword in keywords)


def _giver_world_state_blocks_offer(
    giver_name, giver_profile, *, world_state=None, canon_characters=None
):
    ws_ctx = mission_world_state_context(
        giver_name, giver_profile, world_state=world_state, canon_characters=canon_characters
    )
    return ws_ctx.get("blocks_offer", False)


def _giver_matches_disallowed_keywords(name_text, job_text):
    return _has_any_keyword(name_text, MISSION_GIVER_DISALLOWED_KEYWORDS) or _has_any_keyword(
        job_text, MISSION_GIVER_DISALLOWED_KEYWORDS
    )


def _giver_matches_allowed_role(job_text):
    return _has_any_keyword(job_text, MISSION_GIVER_ALLOWED_JOB_KEYWORDS)


def _giver_matches_allowed_faction_name_combo(name_text, faction_text):
    return _has_any_keyword(
        faction_text, MISSION_GIVER_ALLOWED_FACTION_KEYWORDS
    ) and _has_any_keyword(name_text, MISSION_GIVER_ALLOWED_NAME_KEYWORDS)


def can_npc_offer_missions(giver_name, giver_profile, canon_characters=None, world_state=None):
    canon_characters = canon_characters or {}
    profile = giver_profile or {}
    name_key = str(giver_name or "").strip().lower()
    if not name_key:
        return False
    if _giver_world_state_blocks_offer(
        giver_name,
        giver_profile,
        world_state=world_state,
        canon_characters=canon_characters,
    ):
        return False
    if name_key in canon_characters:
        return True

    name = str(profile.get("Name", giver_name) or "").lower()
    job = profile_role_haystack(profile)
    faction = str(profile.get("Faction", "") or "").lower()
    if _giver_matches_disallowed_keywords(name, job):
        return False
    if _giver_matches_allowed_role(job):
        return True
    return _giver_matches_allowed_faction_name_combo(name, faction)


__all__ = [
    "WORLD_STATE_BLOCKED_LIFECYCLES",
    "bulk_supply_role",
    "can_npc_offer_missions",
    "current_town_name",
    "giver_importance",
    "is_barkeep_archetype",
    "is_low_stakes_town_giver",
    "is_rank_and_file_soldier",
    "is_ruler_tier_profile",
    "is_trader_archetype",
    "mission_request_tier",
    "mission_target_value",
    "mission_world_state_context",
    "profile_inventory_names",
    "profile_role_haystack",
    "reward_archetype",
]
