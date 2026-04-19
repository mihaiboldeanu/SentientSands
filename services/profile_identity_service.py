import json
import logging
import os
import random
import re
import time
from collections import defaultdict
from typing import Any

from config import (
    ANIMAL_RACES,
    ANIMALS_FACTION,
    GENERIC_KEYWORDS,
    GENERIC_NAMES,
    GENERIC_PREFIXES,
    KENSHI_NAME_POOL,
    LIVE_CONTEXT_MAX_NONCANON,
    LIVE_CONTEXT_STALE_DAYS,
    NAME_AFFIXES,
    NONE_VALUE,
    PLACEHOLDER_BACKSTORIES,
    PLACEHOLDER_PERSONALITIES,
    SUFFIX_AFFIX_INCIDENCE,
    UNKNOWN,
)
from services.file_service import read_json_file
from services.profile_factory import (
    create_deterministic_profile,
    resolve_id,
    resolve_id_for_file,
    try_migrate_renamed_profile_file,
)
from services.utils import (
    clean_string,
    first_meaningful_value,
    is_meaningful_value,
    meaningful_id,
    normalize_profile_lookup,
)
from services.world_state_service import get_lifecycle, is_canon_character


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


def _extract_numeric_id(raw_id: Any) -> str | None:
    if not raw_id:
        return None
    raw_str = str(raw_id)
    if raw_str.lstrip("-").isdigit():
        return raw_str
    if "|" in raw_str:
        parts = raw_str.split("|")
        for part in reversed(parts):
            part = part.strip()
            if part.lstrip("-").isdigit():
                return part
    return None


def extract_id_from_context(context_json):
    if not context_json:
        return None

    try:
        context_data = parse_context_data(context_json)
        if isinstance(context_data, dict):
            # DEBUG: Log what's in the context
            logging.debug(f"EXTRACT_ID: context_data keys = {list(context_data.keys())}")
            logging.debug(
                f"EXTRACT_ID: storage_id={context_data.get('storage_id')}, id={context_data.get('id')}"
            )

            storage_id = _extract_numeric_id(context_data.get("storage_id"))
            if storage_id:
                return storage_id
            id_val = _extract_numeric_id(context_data.get("id"))
            if id_val:
                return id_val
    except Exception as e:
        logging.error(f"EXTRACT_ID: Exception: {e}")
        return None

    return None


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


def _resolve_live_character_state(
    name: str,
    entry: dict[str, Any],
    *,
    canon_characters=None,
    world_state=None,
) -> str:
    explicit_state = first_meaningful_value(entry.get("character_state"))
    if explicit_state:
        return explicit_state
    if not is_canon_character(name, canon_characters):
        return str(entry.get("character_state", "") or "").strip().lower()

    lifecycle = get_lifecycle(world_state or {}, name) or {}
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
    clean_name = normalize_profile_lookup(name)[0]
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
    clean_name = normalize_profile_lookup(name)[0]
    if not clean_name:
        return {}

    existing = live_contexts.get(clean_name, {})
    merged = dict(existing if isinstance(existing, dict) else {})
    # Preserve existing numeric ID - never let source overwrite it with a name
    existing_id = merged.get("storage_id") or merged.get("id")
    has_numeric_id = existing_id and str(existing_id).lstrip("-").isdigit()
    if isinstance(source, dict):
        merged.update(source)
    if has_numeric_id:
        merged["id"] = existing_id
        if "storage_id" not in source:
            merged["storage_id"] = existing_id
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

    protected = {normalize_profile_lookup(name)[0] for name in (protected_names or []) if name}
    removed = 0
    eligible_noncanon = []
    stale_keys = []

    for key, value in list(live_contexts.items()):
        clean_name = normalize_profile_lookup(key)[0]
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
        raw_sid = npc.get("storage_id") or npc.get("id")
        sid = meaningful_id(raw_sid) if raw_sid else ""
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
        if sid:
            entry["storage_id"] = sid
        _copy_context_fields(entry, npc)
        merged = upsert_live_context(
            live_contexts,
            name,
            entry,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )
        if name == primary_npc and sid:
            existing = live_contexts.get(name, {})
            existing_id = existing.get("storage_id") or existing.get("id")
            has_numeric = existing_id and str(existing_id).lstrip("-").isdigit()
            if not has_numeric:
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

        # Never overwrite an existing numeric ID with a name
        existing_ctx = live_contexts.get(primary_npc, {})
        existing_id = existing_ctx.get("storage_id") or existing_ctx.get("id")
        has_numeric_id = existing_id and str(existing_id).lstrip("-").isdigit()

        if has_numeric_id:
            target_id = existing_id
        else:
            raw_ctx_id = ctx_dict.get("id")
            ctx_id = meaningful_id(raw_ctx_id) if raw_ctx_id else ""
            target_id = primary_id if primary_id else (ctx_id or primary_npc)

        target = {
            "id": target_id,
        }
        raw_storage_id = ctx_dict.get("storage_id")
        if raw_storage_id:
            target["storage_id"] = meaningful_id(raw_storage_id)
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


