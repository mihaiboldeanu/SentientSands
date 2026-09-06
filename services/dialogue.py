"""Game-action catalog and model-dialogue parsing for the fixed DLL contract."""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from services.utils import (
    _strip_reasoning_markup,
    append_unique_action,
    dedupe_actions,
    sanitize_llm_text,
)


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
    ActionSpec("GRANT_MISSION"),
    ActionSpec("UPDATE_MISSION", parse_aliases=("MISSION_UPDATE",)),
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
            "TAKE_CATS",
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
            "SPAWN_ITEM",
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
            "GRANT_MISSION",
            "UPDATE_MISSION",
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


TAG_PATTERN = re.compile(r"\[\s*(?:[^\[\]]|\[[^\[\]]*\])+\s*\]")


@dataclass(frozen=True)
class DialogueLine:
    speaker: str
    text: str


def split_speaker_line(line):
    speaker, sep, text = str(line or "").strip().partition(":")
    return (speaker.strip(), text.strip()) if sep else (None, speaker)


def dialogue_lines(content, primary_npc, speakers, player_name="", strict=False):
    """Only known speaker prefixes are headers; ordinary colons stay in speech."""
    pairs = speakers.items() if isinstance(speakers, dict) else ((name, name) for name in speakers)
    known = {str(alias).casefold(): str(name) for alias, name in pairs}
    known[str(primary_npc).casefold()] = str(primary_npc)
    aliases = {}
    for name in set(known.values()):
        aliases.setdefault(name.split("|", 1)[0].casefold(), []).append(name)
    for alias, names in aliases.items():
        if len(names) == 1:
            known.setdefault(alias, names[0])
    if player_name:
        known[player_name.casefold()] = player_name
    fence = ""
    for raw in _strip_reasoning_markup(str(content or ""), "").splitlines():
        raw = raw.strip()
        if raw.startswith(("```", "~~~")):
            marker = raw[:3]
            fence = "" if marker == fence else fence or marker
            continue
        if not raw or fence:
            continue
        header, text = split_speaker_line(raw)
        speaker = known.get((header or "").casefold())
        if strict and not speaker:
            continue
        if speaker == player_name and player_name:
            continue
        yield DialogueLine(speaker or primary_npc, text if speaker else raw)


def extract_action_keyword(action):
    text = str(action or "").strip()
    # Crowd commands carry a speaker before the bracketed command.
    match = TAG_PATTERN.search(text)
    return _parse_bracket_tag(match.group())[0] if match else ""


def split_dialogue_actions(text):
    """Only a trailing sequence of unquoted registered tags is executable."""
    end, tags = len(text.rstrip()), []
    for match in reversed(list(TAG_PATTERN.finditer(text))):
        if match.end() != end:
            break
        keyword, _ = _parse_bracket_tag(match.group())
        prefix = text[: match.start()]
        if not resolve_parse_alias(keyword) and keyword != "JUDGMENT":
            break
        if len(re.findall(r'(?<!\\)"', prefix)) % 2 or prefix.count("`") % 2:
            break
        if prefix.count("“") != prefix.count("”"):
            break
        tags.append(match.group())
        end = len(prefix.rstrip())
    return text[:end].strip(), list(reversed(tags))


def extract_actions_and_judgments(
    content, mode, primary_data, primary_npc, speakers=None, player_name=""
):
    actions, attributed, judges = [], [], {}
    for line in dialogue_lines(
        content, primary_npc, speakers or [primary_npc], player_name, strict=mode == "yell"
    ):
        if mode != "yell" and line.speaker != primary_npc:
            continue
        for raw in split_dialogue_actions(line.text)[1]:
            keyword, args = _parse_bracket_tag(raw)
            if keyword == "JUDGMENT":
                try:
                    judges[line.speaker] = max(-5, min(5, int(args)))
                except ValueError:
                    logging.debug("Invalid judgment: %s", raw)
                continue
            canonical = resolve_parse_alias(keyword)
            if not canonical:
                continue
            if canonical in ITEM_COUNT_ACTION_CANONICALS:
                args = _normalize_item_action_args(args)
                if not args:
                    continue
            if canonical in {"TAKE_CATS", "GIVE_CATS"}:
                if not args.isdigit() or int(args) <= 0:
                    continue
            tag = format_action_tag(canonical, args, profile=primary_data)
            if mode == "yell":
                attributed.append(f"{line.speaker}: {tag}")
            else:
                actions.append(tag)
    return dedupe_actions(actions), judges or {primary_npc: 0}, dedupe_actions(attributed)


