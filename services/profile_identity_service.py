import json
import logging
import random
import re
import time
from typing import Any

from config import (
    ANIMAL_RACES,
    GENERIC_KEYWORDS,
    GENERIC_NAMES,
    GENERIC_PREFIXES,
    LIVE_CONTEXT_MAX_NONCANON,
    LIVE_CONTEXT_STALE_DAYS,
    NAME_AFFIXES,
    NONE_VALUE,
    SUFFIX_AFFIX_INCIDENCE,
    UNKNOWN,
)
from services import profile_factory as _profile_factory
from services.profile_factory import (
    _get_used_names as _get_used_names,
)
from services.profile_factory import (
    _MarkovNameGenerator as _MarkovNameGenerator,
)
from services.profile_factory import (
    _resolve_name_pool as _resolve_name_pool,
)
from services.profile_factory import (
    create_deterministic_profile,
    resolve_id,
)
from services.utils import (
    clean_string,
    first_meaningful_value,
    is_meaningful_value,
    meaningful_id,
    normalize_profile_lookup,
)
from services.world_state_service import get_lifecycle, is_canon_character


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
    return any(prefix.lower() in lower_clean for prefix in prefixes) or any(
        keyword.lower() in lower_clean for keyword in keywords
    )


def is_canon_character_name(name, canon_characters):
    if not name or not isinstance(canon_characters, dict):
        return False
    clean_name = normalize_profile_lookup(name)[0].lower()
    return bool(clean_name and clean_name in canon_characters)


def is_renamed_generic_profile(data) -> bool:
    return isinstance(data, dict) and bool(
        data.get("IsRenamedGeneric") or data.get("is_renamed_generic")
    )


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
    if is_renamed_generic and canonical_original_role:
        return canonical_original_role
    if is_meaningful_value(explicit_job):
        return explicit_job
    if canonical_original_role:
        return canonical_original_role
    if is_renamed_generic:
        return NONE_VALUE
    if clean_name and is_npc_name_generic(clean_name, generic_config or {}):
        return clean_name
    return NONE_VALUE


def preserve_canonical_profile_identity(profile, context=None, *, generic_config=None):
    profile_data = dict(profile or {})
    ctx_data = context if isinstance(context, dict) else {}

    name = clean_string(
        profile_data.get("Name", ""),
        clean_string(ctx_data.get("name", ""), clean_string(ctx_data.get("Name", ""))),
    )
    is_renamed_generic = is_renamed_generic_profile(profile_data) or bool(
        ctx_data.get("is_renamed_generic") or ctx_data.get("IsRenamedGeneric")
    )
    original_generic_role = first_meaningful_value(
        profile_data.get("OriginalGenericRole", ""),
        profile_data.get("original_generic_role", ""),
        ctx_data.get("original_generic_role", ""),
        ctx_data.get("OriginalGenericRole", ""),
        default="",
    )
    original_generic_role = resolve_original_generic_role(
        name,
        original_generic_role,
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )
    explicit_job = resolve_job_source(
        ctx_data.get("job", NONE_VALUE),
        ctx_data.get("role", NONE_VALUE),
        ctx_data.get("title", NONE_VALUE),
        profile_data.get("Job", NONE_VALUE),
        profile_data.get("job", NONE_VALUE),
    )
    resolved_job = resolve_effective_job(
        name,
        explicit_job,
        original_generic_role,
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )

    if original_generic_role:
        profile_data["OriginalGenericRole"] = original_generic_role
    if is_renamed_generic:
        profile_data["IsRenamedGeneric"] = True
    if resolved_job not in (NONE_VALUE, UNKNOWN):
        profile_data["Job"] = resolved_job
    return profile_data


def merge_live_context_profile(profile, live_ctx=None, *, generic_config=None):
    merged = dict(profile or {})
    ctx = live_ctx or {}

    for src_key, dst_key in (("faction", "Faction"), ("origin_faction", "OriginFaction")):
        value = ctx.get(src_key)
        if value not in (None, "", []):
            merged[dst_key] = value

    if isinstance(ctx.get("inventory"), list):
        merged["inventory"] = ctx.get("inventory")
    return preserve_canonical_profile_identity(merged, ctx, generic_config=generic_config)


def resolve_job_source(*sources):
    result = first_meaningful_value(*sources, default=NONE_VALUE)
    return result if result not in (NONE_VALUE, UNKNOWN) else NONE_VALUE