def resolve_profile_context(
    name: Any,
    context: Any = "",
    live_contexts: dict[str, Any] | None = None,
    *,
    id: Any = None,
    characters_dir: str | None = None,
    generic_config=None,
    canon_characters=None,
) -> dict[str, Any]:

    clean_name, clean_id = normalize_profile_lookup(name, id)
    ctx_data = parse_context_data(context)

    live_ctx = {}
    if isinstance(live_contexts, dict):
        live_ctx = live_contexts.get(clean_name) or {}

    merged = dict(live_ctx if isinstance(live_ctx, dict) else {})
    merged.update(ctx_data)
    merged["name"] = clean_name

    # Always prefer numeric ID from id parameter
    if clean_id and str(clean_id).lstrip("-").isdigit():
        merged["id"] = clean_id
        merged["storage_id"] = clean_id
    elif characters_dir:
        storage_id = resolve_id_for_file(characters_dir, clean_name, clean_id)
        merged["id"] = storage_id
    else:
        storage_id = resolve_id(clean_name, clean_id)
        merged["id"] = storage_id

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
    job = resolve_job_source(merged.get("job", NONE_VALUE))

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
    if is_renamed_generic and explicit_job == clean_name and canonical_original_role:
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


def _get_used_names(characters_dir):
    if not os.path.exists(characters_dir):
        return set()

    names = set()
    for filename in os.listdir(characters_dir):
        if not filename.endswith(".json"):
            continue
        filepath = os.path.join(characters_dir, filename)
        try:
            profile = read_json_file(filepath, default=None, log_label=f"used_names:{filename}")
            if profile and isinstance(profile, dict):
                name = profile.get("Name", "")
                if name and name != UNKNOWN:
                    names.add(name.lower())
        except Exception:
            logging.exception("Failed to read used name from file: %s", filename)
    return names


def _resolve_name_pool(gender, names_config, race=""):
    def _merge_nested_pool(bucket):
        if isinstance(bucket, list):
            return bucket
        if isinstance(bucket, dict):
            merged = []
            for sub_list in bucket.values():
                if isinstance(sub_list, list):
                    merged.extend(sub_list)
            if merged:
                return merged
        return []

    gender_key = _gender_key(gender)
    gender_pool = names_config.get(gender_key, {})
    if not gender_pool:
        gender_pool = names_config.get("Neutral", {})
    if not gender_pool:
        return KENSHI_NAME_POOL
    if isinstance(gender_pool, list):
        return gender_pool
    if isinstance(gender_pool, dict):
        clean_race = clean_string(race)
        if race and race in gender_pool:
            race_pool = gender_pool[race]
            if isinstance(race_pool, list):
                return race_pool
            merged = _merge_nested_pool(race_pool)
            if merged:
                return merged
        if clean_race and "hive" in clean_race.lower() and "Hive" in gender_pool:
            hive_pool = gender_pool["Hive"]
            if isinstance(hive_pool, dict):
                lower_race = clean_race.lower()
                for marker, subkey in (
                    ("prince", "Prince"),
                    ("soldier", "Soldier"),
                    ("worker", "Worker"),
                ):
                    if marker in lower_race:
                        specific_pool = hive_pool.get(subkey)
                        if isinstance(specific_pool, list) and specific_pool:
                            return specific_pool
                    merged = _merge_nested_pool(hive_pool)
                    if merged:
                        return merged
            elif isinstance(hive_pool, list):
                return hive_pool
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


_MARKOV_CACHE: dict[tuple[Any, Any], "_MarkovNameGenerator"] = {}


