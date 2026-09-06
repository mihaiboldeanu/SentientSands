import tempfile
import unittest

from services.context_render_service import (
    build_detailed_context_string,
    get_context_render_options,
)
from services.identity_resolver_service import (
    resolve_profile_context,
)
from services.live_context_service import (
    lookup_live_context,
    prune_live_contexts,
    upsert_live_context,
)
from services.llm_service import LLM_REQUEST_PROFILES
from services.prompt_policy import budget_prompt_sections
from services.prompt_service import (
    build_relevant_events_block,
    build_system_prompt,
    format_player_inventory,
)


class PromptsContextTests(unittest.TestCase):
    def test_live_context_prunes_noncanon_but_keeps_canon_and_defaults_alive(self):
        from services import live_context_service as lcs

        orig_lcs_max = lcs.LIVE_CONTEXT_MAX_NONCANON
        orig_lcs_stale = lcs.LIVE_CONTEXT_STALE_DAYS
        lcs.LIVE_CONTEXT_MAX_NONCANON = 1
        lcs.LIVE_CONTEXT_STALE_DAYS = 2
        try:
            live_contexts = {}
            canon_characters = {
                "holy lord phoenix": {
                    "Name": "Holy Lord Phoenix",
                    "Faction": "The Holy Nation",
                    "Job": "Holy Lord Phoenix",
                }
            }
            world_state = {"character_lifecycles": {}, "important_characters": {}}

            upsert_live_context(
                live_contexts,
                "Holy Lord Phoenix",
                {"faction": "The Holy Nation"},
                current_day=1,
                canon_characters=canon_characters,
                world_state=world_state,
            )
            upsert_live_context(
                live_contexts,
                "Dust Boss",
                {"faction": "Bandits"},
                current_day=1,
                canon_characters=canon_characters,
                world_state=world_state,
            )
            upsert_live_context(
                live_contexts,
                "Drifter Joe",
                {"faction": "Drifters"},
                current_day=1,
                canon_characters=canon_characters,
                world_state=world_state,
            )

            removed = prune_live_contexts(
                live_contexts,
                current_day=1,
                canon_characters=canon_characters,
            )

            self.assertEqual(live_contexts["Holy Lord Phoenix"]["character_state"], "alive")
            self.assertTrue(live_contexts["Holy Lord Phoenix"]["_pinned_canon"])
            self.assertIn("Holy Lord Phoenix", live_contexts)
            self.assertEqual(removed, 1)
            self.assertEqual(
                len([name for name in live_contexts if name != "Holy Lord Phoenix"]),
                1,
            )
        finally:
            lcs.LIVE_CONTEXT_MAX_NONCANON = orig_lcs_max
            lcs.LIVE_CONTEXT_STALE_DAYS = orig_lcs_stale

    def test_live_context_keeps_same_name_npcs_distinct_by_numeric_id(self):
        live_contexts = {}

        upsert_live_context(
            live_contexts,
            "Samurai Guard",
            {"storage_id": "111", "id": "Samurai Guard|111", "job": "Gate Guard"},
        )
        upsert_live_context(
            live_contexts,
            "Samurai Guard",
            {"storage_id": "222", "id": "Samurai Guard|222", "job": "Barracks Guard"},
        )

        self.assertEqual(
            lookup_live_context(live_contexts, "Samurai Guard", id="111").get("job"),
            "Gate Guard",
        )
        self.assertEqual(
            lookup_live_context(live_contexts, "Samurai Guard", id="222").get("job"),
            "Barracks Guard",
        )
        self.assertEqual(
            lookup_live_context(live_contexts, "Samurai Guard", id="222").get("storage_id"),
            "222",
        )

        resolved = resolve_profile_context(
            "Samurai Guard",
            "",
            live_contexts,
            id="222",
            generic_config={},
            canon_characters={},
        )
        self.assertEqual(resolved["job"], "Barracks Guard")

    def test_llm_request_profiles_are_centralized(self):
        self.assertEqual(LLM_REQUEST_PROFILES["npc_chat"]["max_tokens"], 1024)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_ambient"]["max_tokens"], 256)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile"]["max_tokens"], 2048)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile_batch"]["max_tokens"], 2048)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile_regen"]["max_tokens"], 1024)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_memory_summary"]["max_tokens"], 256)
        self.assertEqual(LLM_REQUEST_PROFILES["world_rumor"]["max_tokens"], 512)

    def test_context_string_mentions_player_distance(self):
        block = build_detailed_context_string(
            "Triston",
            {
                "Triston": {
                    "race": "Scorchlander",
                    "gender": "male",
                    "faction": "United Cities",
                    "job": "Samurai Elite",
                    "player_dist": 12.4,
                }
            },
            {"faction": "Hiveless Hive"},
            render_options=get_context_render_options("talk", participant_count=1),
        )
        self.assertIn("PLAYER DISTANCE", block)
        self.assertIn("Not in handoff range", block)

    def test_build_system_prompt_uses_compact_setting_and_location_context(self):
        prompt, supplemental = build_system_prompt(
            "Drifter",
            lambda name, default_text="": {
                "npc_base.txt": "You are an NPC in Kenshi.",
                "response_rules.txt": "Stay short.",
                "prompt_action_tags.txt": "",
                "character_bio.txt": "A drifter.",
                "player_faction_description.txt": "",
            }.get(name, default_text),
            lambda: {"global_events_count": 5, "language": "English"},
            tempfile.gettempdir,
            [],
            {
                "race": "Hive Prince",
                "gender": "male",
                "environment": {"town_name": "Heft", "biome": "Great Desert"},
                "inventory": [],
            },
            mode="talk",
            relevant_factions=["Slave Traders"],
        )
        full_prompt = prompt + "\n" + supplemental
        self.assertNotIn("CORE SETTING", full_prompt)
        self.assertIn("LOCAL CONTEXT", full_prompt)
        self.assertIn("Heft", full_prompt)
        self.assertNotIn("WORLD LORE:", full_prompt)

    def test_build_system_prompt_includes_settlement_intel_for_town_intent(self):
        prompt, supplemental = build_system_prompt(
            "Drifter",
            lambda name, default_text="": {
                "npc_base.txt": "You are an NPC in Kenshi.",
                "response_rules.txt": "Stay short.",
                "prompt_action_tags.txt": "",
                "character_bio.txt": "A drifter.",
                "player_faction_description.txt": "",
            }.get(name, default_text),
            lambda: {"global_events_count": 5, "language": "English"},
            tempfile.gettempdir,
            [],
            {
                "race": "Hive Prince",
                "gender": "male",
                "environment": {"town_name": "Heft", "biome": "Great Desert"},
                "inventory": [],
            },
            mode="talk",
            current_topic="Tell me about Bad Teeth",
            relevant_factions=["The Holy Nation"],
        )
        full_prompt = prompt + "\n" + supplemental
        self.assertIn("SETTLEMENT INTEL", full_prompt)
        self.assertIn("Bad Teeth", full_prompt)

    def test_build_system_prompt_includes_visible_and_concealed_inventory_tags(self):
        prompt, supplemental = build_system_prompt(
            "Drifter",
            lambda name, default_text="": {
                "npc_base.txt": "You are an NPC in Kenshi.",
                "response_rules.txt": "Stay short.",
                "prompt_action_tags.txt": "",
                "character_bio.txt": "A drifter.",
                "player_faction_description.txt": "",
            }.get(name, default_text),
            lambda: {"global_events_count": 5, "language": "English"},
            tempfile.gettempdir,
            [],
            {
                "race": "Hive Prince",
                "gender": "male",
                "inventory": [
                    {"name": "Katana", "count": 1, "equipped": True, "slot": "weapon"},
                    {"name": "Ancient Book", "count": 1, "equipped": False, "slot": "bag"},
                ],
            },
            mode="talk",
            relevant_factions=["Slave Traders"],
        )
        full_prompt = prompt + "\n" + supplemental
        self.assertIn("VISIBLE (Worn/Held):", full_prompt)
        self.assertIn("CONCEALED (In Bag/Pack):", full_prompt)
        self.assertIn("Ancient Book", full_prompt)

    def test_build_system_prompt_hides_concealed_inventory_for_yell(self):
        prompt, supplemental = build_system_prompt(
            "Drifter",
            lambda name, default_text="": {
                "npc_base.txt": "You are an NPC in Kenshi.",
                "world_lore.txt": "Kenshi is cruel.",
                "response_rules.txt": "Stay short.",
                "prompt_action_tags.txt": "",
                "character_bio.txt": "A drifter.",
                "player_faction_description.txt": "",
            }.get(name, default_text),
            lambda: {"global_events_count": 5, "language": "English"},
            tempfile.gettempdir,
            [],
            {
                "race": "Hive Prince",
                "gender": "male",
                "inventory": [
                    {"name": "Katana", "count": 1, "equipped": True, "slot": "weapon"},
                    {"name": "Ancient Book", "count": 1, "equipped": False, "slot": "bag"},
                ],
            },
            mode="yell",
            relevant_factions=["Slave Traders"],
        )
        full_prompt = prompt + "\n" + supplemental
        self.assertIn("VISIBLE (Worn/Held):", full_prompt)
        self.assertNotIn("CONCEALED (In Bag/Pack):", full_prompt)
        self.assertNotIn("Ancient Book", full_prompt)

    def test_format_player_inventory_aggregates_duplicate_concealed_items(self):
        rendered = format_player_inventory(
            {
                "inventory": [
                    {"name": "Gohan", "count": 9, "equipped": False, "slot": "bag"},
                    {"name": "Gohan", "count": 9, "equipped": False, "slot": "bag"},
                    {"name": "Gohan", "count": 9, "equipped": False, "slot": "bag"},
                    {"name": "Gohan", "count": 5, "equipped": False, "slot": "bag"},
                ]
            }
        )
        self.assertIn("Gohan (x32)", rendered)
        self.assertEqual(rendered.count("Gohan"), 1)

    def test_format_player_inventory_can_hide_concealed_items(self):
        rendered = format_player_inventory(
            {
                "inventory": [
                    {"name": "Katana", "count": 1, "equipped": True, "slot": "weapon"},
                    {"name": "Ancient Book", "count": 1, "equipped": False, "slot": "bag"},
                ]
            },
            include_concealed=False,
        )
        self.assertIn("VISIBLE (Worn/Held):", rendered)
        self.assertNotIn("CONCEALED (In Bag/Pack):", rendered)
        self.assertNotIn("Ancient Book", rendered)

    def test_context_render_options_trim_expensive_sections_for_talk(self):
        live_contexts = {
            "Ruka": {
                "race": "Shek",
                "gender": "Female",
                "faction": "Shek Kingdom",
                "job": "Warrior",
                "inventory": [
                    {"name": "Sabre", "equipped": True, "count": 1, "slot": "weapon"},
                    {"name": "Dried Meat", "equipped": False, "count": 2, "slot": "bag"},
                ],
                "nearby": [
                    {
                        "name": "Beep",
                        "race": "Hive Prince",
                        "gender": "Male",
                        "faction": "Mongrel",
                        "health": "Fine",
                        "dist": 4,
                    },
                ],
                "stats": {
                    "strength": 30,
                    "dexterity": 25,
                    "toughness": 40,
                    "perception": 20,
                    "melee_attack": 35,
                },
            }
        }
        block = build_detailed_context_string(
            "Ruka",
            live_contexts,
            {"faction": "Nameless"},
            render_options=get_context_render_options("talk", participant_count=1),
        )
        self.assertIn("CURRENT SITUATION of Ruka", block)
        self.assertNotIn("INVENTORY HELD", block)
        self.assertNotIn("PEOPLE NEARBY", block)
        self.assertNotIn("VISIBLE POWER", block)

    def test_context_render_options_keep_nearby_for_yell(self):
        live_contexts = {
            "Ruka": {
                "race": "Shek",
                "gender": "Female",
                "faction": "Shek Kingdom",
                "job": "Warrior",
                "nearby": [
                    {
                        "name": "Beep",
                        "race": "Hive Prince",
                        "gender": "Male",
                        "faction": "Mongrel",
                        "health": "Fine",
                        "dist": 4,
                    },
                ],
            }
        }
        block = build_detailed_context_string(
            "Ruka",
            live_contexts,
            {"faction": "Nameless"},
            render_options=get_context_render_options("yell", participant_count=3),
        )
        self.assertIn("PEOPLE NEARBY", block)

    def test_context_render_uses_only_supported_raw_stats_for_notable_skills(self):
        live_contexts = {
            "Ruka": {
                "race": "Shek",
                "gender": "Female",
                "faction": "Shek Kingdom",
                "job": "Warrior",
                "stats": {
                    "strength": 30,
                    "dexterity": 25,
                    "toughness": 40,
                    "perception": 20,
                    "melee_attack": 35,
                    "melee_defence": 18,
                    "athletics": 21,
                    "katanas": 80,
                    "hackers": 50,
                },
            }
        }
        block = build_detailed_context_string(
            "Ruka",
            live_contexts,
            {"faction": "Nameless"},
            render_options={
                "include_identity": True,
                "include_role": True,
                "include_stats": True,
                "stats_skill_limit": 10,
            },
        )
        self.assertIn("Melee attack: 35", block)
        self.assertIn("Melee defence: 18", block)
        self.assertIn("Athletics: 21", block)
        self.assertNotIn("Katanas: 80", block)
        self.assertNotIn("Hackers: 50", block)

    def test_prompt_budget_sections_trims_lower_priority_first(self):
        sections = budget_prompt_sections(
            [
                {
                    "name": "system_prompt",
                    "text": "S" * 100,
                    "max_chars": 100,
                    "min_chars": 80,
                    "trim_priority": 1,
                    "keep": "start",
                },
                {
                    "name": "history",
                    "text": "H" * 100,
                    "max_chars": 100,
                    "min_chars": 20,
                    "trim_priority": 5,
                    "keep": "end",
                },
            ],
            total_budget=150,
        )
        self.assertEqual(len(sections["system_prompt"]), 100)
        self.assertLess(len(sections["history"]), 100)

    def test_prompt_budget_end_keep_preserves_recent_tail(self):
        tail_text = "old_" * 30 + "recent_marker"
        sections = budget_prompt_sections(
            [
                {
                    "name": "history",
                    "text": tail_text,
                    "max_chars": len(tail_text),
                    "min_chars": 20,
                    "trim_priority": 5,
                    "keep": "end",
                }
            ],
            total_budget=25,
        )
        self.assertIn("recent_marker", sections["history"])

    def test_relevant_events_block_filters_out_irrelevant_local_trade_noise(self):
        block = build_relevant_events_block(
            [
                (
                    "- [Day 1, 10:00] [trade] Brooks (Mercenary Guild"
                    ") -> Shop Counter (Player's Squad: Nameless) @ H"
                    "eft: Bought Katana"
                ),
                (
                    "- [Day 1, 10:05] [chat] Oshin (United Cities) ->"
                    " Drifter @ Heft: Watch your tongue"
                ),
            ],
            mode="talk",
            current_topic="do you like me",
            npc_names=["Oshin"],
            relevant_factions=["Nameless", "United Cities"],
            player_faction="Nameless",
            location_terms=["Heft"],
        )
        self.assertIn("Oshin", block)
        self.assertNotIn("Bought Katana", block)

    def test_relevant_events_block_does_not_pull_same_faction_chat_into_direct_talk(self):
        block = build_relevant_events_block(
            [
                "- [Day 1, 11:33] [CHAT] Aelfin (Trade Ninjas) -> Boxes "
                "(Player's Squad: Nameless) @ The Hub: ... [ACTION: JUDGMENT: -1]",
            ],
            mode="talk",
            current_topic="what is the matter",
            npc_names=["Volker"],
            relevant_factions=["Trade Ninjas"],
            player_faction="Nameless",
            location_terms=["The Hub"],
        )
        self.assertEqual(block, "")
