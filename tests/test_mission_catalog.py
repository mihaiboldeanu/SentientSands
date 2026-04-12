import pytest
from services.mission_catalog_service import (
    catalog_items,
    catalog_named_set,
    mission_item_family,
    estimate_item_unit_value,
)


def test_catalog_items_materials():
    items = catalog_items("materials")
    assert "Iron Plates" in items
    assert "Steel Bars" in items
    assert len(items) > 0


def test_catalog_items_food():
    items = catalog_items("food")
    assert "Gohan" in items
    assert "Foodcube" in items


def test_catalog_named_set_soldier_drinks():
    items = catalog_named_set("soldier_drinks")
    assert "Grog" in items
    assert "Sake" in items
    assert "Cactus Rum" in items


def test_mission_item_family_first_aid():
    # "Basic First Aid Kit" should belong to "first aid kit" family
    family = mission_item_family("Basic First Aid Kit")
    assert family == "first aid kit"


def test_mission_item_family_alcohol():
    # "Grog" should belong to "alcohol" family
    family = mission_item_family("Grog")
    assert family == "alcohol"


def test_mission_item_family_unknown():
    # Unknown item should return itself (normalized)
    family = mission_item_family("NonExistentItem")
    assert family == "nonexistentitem"


def test_estimate_item_unit_value_explicit():
    # AI Core has explicit value 25000
    value = estimate_item_unit_value("AI Core")
    assert value == 25000


def test_estimate_item_unit_value_family():
    # "Basic First Aid Kit" is in "first aid kit" family.
    # Family members: "First Aid Kit" (600), "Basic First Aid Kit" (600), etc.
    # The logic uses max(member_values) for the family.
    value = estimate_item_unit_value("Basic First Aid Kit")
    assert value == 600


def test_estimate_item_unit_value_unknown():
    value = estimate_item_unit_value("SomethingRandom")
    assert value == 0