class _MarkovNameGenerator:
    def __init__(self, pool: list[str]):
        self.transitions = defaultdict(list)
        self.max_len = 0
        self._train(pool)

    def _train(self, pool: list[str]):
        if not pool:
            return

        valid_names = [n for n in pool if n]
        if not valid_names:
            return

        self.max_len = max(len(name) for name in valid_names)

        for name in valid_names:
            s = f"  {name}  "
            for i in range(len(s) - 2):
                state = (s[i], s[i + 1])
                next_char = s[i + 2]
                self.transitions[state].append(next_char)

    def generate(self) -> str:
        if not self.transitions:
            return ""

        name = []
        state = (" ", " ")

        while True:
            next_char = random.choice(self.transitions.get(state, [" "]))
            if next_char == " ":
                break
            name.append(next_char)
            state = (state[1], next_char)
            if len(name) >= self.max_len:
                break

        return "".join(name)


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

    if pool:
        cache_key = (gender, race)
        if cache_key not in _MARKOV_CACHE:
            _MARKOV_CACHE[cache_key] = _MarkovNameGenerator(pool)

        generator = _MARKOV_CACHE[cache_key]
        for _ in range(50):
            candidate = generator.generate()
            if candidate and len(candidate) <= generator.max_len:
                if candidate.lower() not in used and candidate.lower() not in canon_used:
                    return candidate

    base = random.choice(pool if pool else KENSHI_NAME_POOL)
    for index in range(1, 1000):
        candidate = f"{base} {index}"
        if candidate.lower() not in used and candidate.lower() not in canon_used:
            return candidate

    return f"{base}_{random.randint(1000, 9999)}"


def _resolve_name_affixes(names_config=None):
    if isinstance(names_config, dict):
        value = names_config.get("Affixes")
        if isinstance(value, list):
            return value
    return NAME_AFFIXES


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


def _is_word_or_phrase_match(needle, haystack):
    clean_needle = clean_string(needle)
    clean_haystack = clean_string(haystack)
    if not clean_needle or not clean_haystack:
        return False
    return (
        re.search(rf"\b{re.escape(clean_needle)}\b", clean_haystack, flags=re.IGNORECASE)
        is not None
    )


def _match_text_conditions(values, haystack):
    if not values:
        return False
    haystack = clean_string(haystack)
    return any(_is_word_or_phrase_match(value, haystack) for value in values)


def _match_list_condition(current_value, allowed_values):
    if not isinstance(allowed_values, list) or not allowed_values:
        return False
    current = clean_string(current_value).lower()
    return any(clean_string(item).lower() == current for item in allowed_values if item)


def _match_race_condition(current_race, allowed_races):
    if not isinstance(allowed_races, list) or not allowed_races:
        return False
    current = clean_string(current_race).lower()
    if not current:
        return False
    for allowed in allowed_races:
        label = clean_string(allowed).lower()
        if not label:
            continue
        if current == label:
            return True
        if label == "hive" and "hive" in current:
            return True
    return False


def _pick_weighted_affix(candidates, rng):
    if not candidates:
        return None
    top_priority = max(int(candidate.get("priority", 0) or 0) for candidate in candidates)
    top_candidates = [
        candidate
        for candidate in candidates
        if int(candidate.get("priority", 0) or 0) == top_priority
    ]
    if len(top_candidates) == 1:
        return top_candidates[0]

    weights = [max(1, int(candidate.get("weight", 1) or 1)) for candidate in top_candidates]
    return rng.choices(top_candidates, weights=weights, k=1)[0]


def _build_affix_match_context(
    base_name,
    original_name,
    *,
    profile_context=None,
    race=UNKNOWN,
    gender=UNKNOWN,
):
    ctx_data = parse_context_data(profile_context)
    return {
        "base_name": clean_string(base_name),
        "original_name": clean_string(original_name),
        "race": clean_string(ctx_data.get("race", race), race),
        "gender": clean_string(ctx_data.get("gender", gender), gender).lower(),
        "faction": clean_string(ctx_data.get("faction", UNKNOWN)),
    }


def _affix_matches_conditions(affix, match_ctx):
    conditions = affix.get("conditions")
    if conditions is None:
        return True
    if not isinstance(conditions, dict):
        return False

    for key, value in conditions.items():
        if key == "original_name_contains":
            if not _match_text_conditions(value, match_ctx["original_name"]):
                return False
            continue
        if key == "race":
            if not _match_race_condition(match_ctx["race"], value):
                return False
            continue
        if key in {"gender", "faction"}:
            if not _match_list_condition(match_ctx[key], value):
                return False
            continue
        return False

    return True


def _iter_matching_affixes(match_ctx, names_config=None):
    for affix in _resolve_name_affixes(names_config):
        if not isinstance(affix, dict):
            continue
        template = str(affix.get("template", ""))
        position = str(affix.get("position", "")).lower().strip()
        if "{name}" not in template or position not in {"prefix", "suffix"}:
            continue
        if _affix_matches_conditions(affix, match_ctx):
            yield affix


