import json
import logging
import os
import random
import re
import time
from typing import Any

from config import (
    ANIMAL_RACES,
    CHARACTER_PROFILE_CONFIG,
    GENERIC_KEYWORDS,
    GENERIC_NAMES,
    GENERIC_PREFIXES,
    KENSHI_NAME_POOL,
    LIVE_CONTEXT_CONFIG,
    NAME_PREFIX_TEMPLATES,
    NAME_SUFFIX_TEMPLATES,
    NONE_VALUE,
    UNKNOWN,
)
from services.file_service import read_json_file
from services.utils import (
    clean_string,
    first_meaningful_value,
    is_meaningful_value,
    normalize_profile_lookup,
)
from services.world_state_service import get_character_lifecycle_state, is_canon_character

ANIMALS_FACTION = "Animals"
LIVE_CONTEXT_MAX_NONCANON = max(1, int(LIVE_CONTEXT_CONFIG.get("max_noncanon_entries", 400)))
LIVE_CONTEXT_STALE_DAYS = max(1, int(LIVE_CONTEXT_CONFIG.get("stale_after_game_days", 2)))

PLACEHOLDER_PERSONALITIES = CHARACTER_PROFILE_CONFIG["placeholder_personalities"]
PLACEHOLDER_BACKSTORIES = CHARACTER_PROFILE_CONFIG["placeholder_backstories"]


def sanitize_storage_name(value: Any) -> str:
    return "".join(char for char in str(value) if char.isalnum() or char in (" ", "_", "-")).strip()


def _gender_key(gender: Any) -> str:
    lower = str(gender).lower()
    if lower == "male":
        return "Male"
    if lower == "female":
        return "Female"
    return "Neutral"


def relation_from_context(ctx_data: dict[str, Any]) -> int:
    try:
        return int(float(ctx_data.get("relation", 0)) / 2)
    except (TypeError, ValueError):
        return 0


