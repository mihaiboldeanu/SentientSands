import os
import threading
from copy import deepcopy
from datetime import UTC, datetime

from config import (
    EVENT_STATE_RULES,
    IMPORTANT_BACKSTORY_KEYWORDS,
    ROLE_TOKENS,
    STATE_NOTE_TEMPLATES,
)
from services.domain_records import normalize_world_state_record
from services.faction_service import load_faction_metadata
from services.file_service import read_json_file, write_json_file
from services.utils import display_name, normalize_key, normalize_whitespace

WORLD_STATE_VERSION = 1
WORLD_STATE_FILENAME = "world_state.json"
_WORLD_STATE_LOCK = threading.Lock()

DEFAULT_WORLD_STATE = {
    "version": WORLD_STATE_VERSION,
    "important_characters": {},
    "faction_leaders": {},
    "character_lifecycles": {},
    "observations": [],
}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def matches_any(text: str, keywords) -> bool:
    return any(token in text for token in keywords)


def world_state_path(campaign_dir: str) -> str:
    return os.path.join(campaign_dir, WORLD_STATE_FILENAME)


def normalized_state(world_state: dict | None) -> dict:
    return normalize_world_state_record(world_state or DEFAULT_WORLD_STATE).to_dict()


def write_back(target: dict, new_state: dict) -> None:
    target.clear()
    target.update(new_state)


def ensure_world_state_file(campaign_dir: str) -> None:
    os.makedirs(campaign_dir, exist_ok=True)
    path = world_state_path(campaign_dir)
    if not os.path.exists(path):
        write_json_file(
            path, DEFAULT_WORLD_STATE, indent=2, ensure_ascii=False, log_label=WORLD_STATE_FILENAME
        )


def load_json_file(path: str, default: dict) -> dict:
    if not os.path.exists(path):
        return deepcopy(default)
    data = read_json_file(path, default=None, log_label=os.path.basename(path))
    if not isinstance(data, dict):
        return deepcopy(default)
    merged = deepcopy(default)
    merged.update(data)
    return merged


def save_json_file(path: str, data: dict) -> None:
    write_json_file(path, data, indent=2, ensure_ascii=False, log_label=os.path.basename(path))


def load_world_state(get_campaign_dir) -> dict:
    with _WORLD_STATE_LOCK:
        campaign_dir = get_campaign_dir()
        ensure_world_state_file(campaign_dir)
        return normalized_state(load_json_file(world_state_path(campaign_dir), DEFAULT_WORLD_STATE))


def save_world_state(get_campaign_dir, state: dict) -> None:
    with _WORLD_STATE_LOCK:
        campaign_dir = get_campaign_dir()
        ensure_world_state_file(campaign_dir)
        save_json_file(world_state_path(campaign_dir), normalized_state(state))


def looks_like_leader(name: str, profile: dict | None) -> bool:
    profile = profile or {}
    text = " ".join(
        [
            normalize_whitespace(name),
            normalize_whitespace(profile.get("Job")),
            normalize_whitespace(profile.get("Role")),
            normalize_whitespace(profile.get("Title")),
        ]
    ).lower()
    return matches_any(text, ROLE_TOKENS["leader"])


def looks_important(profile: dict | None) -> bool:
    profile = profile or {}
    text = " ".join(
        [
            normalize_whitespace(profile.get("Name")),
            normalize_whitespace(profile.get("Job")),
            normalize_whitespace(profile.get("Backstory")),
            normalize_whitespace(profile.get("Personality")),
        ]
    ).lower()
    return matches_any(text, IMPORTANT_BACKSTORY_KEYWORDS) or looks_like_leader(
        profile.get("Name"), profile
    )


def is_canon_character(name: str, canon_characters: dict | None = None) -> bool:
    canon_characters = canon_characters or {}
    return isinstance(canon_characters, dict) and bool(canon_characters.get(normalize_key(name)))