def _match_applied_affix(name, names_config=None):
    clean_name = clean_string(name)
    if not clean_name:
        return None

    lore_names = _flatten_known_lore_names(names_config)
    if not lore_names:
        return None

    matches = []
    for affix in _resolve_name_affixes(names_config):
        if not isinstance(affix, dict):
            continue
        template_text = str(affix.get("template", ""))
        position = str(affix.get("position", "")).lower().strip()
        if "{name}" not in template_text or position not in {"prefix", "suffix"}:
            continue
        before, after = template_text.split("{name}", 1)
        if before and not clean_name.startswith(before):
            continue
        if after and not clean_name.endswith(after):
            continue
        middle = clean_name[len(before) :]
        if after:
            middle = middle[: -len(after)]
        if clean_string(middle) not in lore_names:
            continue
        matches.append(
            (
                int(affix.get("priority", 0) or 0),
                len(before) + len(after),
                affix,
            )
        )

    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return matches[0][2]


def is_generated_affix_name(name, names_config=None):
    return _match_applied_affix(name, names_config=names_config) is not None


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
        resolved_job,
        current_name,
    ):
        clean_candidate = clean_string(candidate)
        if not clean_candidate:
            continue
        if clean_candidate == clean_string(current_name) and is_generated_affix_name(
            clean_candidate, names_config=names_config
        ):
            continue
        if is_npc_name_generic(clean_candidate, generic_config or {}):
            return clean_candidate
    return ""


def _pick_matching_affix(
    base_name,
    original_name,
    *,
    names_config=None,
    profile_context=None,
    race=UNKNOWN,
    gender=UNKNOWN,
):
    match_ctx = _build_affix_match_context(
        base_name,
        original_name,
        profile_context=profile_context,
        race=race,
        gender=gender,
    )
    seed = "|".join(
        part
        for part in (
            match_ctx["base_name"],
            match_ctx["original_name"],
            match_ctx["race"],
            match_ctx["gender"],
            match_ctx["faction"],
        )
        if part
    )
    rng = random.Random(seed or match_ctx["base_name"])
    candidates = list(_iter_matching_affixes(match_ctx, names_config=names_config))
    if not candidates:
        return None

    prefix_candidates = [item for item in candidates if item.get("position") == "prefix"]
    if prefix_candidates:
        return _pick_weighted_affix(prefix_candidates, rng)

    if rng.random() >= SUFFIX_AFFIX_INCIDENCE:
        return None
    suffix_candidates = [item for item in candidates if item.get("position") == "suffix"]
    return _pick_weighted_affix(suffix_candidates, rng)


