import unittest

from services.chat_service import _filter_distance_unsafe_actions
from services.dialogue import (
    apply_judgment_effects,
    extract_actions_and_judgments,
    filter_visible_response,
    format_action_tag,
    judgment_to_faction_delta,
    resolve_command_alias,
    resolve_parse_alias,
    uncategorized_actions,
)
from services.identity_resolver_service import (
    can_join_group_interaction,
)
from services.utils import dedupe_actions


class DialogueTests(unittest.TestCase):
    def test_extract_actions_allows_supported_task_tags_in_normal_talk(self):
        actions, judges, per_speaker_actions = extract_actions_and_judgments(
            "I am tired. [TASK: IDLE] [JUDGMENT: 1]",
            "talk",
            {"Name": "Triston", "ConversationHistory": []},
            "Triston",
        )
        self.assertEqual(actions, ["[TASK: IDLE]"])
        self.assertEqual(judges, {"Triston": 1})
        self.assertEqual(per_speaker_actions, [])

    def test_extract_actions_normalizes_malformed_item_counts(self):
        actions, judges, per_speaker_actions = extract_actions_and_judgments(
            "Take it. [ACTION: TAKE_ITEM:Gohan 10] [ACTION: GIVE_ITEM:Holy Flame]",
            "talk",
            {"Name": "Triston", "ConversationHistory": []},
            "Triston",
        )
        self.assertIn("[ACTION: TAKE_ITEM: Gohan:10]", actions)
        self.assertIn("[ACTION: GIVE_ITEM: Holy Flame:1]", actions)
        self.assertEqual(judges, {"Triston": 0})
        self.assertEqual(per_speaker_actions, [])

    def test_extract_actions_dedupes_exact_duplicate_tags(self):
        actions, judges, per_speaker_actions = extract_actions_and_judgments(
            "Take it. [ACTION: TAKE_ITEM:Gohan 10] [ACTION: TAKE_ITEM:Gohan 10]",
            "talk",
            {"Name": "Triston", "ConversationHistory": []},
            "Triston",
        )
        self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Gohan:10]"])
        self.assertEqual(judges, {"Triston": 0})
        self.assertEqual(per_speaker_actions, [])

    def test_apply_judgment_effects_does_not_duplicate_faction_tags(self):
        actions = ["[ACTION: FACTION_RELATIONS: United Cities: 1]"]
        char_datas = {"Triston": {"Name": "Triston", "Faction": "United Cities", "Relation": 10}}
        apply_judgment_effects(actions, {"Triston": 4}, char_datas)
        self.assertEqual(actions, ["[ACTION: FACTION_RELATIONS: United Cities: 1]"])

    def test_dedupe_actions_preserves_order(self):
        self.assertEqual(
            dedupe_actions(
                [
                    "[ACTION: TAKE_ITEM: Gohan:10]",
                    "[ACTION: TAKE_ITEM: Gohan:10]",
                    "[ACTION: GIVE_CATS: 200]",
                    "[ACTION: TAKE_ITEM: Gohan:10]",
                ]
            ),
            ["[ACTION: TAKE_ITEM: Gohan:10]", "[ACTION: GIVE_CATS: 200]"],
        )

    def test_filter_visible_response_strips_single_speaker_name_prefix(self):
        visible = filter_visible_response(
            "Triston: I will take the shipment now. [ACTION: TAKE_ITEM: Gohan:10]",
            "talk",
            ["Triston"],
            "Drip",
            "Triston",
            {},
        )
        self.assertEqual(visible, "I will take the shipment now.")

    def test_distance_filter_blocks_transfer_actions_when_too_far(self):
        actions, blocked = _filter_distance_unsafe_actions(
            [
                "[ACTION: TAKE_ITEM: Gohan:10]",
                "[ACTION: TAKE_CATS: 500]",
                "[ACTION: FOLLOW_PLAYER]",
            ],
            18.0,
        )
        self.assertTrue(blocked)
        self.assertEqual(actions, ["[ACTION: FOLLOW_PLAYER]"])

    def test_can_join_group_interaction_skips_animals(self):
        self.assertFalse(can_join_group_interaction("Bonedog", "Bonedog"))
        self.assertTrue(can_join_group_interaction("Ruka", "Shek"))

    def test_ambient_normalization_skips_animals(self):
        from services import ambient_service as ambient

        npcs = ambient._normalize_npcs(
            [
                {"name": "Bonedog", "race": "Bonedog", "id": 1},
                {"name": "Ruka", "race": "Shek", "id": 2},
            ]
        )
        self.assertEqual([npc.name for npc in npcs], ["Ruka"])

    def test_build_listeners_skips_non_primary_animals(self):
        from services import live_context_service as cps

        class _Server:
            def get_config_radii(self):
                return 100.0, 100.0, 200.0

        listeners, npcs = cps._build_listeners(
            _Server(),
            "Ruka",
            "Drifter",
            "yell",
            [
                {"name": "Bonedog", "race": "Bonedog", "dist": 10},
                {"name": "Bard", "race": "Greenlander", "dist": 10},
            ],
        )
        self.assertEqual(set(listeners), {"Ruka", "Bard"})
        self.assertEqual(set(npcs), {"Ruka", "Bard"})

    def test_filter_visible_response_ignores_think_tags(self):
        content = "</think>\nI am fine. The Guild pays for my health. What do you want?"
        visible = filter_visible_response(content, "talk", ["Zackary"], "Tuk-Fro", "Zackary", {})
        self.assertEqual(visible, "I am fine. The Guild pays for my health. What do you want?")

    def test_action_registry_formats_dll_aliases_and_default_arg_actions(self):
        self.assertEqual(resolve_command_alias("attack"), "ATTACK")
        self.assertEqual(resolve_parse_alias("JOIN_PARTY"), "JOIN_PARTY")
        self.assertEqual(format_action_tag("ATTACK", prefer_command_format=True), "[ATTACK]")
        self.assertEqual(
            format_action_tag("LEAVE", profile={"Faction": "Shek Kingdom"}),
            "[ACTION: LEAVE: Shek Kingdom]",
        )

    def test_action_registry_judgment_to_faction_delta(self):
        self.assertEqual(judgment_to_faction_delta(5), 2)
        self.assertEqual(judgment_to_faction_delta(4), 1)
        self.assertEqual(judgment_to_faction_delta(0), 0)
        self.assertEqual(judgment_to_faction_delta(-4), -1)
        self.assertEqual(judgment_to_faction_delta(-5), -2)

    def test_all_registered_actions_have_categories(self):
        self.assertEqual(uncategorized_actions(), ())
