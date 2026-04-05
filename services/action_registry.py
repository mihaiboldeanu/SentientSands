import re
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class ActionSpec:
    canonical: str
    command_aliases: tuple[str, ...] = ()
    parse_aliases: tuple[str, ...] = ()
    llm_tag_prefix: str = "ACTION"
    command_tag_prefix: str | None = None
    command_transform: Callable | None = None
    task_like: bool = False
    default_arg_from_profile: str | None = None


ACTION_SPECS = (
    ActionSpec(
        "ATTACK", command_aliases=("attack",), llm_tag_prefix="ACTION", command_tag_prefix="RAW"
    ),
    ActionSpec("FOLLOW_PLAYER", command_aliases=("follow",)),
    ActionSpec("IDLE", command_aliases=("idle",), task_like=True),
    ActionSpec("PATROL_TOWN", command_aliases=("patrol",)),
    ActionSpec("JOIN_PARTY", command_aliases=("join",)),
    ActionSpec("LEAVE", command_aliases=("leave",), default_arg_from_profile="Faction"),
    ActionSpec("FREE_PLAYER", command_aliases=("free",)),
    ActionSpec("BREAKOUT_PLAYER", command_aliases=("breakout",)),
    ActionSpec("MOVE_ON_FREE_WILL", command_aliases=("move",)),
    ActionSpec("MOVE_ON_FREE_WILL_FAST", command_aliases=("movefast",)),
    ActionSpec("GO_HOMEBUILDING", command_aliases=("home",)),
    ActionSpec("STAND_AT_SHOPKEEPER_NODE", command_aliases=("shop",)),
    ActionSpec("RAID_TOWN", command_aliases=("raid",)),
    ActionSpec("TRAVEL_TO_TARGET_TOWN", command_aliases=("travel",)),
    ActionSpec("JOB_MEDIC", command_aliases=("medic",)),
    ActionSpec("FIND_AND_RESCUE", command_aliases=("rescue",)),
    ActionSpec("JOB_REPAIR_ROBOT", command_aliases=("repair",)),
    ActionSpec("NOTIFY", command_aliases=("notify",)),
    ActionSpec("GIVE_CATS", command_aliases=("give_cats",)),
    ActionSpec("TAKE_CATS", command_aliases=("take_cats",)),
    ActionSpec("TAKE_ITEM", command_aliases=("take_item", "take")),
    ActionSpec("DROP_ITEM", command_aliases=("drop",)),
    ActionSpec("SPAWN_ITEM", command_aliases=("spawn",)),
    ActionSpec("MISSION_UPDATE"),
    ActionSpec("GIVE_ITEM"),
    ActionSpec("FACTION_RELATIONS", command_aliases=("relations",)),
    ActionSpec("ATTACK_TOWN"),
    ActionSpec("RELEASE_PLAYER"),
    ActionSpec("RELEASE_PRISONER"),
    ActionSpec("BREAKOUT_PRISONER"),
    ActionSpec("JUDGMENT", llm_tag_prefix="RAW"),
)

ACTION_BY_CANONICAL = {spec.canonical: spec for spec in ACTION_SPECS}

ACTION_CATEGORY_MEMBERS = {
    "basic": frozenset(
        {
            "ATTACK",
            "JOIN_PARTY",
            "FOLLOW_PLAYER",
            "LEAVE",
            "IDLE",
        }
    ),
    "trade": frozenset(
        {
            "GIVE_ITEM",
            "TAKE_ITEM",
            "GIVE_CATS",
            "TAKE_CATS",
            "DROP_ITEM",
            "STAND_AT_SHOPKEEPER_NODE",
        }
    ),
    "recruitment": frozenset(
        {
            "TAKE_CATS",
            "TAKE_ITEM",
            "JOIN_PARTY",
            "FOLLOW_PLAYER",
            "LEAVE",
        }
    ),
    "movement": frozenset(
        {
            "IDLE",
            "PATROL_TOWN",
            "MOVE_ON_FREE_WILL",
            "MOVE_ON_FREE_WILL_FAST",
            "GO_HOMEBUILDING",
            "TRAVEL_TO_TARGET_TOWN",
            "STAND_AT_SHOPKEEPER_NODE",
        }
    ),
    "support": frozenset(
        {
            "TAKE_CATS",
            "TAKE_ITEM",
            "JOB_MEDIC",
            "JOB_REPAIR_ROBOT",
            "FIND_AND_RESCUE",
            "FREE_PLAYER",
            "RELEASE_PLAYER",
            "BREAKOUT_PLAYER",
            "RELEASE_PRISONER",
            "BREAKOUT_PRISONER",
        }
    ),
    "combat": frozenset(
        {
            "TAKE_CATS",
            "TAKE_ITEM",
            "ATTACK",
            "RAID_TOWN",
            "ATTACK_TOWN",
        }
    ),
    "notify": frozenset(
        {
            "NOTIFY",
        }
    ),
    "diplomacy": frozenset(
        {
            "TAKE_CATS",
            "TAKE_ITEM",
            "FACTION_RELATIONS",
        }
    ),
    "mission": frozenset(
        {
            "TAKE_ITEM",
            "TAKE_CATS",
            "GIVE_ITEM",
            "GIVE_CATS",
            "SPAWN_ITEM",
            "FACTION_RELATIONS",
            "MISSION_UPDATE",
        }
    ),
    "meta": frozenset(
        {
            "JUDGMENT",
        }
    ),
}