def is_character_important(
    name: str, canon_characters: dict | None = None, world_state: dict | None = None
) -> bool:
    key = normalize_key(name)
    if not key:
        return False

    state = normalized_state(world_state)
    if key in state.get("important_characters", {}):
        return True

    canon_characters = canon_characters or {}
    return isinstance(canon_characters, dict) and key in canon_characters


def get_lifecycle(world_state: dict, name: str) -> dict:
    state = normalized_state(world_state)
    return state.get("character_lifecycles", {}).get(normalize_key(name), {})


def get_character_lifecycle_state(world_state: dict, name: str) -> dict:
    return get_lifecycle(world_state, name)


def get_faction_primary_leader(world_state: dict, faction: str) -> str:
    state = normalized_state(world_state)
    return state.get("faction_leaders", {}).get(normalize_whitespace(faction), "")


def faction_has_living_leader(world_state: dict, faction: str) -> bool:
    leader = get_faction_primary_leader(world_state, faction)
    if not leader:
        return False
    lifecycle = get_lifecycle(world_state, leader)
    return str(lifecycle.get("state", "unknown")).lower() not in {"dead", "missing"}


def update_character_state(
    world_state: dict,
    name: str,
    state_value: str,
    *,
    source: str | None = None,
    faction: str | None = None,
    note: str | None = None,
) -> bool:
    if not name:
        return False

    state = normalized_state(world_state)
    key = normalize_key(name)
    lifecycle = state.setdefault("character_lifecycles", {}).setdefault(key, {})

    changed = lifecycle.get("state") != state_value
    lifecycle.update(
        {
            "name": normalize_whitespace(name),
            "state": state_value,
            "last_observed_source": source or lifecycle.get("last_observed_source", "event"),
            "last_observed_at": now_iso(),
        }
    )
    if note:
        lifecycle["last_note"] = note

    if faction:
        state.setdefault("important_characters", {}).setdefault(
            key,
            {
                "name": display_name(name),
                "faction": normalize_whitespace(faction),
                "state": state_value,
                "source": source or "event",
            },
        )

    write_back(world_state, state)
    return changed


def mark_character_dead(
    world_state: dict, name: str, *, source=None, faction=None, observed_at=None
) -> bool:
    if not name:
        return False

    state = normalized_state(world_state)
    key = normalize_key(name)
    lifecycle = state.setdefault("character_lifecycles", {}).setdefault(key, {})

    changed = lifecycle.get("state") != "dead"
    lifecycle.update(
        {
            "name": normalize_whitespace(name),
            "state": "dead",
            "last_observed_source": source or lifecycle.get("last_observed_source", "event"),
            "last_observed_at": observed_at or lifecycle.get("last_observed_at") or now_iso(),
        }
    )

    write_back(world_state, state)
    return changed


def _metadata_leader_name(value: str | None) -> str:
    text = normalize_whitespace(value)
    if not text:
        return ""
    if text.lower().startswith("none"):
        return ""
    return text


def _resolve_metadata_leader_display_name(
    faction: str, leader_name: str, canon_characters: dict | None
) -> str:
    if not isinstance(canon_characters, dict):
        return display_name(leader_name)

    leader_norm = normalize_key(leader_name)
    for raw_name, profile in canon_characters.items():
        if not isinstance(profile, dict):
            continue
        if normalize_whitespace(profile.get("Faction")) != faction:
            continue
        canon_name = normalize_whitespace(profile.get("Name") or raw_name)
        canon_norm = normalize_key(canon_name)
        if (
            canon_norm == leader_norm
            or canon_norm in leader_norm
            or leader_norm in canon_norm
        ):
            return display_name(canon_name)

    return display_name(leader_name)