def filter_visible_response(content, mode, npcs, player_name, primary_npc, name_to_id):
    speakers = {name: name for name in npcs or []}
    for name, sid in (name_to_id or {}).items():
        if name in speakers and sid and "|" not in name:
            speakers[f"{name}|{sid}"] = name
    output = []
    for line in dialogue_lines(content, primary_npc, speakers, player_name, strict=mode == "yell"):
        if mode != "yell" and line.speaker != primary_npc:
            continue
        text = sanitize_llm_text(split_dialogue_actions(line.text)[0]).strip()
        if text:
            output.append(f"{line.speaker}: {text}" if mode == "yell" else text)
    return ("\n" if mode == "yell" else " ").join(output) or "..."


def _normalize_item_action_args(args):
    text = re.sub(r"\s+", " ", str(args or "").strip())
    if not text:
        return ""

    parts = [part.strip() for part in text.split(":")]
    if len(parts) >= 2 and re.fullmatch(r"-?\d+", parts[-1]):
        name = ":".join(parts[:-1]).strip()
        count = max(1, int(parts[-1]))
        return f"{name}:{count}" if name else ""

    match = re.match(r"^(.*?)(?:\s+|:\s*)x?(\d+)$", text, flags=re.IGNORECASE)
    if match:
        name = match.group(1).strip(" :")
        count = max(1, int(match.group(2)))
        return f"{name}:{count}" if name else ""

    return f"{text}:1"


def _parse_bracket_tag(raw):
    clean = raw.strip("[] \t")
    while True:
        previous = clean
        clean = re.sub(r"^(ACTION|TASK|TAG):\s*", "", clean, flags=re.IGNORECASE).strip()
        if clean == previous:
            break

    if ":" in clean:
        keyword, args = clean.split(":", 1)
        keyword = keyword.strip().upper()
        args = args.strip()
        if args.upper().startswith(keyword):
            args = re.sub(rf"^{re.escape(keyword)}\s*:?\s*", "", args, flags=re.IGNORECASE).strip()
    else:
        keyword = clean.upper()
        args = ""
    return keyword, args


def apply_judgment_effects(actions, judges, char_datas):
    for judge_name, judgment in judges.items():
        if judgment == 0:
            continue

        judge_data = char_datas.get(judge_name)
        if not judge_data:
            continue

        current_rel = judge_data.get("Relation", 0)
        try:
            current_rel = int(current_rel)
        except Exception:
            current_rel = 0

        new_rel = max(-100, min(100, current_rel + judgment))
        if new_rel != current_rel:
            judge_data["Relation"] = new_rel
            logging.info(
                f"RELATION: {judge_name} personal relation updated "
                f"{current_rel} -> {new_rel} (judgment={judgment})"
            )

        faction_delta = judgment_to_faction_delta(judgment)
        if faction_delta != 0:
            npc_faction = judge_data.get("Faction", "None")
            if npc_faction and npc_faction not in ["None", "Nameless", "No Faction"]:
                faction_tag = format_action_tag(
                    "FACTION_RELATIONS", f"{npc_faction}: {faction_delta}"
                )
                append_unique_action(actions, faction_tag)
                logging.info(
                    f"RELATION: Scheduled faction relation change via {judge_name} "
                    f"for {npc_faction}: {faction_delta}"
                )
