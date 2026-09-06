from typing import Any

from config import (
    ANIMAL_RACES,
    GENERIC_KEYWORDS,
    GENERIC_NAMES,
    GENERIC_PREFIXES,
    NONE_VALUE,
    UNKNOWN,
)
from services.domain_records import resolve_identity_fields
from services.live_context_service import (
    can_join_group_interaction,
    context_numeric_id,
    is_animal_entity,
    lookup_live_context,
    parse_context_data,
)

__all__ = [
    "can_join_group_interaction",
    "is_animal_entity",
]

from services.utils import (
    clean_string,
    first_meaningful_value,
    is_meaningful_value,
    normalize_profile_lookup,
    resolve_id,
)
from services.utils import (
    numeric_id as _extract_numeric_id,
)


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
    explicit_job = resolve_identity_fields(
        ctx_data,
        job_sources=(profile_data.get("Job"), profile_data.get("job")),
    )["job"]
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


def relation_from_context(ctx_data: dict[str, Any]) -> int:
    try:
        return int(float(ctx_data.get("relation", 0)) / 2)
    except (TypeError, ValueError):
        return 0


def resolve_character_id(
    name,
    *,
    context="",
    token=None,
    live_contexts=None,
    name_to_id=None,
    nearby_data=None,
):
    """Explicit instance IDs win over any cached name match."""
    clean_name, name_id = normalize_profile_lookup(name)
    for value in (
        token,
        name_id,
        context_numeric_id(parse_context_data(context)),
        (name_to_id or {}).get(clean_name),
    ):
        if numeric_id := _extract_numeric_id(value):
            return numeric_id
    candidates = {
        context_numeric_id(npc)
        for npc in nearby_data or []
        if isinstance(npc, dict) and npc.get("name") == clean_name
    }
    candidates.discard(None)
    if len(candidates) == 1:
        return candidates.pop()
    if len(candidates) > 1:
        return None
    return context_numeric_id(lookup_live_context(live_contexts, clean_name))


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
    clean_id = _extract_numeric_id(clean_id) or context_numeric_id(ctx_data) or clean_id
    live_ctx = lookup_live_context(live_contexts, clean_name, id=clean_id) if live_contexts else {}

    merged = dict(live_ctx if isinstance(live_ctx, dict) else {})
    merged.update(ctx_data)
    merged["name"] = clean_name

    storage_id = _extract_numeric_id(clean_id) or context_numeric_id(merged)
    merged["id"] = merged["storage_id"] = storage_id or resolve_id(clean_name, clean_id)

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