def apply_rename_affixes(
    base_name,
    original_name,
    *,
    names_config=None,
    generic_config=None,
    profile_context=None,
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

    affix = _pick_matching_affix(
        base_name,
        original_name,
        names_config=names_config,
        profile_context=profile_context,
        race=race,
        gender=gender,
    )
    if affix:
        return str(affix.get("template", "{name}")).format(name=base_name).strip()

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
    serial=None,
    characters_dir=None,
):
    if not new_name or not original_name:
        return None
    if is_canon_character_name(original_name, canon_characters):
        logging.info("IDENTITY: %s is canon; skipping generic rename seed", original_name)
        return None
    if not is_npc_name_generic(original_name, generic_config or {}):
        return None

    ctx_data = dict(profile_context or {})
    ctx_data["is_renamed_generic"] = True

    if characters_dir:
        race_ctx = ctx_data.get("race", UNKNOWN)
        gender_ctx = ctx_data.get("gender", "male")
        new_name = _resolve_unique_name(
            new_name, characters_dir, canon_characters=canon_characters,
            names_config=names_config, race=race_ctx, gender=gender_ctx,
        )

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
    job = resolve_job_source(
        ctx_data.get("job", NONE_VALUE),
        ctx_data["original_generic_role"],
    )
    faction = ctx_data.get("faction", UNKNOWN)
    origin_faction = ctx_data.get("origin_faction", faction)

    resolved = {
        "race": race,
        "gender": ctx_data.get("gender", UNKNOWN),
        "faction": faction,
        "origin_faction": origin_faction,
        "job": job,
        "original_generic_role": ctx_data["original_generic_role"],
        "is_renamed_generic": True,
        "is_animal": is_animal_entity(new_name, race),
    }

    if not serial:
        logging.warning(
            "IDENTITY: Cannot seed renamed generic profile '%s' -> '%s' without serial",
            original_name,
            new_name,
        )
        return None
    profile = create_deterministic_profile(
        new_name,
        {
            **ctx_data,
            "race": race,
            "gender": resolved["gender"],
            "faction": faction,
            "origin_faction": origin_faction,
            "job": job,
            "id": serial,
        },
        resolved=resolved,
        original_generic_role=ctx_data["original_generic_role"],
        fallback_job=job,
        relation=relation_from_context(ctx_data),
    )
    save_character_data_fn(serial, profile)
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
    serial=None,
):
    if is_npc_name_generic(old_name, generic_config):
        original_generic_role = clean_string(
            char_data.get("OriginalGenericRole", ""),
            old_name,
        )
        resolved_job = resolve_job_source(
            char_data.get("job", NONE_VALUE),
            original_generic_role,
        )
        resolved = {
            "race": char_data.get("Race", UNKNOWN),
            "gender": char_data.get("Sex", UNKNOWN),
            "faction": char_data.get("Faction", UNKNOWN),
            "origin_faction": char_data.get("OriginFaction", UNKNOWN),
            "job": resolved_job,
            "original_generic_role": original_generic_role,
            "is_renamed_generic": True,
            "is_animal": is_animal_entity(new_name, char_data.get("Race", UNKNOWN)),
        }
        if not serial:
            logging.warning(
                "RENAME: Cannot create transient profile for '%s' -> '%s' without serial",
                old_name,
                new_name,
            )
            return {"status": "error", "message": "Missing serial ID"}, 400
        profile = create_deterministic_profile(
            new_name,
            {
                **(char_data or {}),
                "Name": new_name,
                "id": serial,
                "is_renamed_generic": True,
                "original_generic_role": original_generic_role,
            },
            resolved=resolved,
            original_generic_role=original_generic_role,
            fallback_job=resolved_job,
            relation=relation_from_context(char_data or {}),
        )
        save_character_data_fn(serial, profile)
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


def _resolve_unique_name(new_name, characters_dir, old_name=None, canon_characters=None,
                         names_config=None, race="", gender=""):
    used = _get_used_names(characters_dir)
    if canon_characters:
        used |= {str(n).strip().lower() for n in canon_characters.keys()}

    candidate = new_name
    if candidate.lower() in used and candidate.lower() != old_name.lower():
        candidate = generate_unique_lore_name(
            gender=gender or "male",
            names_config=names_config or {},
            characters_dir=characters_dir,
            canon_characters=canon_characters,
            race=race,
        )
        if candidate.lower() in used:
            candidate = generate_unique_lore_name(
                gender=gender or "male",
                names_config=names_config or {},
                characters_dir=characters_dir,
                canon_characters=canon_characters,
                race=race,
            )
        logging.info("RENAME: Name '%s' taken, using Markov-generated '%s'", new_name, candidate)
    return candidate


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
    names_config=None,
):
    if not old_name or not new_name:
        return {"status": "error", "message": "Missing names"}, 400

    if is_animal_entity(old_name, race):
        return {"status": "ok", "message": "Animals keep generic identities"}, 200
    if is_canon_character_name(old_name, canon_characters):
        return {"status": "ok", "name": old_name, "canon": True}, 200

    gender = (context if isinstance(context, dict) else {}).get("gender", "male")
    new_name = _resolve_unique_name(
        new_name, characters_dir, old_name, canon_characters,
        names_config=names_config, race=race, gender=gender,
    )

    char_data = get_character_data_fn(old_name, context, skip_generate=True)
    if char_data.get("_transient"):
        return _handle_transient_rename(
            old_name=old_name,
            new_name=new_name,
            char_data=char_data,
            generic_config=generic_config,
            save_character_data_fn=save_character_data_fn,
            serial=char_data.get("ID"),
        )

    old_id = char_data.get("ID")
    if not old_id:
        return {"status": "error", "message": "Profile ID resolution failed"}, 500

    if is_npc_name_generic(old_name, generic_config):
        # Preserve OriginalGenericRole - set and forget
        if not char_data.get("OriginalGenericRole"):
            char_data["OriginalGenericRole"] = old_name
        char_data["IsRenamedGeneric"] = True
        # Job from OriginalGenericRole
        char_data["Job"] = resolve_job_source(
            NONE_VALUE,
            char_data.get("OriginalGenericRole", ""),
        )

    char_data["Name"] = new_name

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
    "resolve_id_for_file",
    "resolve_job_source",
    "seed_renamed_generic_profile",
    "upsert_live_context",
]