def seed_canon_characters(world_state: dict, canon_characters: dict | None) -> None:
    if not isinstance(canon_characters, dict):
        return

    state = normalized_state(world_state)
    important = state.setdefault("important_characters", {})
    leaders = state.setdefault("faction_leaders", {})
    faction_metadata = load_faction_metadata()

    for faction_name, meta in faction_metadata.items():
        if not isinstance(meta, dict):
            continue
        faction = normalize_whitespace(faction_name)
        leader_name = _metadata_leader_name(meta.get("Leader"))
        if faction and leader_name and faction not in leaders:
            leaders[faction] = _resolve_metadata_leader_display_name(
                faction,
                leader_name,
                canon_characters,
            )

    for raw_name, profile in canon_characters.items():
        if not isinstance(profile, dict):
            continue
        if not is_canon_character(raw_name, canon_characters):
            continue

        name = display_name(profile.get("Name") or raw_name)
        key = normalize_key(name)
        faction = normalize_whitespace(profile.get("Faction"))

        important.setdefault(
            key,
            {
                "name": name,
                "faction": faction,
                "job": normalize_whitespace(profile.get("Job")),
                "source": "canon",
                "state": "alive",
            },
        )

        if (
            faction
            and faction not in leaders
            and faction not in faction_metadata
            and (looks_like_leader(name, profile) or profile.get("IsFactionLeader"))
        ):
            leaders[faction] = name

    write_back(world_state, state)


def _build_observation_result(
    applied: bool, reason: str, subject: str, state: str, faction: str
) -> dict:
    return {
        "applied": applied,
        "reason": reason,
        "subject": subject,
        "state": state,
        "faction": faction,
    }


def _extract_observation_subject(
    etype: str,
    actor: str,
    target: str,
    msg: str,
    actor_faction: str | None,
    target_faction: str | None,
) -> tuple[str, str, str]:
    subject = target or actor
    faction = target_faction or actor_faction or ""
    text = f"{etype} {msg}".lower()
    return subject, faction, text


def _check_subject_validity(subject: str, faction: str) -> dict | None:
    if not subject:
        return _build_observation_result(False, "no_subject", "", "", faction)
    return None


def _match_state_from_keywords(text: str, subject_name: str, faction: str) -> dict | None:
    for state_value, keywords in EVENT_STATE_RULES:
        if matches_any(text, keywords):
            return _build_observation_result(
                True, f"matched_{state_value}", subject_name, state_value, faction
            )
    return None


def classify_world_observation(
    world_state: dict,
    etype: str,
    actor: str,
    target: str,
    msg: str,
    *,
    actor_faction: str | None = None,
    target_faction: str | None = None,
) -> dict:
    subject, faction, text = _extract_observation_subject(
        etype, actor, target, msg, actor_faction, target_faction
    )

    no_subject_result = _check_subject_validity(subject, faction)
    if no_subject_result:
        return no_subject_result

    subject_name = normalize_whitespace(subject)
    if not is_character_important(subject_name, world_state=world_state):
        return _build_observation_result(False, "not_canon_important", subject_name, "", faction)

    state_match = _match_state_from_keywords(text, subject_name, faction)
    if state_match:
        return state_match

    if target and is_character_important(target, world_state=world_state):
        return _build_observation_result(
            True, "observed_target", normalize_whitespace(target), "observed", target_faction or ""
        )

    if actor and is_character_important(actor, world_state=world_state):
        return _build_observation_result(
            True, "observed_actor", normalize_whitespace(actor), "observed", actor_faction or ""
        )

    return _build_observation_result(False, "no_state_signal", subject_name, "", faction)


def record_world_observation(
    world_state: dict,
    etype: str,
    actor: str,
    target: str,
    msg: str,
    *,
    actor_faction: str | None = None,
    target_faction: str | None = None,
) -> bool:
    result = classify_world_observation(
        world_state,
        etype,
        actor,
        target,
        msg,
        actor_faction=actor_faction,
        target_faction=target_faction,
    )
    if not result["applied"]:
        return False

    subject = result["subject"]
    state_value = result["state"]
    faction = result["faction"] or target_faction or actor_faction

    if state_value == "dead":
        return mark_character_dead(world_state, subject, source=etype, faction=faction)

    return update_character_state(
        world_state,
        subject,
        state_value,
        source=etype,
        faction=faction,
        note=msg if state_value in {"observed", "unconscious", "imprisoned", "enslaved"} else None,
    )


