from functools import lru_cache

from services.mission_store import load_mission_items
from services.utils import normalize_key


@lru_cache(maxsize=1)
def _catalog_cache():
    raw = load_mission_items()

    categories = {
        name: [str(item).strip() for item in (items or []) if str(item).strip()]
        for name, items in (raw.get("categories", {}) or {}).items()
    }
    named_sets = {
        name: [str(item).strip() for item in (items or []) if str(item).strip()]
        for name, items in (raw.get("named_sets", {}) or {}).items()
    }
    item_values = {
        normalize_key(name): int(value or 0)
        for name, value in (raw.get("item_values", {}) or {}).items()
        if normalize_key(name)
    }

    family_lookup = {}
    family_members = {}
    family_value_lookup = {}
    for family_name, members in (raw.get("item_families", {}) or {}).items():
        family_key = normalize_key(family_name)
        if not family_key:
            continue
        family_lookup[family_key] = family_key
        family_members[family_key] = []
        member_values = []
        for item_name in members or []:
            item_key = normalize_key(item_name)
            if not item_key:
                continue
            family_lookup[item_key] = family_key
            family_members[family_key].append(item_key)
            if item_key in item_values and item_values[item_key] > 0:
                member_values.append(item_values[item_key])
        if member_values:
            family_value_lookup[family_key] = max(member_values)

    bucket_lookup = {}
    for bucket, items in (raw.get("supply_buckets", {}) or {}).items():
        for item in items or []:
            key = normalize_key(item)
            if key:
                bucket_lookup[key] = bucket

    return {
        "categories": categories,
        "named_sets": named_sets,
        "item_values": item_values,
        "family_lookup": family_lookup,
        "family_members": family_members,
        "family_values": family_value_lookup,
        "bucket_lookup": bucket_lookup,
    }


def catalog_items(category):
    return list(_catalog_cache()["categories"].get(category, []))


def catalog_named_set(name):
    return list(_catalog_cache()["named_sets"].get(name, []))


def mission_item_family(value):
    normalized = normalize_key(value)
    if not normalized:
        return ""
    cache = _catalog_cache()
    family_lookup = cache["family_lookup"]
    result = family_lookup.get(normalized)
    if result:
        return result

    for family_key, members in cache["family_members"].items():
        if normalized in family_key or family_key in normalized:
            return family_key
        if any(normalized in member or member in normalized for member in members):
            return family_key
    return normalized


def normalize_requested_items(requested_items):
    merged = {}
    for entry in requested_items or []:
        if isinstance(entry, str):
            name = entry.strip()
            required = 1
            unit_value = 0
        else:
            name = str(entry.get("name", "")).strip()
            required = int(entry.get("required", entry.get("count", 0)) or 0)
            unit_value = int(
                entry.get("unit_value", entry.get("value", entry.get("price", 0))) or 0
            )
        if not name or required <= 0:
            continue
        key = normalize_key(name)
        if key not in merged:
            merged[key] = {"name": name, "required": 0, "delivered": 0, "unit_value": 0}
        merged[key]["required"] += required
        if unit_value > 0:
            merged[key]["unit_value"] = max(int(merged[key].get("unit_value", 0) or 0), unit_value)
    return list(merged.values())


def estimate_item_unit_value(item_name):
    text = normalize_key(item_name)
    if not text:
        return 0
    cache = _catalog_cache()
    explicit_value = cache["item_values"].get(text)
    if explicit_value:
        return explicit_value
    family_key = cache["family_lookup"].get(text)
    if family_key:
        family_value = cache["family_values"].get(family_key)
        if family_value:
            return family_value
    return 0


def mission_requested_value(requested_items, requested_cats):
    total = max(0, int(requested_cats or 0))
    for entry in requested_items or []:
        required = max(0, int(entry.get("required", 0) or 0))
        unit_value = max(0, int(entry.get("unit_value", 0) or 0))
        if unit_value <= 0:
            unit_value = estimate_item_unit_value(entry.get("name", ""))
        total += required * unit_value
    return total


__all__ = [
    "catalog_items",
    "catalog_named_set",
    "estimate_item_unit_value",
    "mission_item_family",
    "mission_requested_value",
    "normalize_requested_items",
]