def parse_context_data(context) -> dict[str, Any]:
    def _normalize_job_aliases(data: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(data or {})
        job = resolve_job_source(
            normalized.get("job", NONE_VALUE),
            normalized.get("role", NONE_VALUE),
            normalized.get("title", NONE_VALUE),
        )
        if is_meaningful_value(job):
            normalized["job"] = job
        normalized.pop("role", None)
        normalized.pop("title", None)
        return normalized

    if isinstance(context, dict):
        return _normalize_job_aliases(context)

    if isinstance(context, str) and context.strip().startswith("{"):
        try:
            parsed = json.loads(context)
            return _normalize_job_aliases(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    return {}


def extract_id_from_context(context_json):
    if not context_json:
        return None

    try:
        context_data = parse_context_data(context_json)
        if isinstance(context_data, dict):
            return context_data.get("storage_id") or context_data.get("id")
    except Exception:
        return None

    return None


def _clean_live_context_name(name: Any) -> str:
    return str(name or "").split("|")[0].strip()


def _resolve_current_day(*sources) -> int | None:
    for source in sources:
        if not isinstance(source, dict):
            continue
        day = source.get("day")
        if day in (None, ""):
            continue
        try:
            return int(day)
        except Exception:
            continue
    return None


def _meaningful_character_state(value: Any) -> str:
    state = str(value or "").strip().lower()
    if state in {"", "unknown", "normal"}:
        return ""
    return state


def _resolve_live_character_state(
    name: str,
    entry: dict[str, Any],
    *,
    canon_characters=None,
    world_state=None,
) -> str:
    explicit_state = _meaningful_character_state(entry.get("character_state"))
    if explicit_state:
        return explicit_state
    if not is_canon_character(name, canon_characters):
        return str(entry.get("character_state", "") or "").strip().lower()

    lifecycle = get_character_lifecycle_state(world_state or {}, name) or {}
    lifecycle_state = str(lifecycle.get("state", "") or "").strip().lower()
    if lifecycle_state and lifecycle_state != "unknown":
        return lifecycle_state
    return "alive"


def _touch_live_context_metadata(
    name: str,
    entry: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = _clean_live_context_name(name)
    day = _resolve_current_day(entry, {"day": current_day})
    if day is not None:
        entry["_last_seen_day"] = day
    entry["_last_seen_at"] = time.monotonic()

    if is_canon_character(clean_name, canon_characters):
        entry["_pinned_canon"] = True
        entry["character_state"] = _resolve_live_character_state(
            clean_name,
            entry,
            canon_characters=canon_characters,
            world_state=world_state,
        )
    return entry


def upsert_live_context(
    live_contexts: dict[str, dict[str, Any]],
    name: Any,
    source: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = _clean_live_context_name(name)
    if not clean_name:
        return {}

    existing = live_contexts.get(clean_name, {})
    merged = dict(existing if isinstance(existing, dict) else {})
    if isinstance(source, dict):
        merged.update(source)
    merged = _touch_live_context_metadata(
        clean_name,
        merged,
        current_day=current_day,
        canon_characters=canon_characters,
        world_state=world_state,
    )
    live_contexts[clean_name] = merged
    return merged


def prune_live_contexts(
    live_contexts: dict[str, dict[str, Any]],
    *,
    current_day: int | None = None,
    canon_characters=None,
    protected_names=None,
) -> int:
    if not isinstance(live_contexts, dict) or not live_contexts:
        return 0

    protected = {_clean_live_context_name(name) for name in (protected_names or []) if name}
    removed = 0
    eligible_noncanon = []
    stale_keys = []

    for key, value in list(live_contexts.items()):
        clean_name = _clean_live_context_name(key)
        if clean_name in protected:
            continue
        if bool((value or {}).get("_pinned_canon")) or is_canon_character(
            clean_name, canon_characters
        ):
            continue

        last_seen_day = value.get("_last_seen_day")
        if current_day is not None and isinstance(last_seen_day, int):
            if current_day - last_seen_day >= LIVE_CONTEXT_STALE_DAYS:
                stale_keys.append(key)
                continue

        eligible_noncanon.append((float(value.get("_last_seen_at", 0.0) or 0.0), key))

    for key in stale_keys:
        if live_contexts.pop(key, None) is not None:
            removed += 1

    overflow = len(eligible_noncanon) - LIVE_CONTEXT_MAX_NONCANON
    if overflow > 0:
        for _, key in sorted(eligible_noncanon, key=lambda item: item[0])[:overflow]:
            if live_contexts.pop(key, None) is not None:
                removed += 1

    return removed


def _copy_context_fields(target: dict[str, Any], source: dict[str, Any]) -> None:
    if not isinstance(target, dict) or not isinstance(source, dict):
        return

    job = resolve_job_source(
        source.get("job", NONE_VALUE),
        source.get("role", NONE_VALUE),
        source.get("title", NONE_VALUE),
    )
    if is_meaningful_value(job):
        target["job"] = job

    field_map = {
        "race": "race",
        "faction": "faction",
        "gender": "gender",
        "origin_faction": "origin_faction",
        "original_generic_role": "original_generic_role",
        "memories": "memories",
        "is_trader": "is_trader",
        "in_shop": "in_shop",
        "money": "money",
        "current_goal": "current_goal",
        "character_state": "character_state",
    }
    for src_key, dst_key in field_map.items():
        value = source.get(src_key)
        if value not in (None, "", []):
            target[dst_key] = value


def register_nearby_live_contexts(
    live_contexts: dict[str, dict[str, Any]],
    nearby: list[dict[str, Any]],
    *,
    primary_npc: str,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> None:
    for npc in nearby:
        name = npc.get("name")
        sid = npc.get("storage_id") or npc.get("id")
        if not name:
            continue

        entry = {
            "id": f"{name}|{sid}" if sid else name,
            "race": npc.get("race", UNKNOWN),
            "faction": npc.get("faction", UNKNOWN),
            "gender": npc.get("gender", UNKNOWN),
            "nearby": [x for x in nearby if x.get("name") != name],
            "player_dist": npc.get("dist", 999.0),
        }
        _copy_context_fields(entry, npc)
        merged = upsert_live_context(
            live_contexts,
            name,
            entry,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )
        if name == primary_npc:
            merged["id"] = f"{name}|{sid}" if sid else name


def register_primary_live_context(
    live_contexts: dict[str, dict[str, Any]],
    *,
    primary_npc: str,
    context: Any,
    primary_id: Any,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> None:
    if not primary_npc or not context:
        return

    try:
        ctx_dict = parse_context_data(context)
        if not ctx_dict:
            return

        target = {
            "id": primary_id if primary_id else (ctx_dict.get("id") or primary_npc),
        }
        if ctx_dict.get("storage_id"):
            target["storage_id"] = ctx_dict.get("storage_id")
        if ctx_dict.get("race"):
            target["race"] = ctx_dict.get("race")
        if ctx_dict.get("faction"):
            target["faction"] = ctx_dict.get("faction")
        if ctx_dict.get("origin_faction"):
            target["origin_faction"] = ctx_dict.get("origin_faction")
        if "nearby" in ctx_dict:
            target["nearby"] = ctx_dict["nearby"]
        if "dist" in ctx_dict:
            target["player_dist"] = ctx_dict["dist"]
        _copy_context_fields(target, ctx_dict)
        upsert_live_context(
            live_contexts,
            primary_npc,
            target,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )
    except Exception as exc:
        logging.error(f"Error registering primary context: {exc}")


def _resolve_storage_id(name: Any, char_id: Any = None) -> str:
    if char_id not in (None, ""):
        return str(char_id).strip()
    return normalize_profile_lookup(name)[0]


def build_character_profile_path(characters_dir: str, storage_id: Any) -> str:
    safe_filename = sanitize_storage_name(storage_id)
    return os.path.join(characters_dir, f"{safe_filename}.json")


def resolve_profile_context(
    name: Any,
    context: Any = "",
    live_contexts: dict[str, Any] | None = None,
    *,
    char_id: Any = None,
    characters_dir: str | None = None,
    generic_config=None,
    canon_characters=None,
) -> dict[str, Any]:
    clean_name, clean_char_id = normalize_profile_lookup(name, char_id)
    ctx_data = parse_context_data(context)

    live_ctx = {}
    if isinstance(live_contexts, dict):
        live_ctx = live_contexts.get(clean_name) or {}

    merged = dict(live_ctx if isinstance(live_ctx, dict) else {})
    merged.update(ctx_data)
    merged["name"] = clean_name

    if clean_char_id not in (None, "") and "id" not in merged:
        merged["id"] = clean_char_id

    if characters_dir:
        storage_id = resolve_existing_storage_id(characters_dir, clean_name, clean_char_id)
    else:
        storage_id = _resolve_storage_id(clean_name, clean_char_id)
    merged["storage_id"] = storage_id

    race = merged.get("race", UNKNOWN)
    gender = merged.get("gender", UNKNOWN)
    faction = merged.get("faction", merged.get("factionID", UNKNOWN))
    origin_faction = merged.get("origin_faction", UNKNOWN)
    is_renamed_generic = is_renamed_generic_profile(merged)
    original_generic_role = resolve_original_generic_role(
        clean_name,
        merged.get("original_generic_role", "") or merged.get("OriginalGenericRole", ""),
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )
    job = resolve_effective_job(
        clean_name,
        merged.get("job", NONE_VALUE),
        original_generic_role,
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )

    merged.update(
        {
            "race": race,
            "gender": gender,
            "faction": faction,
            "origin_faction": origin_faction,
            "job": job,
            "original_generic_role": original_generic_role,
            "is_renamed_generic": is_renamed_generic,
            "is_animal": is_animal_entity(clean_name, race),
            "is_canon": is_canon_character_name(clean_name, canon_characters),
            "is_generic": False
            if is_renamed_generic
            else is_npc_name_generic(clean_name, generic_config or {}),
        }
    )
    return merged


def _profile_selection_score(data: Any) -> tuple[int, int, int, int]:
    if not isinstance(data, dict):
        return (0, 0, 0, 0)

    history_len = len(data.get("ConversationHistory", []) or [])
    personality = clean_string(data.get("Personality", "")).lower()
    generic_penalty = int(
        any(
            token in personality
            for token in ("generic npc", "quiet traveler", "weary wanderer", "weary traveler")
        )
    )
    lore_quality = int(
        is_meaningful_value(data.get("Personality", ""))
        and is_meaningful_value(data.get("Backstory", ""))
    )
    job_quality = int(is_meaningful_value(data.get("Job", NONE_VALUE)))
    return (history_len, lore_quality, job_quality, -generic_penalty)


def resolve_existing_storage_id(characters_dir: str, name: Any, char_id: Any = None) -> str:
    preferred_id = _resolve_storage_id(name, char_id)
    preferred_path = build_character_profile_path(characters_dir, preferred_id)

    name_id = _resolve_storage_id(name, None)
    name_path = build_character_profile_path(characters_dir, name_id)
    preferred_exists = os.path.exists(preferred_path)
    name_exists = os.path.exists(name_path)

    if preferred_exists and name_exists and preferred_id != name_id:
        preferred_data = read_json_file(
            preferred_path, default=None, log_label=f"profile-select:{preferred_id}"
        )
        name_data = read_json_file(name_path, default=None, log_label=f"profile-select:{name_id}")
        if _profile_selection_score(name_data) > _profile_selection_score(preferred_data):
            return name_id
        return preferred_id

    if preferred_exists:
        return preferred_id
    if name_exists:
        return name_id

    return preferred_id


def is_npc_name_generic(name, generic_config):
    if not name:
        return True

    clean_name = normalize_profile_lookup(name)[0]
    if any(keyword.lower() in str(name).lower() for keyword in ANIMAL_RACES):
        return False

    if clean_name in GENERIC_NAMES:
        return True

    generic_config = generic_config or {}
    prefixes = generic_config.get("prefixes") or GENERIC_PREFIXES
    keywords = generic_config.get("keywords") or GENERIC_KEYWORDS
    lower_clean = clean_name.lower()

    if any(prefix.lower() in lower_clean for prefix in prefixes):
        return True
    if any(keyword.lower() in lower_clean for keyword in keywords):
        return True
    return False


def is_canon_character_name(name, canon_characters):
    if not name or not isinstance(canon_characters, dict):
        return False
    clean_name = normalize_profile_lookup(name)[0].lower()
    return bool(clean_name and clean_name in canon_characters)


def is_renamed_generic_profile(data) -> bool:
    if not isinstance(data, dict):
        return False
    return bool(data.get("IsRenamedGeneric") or data.get("is_renamed_generic"))


def resolve_original_generic_role(
    name,
    original_generic_role="",
    generic_config=None,
    is_renamed_generic=False,
):
    recovered = clean_string(original_generic_role)
    if recovered:
        return recovered

    if is_renamed_generic:
        return ""

    clean_name = normalize_profile_lookup(name)[0]
    if clean_name and is_npc_name_generic(clean_name, generic_config or {}):
        return clean_name
    return ""


def resolve_effective_job(
    name,
    explicit_job=NONE_VALUE,
    original_generic_role="",
    generic_config=None,
    is_renamed_generic=False,
):
    explicit_job = clean_string(explicit_job, default=NONE_VALUE)
    if explicit_job.lower() == "animal":
        explicit_job = NONE_VALUE
    canonical_original_role = resolve_original_generic_role(
        name,
        original_generic_role,
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )
    clean_name = normalize_profile_lookup(name)[0]
    if (
        is_renamed_generic
        and explicit_job == clean_name
        and canonical_original_role
    ):
        explicit_job = NONE_VALUE
    if is_meaningful_value(explicit_job):
        return explicit_job

    if canonical_original_role:
        return canonical_original_role

    if is_renamed_generic:
        return NONE_VALUE

    if clean_name and is_npc_name_generic(clean_name, generic_config or {}):
        return clean_name
    return NONE_VALUE


def resolve_job_source(*sources):
    result = first_meaningful_value(*sources, default=NONE_VALUE)
    return result if result not in (NONE_VALUE, UNKNOWN) else NONE_VALUE


def is_animal_entity(name="", race=""):
    haystacks = [str(name or "").lower(), str(race or "").lower()]
    for keyword in ANIMAL_RACES:
        needle = keyword.lower()
        if any(needle in haystack for haystack in haystacks):
            return True
    return False


def can_join_group_interaction(name="", race=""):
    return not is_animal_entity(name, race)


def build_animal_profile(name, race=UNKNOWN, gender=UNKNOWN, faction=ANIMALS_FACTION, relation=0):
    resolved_race = race if is_meaningful_value(race) else name
    resolved_faction = faction if is_meaningful_value(faction) else ANIMALS_FACTION
    return {
        "ID": name,
        "Name": name,
        "Race": resolved_race,
        "Sex": gender if is_meaningful_value(gender) else UNKNOWN,
        "Faction": resolved_faction,
        "OriginFaction": resolved_faction,
        "Job": "Animal",
        "Personality": "An animal driven by instinct, territory, fear, hunger, and curiosity.",
        "Backstory": "A creature of Kenshi that reacts through posture, noise, and motion rather than speech.",
        "CommonKnowledge": "",
        "RegionalKnowledge": "",
        "FactionKnowledge": "",
        "RoleKnowledge": "",
        "Knowledge": "",
        "FactionRules": "",
        "HiddenKnowledge": "",
        "SpeechQuirks": "Growls, snarls, chirps, hisses, bleats, or other animal noises only.",
        "ConversationHistory": [],
        "MemorySummary": "",
        "Relation": relation_from_context({"relation": relation}),
        "IsAnimal": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": True,
    }


def _get_used_names(characters_dir):
    if not os.path.exists(characters_dir):
        return set()

    names = set()
    for filename in os.listdir(characters_dir):
        if not filename.endswith(".json"):
            continue
        base = filename[:-5]
        names.add(base.split("_")[0].lower() if "_" in base else base.lower())
    return names


def _resolve_name_pool(gender, names_config, race=""):
    gender_key = _gender_key(gender)
    gender_pool = names_config.get(gender_key, {})
    if not gender_pool:
        gender_pool = names_config.get("Neutral", {})
    if not gender_pool:
        return KENSHI_NAME_POOL
    if isinstance(gender_pool, list):
        return gender_pool
    if isinstance(gender_pool, dict):
        if race and race in gender_pool:
            race_pool = gender_pool[race]
            if isinstance(race_pool, list):
                return race_pool
            if isinstance(race_pool, dict):
                merged = []
                for sub_list in race_pool.values():
                    if isinstance(sub_list, list):
                        merged.extend(sub_list)
                if merged:
                    return merged
        merged = []
        for sub_pool in gender_pool.values():
            if isinstance(sub_pool, list):
                merged.extend(sub_pool)
            elif isinstance(sub_pool, dict):
                for sub_list in sub_pool.values():
                    if isinstance(sub_list, list):
                        merged.extend(sub_list)
        if merged:
            return merged
    return KENSHI_NAME_POOL


def generate_unique_lore_name(gender, names_config, characters_dir, canon_characters=None, race=""):
    pool = _resolve_name_pool(gender, names_config, race)
    used = _get_used_names(characters_dir)
    canon_used = set()
    if isinstance(canon_characters, dict):
        canon_used = {str(name).strip().lower() for name in canon_characters.keys()}

    available = [
        name for name in pool if name.lower() not in used and name.lower() not in canon_used
    ]
    if available:
        return random.choice(available)

    base = random.choice(pool if pool else KENSHI_NAME_POOL)
    for index in range(1, 1000):
        candidate = f"{base} {index}"
        if candidate.lower() not in used and candidate.lower() not in canon_used:
            return candidate

    return f"{base}_{random.randint(1000, 9999)}"


def _resolve_name_affix_templates(names_config, key, fallback):
    if isinstance(names_config, dict):
        value = names_config.get(key)
        if isinstance(value, dict):
            return value
    return fallback


def _iter_name_pool_values(value):
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                yield clean_string(item)
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _iter_name_pool_values(nested)


def _flatten_known_lore_names(names_config=None):
    if not isinstance(names_config, dict):
        return set()

    names = set()
    for key in ("Male", "Female", "Neutral"):
        names.update(name for name in _iter_name_pool_values(names_config.get(key)) if name)
    return names


def is_generated_affix_name(name, names_config=None):
    clean_name = clean_string(name)
    if not clean_name:
        return False

    lore_names = _flatten_known_lore_names(names_config)
    if not lore_names:
        return False

    for group_name, fallback in (
        ("Prefixes", NAME_PREFIX_TEMPLATES),
        ("Suffixes", NAME_SUFFIX_TEMPLATES),
    ):
        templates = _resolve_name_affix_templates(names_config, group_name, fallback)
        if not isinstance(templates, dict):
            continue
        for template in templates.values():
            template_text = str(template)
            if "{name}" not in template_text:
                continue
            before, after = template_text.split("{name}", 1)
            if before and not clean_name.startswith(before):
                continue
            if after and not clean_name.endswith(after):
                continue
            middle = clean_name[len(before) :]
            if after:
                middle = middle[: -len(after)]
            if clean_string(middle) in lore_names:
                return True
    return False


def resolve_generic_identity_source(
    current_name,
    profile_context=None,
    *,
    generic_config=None,
    names_config=None,
):
    ctx_data = parse_context_data(profile_context)
    resolved_job = resolve_job_source(
        ctx_data.get("job", NONE_VALUE),
        ctx_data.get("role", NONE_VALUE),
        ctx_data.get("title", NONE_VALUE),
    )
    for candidate in (
        ctx_data.get("original_generic_role", ""),
        current_name,
        resolved_job,
    ):
        clean_candidate = clean_string(candidate)
        if not clean_candidate:
            continue
        if is_generated_affix_name(clean_candidate, names_config=names_config):
            continue
        if is_npc_name_generic(clean_candidate, generic_config or {}):
            return clean_candidate
    return ""


def _extract_rename_prefix_template(original_name, names_config=None):
    templates = _resolve_name_affix_templates(names_config, "Prefixes", NAME_PREFIX_TEMPLATES)
    if not isinstance(templates, dict):
        return ""

    source = clean_string(original_name)
    if not source:
        return ""

    matches = []
    for prefix, template in templates.items():
        label = clean_string(prefix)
        if not label or "{name}" not in str(template):
            continue
        match = re.search(rf"\b{re.escape(label)}\b", source, flags=re.IGNORECASE)
        if not match:
            continue
        word_count = len(label.split())
        matches.append((match.start(), word_count, len(label), str(template)))

    if not matches:
        return ""

    matches.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return matches[0][3]


def _pick_rename_suffix_template(base_name, original_name, names_config=None, seed_source=""):
    templates = _resolve_name_affix_templates(names_config, "Suffixes", NAME_SUFFIX_TEMPLATES)
    if not isinstance(templates, dict) or not templates:
        return ""

    seed = "|".join(
        part
        for part in (
            clean_string(seed_source),
            clean_string(original_name),
            clean_string(base_name),
        )
        if part
    )
    rng = random.Random(seed or clean_string(base_name))
    if rng.random() >= 0.025:
        return ""

    valid_templates = [str(template) for template in templates.values() if "{name}" in str(template)]
    if not valid_templates:
        return ""
    return rng.choice(valid_templates)


def apply_rename_affixes(
    base_name,
    original_name,
    *,
    names_config=None,
    generic_config=None,
    race=UNKNOWN,
    gender=UNKNOWN,
    canon_characters=None,
):
    base_name = clean_string(base_name)
    original_name = clean_string(original_name)
    if not base_name or not original_name:
        return base_name
    if is_canon_character_name(original_name, canon_characters):
        return base_name
    if is_animal_entity(original_name, race):
        return base_name
    if not is_npc_name_generic(original_name, generic_config or {}):
        return base_name

    prefix_template = _extract_rename_prefix_template(original_name, names_config=names_config)
    if prefix_template:
        return prefix_template.format(name=base_name).strip()

    suffix_template = _pick_rename_suffix_template(
        base_name,
        original_name,
        names_config=names_config,
        seed_source=f"{gender}|{race}",
    )
    if suffix_template:
        return suffix_template.format(name=base_name).strip()

    return base_name


def seed_renamed_generic_profile(
    new_name,
    original_name,
    *,
    profile_context=None,
    save_character_data_fn,
    generic_config=None,
    names_config=None,
    canon_characters=None,
):
    if not new_name or not original_name:
        return None
    if is_canon_character_name(original_name, canon_characters):
        logging.info("IDENTITY: %s is canon; skipping generic rename seed", original_name)
        return None
    if not is_npc_name_generic(original_name, generic_config or {}):
        return None

    from services.profile_generation_service import create_deterministic_profile

    ctx_data = dict(profile_context or {})
    ctx_data["is_renamed_generic"] = True
    canonical_source = resolve_generic_identity_source(
        original_name,
        ctx_data,
        generic_config=generic_config,
        names_config=names_config,
    )
    ctx_data["original_generic_role"] = first_meaningful_value(
        clean_string(ctx_data.get("original_generic_role", "")),
        clean_string(canonical_source),
        clean_string(original_name),
        default="",
    )
    race = ctx_data.get("race", UNKNOWN)
    job = resolve_effective_job(
        new_name,
        ctx_data.get("job", NONE_VALUE),
        ctx_data["original_generic_role"],
        generic_config,
        is_renamed_generic=True,
    )
    faction = ctx_data.get("faction", UNKNOWN)
    origin_faction = ctx_data.get("origin_faction", faction)
    profile = create_deterministic_profile(
        new_name,
        {
            **ctx_data,
            "race": race,
            "gender": ctx_data.get("gender", UNKNOWN),
            "faction": faction,
            "origin_faction": origin_faction,
            "job": job,
            "storage_id": new_name,
        },
        generic_config=generic_config,
    )
    save_character_data_fn(new_name, profile)
    logging.info(
        "IDENTITY: Seeded renamed generic profile '%s' -> '%s' with job '%s'",
        original_name,
        new_name,
        job,
    )
    return profile


def _handle_transient_rename(
    old_name,
    new_name,
    char_data,
    generic_config,
    save_character_data_fn,
):
    if is_npc_name_generic(old_name, generic_config):
        from services.profile_generation_service import create_deterministic_profile

        profile = create_deterministic_profile(
            new_name,
            {
                **(char_data or {}),
                "Name": new_name,
                "ID": new_name,
                "storage_id": new_name,
                "is_renamed_generic": True,
                "original_generic_role": clean_string(
                    char_data.get("OriginalGenericRole", ""),
                    old_name,
                ),
            },
            generic_config=generic_config,
        )
        save_character_data_fn(new_name, profile)
        logging.info(
            "RENAME: Seeded placeholder profile for renamed generic NPC '%s' -> '%s'",
            old_name,
            new_name,
        )
        return {"status": "ok", "new_id": new_name}, 200

    logging.info(
        "RENAME: No persistent profile for %s, renaming aborted (will create new on next chat)",
        old_name,
    )
    return {"status": "ok", "message": "No profile to rename"}, 200


def rename_character_profile(
    old_name,
    new_name,
    *,
    race=UNKNOWN,
    context="",
    get_character_data_fn,
    save_character_data_fn,
    generic_config,
    characters_dir,
    canon_characters=None,
):
    if not old_name or not new_name:
        return {"status": "error", "message": "Missing names"}, 400

    if is_animal_entity(old_name, race):
        return {"status": "ok", "message": "Animals keep generic identities"}, 200
    if is_canon_character_name(old_name, canon_characters):
        return {"status": "ok", "name": old_name, "canon": True}, 200

    char_data = get_character_data_fn(old_name, context, skip_generate=True)
    if char_data.get("_transient"):
        return _handle_transient_rename(
            old_name=old_name,
            new_name=new_name,
            char_data=char_data,
            generic_config=generic_config,
            save_character_data_fn=save_character_data_fn,
        )

    old_id = char_data.get("ID")
    if not old_id:
        return {"status": "error", "message": "Profile ID resolution failed"}, 500

    if is_npc_name_generic(old_name, generic_config):
        canonical_role = clean_string(
            char_data.get("OriginalGenericRole", ""),
            old_name,
        )
        char_data.setdefault("OriginalGenericRole", canonical_role or old_name)
        char_data["IsRenamedGeneric"] = True
        char_data["Job"] = resolve_effective_job(
            new_name,
            char_data.get("Job", NONE_VALUE),
            char_data.get("OriginalGenericRole", ""),
            generic_config,
            is_renamed_generic=True,
        )

    char_data["Name"] = new_name

    from services.profile_store import try_migrate_renamed_profile_file

    migrated = try_migrate_renamed_profile_file(
        old_name=old_name,
        new_name=new_name,
        old_id=old_id,
        char_data=char_data,
        characters_dir=characters_dir,
    )
    if migrated is not None:
        return migrated

    save_character_data_fn(old_id, char_data)
    return {"status": "ok"}, 200


__all__ = [
    "ANIMALS_FACTION",
    "LIVE_CONTEXT_MAX_NONCANON",
    "LIVE_CONTEXT_STALE_DAYS",
    "PLACEHOLDER_BACKSTORIES",
    "PLACEHOLDER_PERSONALITIES",
    "apply_rename_affixes",
    "build_animal_profile",
    "build_character_profile_path",
    "can_join_group_interaction",
    "extract_id_from_context",
    "generate_unique_lore_name",
    "is_animal_entity",
    "is_canon_character_name",
    "is_generated_affix_name",
    "is_npc_name_generic",
    "is_renamed_generic_profile",
    "parse_context_data",
    "prune_live_contexts",
    "resolve_original_generic_role",
    "rename_character_profile",
    "register_nearby_live_contexts",
    "register_primary_live_context",
    "relation_from_context",
    "resolve_effective_job",
    "resolve_generic_identity_source",
    "resolve_profile_context",
    "resolve_existing_storage_id",
    "resolve_job_source",
    "sanitize_storage_name",
    "seed_renamed_generic_profile",
    "upsert_live_context",
]
