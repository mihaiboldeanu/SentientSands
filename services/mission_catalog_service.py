import re

from services.mission_store import load_mission_items


def normalize_item_name(value):
    return re.sub(r"\s+", " ", str(value or "").strip()).lower()


def catalog_item_families():
    lookup = {}
    item_families = load_mission_items().get("item_families", {}) or {}
    for family_name, members in item_families.items():
        family_key = normalize_item_name(family_name)
        if not family_key:
            continue
        lookup[family_key] = family_key
        for item_name in members or []:
            item_key = normalize_item_name(item_name)
            if item_key:
                lookup[item_key] = family_key
    return lookup


def catalog_items(category):
    items = (load_mission_items().get("categories", {}) or {}).get(category, []) or []
    return [str(item).strip() for item in items if str(item).strip()]


def catalog_named_set(name):
    items = (load_mission_items().get("named_sets", {}) or {}).get(name, []) or []
    return [str(item).strip() for item in items if str(item).strip()]


def catalog_named_set_lookup(name):
    return {normalize_item_name(item) for item in catalog_named_set(name)}


def catalog_item_values():
    return {
        normalize_item_name(name): int(value or 0)
        for name, value in (load_mission_items().get("item_values", {}) or {}).items()
        if normalize_item_name(name)
    }


def catalog_bucket_lookup():
    lookup = {}
    for bucket, items in (load_mission_items().get("supply_buckets", {}) or {}).items():
        for item in items or []:
            key = normalize_item_name(item)
            if key:
                lookup[key] = bucket
    return lookup


def mission_item_family(value):
    normalized = normalize_item_name(value)
    family_lookup = catalog_item_families()
    result = family_lookup.get(normalized)
    if result:
        return result
    for key, family in family_lookup.items():
        if family != key and normalized in key:
            return family
    return normalized


def pick_existing_items(preferred_names, category=None, limit=None):
    catalog_names = (
        {normalize_item_name(name): name for name in catalog_items(category)} if category else {}
    )
    chosen = []
    seen = set()
    for name in preferred_names:
        normalized = normalize_item_name(name)
        if category:
            resolved = catalog_names.get(normalized)
            if not resolved:
                continue
        else:
            resolved = str(name).strip()
        if not resolved or normalized in seen:
            continue
        chosen.append(resolved)
        seen.add(normalized)
        if limit and len(chosen) >= limit:
            break
    return chosen


def catalog_expensive_items(min_value=1000, limit=None, excluded_families=None):
    values = catalog_item_values()
    excluded_families = set(excluded_families or [])
    items = []
    for item_name, item_value in sorted(values.items(), key=lambda pair: (-pair[1], pair[0])):
        if item_value < min_value:
            continue
        if mission_item_family(item_name) in excluded_families:
            continue
        items.append(item_name)
        if limit and len(items) >= limit:
            break
    return items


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
        key = normalize_item_name(name)
        if key not in merged:
            merged[key] = {"name": name, "required": 0, "delivered": 0, "unit_value": 0}
        merged[key]["required"] += required
        if unit_value > 0:
            merged[key]["unit_value"] = max(int(merged[key].get("unit_value", 0) or 0), unit_value)
    return list(merged.values())


def mission_requested_value(requested_items, requested_cats):
    total = max(0, int(requested_cats or 0))
    for entry in requested_items or []:
        required = max(0, int(entry.get("required", 0) or 0))
        unit_value = max(0, int(entry.get("unit_value", 0) or 0))
        if unit_value <= 0:
            unit_value = estimate_item_unit_value(entry.get("name", ""))
        total += required * unit_value
    return total


def reward_overlaps_requested(reward_name, requested_items):
    reward_family = mission_item_family(reward_name)
    return any(
        mission_item_family(entry.get("name", "")) == reward_family
        for entry in (requested_items or [])
    )


def estimate_item_unit_value(item_name):
    text = normalize_item_name(item_name)
    explicit_values = catalog_item_values()
    if text in explicit_values:
        return explicit_values[text]
    for needle, value in explicit_values.items():
        if needle in text:
            return value
    if any(
        token in text
        for token in ("helmet", "boots", "pants", "shirt", "armour", "armor", "robe", "vest")
    ):
        return 900
    if any(
        token in text
        for token in ("blade", "weapon", "sabre", "club", "polearm", "hacker", "crossbow")
    ):
        return 1400
    if any(token in text for token in ("medkit", "bandage", "splint")):
        return 500
    if any(token in text for token in ("food", "ration", "meat", "bread")):
        return 120
    return 250


def classify_supply_bucket(item_name):
    text = normalize_item_name(item_name)
    bucket_lookup = catalog_bucket_lookup()
    if text in bucket_lookup:
        return bucket_lookup[text]
    if any(token in text for token in ("medkit", "bandage", "first aid", "splint", "disinfectant")):
        return "medicine"
    if any(
        token in text
        for token in (
            "sabre",
            "katana",
            "club",
            "blade",
            "polearm",
            "crossbow",
            "weapon",
            "fragment axe",
            "hacker",
        )
    ):
        return "weapons"
    if any(
        token in text
        for token in (
            "helmet",
            "armor",
            "armour",
            "pants",
            "shirt",
            "boots",
            "vest",
            "robe",
            "plate",
            "mail",
        )
    ):
        return "armor"
    if any(token in text for token in ("meat", "gohan", "ration", "food", "bread")):
        return "food"
    return "materials"


__all__ = [
    "catalog_bucket_lookup",
    "catalog_expensive_items",
    "catalog_item_families",
    "catalog_item_values",
    "catalog_items",
    "catalog_named_set",
    "catalog_named_set_lookup",
    "classify_supply_bucket",
    "estimate_item_unit_value",
    "mission_item_family",
    "mission_requested_value",
    "normalize_item_name",
    "normalize_requested_items",
    "pick_existing_items",
    "reward_overlaps_requested",
]