def is_animal_entity(name="", race=""):
    haystacks = [str(name or "").lower(), str(race or "").lower()]
    return any(keyword.lower() in haystack for keyword in ANIMAL_RACES for haystack in haystacks)


def can_join_group_interaction(name="", race=""):
    return not is_animal_entity(name, race)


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
    for part in reversed(str(raw_id).split("|")):
        part = part.strip()
        if part.lstrip("-").isdigit():
            return part
    return None


def resolve_character_id(
    name: Any,
    *,
    context: Any = "",
    token: Any = None,
    live_contexts: dict[str, dict[str, Any]] | None = None,
    name_to_id: dict[str, Any] | None = None,
    nearby_data: list[dict[str, Any]] | None = None,
) -> str | None:
    clean_name = normalize_profile_lookup(name)[0]
    if context:
        try:
            context_data = parse_context_data(context)
            for key in ("storage_id", "id"):
                context_id = _extract_numeric_id(context_data.get(key))
                if context_id:
                    return context_id
        except Exception as exc:
            logging.error(f"EXTRACT_ID: Exception: {exc}")

    token_id = _extract_numeric_id(token)
    if token_id:
        return token_id

    mapped_id = meaningful_id((name_to_id or {}).get(clean_name)) if name_to_id else ""
    mapped_numeric = _extract_numeric_id(mapped_id)
    if mapped_numeric:
        return mapped_numeric

    for npc in nearby_data or []:
        if not isinstance(npc, dict) or npc.get("name", "") != clean_name:
            continue
        nearby_numeric = _extract_numeric_id(meaningful_id(npc.get("id") or npc.get("storage_id")))
        if nearby_numeric:
            return nearby_numeric

    entry = lookup_live_context(live_contexts, clean_name)
    return _extract_numeric_id(entry.get("storage_id") or entry.get("id")) if entry else None


def _touch_live_context_metadata(
    name: str,
    entry: dict[str, Any],
    *,
    current_day: int | None = None,
    canon_characters=None,
    world_state=None,
) -> dict[str, Any]:
    clean_name = normalize_profile_lookup(name)[0]
    for source in (entry, {"day": current_day}):
        if not isinstance(source, dict):
            continue
        day = source.get("day")
        if day in (None, ""):
            continue
        try:
            entry["_last_seen_day"] = int(day)
            break
        except Exception:
            continue
    entry["_last_seen_at"] = time.monotonic()

    if is_canon_character(clean_name, canon_characters):
        entry["_pinned_canon"] = True
        explicit_state = first_meaningful_value(entry.get("character_state"))
        if explicit_state:
            entry["character_state"] = explicit_state
        else:
            lifecycle_state = str(
                (get_lifecycle(world_state or {}, clean_name) or {}).get("state", "") or ""
            ).strip().lower()
            entry["character_state"] = (
                lifecycle_state if lifecycle_state and lifecycle_state != "unknown" else "alive"
            )
    elif "character_state" in entry:
        entry["character_state"] = str(entry.get("character_state", "") or "").strip().lower()
    return entry


def build_live_context_key(
    name: Any, source: dict[str, Any] | None = None, *, id: Any = None
) -> str:
    clean_name = normalize_profile_lookup(name)[0]
    numeric_id = _extract_numeric_id(
        id
        if id not in (None, "")
        else ((source or {}).get("storage_id") or (source or {}).get("id"))
    )
    return f"{clean_name}|{numeric_id}" if clean_name and numeric_id else clean_name