def reconcile_world_state(world_state: dict, canon_characters=None, live_contexts=None) -> dict:
    state = normalized_state(world_state)
    canon_characters = canon_characters or {}
    live_contexts = live_contexts or {}

    seed_canon_characters(state, canon_characters)

    state["important_characters"] = {
        key: value
        for key, value in state.get("important_characters", {}).items()
        if is_canon_character(value.get("name") or key, canon_characters)
    }

    for name, ctx in live_contexts.items():
        if not is_canon_character(name, canon_characters):
            continue
        state.setdefault("important_characters", {}).setdefault(
            normalize_key(name),
            {
                "name": display_name(name),
                "faction": normalize_whitespace(ctx.get("faction") or ctx.get("Faction")),
                "job": normalize_whitespace(ctx.get("job") or ctx.get("Job")),
                "source": "live_context",
                "state": "alive",
            },
        )

    for key, value in state.get("important_characters", {}).items():
        profile = canon_characters.get(normalize_key(value.get("name") or key), {})
        if profile:
            value["name"] = display_name(profile.get("Name") or value.get("name") or key)

    return normalized_state(state)


def build_world_state_prompt_block(world_state: dict, relevant_factions=None, max_items=6) -> str:
    state = normalized_state(world_state)
    important = state.get("important_characters", {})
    lifecycles = state.get("character_lifecycles", {})
    leaders = state.get("faction_leaders", {})
    relevant_factions = [
        normalize_whitespace(f) for f in (relevant_factions or []) if normalize_whitespace(f)
    ]

    lines = []
    for faction in relevant_factions[:max_items]:
        leader = leaders.get(faction)
        if not leader:
            continue
        leader_state = str(lifecycles.get(normalize_key(leader), {}).get("state", "alive")).lower()
        leader_name = display_name(leader)

        if leader_state == "dead":
            lines.append(f"- {faction}: primary leader {leader_name} is dead.")
        elif leader_state in {"missing", "unconscious", "imprisoned", "enslaved"}:
            lines.append(f"- {faction}: primary leader {leader_name} is {leader_state}.")
        else:
            lines.append(f"- {faction}: primary leader {leader_name} is alive.")

    if not lines:
        for key, entry in list(important.items())[:max_items]:
            state_text = str(entry.get("state", "unknown")).lower()
            if state_text == "unknown":
                continue
            name = display_name(entry.get("name", key))
            faction = entry.get("faction", "")
            verb = "is dead" if state_text == "dead" else f"is {state_text}"
            lines.append(f"- {name} ({faction}) {verb}.")

    return "" if not lines else "WORLD STATE:\n" + "\n".join(lines[:max_items])


def build_character_world_state_note(
    world_state: dict, name: str, faction: str | None = None
) -> str:
    lifecycle = (
        normalized_state(world_state).get("character_lifecycles", {}).get(normalize_key(name), {})
    )
    if not lifecycle:
        return ""

    state_text = str(lifecycle.get("state", "unknown")).lower()
    display = display_name(lifecycle.get("name", name))
    faction_text = f" of {faction}" if faction else ""

    if state_text == "observed":
        note = normalize_whitespace(lifecycle.get("last_note"))
        base = STATE_NOTE_TEMPLATES["observed"].format(name=display, faction=faction_text)
        return f"WORLD STATE: {base} {note}".strip() if note else f"WORLD STATE: {base}"

    template = STATE_NOTE_TEMPLATES.get(state_text, "{name}{faction} is {state}.")
    text = template.format(name=display, faction=faction_text, state=state_text)
    return f"WORLD STATE: {text}"
