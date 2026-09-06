import logging
import random
import re

from config import (
    NAME_AFFIXES,
    NONE_VALUE,
    SUFFIX_AFFIX_INCIDENCE,
    UNKNOWN,
)
from services.domain_records import resolve_identity_fields, resolve_job_source
from services.identity_resolver_service import (
    is_animal_entity,
    is_canon_character_name,
    is_npc_name_generic,
    relation_from_context,
)
from services.live_context_service import _extract_numeric_id, parse_context_data
from services.profile_store import (
    _get_used_names as _get_used_names,
)
from services.profile_store import (
    _MarkovNameGenerator as _MarkovNameGenerator,
)
from services.profile_store import (
    _resolve_name_pool as _resolve_name_pool,
)
from services.profile_store import (
    create_deterministic_profile,
)
from services.profile_store import generate_unique_lore_name as generate_unique_lore_name
from services.utils import (
    clean_string,
    first_meaningful_value,
)

# lookup_live_context / upsert_live_context / prune_live_contexts moved to
# services.live_context_service (single owner, lock-protected). Re-exported here.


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
            if (
                not isinstance(value, list)
                or not value
                or not any(clean_string(item).lower() == current for item in value if item)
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
    resolved = resolve_identity_fields(ctx_data, origin_fallback=True)
    resolved["original_generic_role"] = ctx_data["original_generic_role"]
    resolved["is_renamed_generic"] = True
    race = resolved["race"]
    job = resolve_job_source(resolved["job"], resolved["original_generic_role"])
    resolved["job"] = job
    faction = resolved["faction"]
    origin_faction = resolved["origin_faction"]
    resolved["is_animal"] = is_animal_entity(new_name, race)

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
        resolved = resolve_identity_fields(char_data)
        resolved_job = resolve_job_source(resolved["job"], original_generic_role)
        resolved["job"] = resolved_job
        resolved["original_generic_role"] = original_generic_role
        resolved["is_renamed_generic"] = True
        resolved["is_animal"] = is_animal_entity(new_name, resolved["race"])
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
    if char_data.get("_transient"):
        return _handle_transient_rename(
            old_name=old_name,
            new_name=new_name,
            char_data=char_data,
            generic_config=generic_config,
            save_character_data_fn=save_character_data_fn,
            serial=serial or _extract_numeric_id(char_data.get("ID")),
        )

    old_id = char_data.get("ID") or serial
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
