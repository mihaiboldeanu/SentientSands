import tempfile
import unittest

from services.identity_resolver_service import (
    merge_live_context_profile,
)
from services.mission_data import load_mission_state, save_mission_state
from services.mission_service import create_mission
from services.mission_service_actions import apply_mission_actions


class MissionActionsTests(unittest.TestCase):
    def test_mission_creation_threads_world_state_note_into_description(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            world_state = {
                "important_characters": {},
                "faction_leaders": {"The Holy Nation": "Holy Lord Phoenix"},
                "character_lifecycles": {
                    "holy lord phoenix": {"name": "Holy Lord Phoenix", "state": "imprisoned"}
                },
                "observations": [],
                "version": 1,
            }
            mission = create_mission(
                lambda: temp_dir,
                "Onton",
                {"Name": "Onton", "Faction": "The Holy Nation", "Job": "High Paladin"},
                mission_type="delivery",
                requested_items=[{"name": "First Aid Kit", "required": 3}],
                player_context={"day": 10},
                canon_characters={"onton": {"Name": "Onton"}},
                world_state=world_state,
            )
            self.assertIn("WORLD STATE", mission["description"])
            self.assertIn("Holy Lord Phoenix", mission["world_state_note"])

    def test_apply_mission_actions_leaves_normal_reward_tags_alone_without_mission_update(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "ID": "Emperor Tengu",
                "Name": "Emperor Tengu",
                "Faction": "United Cities",
                "Job": "Emperor",
                "Relation": 10,
            }
            create_mission(
                get_campaign_dir,
                "Emperor Tengu",
                giver,
                mission_type="delivery",
                requested_items=[{"name": "Luxury Goods", "required": 1}],
                rewards={
                    "cats": 5304,
                    "items": [{"name": "Jitte", "count": 1}],
                    "personal_relation": 7,
                    "faction_relation": 3,
                },
                status="offered",
                canon_characters={"emperor tengu": {"Name": "Emperor Tengu"}},
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Emperor Tengu",
                giver,
                [
                    "[ACTION: GIVE_CATS: 5304]",
                    "[ACTION: GIVE_ITEM: Jitte]",
                    "[ACTION: FACTION_RELATIONS:United Cities:3]",
                ],
                {"money": 0, "inventory": []},
            )
            self.assertEqual(
                actions,
                [
                    "[ACTION: GIVE_CATS: 5304]",
                    "[ACTION: GIVE_ITEM: Jitte]",
                    "[ACTION: FACTION_RELATIONS:United Cities:3]",
                ],
            )
            self.assertIsNone(result)

    def test_apply_mission_actions_accepts_first_aid_kit_variants_for_generic_objective(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "Relation": 10,
            }
            create_mission(
                get_campaign_dir,
                "Triston",
                giver,
                mission_type="donation",
                requested_items=[
                    {"name": "First Aid Kit", "required": 7},
                    {"name": "Gohan", "required": 12},
                ],
                rewards={"cats": 1000},
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {
                    "money": 0,
                    "inventory": [
                        {"name": "Basic First Aid Kit", "count": 10},
                        {"name": "Gohan", "count": 28},
                    ],
                },
                player_message="take the goods for the mission",
            )
            self.assertIn("[ACTION: TAKE_ITEM: Basic First Aid Kit:7]", actions)
            self.assertIn("[ACTION: TAKE_ITEM: Gohan:12]", actions)
            self.assertIsNotNone(result)
            self.assertTrue(result["completed"])

    def test_apply_mission_actions_accepts_cactus_rum_for_rum_objective(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Axel",
                "Faction": "Traders Guild",
                "Job": "Samurai Heavy",
                "Relation": 10,
            }
            create_mission(
                get_campaign_dir,
                "Axel",
                giver,
                mission_type="delivery",
                requested_items=[{"name": "Rum", "required": 1}],
                rewards={"items": [{"name": "Gohan", "count": 2}]},
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Axel",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {
                    "money": 0,
                    "inventory": [{"name": "Cactus Rum", "count": 1}],
                },
                player_message="here is the rum",
            )
            self.assertIn("[ACTION: TAKE_ITEM: Cactus Rum:1]", actions)
            self.assertIn("[ACTION: GIVE_ITEM: Gohan:2]", actions)
            self.assertIsNotNone(result)
            self.assertTrue(result["completed"])
            self.assertTrue(result["rewards_granted"])

    def test_apply_mission_actions_prefers_offered_payment_mission_over_completed_reward_pending(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Fuu",
                "Faction": "Traders Guild",
                "Job": "Samurai Heavy",
                "Relation": 10,
            }
            create_mission(
                get_campaign_dir,
                "Fuu",
                giver,
                mission_type="payment",
                requested_cats=600,
                rewards={"items": [{"name": "Gohan", "count": 2}]},
                status="offered",
            )
            state = load_mission_state(get_campaign_dir)
            state["missions"].insert(
                0,
                {
                    "id": "fuu_purchase_order_999",
                    "type": "purchase_order",
                    "status": "completed",
                    "repeatable": False,
                    "giver_name": "Fuu",
                    "giver_storage_id": "Fuu",
                    "giver_faction": "Traders Guild",
                    "giver_job": "Samurai Heavy",
                    "giver_importance": 1,
                    "title": "Traders Guild Purchase Order",
                    "description": (
                        "Fuu has guild business to settle around Trader's"
                        " Edge and wants you to procure 1x Rum."
                    ),
                    "requested_items": [{"name": "Rum", "required": 1, "delivered": 1}],
                    "requested_cats": 0,
                    "paid_cats": 0,
                    "rewards": {"cats": 765, "items": [{"name": "Gohan", "count": 2}]},
                    "created_day": 1,
                    "updated_day": 2,
                    "completed_day": 2,
                    "reward_claimed": False,
                    "reward_effects_applied": {
                        "personal_relation": False,
                        "faction_relation": False,
                    },
                    "notes": [],
                },
            )
            save_mission_state(get_campaign_dir, state)

            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Fuu",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {"money": 3010, "inventory": []},
                player_message="please take the 600 cats",
                live_contexts={"Fuu": {"inventory": []}},
            )

            self.assertEqual(
                actions,
                [
                    "[ACTION: TAKE_CATS: 600]",
                    "[ACTION: SPAWN_ITEM: String of Cats:60]",
                    "[ACTION: GIVE_ITEM: Gohan:2]",
                ],
            )
            self.assertIsNotNone(result)
            self.assertEqual(result["mission_id"], "fuu_cats_001")

    def test_mission_update_does_not_emit_item_take_for_missing_inventory(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "Relation": 55,
            }
            create_mission(
                get_campaign_dir,
                "Triston",
                giver,
                mission_type="delivery",
                requested_items=[{"name": "First Aid Kit", "required": 2}],
                rewards={"cats": 100},
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {"money": 0, "inventory": [{"name": "Gohan", "count": 5}]},
                player_message="take the kits",
                live_contexts={"Triston": {"inventory": []}},
            )
            self.assertEqual(actions, [])
            self.assertIsNone(result)

    def test_apply_mission_actions_rewrites_give_item_objective_to_take_item(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {"Name": "Koin", "Faction": "United Cities", "Job": "Treasurer", "Relation": 0}
            create_mission(
                get_campaign_dir,
                "Koin",
                giver,
                mission_type="donation",
                requested_items=[{"name": "Gohan", "required": 24}],
                rewards={"cats": 500, "items": [], "personal_relation": 0, "faction_relation": 0},
                status="offered",
                canon_characters={"koin": {"Name": "Koin"}},
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Koin",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {"money": 0, "inventory": [{"name": "Gohan", "count": 39}]},
                player_message="take 23 gohan for the mission",
            )
            self.assertIn("[ACTION: TAKE_ITEM: Gohan:24]", actions)
            self.assertNotIn("[ACTION: GIVE_ITEM: Gohan:23]", actions)
            self.assertIsNotNone(result)
            self.assertTrue(result["completed"])

    def test_apply_mission_actions_uses_remaining_count_when_model_omits_counts(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "Relation": 47,
            }
            create_mission(
                get_campaign_dir,
                "Triston",
                giver,
                mission_type="delivery",
                requested_items=[
                    {"name": "First Aid Kit", "required": 7},
                    {"name": "Gohan", "required": 12},
                ],
                rewards={"cats": 9540, "personal_relation": 4},
                status="partial",
            )
            state = load_mission_state(get_campaign_dir)
            state["missions"][0]["requested_items"][1]["delivered"] = 2
            save_mission_state(get_campaign_dir, state)
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {
                    "money": 67498,
                    "inventory": [
                        {"name": "Swamp First Aid Kit", "count": 1},
                        {"name": "Individual First Aid Kit", "count": 20},
                        {"name": "Gohan", "count": 12},
                    ],
                },
                player_message="please take the items for the mission",
            )
            self.assertIn("[ACTION: TAKE_ITEM: Swamp First Aid Kit:1]", actions)
            self.assertIn("[ACTION: TAKE_ITEM: Individual First Aid Kit:6]", actions)
            self.assertIn("[ACTION: TAKE_ITEM: Gohan:10]", actions)
            self.assertIn("[ACTION: GIVE_CATS: 9540]", actions)
            self.assertNotIn("[ACTION: TAKE_CATS: 9540]", actions)
            self.assertTrue(result["completed"])

    def test_apply_mission_actions_limits_multi_item_turn_in_to_one_transfer_action(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "Relation": 55,
            }
            create_mission(
                get_campaign_dir,
                "Triston",
                giver,
                mission_type="delivery",
                requested_items=[
                    {"name": "First Aid Kit", "required": 7},
                    {"name": "Gohan", "required": 12},
                ],
                rewards={"cats": 9540, "items": [], "personal_relation": 0, "faction_relation": 0},
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {
                    "money": 64708,
                    "inventory": [
                        {"name": "Individual First Aid Kit", "count": 20},
                        {"name": "Gohan", "count": 16},
                    ],
                },
                player_message="take them for the mission",
            )
            self.assertIn("[ACTION: TAKE_ITEM: Individual First Aid Kit:7]", actions)
            self.assertIn("[ACTION: TAKE_ITEM: Gohan:12]", actions)
            self.assertIsNotNone(result)
            self.assertTrue(result["completed"])

    def test_apply_mission_actions_leaves_normal_take_tags_alone_without_mission_update(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "Relation": 55,
            }
            create_mission(
                get_campaign_dir,
                "Triston",
                giver,
                mission_type="delivery",
                requested_items=[
                    {"name": "First Aid Kit", "required": 16},
                    {"name": "Gohan", "required": 12},
                ],
                rewards={"cats": 9240, "items": [], "personal_relation": 0, "faction_relation": 0},
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                [
                    "[ACTION: TAKE_ITEM: Individual First Aid Kit:7]",
                    "[ACTION: TAKE_ITEM: Gohan:12]",
                ],
                {
                    "money": 64708,
                    "inventory": [
                        {"name": "Individual First Aid Kit", "count": 20},
                        {"name": "Gohan", "count": 20},
                    ],
                },
                player_message="give me a mission a goal",
            )
            self.assertEqual(
                actions,
                [
                    "[ACTION: TAKE_ITEM: Individual First Aid Kit:7]",
                    "[ACTION: TAKE_ITEM: Gohan:12]",
                ],
            )
            self.assertIsNone(result)

    def test_apply_mission_actions_ignores_llm_item_count_when_player_did_not_specify_count(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "Relation": 55,
            }
            create_mission(
                get_campaign_dir,
                "Triston",
                giver,
                mission_type="delivery",
                requested_items=[{"name": "Gohan", "required": 12}],
                rewards={"cats": 0, "items": [], "personal_relation": 0, "faction_relation": 0},
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {"money": 70288, "inventory": [{"name": "Gohan", "count": 24}]},
                player_message="i have the gohan take it",
            )
        self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Gohan:12]"])
        self.assertTrue(result["completed"])

    def test_create_mission_caps_requested_items_to_two_for_non_traders(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            mission = create_mission(
                get_campaign_dir,
                "Outpost Guard",
                {"Name": "Outpost Guard", "Faction": "United Cities", "Job": "Guard"},
                mission_type="delivery",
                requested_items=[
                    {"name": "Luxury Goods", "required": 1},
                    {"name": "Ancient Science Book", "required": 1},
                    {"name": "Engineering Research", "required": 1},
                ],
                player_context={"day": 1},
                canon_characters={},
            )
            self.assertLessEqual(len(mission["requested_items"]), 2)
            self.assertEqual(
                [item["name"] for item in mission["requested_items"]],
                ["Luxury Goods", "Ancient Science Book"],
            )

    def test_trader_purchase_order_can_keep_many_items(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            mission = create_mission(
                get_campaign_dir,
                "Quartermaster",
                {"Name": "Quartermaster", "Faction": "Traders Guild", "Job": "Quartermaster"},
                mission_type="purchase_order",
                requested_items=[
                    {"name": "Luxury Goods", "required": 1},
                    {"name": "Ancient Science Book", "required": 1},
                    {"name": "Engineering Research", "required": 1},
                    {"name": "Electrical Components", "required": 12},
                    {"name": "Bandages and Disinfectants", "required": 24},
                    {"name": "Gohan", "required": 48},
                ],
                player_context={"day": 1},
                canon_characters={},
            )
            self.assertEqual(len(mission["requested_items"]), 6)
            self.assertEqual(
                [item["name"] for item in mission["requested_items"]],
                [
                    "Luxury Goods",
                    "Ancient Science Book",
                    "Engineering Research",
                    "Electrical Components",
                    "Bandages and Disinfectants",
                    "Gohan",
                ],
            )
            self.assertTrue(all(item["required"] >= 1 for item in mission["requested_items"]))

    def test_bribe_mission_completion_applies_personal_relation_bonus(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Gate Guard",
                "Faction": "United Cities",
                "Job": "Guard",
                "Relation": 10,
                "inventory": [{"name": "Rum", "count": 2}],
            }
            create_mission(
                get_campaign_dir,
                "Gate Guard",
                giver,
                mission_type="payment",
                requested_cats=700,
                rewards={"cats": 0, "personal_relation": 8},
                repeatable=True,
                status="offered",
                player_context={"environment": {"town_name": "Heft"}},
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Gate Guard",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {"money": 1000, "inventory": []},
                player_message="take the 700 cats",
            )
            self.assertEqual(
                actions, ["[ACTION: TAKE_CATS: 700]", "[ACTION: SPAWN_ITEM: String of Cats:70]"]
            )
            self.assertTrue(result["completed"])
            self.assertEqual(result["personal_relation_delta"], 8)
            self.assertEqual(giver["Relation"], 18)

    def test_merge_mission_giver_profile_preserves_canonical_role_for_renamed_generic(self):
        profile = merge_live_context_profile(
            {
                "Name": "Captain Seokan",
                "Job": "Captain Seokan",
            },
            {
                "job": "Captain Seokan",
                "original_generic_role": "Samurai Captain",
                "is_renamed_generic": True,
            },
        )

        self.assertEqual(profile["Job"], "Samurai Captain")
        self.assertEqual(profile["OriginalGenericRole"], "Samurai Captain")
        self.assertTrue(profile["IsRenamedGeneric"])

    def test_merge_mission_giver_profile_ignores_poisoned_live_original_role(self):
        profile = merge_live_context_profile(
            {
                "Name": "Captain Jinho",
                "Job": "Samurai Captain",
                "OriginalGenericRole": "Samurai Captain",
                "IsRenamedGeneric": True,
            },
            {
                "job": "Captain Jinho",
                "original_generic_role": "Captain Jinho",
                "is_renamed_generic": True,
            },
        )

        self.assertEqual(profile["Job"], "Samurai Captain")
        self.assertEqual(profile["OriginalGenericRole"], "Samurai Captain")
        self.assertTrue(profile["IsRenamedGeneric"])

    def test_mission_giver_profile_preserves_canonical_role_over_poisoned_live_job(self):
        profile = merge_live_context_profile(
            {
                "Name": "Captain Jinho",
                "Job": "Samurai Captain",
                "OriginalGenericRole": "Samurai Captain",
                "IsRenamedGeneric": True,
            },
            {
                "job": "Captain Jinho",
                "original_generic_role": "Captain Jinho",
                "is_renamed_generic": True,
            },
        )

        self.assertEqual(profile["Job"], "Samurai Captain")
        self.assertEqual(profile["OriginalGenericRole"], "Samurai Captain")
        self.assertTrue(profile["IsRenamedGeneric"])


class MissionInventoryAllocationTests(unittest.TestCase):
    def test_shared_family_stack_satisfies_only_one_objective(self):
        from services.mission_service_actions import _take_requested_items

        mission = {
            "requested_items": [
                {"name": "Grog", "required": 1, "delivered": 0},
                {"name": "Sake", "required": 1, "delivered": 0},
            ]
        }
        actions, _ = _take_requested_items(mission, {"inventory": [{"name": "Grog", "count": 1}]})
        self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Grog:1]"])
        self.assertEqual(mission["requested_items"][0]["delivered"], 1)
        self.assertEqual(mission["requested_items"][1]["delivered"], 0)

    def test_multiple_stacks_combine_into_one_aggregated_transfer(self):
        from services.mission_service_actions import _take_requested_items

        mission = {"requested_items": [{"name": "Grog", "required": 2, "delivered": 0}]}
        actions, _ = _take_requested_items(
            mission,
            {"inventory": [{"name": "Grog", "count": 1}, {"name": "Grog", "count": 1}]},
        )
        # Aggregated so later exact-string deduplication cannot collapse them.
        self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Grog:2]"])
        self.assertEqual(mission["requested_items"][0]["delivered"], 2)


class MissionTransferAggregationTests(unittest.TestCase):
    def test_two_units_from_two_stacks_yield_one_two_unit_transfer(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "ID": "7",
                "Name": "Ruka",
                "Faction": "Drifters",
                "Job": "Guard",
                "Relation": 10,
            }
            create_mission(
                get_campaign_dir,
                "Ruka",
                giver,
                mission_type="delivery",
                requested_items=[{"name": "Grog", "required": 2}],
                status="offered",
            )
            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Ruka",
                giver,
                ["[ACTION: UPDATE_MISSION]"],
                {
                    "money": 0,
                    "inventory": [{"name": "Grog", "count": 1}, {"name": "Grog", "count": 1}],
                },
            )
            takes = [a for a in actions if "TAKE_ITEM" in a]
            self.assertEqual(takes, ["[ACTION: TAKE_ITEM: Grog:2]"])
            saved = load_mission_state(get_campaign_dir)
            active = [m for m in saved["missions"] if m["giver_name"] == "Ruka"]
            self.assertTrue(active)
            self.assertEqual(active[0]["requested_items"][0]["delivered"], 2)