def lookup_live_context(
    live_contexts: dict[str, dict[str, Any]] | None,
    name: Any,
    *,
    id: Any = None,
) -> dict[str, Any]:
    if not isinstance(live_contexts, dict):
        return {}

    clean_name, clean_id = normalize_profile_lookup(name, id)
    numeric_id = _extract_numeric_id(clean_id)
    if clean_name and numeric_id:
        exact = live_contexts.get(build_live_context_key(clean_name, id=numeric_id))
        if isinstance(exact, dict):
            return exact

    if numeric_id:
        for value in live_contexts.values():
            if not isinstance(value, dict):
                continue
            entry_id = _extract_numeric_id(value.get("storage_id") or value.get("id"))
            if entry_id == numeric_id:
                return value

    direct = live_contexts.get(clean_name)
    if isinstance(direct, dict):
        return direct

    clean_name_lower = clean_name.lower()
    for key, value in live_contexts.items():
        key_name = normalize_profile_lookup(key)[0].lower()
        if key_name == clean_name_lower and isinstance(value, dict):
            return value
    return {}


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

    storage_key = build_live_context_key(clean_name, source)
    existing = lookup_live_context(
        live_contexts, clean_name, id=(source or {}).get("storage_id")
    ) or lookup_live_context(live_contexts, clean_name, id=(source or {}).get("id"))
    merged = dict(existing if isinstance(existing, dict) else {})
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
    live_contexts[storage_key] = merged
    if storage_key != clean_name:
        legacy = live_contexts.get(clean_name)
        legacy_id = _extract_numeric_id(
            (legacy or {}).get("storage_id") or (legacy or {}).get("id")
        )
        if legacy_id in (
            None,
            "",
            _extract_numeric_id(merged.get("storage_id") or merged.get("id")),
        ):
            live_contexts.pop(clean_name, None)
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

    for key in (
        "race",
        "faction",
        "gender",
        "origin_faction",
        "original_generic_role",
        "memories",
        "is_trader",
        "in_shop",
        "money",
        "current_goal",
        "character_state",
    ):
        value = source.get(key)
        if value not in (None, "", []):
            target[key] = value