ACTION_TO_CATEGORIES = {}
for category, members in ACTION_CATEGORY_MEMBERS.items():
    for canonical in members:
        ACTION_TO_CATEGORIES.setdefault(canonical, set()).add(category)

TRANSFER_ACTION_CANONICALS = frozenset(
    {
        "TAKE_ITEM",
        "GIVE_ITEM",
        "TAKE_CATS",
        "GIVE_CATS",
        "DROP_ITEM",
        "SPAWN_ITEM",
    }
)

ITEM_COUNT_ACTION_CANONICALS = frozenset(
    {
        "TAKE_ITEM",
        "GIVE_ITEM",
        "DROP_ITEM",
        "SPAWN_ITEM",
    }
)

COMMAND_TO_CANONICAL = {}
PARSE_ALIAS_TO_CANONICAL = {}
for spec in ACTION_SPECS:
    for alias in spec.command_aliases:
        COMMAND_TO_CANONICAL[alias] = spec.canonical
    PARSE_ALIAS_TO_CANONICAL[spec.canonical] = spec.canonical
    for alias in spec.parse_aliases:
        PARSE_ALIAS_TO_CANONICAL[alias] = spec.canonical


def get_action_spec(canonical):
    return ACTION_BY_CANONICAL.get(canonical)


def get_actions_for_categories(categories):
    wanted = set(categories or [])
    selected = []
    for spec in ACTION_SPECS:
        spec_categories = ACTION_TO_CATEGORIES.get(spec.canonical, set())
        if spec_categories.intersection(wanted):
            selected.append(spec.canonical)
    return tuple(selected)


def uncategorized_actions():
    return tuple(
        spec.canonical for spec in ACTION_SPECS if spec.canonical not in ACTION_TO_CATEGORIES
    )


def resolve_command_alias(command):
    return COMMAND_TO_CANONICAL.get(command.lower())


def resolve_parse_alias(keyword):
    keyword = (keyword or "").strip().upper()
    if keyword in PARSE_ALIAS_TO_CANONICAL:
        return PARSE_ALIAS_TO_CANONICAL[keyword]

    for alias, canonical in PARSE_ALIAS_TO_CANONICAL.items():
        if alias == keyword or (alias in keyword and len(keyword) < len(alias) + 3):
            return canonical
    return None


def _pick_default_arg(spec, profile):
    if not spec or not spec.default_arg_from_profile or not profile:
        return ""
    value = profile.get(spec.default_arg_from_profile, "")
    if value and value != "Unknown":
        return str(value)
    return ""


def format_action_tag(canonical, args="", profile=None, prefer_command_format=False):
    spec = get_action_spec(canonical)
    if not spec:
        return None

    final_args = str(args).strip() if args is not None else ""
    if not final_args:
        final_args = _pick_default_arg(spec, profile)

    if prefer_command_format and spec.command_tag_prefix == "RAW":
        return f"[{canonical}{f': {final_args}' if final_args else ''}]"

    if spec.task_like:
        return f"[TASK: {canonical}{f': {final_args}' if final_args else ''}]"

    return f"[ACTION: {canonical}{f': {final_args}' if final_args else ''}]"


def parse_action_tag(action):
    text = str(action or "").strip()
    if not (text.startswith("[") and text.endswith("]")):
        return None, ""
    inner = text[1:-1].strip()
    inner = re.sub(r"^(ACTION|TASK|TAG):\s*", "", inner, flags=re.IGNORECASE).strip()
    if ":" not in inner:
        return inner.upper(), ""
    keyword, args = inner.split(":", 1)
    return keyword.strip().upper(), args.strip()


def dedupe_actions(actions):
    seen = set()
    ordered = []
    for action in actions or []:
        text = str(action or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    return ordered


def append_unique_action(actions, action):
    text = str(action or "").strip()
    if not text:
        return actions
    if text not in set(str(existing or "").strip() for existing in actions or []):
        actions.append(text)
    return actions


def judgment_to_faction_delta(judgment):
    if judgment >= 5:
        return 2
    if judgment >= 4:
        return 1
    if judgment <= -5:
        return -2
    if judgment <= -4:
        return -1
    return 0