def register_nearby_live_contexts(
    live_contexts: dict[str, dict[str, Any]],
    nearby: list[dict[str, Any]],
    *,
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
        upsert_live_context(
            live_contexts,
            name,
            entry,
            current_day=current_day,
            canon_characters=canon_characters,
            world_state=world_state,
        )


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

        existing_ctx = lookup_live_context(live_contexts, primary_npc, id=primary_id)
        existing_id = existing_ctx.get("storage_id") or existing_ctx.get("id")
        has_numeric_id = existing_id and str(existing_id).lstrip("-").isdigit()
        if has_numeric_id:
            target_id = existing_id
        else:
            raw_ctx_id = ctx_dict.get("id")
            ctx_id = meaningful_id(raw_ctx_id) if raw_ctx_id else ""
            target_id = primary_id if primary_id else (ctx_id or primary_npc)

        target = {"id": target_id}
        raw_storage_id = ctx_dict.get("storage_id")
        if raw_storage_id:
            target["storage_id"] = meaningful_id(raw_storage_id)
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
    generic_config=None,
    canon_characters=None,
) -> dict[str, Any]:
    clean_name, clean_id = normalize_profile_lookup(name, id)
    ctx_data = parse_context_data(context)
    live_ctx = lookup_live_context(live_contexts, clean_name, id=clean_id) if live_contexts else {}

    merged = dict(live_ctx if isinstance(live_ctx, dict) else {})
    merged.update(ctx_data)
    merged["name"] = clean_name

    if clean_id and str(clean_id).lstrip("-").isdigit():
        merged["id"] = clean_id
        merged["storage_id"] = clean_id
    else:
        merged["id"] = resolve_id(clean_name, clean_id)

    race = merged.get("race", UNKNOWN)
    is_renamed_generic = is_renamed_generic_profile(merged)
    original_generic_role = resolve_original_generic_role(
        clean_name,
        merged.get("original_generic_role", "") or merged.get("OriginalGenericRole", ""),
        generic_config,
        is_renamed_generic=is_renamed_generic,
    )
    merged.update(
        {
            "race": race,
            "gender": merged.get("gender", UNKNOWN),
            "faction": merged.get("faction", merged.get("factionID", UNKNOWN)),
            "origin_faction": merged.get("origin_faction", UNKNOWN),
            "job": resolve_effective_job(
                clean_name,
                merged.get("job", NONE_VALUE),
                original_generic_role,
                generic_config,
                is_renamed_generic=is_renamed_generic,
            ),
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


def generate_unique_lore_name(*args, **kwargs):
    original_get_used_names = _profile_factory._get_used_names
    _profile_factory._get_used_names = _get_used_names
    try:
        return _profile_factory.generate_unique_lore_name(*args, **kwargs)
    finally:
        _profile_factory._get_used_names = original_get_used_names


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


def _affix_matches_conditions(affix, match_ctx):
    conditions = affix.get("conditions")
    if conditions is None:
        return True
    if not isinstance(conditions, dict):
        return False

    for key, value in conditions.items():
        if key == "original_name_contains":
            haystack = clean_string(match_ctx["original_name"])
            if not value or not any(
                haystack
                and clean_string(item)
                and re.search(
                    rf"\b{re.escape(clean_string(item))}\b",
                    haystack,
                    flags=re.IGNORECASE,
                )
                for item in value
            ):
                return False
            continue
        if key == "race":
            current = clean_string(match_ctx["race"]).lower()
            if not isinstance(value, list) or not value or not current:
                return False
            if not any(
                (label := clean_string(item).lower())
                and (current == label or (label == "hive" and "hive" in current))
                for item in value
            ):
                return False
            continue
        if key in {"gender", "faction"}:
            current = clean_string(match_ctx[key]).lower()
            if not isinstance(value, list) or not value or not any(
                clean_string(item).lower() == current for item in value if item
            ):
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
        if "{name}" in template and position in {"prefix", "suffix"}:
            if _affix_matches_conditions(affix, match_ctx):
                yield affix


def _match_applied_affix(name, names_config=None):
    clean_name = clean_string(name)
    lore_names = _flatten_known_lore_names(names_config)
    if not clean_name or not lore_names:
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
        if clean_string(middle) in lore_names:
            matches.append((int(affix.get("priority", 0) or 0), len(before) + len(after), affix))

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
    for candidate in (ctx_data.get("original_generic_role", ""), resolved_job, current_name):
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
    ctx_data = parse_context_data(profile_context)
    match_ctx = {
        "base_name": clean_string(base_name),
        "original_name": clean_string(original_name),
        "race": clean_string(ctx_data.get("race", race), race),
        "gender": clean_string(ctx_data.get("gender", gender), gender).lower(),
        "faction": clean_string(ctx_data.get("faction", UNKNOWN)),
    }
    seed = "|".join(part for part in match_ctx.values() if part)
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
        new_name = _resolve_unique_name(
            new_name,
            characters_dir,
            old_name=original_name,
            canon_characters=canon_characters,
            names_config=names_config,
            race=ctx_data.get("race", UNKNOWN),
            gender=ctx_data.get("gender", "male"),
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
    job = resolve_job_source(ctx_data.get("job", NONE_VALUE), ctx_data["original_generic_role"])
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
        original_generic_role = clean_string(char_data.get("OriginalGenericRole", ""), old_name)
        resolved_job = resolve_job_source(char_data.get("job", NONE_VALUE), original_generic_role)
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


def _resolve_unique_name(
    new_name,
    characters_dir,
    old_name=None,
    canon_characters=None,
    names_config=None,
    race="",
    gender="",
):
    used = _get_used_names(characters_dir)
    if canon_characters:
        used |= {str(name).strip().lower() for name in canon_characters.keys()}

    candidate = new_name
    old_name_lower = old_name.lower() if old_name else ""
    if candidate.lower() in used and candidate.lower() != old_name_lower:
        for _ in range(2):
            candidate = generate_unique_lore_name(
                gender=gender or "male",
                names_config=names_config or {},
                characters_dir=characters_dir,
                canon_characters=canon_characters,
                race=race,
            )
            if candidate.lower() not in used:
                break
    return candidate


def rename_character_profile(
    old_name,
    new_name,
    *,
    race=UNKNOWN,
    context="",
    serial=None,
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

    ctx_data = parse_context_data(context)
    serial = (
        serial
        or _extract_numeric_id(ctx_data.get("storage_id"))
        or _extract_numeric_id(ctx_data.get("id"))
    )

    char_data = get_character_data_fn(old_name, context, id=serial, skip_generate=True)
    if clean_string(char_data.get("Name", "")) != clean_string(new_name):
        new_name = _resolve_unique_name(
            new_name,
            characters_dir,
            old_name,
            canon_characters,
            names_config=names_config,
            race=race,
            gender=ctx_data.get("gender", "male"),
        )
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
        if not char_data.get("OriginalGenericRole"):
            char_data["OriginalGenericRole"] = old_name
        char_data["IsRenamedGeneric"] = True
        char_data["Job"] = resolve_job_source(NONE_VALUE, char_data.get("OriginalGenericRole", ""))

    char_data["Name"] = new_name
    save_character_data_fn(old_id, char_data)
    return {"status": "ok"}, 200
