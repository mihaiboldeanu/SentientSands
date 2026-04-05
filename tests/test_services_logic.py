import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from services.action_intent_service import extract_recent_direct_conversation
from services.action_registry import (
    dedupe_actions,
    format_action_tag,
    judgment_to_faction_delta,
    resolve_command_alias,
    resolve_parse_alias,
    uncategorized_actions,
)
from services.profile_access_service import (
    get_character_data,
    rename_character_profile,
    seed_renamed_generic_profile,
)
from services.profile_identity_service import (
    generate_unique_lore_name,
    is_animal_entity,
    is_canon_character_name,
    resolve_effective_job,
    resolve_existing_storage_id,
)
from services.profile_runtime_service import prune_live_contexts, upsert_live_context
from services.profile_persistence_service import save_character_data, should_save_profile
from services.chat_service import _filter_distance_unsafe_actions
from services.context_render_service import (
    build_detailed_context_string,
    build_memory_prompt_block,
    get_context_render_options,
    summarize_conversation_history,
)
from services.conversation_support import (
    apply_judgment_effects,
    extract_actions_and_judgments,
    filter_visible_response,
)
from services.domain_records import (
    normalize_character_record,
    normalize_faction_state,
    normalize_mission_state,
)
from services.event_service import generate_global_narrative_thread, record_event_to_history
from services.llm_service import LLM_REQUEST_PROFILES
from services.memory_service import maybe_rollup_character_memory
from services.lore_geography_service import (
    get_effective_faction_context,
    get_geography_entry,
    load_geography_data,
)
from services.lore_knowledge_service import (
    build_default_knowledge_fields,
    build_default_knowledge_paragraph,
    build_knowledge_layers,
)
from services.mission_rules import (
    create_mission,
    format_mission_brief,
    get_active_mission_for_npc,
    maybe_create_mission_from_request,
)
from services.mission_runtime_action_service import (
    apply_mission_actions,
    apply_mission_personal_relation,
)
from services.mission_runtime_transfer_service import reconcile_pending_mission_transfers
from services.mission_store import load_faction_state, load_mission_state, save_mission_state
from services.prompt_service import (
    budget_prompt_sections,
    build_action_guidance,
    build_relevant_events_block,
    build_relevant_faction_lore,
    build_system_prompt,
    format_player_inventory,
)
from services.query_history import get_history_payload
from services.query_profiles import list_characters_payload, regenerate_profile
from services.world_state_service import (
    build_character_world_state_note,
    build_world_state_prompt_block,
    faction_has_living_leader,
    load_world_state,
    reconcile_world_state,
    record_world_observation,
    save_world_state,
)


class ServiceLogicTests(unittest.TestCase):
    def test_live_context_prunes_noncanon_but_keeps_canon_and_defaults_alive(self):
        from services import profile_runtime_service as prs

        original_max = prs.LIVE_CONTEXT_MAX_NONCANON
        original_stale = prs.LIVE_CONTEXT_STALE_DAYS
        prs.LIVE_CONTEXT_MAX_NONCANON = 1
        prs.LIVE_CONTEXT_STALE_DAYS = 2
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
            prs.LIVE_CONTEXT_MAX_NONCANON = original_max
            prs.LIVE_CONTEXT_STALE_DAYS = original_stale

    def test_world_state_seeds_and_tracks_deaths(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            state = load_world_state(get_campaign_dir)
            self.assertIn("important_characters", state)

            state = reconcile_world_state(
                state,
                canon_characters={
                    "holy lord phoenix": {
                        "Name": "Holy Lord Phoenix",
                        "Faction": "The Holy Nation",
                        "Job": "Holy Lord Phoenix",
                    },
                    "harmothoe": {
                        "Name": "Harmothoe",
                        "Faction": "Free Traders",
                        "Job": "Caravan Leader",
                        "Backstory": "Harmothoe is a unique caravan leader of the Free Traders.",
                    },
                    "moll": {
                        "Name": "Moll",
                        "Faction": "Flotsam Ninjas",
                        "Job": "Leader",
                        "Backstory": "Moll is the leader of the Flotsam Ninjas.",
                    },
                },
                live_contexts={},
            )
            self.assertIn("holy lord phoenix", state["important_characters"])

            changed = record_world_observation(
                state,
                "death",
                "River Raptor",
                "Holy Lord Phoenix",
                "Holy Lord Phoenix was killed in Blister Hill.",
                target_faction="The Holy Nation",
            )
            self.assertTrue(changed)
            self.assertFalse(faction_has_living_leader(state, "The Holy Nation"))
            self.assertEqual(state["character_lifecycles"]["holy lord phoenix"]["state"], "dead")

            random_changed = record_world_observation(
                state,
                "death",
                "Random Guard",
                "Unlisted Mercenary",
                "Unlisted Mercenary was killed outside the gate.",
                target_faction="Mercenaries",
            )
            self.assertFalse(random_changed)
            self.assertNotIn("unlisted mercenary", state["character_lifecycles"])

            imprisoned_changed = record_world_observation(
                state,
                "imprisonment",
                "United City Guard",
                "Harmothoe",
                "Harmothoe was imprisoned in Heft.",
                target_faction="Free Traders",
            )
            self.assertTrue(imprisoned_changed)
            self.assertEqual(state["character_lifecycles"]["harmothoe"]["state"], "imprisoned")

            enslaved_changed = record_world_observation(
                state,
                "slavery",
                "Slave Trader",
                "Moll",
                "Moll was forced into slavery.",
                target_faction="Slave Traders",
            )
            self.assertTrue(enslaved_changed)
            self.assertEqual(state["character_lifecycles"]["moll"]["state"], "enslaved")

            save_world_state(get_campaign_dir, state)
            reloaded = load_world_state(get_campaign_dir)
            self.assertEqual(
                reloaded["character_lifecycles"]["harmothoe"]["state"],
                "imprisoned",
            )
            self.assertEqual(reloaded["character_lifecycles"]["moll"]["state"], "enslaved")

    def test_domain_records_round_trip_old_dict_shapes(self):
        character = normalize_character_record(
            {
                "ID": "Ruka",
                "Name": "Ruka",
                "Race": "Shek",
                "ConversationHistory": ["hello"],
                "MemorySummary": "A short memory",
                "memories": {"short_term": [1], "long_term": [6]},
                "NeedsProfileGeneration": True,
                "CustomFlag": "kept",
            }
        ).to_dict()
        self.assertEqual(character["Name"], "Ruka")
        self.assertTrue(character["NeedsProfileGeneration"])
        self.assertEqual(character["memories"]["short_term"], [1])
        self.assertEqual(character["CustomFlag"], "kept")

        mission_state = normalize_mission_state({"missions": [{"id": "m1", "giver_name": "Ruka"}]})
        self.assertEqual(mission_state["version"], 1)
        self.assertEqual(mission_state["missions"][0]["giver_name"], "Ruka")

        faction_state = normalize_faction_state(
            {"factions": {"The Holy Nation": {"player_favor": "3", "custom": "kept"}}}
        )
        self.assertEqual(faction_state["version"], 1)
        self.assertEqual(faction_state["factions"]["The Holy Nation"]["player_favor"], 3)
        self.assertEqual(faction_state["factions"]["The Holy Nation"]["custom"], "kept")

    def test_llm_request_profiles_are_centralized(self):
        self.assertEqual(LLM_REQUEST_PROFILES["npc_chat"]["max_tokens"], 512)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_ambient"]["max_tokens"], 256)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile"]["max_tokens"], 768)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile_batch"]["max_tokens"], 2048)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile_regen"]["max_tokens"], 1024)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_memory_summary"]["max_tokens"], 220)
        self.assertEqual(LLM_REQUEST_PROFILES["world_rumor"]["max_tokens"], 512)

    def test_memory_rollup_summarizes_overflow_history(self):
        class FakeServer:
            def __init__(self):
                self.calls = []

            def call_llm(self, messages, request_type="npc_memory_summary"):
                self.calls.append((request_type, messages))
                return (
                    '{"SummaryBullet":"They argued about supplies and trust.","ShortTermMemories":[1],'
                    '"LongTermMemories":[6]}'
                )

        server = FakeServer()
        char_data = {
            "Name": "Antony",
            "Race": "Greenlander",
            "Faction": "The Holy Nation",
            "Job": "Barman",
            "ConversationHistory": [f"[Day 1, 10:{i:02d}] Pollema: line {i}" for i in range(18)],
            "MemorySummary": "",
        }

        changed = maybe_rollup_character_memory(server, "Antony", char_data)

        self.assertTrue(changed)
        self.assertIn("They argued about supplies and trust.", char_data["MemorySummary"])
        self.assertEqual(char_data["memories"]["short_term"], [1])
        self.assertEqual(char_data["memories"]["long_term"], [6])
        self.assertEqual(char_data["memories"]["summary_cursor"], 10)
        self.assertEqual(len(server.calls), 1)

    def test_record_event_to_history_suppresses_duplicates(self):
        event_history = []
        event_throttle = {}
        last_state_log = {}
        counter = record_event_to_history(
            "CHAT",
            "Ruka",
            "Drifter",
            "Move.",
            "Shek Kingdom",
            "Nameless",
            {"faction": "Nameless"},
            event_history,
            event_throttle,
            last_state_log,
            threading.Lock(),
            threading.Lock(),
            lambda: "[Day 1, 10:00] ",
            lambda: tempfile.gettempdir(),
            lambda: None,
            0,
        )
        counter = record_event_to_history(
            "CHAT",
            "Ruka",
            "Drifter",
            "Move.",
            "Shek Kingdom",
            "Nameless",
            {"faction": "Nameless"},
            event_history,
            event_throttle,
            last_state_log,
            threading.Lock(),
            threading.Lock(),
            lambda: "[Day 1, 10:00] ",
            lambda: tempfile.gettempdir(),
            lambda: None,
            counter,
        )
        self.assertEqual(len(event_history), 1)
        self.assertEqual(counter, 1)

    def test_record_event_to_history_logs_capture_and_world_state_result(self):
        event_history = []
        event_throttle = {}
        last_state_log = {}
        with self.assertLogs(level="INFO") as logs:
            counter = record_event_to_history(
                "death",
                "River Raptor",
                "Holy Lord Phoenix",
                "Holy Lord Phoenix was killed in Blister Hill.",
                "Raptors",
                "The Holy Nation",
                {"faction": "Nameless"},
                event_history,
                event_throttle,
                last_state_log,
                threading.Lock(),
                threading.Lock(),
                lambda: "[Day 1, 10:00] ",
                lambda: tempfile.gettempdir(),
                lambda: None,
                0,
                world_state_update_fn=lambda *args, **kwargs: {
                    "applied": True,
                    "reason": "matched_death",
                    "subject": "Holy Lord Phoenix",
                    "state": "dead",
                },
            )
        self.assertEqual(counter, 1)
        self.assertEqual(len(event_history), 1)
        self.assertTrue(any("EVENT_CAPTURE:" in line for line in logs.output))
        self.assertTrue(any("WORLD_STATE: status=applied" in line for line in logs.output))

    def test_generate_global_narrative_thread_uses_grouped_events(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            world_events_path = os.path.join(temp_dir, "world_events.txt")
            with open(world_events_path, "w", encoding="utf-8") as handle:
                handle.write("# RUMORS\n")

            sent_commands = []
            result = generate_global_narrative_thread(
                [
                    "[Day 1, 10:00] [CHAT] Ruka (Shek Kingdom) -> Drifter (Player's Squad: Nameless) @ Hub: Move.",
                    "[Day 1, 10:05] [CHAT] Beep (Mongrel) -> Drifter (Player's Squad: Nameless) @ Hub: Beep.",
                    "[Day 1, 10:10] [CHAT] Guard (Holy Nation) -> Drifter (Player's Squad: Nameless) @ Stack: Halt.",
                    "[Day 1, 10:15] [CHAT] Trader (United Cities) -> Drifter (Player's Squad: Nameless) @ Heng: Buy.",
                    "[Day 1, 10:20] [CHAT] Bandit (None) -> Drifter (Player's Squad: Nameless) @ Hub: Hand it over.",
                ],
                {"faction": "Nameless"},
                lambda: {"global_events_count": 5, "language": "English"},
                lambda: temp_dir,
                lambda _name, default_text="": default_text,
                lambda messages, **_kwargs: "Dust bandits are getting bolder around the Hub.",
                lambda: "[Day 1, 10:20] ",
                lambda cmd: sent_commands.append(cmd),
            )
            self.assertIn("[RUMOR:", result)
            self.assertTrue(sent_commands)

    def test_get_character_data_uses_live_context_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            progress_lock = threading.Lock()
            profiles_in_progress = set()
            live_contexts = {
                "Ruka": {
                    "race": "Shek",
                    "gender": "Female",
                    "faction": "Shek Kingdom",
                    "origin_faction": "Shek Kingdom",
                    "job": "Warrior",
                    "relation": 10,
                }
            }
            data = get_character_data(
                "Ruka",
                "",
                None,
                True,
                {},
                live_contexts,
                temp_dir,
                progress_lock,
                profiles_in_progress,
                {},
                lambda *_args, **_kwargs: None,
                lambda *_args, **_kwargs: None,
                lambda *_args, **_kwargs: False,
                lambda name, default_text="": (
                    """
## THE SHEK KINGDOM
Common Knowledge: Shek respect strength and combat skill above all else.

Faction Laws:
Strength commands respect and authority.
Cowardice brings shame.
"""
                    if name == "world_lore.txt"
                    else default_text
                ),
            )
            self.assertEqual(data["Race"], "Shek")
            self.assertEqual(data["Faction"], "Shek Kingdom")
            self.assertIn("strength", data["Knowledge"].lower())
            self.assertIn("Cowardice brings shame", data["FactionRules"])
            self.assertIn("Shek pride", data["HiddenKnowledge"])
            self.assertFalse(data["_transient"])
            self.assertTrue(data["NeedsProfileGeneration"])
            self.assertFalse(data["HasLLMProfile"])
            self.assertEqual(data["ProfileTier"], "seed")

    def test_get_character_data_uses_transient_animal_profile(self):
        data = get_character_data(
            "Bonedog",
            {"race": "Bonedog", "gender": "Unknown", "faction": "Animals", "relation": 0},
            None,
            False,
            {},
            {},
            tempfile.gettempdir(),
            threading.Lock(),
            set(),
            {},
            lambda *_args, **_kwargs: None,
            lambda *_args, **_kwargs: None,
            lambda *_args, **_kwargs: False,
            lambda _name, default_text="": default_text,
        )
        self.assertEqual(data["Job"], "Animal")
        self.assertEqual(data["Knowledge"], "")
        self.assertTrue(data["_transient"])

    def test_animals_are_never_saved_as_profiles(self):
        self.assertTrue(is_animal_entity("Bonedog", "Bonedog"))
        self.assertFalse(
            should_save_profile(
                "Bonedog", "Bonedog", {"Race": "Bonedog", "Personality": "An animal"}
            )
        )

    def test_history_payload_reads_id_backed_profile_by_npc_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            chars_dir = os.path.join(temp_dir, "characters")
            os.makedirs(chars_dir, exist_ok=True)
            save_character_data(
                chars_dir,
                "3592040960",
                {
                    "ID": "3592040960",
                    "Name": "Ira",
                    "Faction": "Traders Guild",
                    "Race": "Greenlander",
                    "Personality": "Sharp and impatient.",
                    "Backstory": "Keeps the trade floor moving.",
                    "ConversationHistory": [
                        "[Day 1, 14:10] Sablit: hellp sir",
                        "[Day 1, 14:10] Ira: State your business clearly.",
                    ],
                    "Relation": 2,
                },
            )

            server = SimpleNamespace(
                CHARACTERS_DIR=chars_dir,
                LIVE_CONTEXTS={"Ira": {"id": "3592040960"}},
                get_character_data=lambda name, context="", char_id=None: {
                    "Name": name,
                    "ConversationHistory": [],
                },
                generate_relation_bar=lambda relation: f"RELATION: {relation}",
                get_active_mission_for_npc=lambda _name: None,
                format_mission_brief=lambda mission, heading="CURRENT MISSION": "",
            )

            payload, status = get_history_payload(server, {"npc": "Ira"})
            self.assertEqual(status, 200)
            self.assertIn("State your business clearly.", payload["text"])

    def test_list_characters_payload_only_shows_profiles_with_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            chars_dir = os.path.join(temp_dir, "characters")
            os.makedirs(chars_dir, exist_ok=True)

            save_character_data(
                chars_dir,
                "Seeded",
                {
                    "ID": "Seeded",
                    "Name": "Seeded",
                    "ConversationHistory": [],
                    "Race": "Shek",
                },
            )
            save_character_data(
                chars_dir,
                "Ira",
                {
                    "ID": "Ira",
                    "Name": "Ira",
                    "ConversationHistory": ["[Day 1, 14:10] Sablit: hello"],
                    "Race": "Shek",
                },
            )

            server = SimpleNamespace(
                CHARACTERS_DIR=chars_dir,
                load_settings=lambda: {"favorites": ["Seeded", "Ira"]},
            )

            payload, status = list_characters_payload(server, {})
            self.assertEqual(status, 200)
            self.assertIn("Ira|Ira", payload["characters"])
            self.assertNotIn("Seeded|Seeded", payload["characters"])
            self.assertEqual(payload["favorites"], ["Ira"])

    def test_maybe_create_mission_from_request_builds_offered_mission_for_eligible_npc(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mission = maybe_create_mission_from_request(
                lambda: temp_dir,
                "Onton",
                {
                    "Name": "Onton",
                    "Faction": "The Holy Nation",
                    "Job": "High Paladin",
                    "Relation": 10,
                },
                "Do you have any work for me? How can I help?",
                player_context={
                    "money": 1200,
                    "inventory": [{"name": "First Aid Kit", "count": 2}],
                    "environment": {"town_name": "Bad Teeth"},
                },
                relation_score=10,
                faction_stance=15,
                canon_characters={"onton": {"Name": "Onton"}},
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["status"], "offered")
            self.assertIn(mission["type"], {"delivery", "donation"})
            self.assertTrue(mission["requested_items"])
            self.assertIn("Onton", mission["description"])

    def test_maybe_create_mission_from_request_reuses_existing_active_mission(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            create_mission(
                get_campaign_dir,
                "Longen",
                {"Name": "Longen", "Faction": "Traders Guild", "Job": "Guild Boss"},
                mission_type="purchase_order",
                requested_items=[{"name": "Luxury Goods", "required": 2}],
                status="offered",
                canon_characters={"longen": {"Name": "Longen"}},
            )
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Longen",
                {"Name": "Longen", "Faction": "Traders Guild", "Job": "Guild Boss"},
                "Got any work for me?",
                player_context={"money": 1000},
                relation_score=0,
                faction_stance=10,
                canon_characters={"longen": {"Name": "Longen"}},
            )
            self.assertEqual(mission["requested_items"][0]["name"], "Luxury Goods")
            self.assertEqual(len(load_mission_state(get_campaign_dir)["missions"]), 1)

    def test_maybe_create_mission_from_request_ignores_ineligible_or_hostile_npcs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assertIsNone(
                maybe_create_mission_from_request(
                    lambda: temp_dir,
                    "Heng Citizen",
                    {"Name": "Heng Citizen", "Faction": "United Cities", "Job": "Citizen"},
                    "Any work for me?",
                    player_context={"money": 1000},
                )
            )
            self.assertIsNone(
                maybe_create_mission_from_request(
                    lambda: temp_dir,
                    "Samurai Sergeant",
                    {
                        "Name": "Samurai Sergeant",
                        "Faction": "United Cities",
                        "Job": "Samurai Sergeant",
                    },
                    "Any work for me?",
                    player_context={"money": 1000},
                    relation_score=-40,
                    faction_stance=-50,
                )
            )

    def test_maybe_create_mission_from_request_accepts_role_hints_when_job_is_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mission = maybe_create_mission_from_request(
                lambda: temp_dir,
                "Triston",
                {
                    "Name": "Triston",
                    "Faction": "United Cities",
                    "Job": "None",
                    "Role": "Samurai Elite",
                    "Title": "Sergeant",
                },
                "Please give me a task",
                player_context={"money": 2000},
                relation_score=20,
                faction_stance=25,
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["status"], "offered")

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

    def test_emperor_mission_requests_higher_value_supplies(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mission = maybe_create_mission_from_request(
                lambda: temp_dir,
                "Emperor Tengu",
                {"Name": "Emperor Tengu", "Faction": "United Cities", "Job": "Emperor"},
                "I want a task",
                player_context={"money": 60000, "environment": {"town_name": "Heft"}},
                relation_score=40,
                faction_stance=70,
                canon_characters={"emperor tengu": {"Name": "Emperor Tengu"}},
            )
            item_names = {entry["name"] for entry in mission["requested_items"]}
            self.assertLessEqual(len(mission["requested_items"]), 2)
            self.assertTrue(
                item_names.intersection(
                    {"Luxury Goods", "Ancient Science Book", "Engineering Research", "Jitte"}
                )
            )
            self.assertTrue(
                all(int(entry["required"]) <= 3 for entry in mission["requested_items"])
            )

    def test_holy_lord_phoenix_mission_avoids_bulk_basic_food_requests(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mission = maybe_create_mission_from_request(
                lambda: temp_dir,
                "Holy Lord Phoenix",
                {
                    "Name": "Holy Lord Phoenix",
                    "Faction": "The Holy Nation",
                    "Job": "Holy Lord Phoenix",
                },
                "do you have a task for me?",
                player_context={"money": 2500, "environment": {"town_name": "Blister Hill"}},
                relation_score=20,
                faction_stance=30,
                canon_characters={"holy lord phoenix": {"Name": "Holy Lord Phoenix"}},
            )
            self.assertIsNotNone(mission)
            self.assertLessEqual(len(mission["requested_items"]), 2)
            requested_names = {entry["name"] for entry in mission["requested_items"]}
            self.assertTrue(
                requested_names.intersection(
                    {"Holy Flame", "Ancient Science Book", "Jitte", "First Aid Kit"}
                )
            )
            self.assertTrue(
                all(int(entry["required"]) <= 6 for entry in mission["requested_items"])
            )

    def test_weak_unstarted_leader_mission_is_refreshed_on_new_request(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            create_mission(
                lambda: temp_dir,
                "Emperor Tengu",
                {"Name": "Emperor Tengu", "Faction": "United Cities", "Job": "Emperor"},
                mission_type="delivery",
                requested_items=[
                    {"name": "First Aid Kit", "required": 4, "unit_value": 600},
                    {"name": "Gohan", "required": 4, "unit_value": 180},
                ],
                status="offered",
                canon_characters={"emperor tengu": {"Name": "Emperor Tengu"}},
            )
            mission = maybe_create_mission_from_request(
                lambda: temp_dir,
                "Emperor Tengu",
                {"Name": "Emperor Tengu", "Faction": "United Cities", "Job": "Emperor"},
                "My lord, give me a task",
                player_context={"money": 60000, "environment": {"town_name": "Heft"}},
                relation_score=40,
                faction_stance=70,
                canon_characters={"emperor tengu": {"Name": "Emperor Tengu"}},
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["status"], "offered")
            self.assertLessEqual(len(mission["requested_items"]), 2)
            self.assertIn(
                mission["requested_items"][0]["name"],
                {"Luxury Goods", "Ancient Science Book", "Engineering Research", "Jitte"},
            )
            self.assertTrue(
                all(int(entry["required"]) <= 3 for entry in mission["requested_items"])
            )
            active = [
                entry
                for entry in load_mission_state(lambda: temp_dir)["missions"]
                if entry.get("status") in {"offered", "active", "partial"}
            ]
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["id"], mission["id"])

    def test_apply_mission_actions_strips_premature_mission_rewards(self):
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
            self.assertEqual(actions, [])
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
                ["[ACTION: TAKE_ITEM: Basic First Aid Kit]", "[ACTION: TAKE_ITEM: Gohan]"],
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
                ["[ACTION: TAKE_ITEM: Rum:1]", "[ACTION: GIVE_ITEM: Gohan]"],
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

    def test_snapshot_mode_plans_variant_take_without_advancing_until_reconciled(self):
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
                ["[ACTION: TAKE_ITEM: Rum:1]", "[ACTION: GIVE_ITEM: Gohan]"],
                {"money": 0, "inventory": [{"name": "Cactus Rum", "count": 1}]},
                player_message="here is the rum",
                live_contexts={"Axel": {"inventory": []}},
            )
            self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Cactus Rum:1]"])
            self.assertEqual(result["status"], "offered")
            self.assertEqual(result["transfer_debug"]["pending_transfer_count"], 1)

            state = load_mission_state(get_campaign_dir)
            self.assertEqual(state["missions"][0]["requested_items"][0]["delivered"], 0)

            summaries = reconcile_pending_mission_transfers(
                get_campaign_dir,
                {"money": 0, "inventory": []},
                live_contexts={"Axel": {"inventory": [{"name": "Cactus Rum", "count": 1}]}},
            )
            self.assertEqual(summaries["Axel"]["status"], "completed")

            state = load_mission_state(get_campaign_dir)
            self.assertEqual(state["missions"][0]["requested_items"][0]["delivered"], 1)
            self.assertEqual(state["missions"][0]["status"], "completed")

    def test_snapshot_mode_accepts_pronoun_mission_handin_confirmation(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Meilan",
                "Faction": "Traders Guild",
                "Job": "Samurai Heavy",
                "Relation": 10,
            }
            create_mission(
                get_campaign_dir,
                "Meilan",
                giver,
                mission_type="delivery",
                requested_items=[{"name": "Rum", "required": 1}],
                rewards={"cats": 765, "items": [{"name": "Gohan", "count": 2}]},
                status="offered",
            )

            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Meilan",
                giver,
                [
                    "[ACTION: TAKE_ITEM: Cactus Rum:1]",
                    "[ACTION: GIVE_CATS:765]",
                    "[ACTION: GIVE_ITEM: Gohan:2]",
                ],
                {"money": 2341, "inventory": [{"name": "Cactus Rum", "count": 1}]},
                player_message="take it i accept",
                live_contexts={"Meilan": {"inventory": []}},
            )

            self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Cactus Rum:1]"])
            self.assertIsNotNone(result)
            self.assertEqual(result["status"], "offered")
            self.assertEqual(result["transfer_debug"]["pending_transfer_count"], 1)

    def test_get_active_mission_for_npc_prefers_unresolved_pending_transfer_mission(self):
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
                mission_type="purchase_order",
                requested_items=[{"name": "Rum", "required": 1}],
                rewards={"cats": 765, "items": [{"name": "Gohan", "count": 2}]},
                status="offered",
            )
            state = load_mission_state(get_campaign_dir)
            state["missions"][0]["pending_transfers"] = [
                {"kind": "objective_item", "variant_name": "Cactus Rum", "count": 1}
            ]
            save_mission_state(get_campaign_dir, state)

            created = maybe_create_mission_from_request(
                get_campaign_dir,
                "Fuu",
                giver,
                "can i help with anything else? any more tasks?",
                player_context={"inventory": [], "money": 1000},
                relation_score=10,
                faction_stance=10,
            )
            self.assertIsNotNone(created)
            self.assertEqual(created["id"], "fuu_purchase_order_001")
            self.assertEqual(len(load_mission_state(get_campaign_dir)["missions"]), 1)
            self.assertEqual(
                get_active_mission_for_npc(get_campaign_dir, "Fuu")["id"], "fuu_purchase_order_001"
            )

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
                    "description": "Fuu has guild business to settle around Trader's Edge and wants you to procure 1x Rum.",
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
                    "pending_transfers": [],
                    "last_transfer_debug": {},
                    "notes": [],
                },
            )
            save_mission_state(get_campaign_dir, state)

            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Fuu",
                giver,
                ["[ACTION: TAKE_CATS: 600]"],
                {"money": 3010, "inventory": []},
                player_message="please take the 600 cats",
                live_contexts={"Fuu": {"inventory": []}},
            )

            self.assertEqual(
                actions, ["[ACTION: TAKE_CATS: 600]", "[ACTION: SPAWN_ITEM: String of Cats:60]"]
            )
            self.assertIsNotNone(result)
            self.assertEqual(result["mission_id"], "fuu_payment_001")

    def test_snapshot_mode_confirms_only_observed_partial_stack_delta(self):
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
                mission_type="delivery",
                requested_items=[{"name": "Gohan", "required": 2}],
                rewards={"cats": 100},
                status="offered",
            )

            actions, result = apply_mission_actions(
                get_campaign_dir,
                "Triston",
                giver,
                ["[ACTION: TAKE_ITEM: Gohan:2]"],
                {"money": 0, "inventory": [{"name": "Gohan", "count": 2}]},
                player_message="take the gohan",
                live_contexts={"Triston": {"inventory": []}},
            )
            self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Gohan:2]"])
            self.assertEqual(result["transfer_debug"]["pending_transfer_count"], 1)

            summaries = reconcile_pending_mission_transfers(
                get_campaign_dir,
                {"money": 0, "inventory": [{"name": "Gohan", "count": 1}]},
                live_contexts={"Triston": {"inventory": [{"name": "Gohan", "count": 1}]}},
            )
            self.assertEqual(summaries["Triston"]["status"], "partial")

            state = load_mission_state(get_campaign_dir)
            self.assertEqual(state["missions"][0]["requested_items"][0]["delivered"], 1)
            self.assertEqual(state["missions"][0]["status"], "partial")

    def test_snapshot_mode_mission_cats_require_money_and_spawn_string_of_cats(self):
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
                ["[ACTION: TAKE_CATS: 700]"],
                {"money": 1000, "inventory": []},
                player_message="take the 700 cats",
                live_contexts={"Gate Guard": {"inventory": []}},
            )
            self.assertEqual(
                actions, ["[ACTION: TAKE_CATS: 700]", "[ACTION: SPAWN_ITEM: String of Cats:70]"]
            )
            self.assertEqual(result["transfer_debug"]["pending_transfer_count"], 1)

            summaries = reconcile_pending_mission_transfers(
                get_campaign_dir,
                {"money": 300, "inventory": []},
                live_contexts={
                    "Gate Guard": {"inventory": [{"name": "String of Cats", "count": 70}]}
                },
            )
            self.assertEqual(summaries["Gate Guard"]["status"], "completed")

            state = load_mission_state(get_campaign_dir)
            self.assertEqual(state["missions"][0]["paid_cats"], 700)
            self.assertEqual(state["missions"][0]["status"], "completed")

    def test_snapshot_reconcile_applies_personal_and_faction_favor_once(self):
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
                rewards={"cats": 0, "personal_relation": 8, "faction_relation": 3},
                repeatable=True,
                status="offered",
                player_context={"environment": {"town_name": "Heft"}},
            )

            apply_mission_actions(
                get_campaign_dir,
                "Gate Guard",
                giver,
                ["[ACTION: TAKE_CATS: 700]"],
                {"money": 1000, "inventory": []},
                player_message="take the 700 cats",
                live_contexts={"Gate Guard": {"inventory": []}},
            )

            relation_store = {"Gate Guard": 10}

            def apply_personal_relation(giver_name, _storage_id, delta, _mission):
                relation_store[giver_name] = relation_store.get(giver_name, 0) + delta

            reconcile_pending_mission_transfers(
                get_campaign_dir,
                {"money": 300, "inventory": []},
                live_contexts={
                    "Gate Guard": {"inventory": [{"name": "String of Cats", "count": 70}]}
                },
                apply_personal_relation_fn=apply_personal_relation,
            )
            reconcile_pending_mission_transfers(
                get_campaign_dir,
                {"money": 300, "inventory": []},
                live_contexts={
                    "Gate Guard": {"inventory": [{"name": "String of Cats", "count": 70}]}
                },
                apply_personal_relation_fn=apply_personal_relation,
            )

            state = load_mission_state(get_campaign_dir)
            mission = state["missions"][0]
            self.assertEqual(relation_store["Gate Guard"], 18)
            self.assertEqual(mission["status"], "completed")
            self.assertTrue(mission["reward_effects_applied"]["personal_relation"])
            self.assertTrue(mission["reward_effects_applied"]["faction_relation"])

            faction_state = load_faction_state(get_campaign_dir)
            self.assertEqual(faction_state["factions"]["United Cities"]["player_favor"], 3)

    def test_get_history_reconciles_delayed_snapshot_once_without_double_counting(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            chars_dir = os.path.join(temp_dir, "characters")
            os.makedirs(chars_dir, exist_ok=True)
            with open(os.path.join(chars_dir, "Axel.json"), "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "Name": "Axel",
                        "Faction": "Traders Guild",
                        "Race": "Greenlander",
                        "Personality": "Weary.",
                        "Backstory": "Guild guard.",
                        "ConversationHistory": [],
                        "Relation": 5,
                    },
                    handle,
                    indent=2,
                )

            create_mission(
                lambda: temp_dir,
                "Axel",
                {"Name": "Axel", "Faction": "Traders Guild", "Job": "Samurai Heavy"},
                mission_type="delivery",
                requested_items=[{"name": "Rum", "required": 1}],
                rewards={"items": [{"name": "Gohan", "count": 2}]},
            )
            apply_mission_actions(
                lambda: temp_dir,
                "Axel",
                {"Name": "Axel", "Faction": "Traders Guild", "Job": "Samurai Heavy"},
                ["[ACTION: TAKE_ITEM: Rum:1]"],
                {"money": 0, "inventory": [{"name": "Cactus Rum", "count": 1}]},
                player_message="take the rum",
                live_contexts={"Axel": {"inventory": []}},
            )

            server = SimpleNamespace()
            server.CHARACTERS_DIR = chars_dir
            server.PLAYER_CONTEXT = {"money": 0, "inventory": [{"name": "Cactus Rum", "count": 1}]}
            server.LIVE_CONTEXTS = {"Axel": {"inventory": []}}

            def generate_relation_bar(relation):
                return f"RELATION: {relation}"

            def get_character_data_stub(name, context=""):
                return {
                    "Name": name,
                    "Faction": "Traders Guild",
                    "Race": "Greenlander",
                    "ConversationHistory": [],
                }

            def get_active_mission_for_npc_stub(name):
                return (
                    load_mission_state(lambda: temp_dir)["missions"][0] if name == "Axel" else None
                )

            def format_mission_brief_stub(mission, heading="CURRENT MISSION"):
                return format_mission_brief(mission, heading=heading)

            def reconcile_pending_mission_transfers_stub():
                return reconcile_pending_mission_transfers(
                    lambda: temp_dir,
                    server.PLAYER_CONTEXT,
                    live_contexts=server.LIVE_CONTEXTS,
                )

            server.generate_relation_bar = generate_relation_bar
            server.get_character_data = get_character_data_stub
            server.get_active_mission_for_npc = get_active_mission_for_npc_stub
            server.format_mission_brief = format_mission_brief_stub
            server.reconcile_pending_mission_transfers = reconcile_pending_mission_transfers_stub

            payload, status = get_history_payload(server, {"npc": "Axel"})
            self.assertEqual(status, 200)
            self.assertIn("Transfer Confirmation: Awaiting snapshot confirmation", payload["text"])

            server.PLAYER_CONTEXT = {"money": 0, "inventory": []}
            server.LIVE_CONTEXTS = {"Axel": {"inventory": [{"name": "Cactus Rum", "count": 1}]}}

            payload, status = get_history_payload(server, {"npc": "Axel"})
            self.assertEqual(status, 200)
            self.assertIn("Delivered: 1/1", payload["text"])
            self.assertIn("Status: Completed", payload["text"])

            payload, status = get_history_payload(server, {"npc": "Axel"})
            self.assertEqual(status, 200)
            self.assertEqual(payload["text"].count("Delivered: 1/1"), 1)

            state = load_mission_state(lambda: temp_dir)
            self.assertEqual(state["missions"][0]["requested_items"][0]["delivered"], 1)

    def test_snapshot_mode_does_not_emit_item_take_for_missing_inventory(self):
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
                ["[ACTION: TAKE_ITEM: First Aid Kit:2]"],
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
                ["[ACTION: GIVE_ITEM: Gohan:23]"],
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
                [
                    "[ACTION: TAKE_ITEM:Swamp First Aid Kit]",
                    "[ACTION: TAKE_ITEM:Individual First Aid Kit]",
                    "[ACTION: TAKE_ITEM:Gohan]",
                    "[ACTION: TAKE_CATS:9540]",
                ],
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
                [
                    "[ACTION: TAKE_ITEM: Individual First Aid Kit:7]",
                    "[ACTION: TAKE_ITEM: Gohan:12]",
                ],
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
            self.assertTrue(result["completed"])

    def test_apply_mission_actions_ignores_mission_take_tags_without_handin_intent(self):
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
            self.assertIn("[ACTION: TAKE_ITEM: Individual First Aid Kit:16]", actions)
            self.assertIn("[ACTION: TAKE_ITEM: Gohan:12]", actions)
            self.assertTrue(result["completed"])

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
                ["[ACTION: TAKE_ITEM: Gohan:2]"],
                {"money": 70288, "inventory": [{"name": "Gohan", "count": 24}]},
                player_message="i have the gohan take it",
            )
        self.assertEqual(actions, ["[ACTION: TAKE_ITEM: Gohan:12]"])
        self.assertTrue(result["completed"])

    def test_rank_and_file_uc_soldier_with_drinks_turns_into_bribe_mission(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "inventory": [{"name": "Sake", "count": 3}, {"name": "Jitte", "count": 1}],
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Triston",
                giver,
                "give me a task",
                player_context={
                    "money": 500,
                    "inventory": [],
                    "environment": {"town_name": "Heft"},
                },
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["type"], "payment")
            self.assertEqual(mission["requested_items"], [])
            self.assertGreaterEqual(mission["requested_cats"], 500)
            self.assertLessEqual(mission["requested_cats"], 1000)
            self.assertTrue(mission["repeatable"])

    def test_rank_and_file_uc_soldier_prefers_field_supplies_over_drinks(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Triston",
                "Faction": "United Cities",
                "Job": "Samurai Elite",
                "inventory": [{"name": "Sake", "count": 3}, {"name": "Jitte", "count": 1}],
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Triston",
                giver,
                "give me a task",
                player_context={"money": 500, "inventory": []},
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            item_names = [item["name"] for item in mission["requested_items"]]
            self.assertLessEqual(len(item_names), 2)
            self.assertNotIn("Sake", item_names)
            self.assertTrue(
                set(item_names).issubset(
                    {
                        "First Aid Kit",
                        "Bandages and Disinfectants",
                        "Gohan",
                        "Foodcube",
                        "Bread",
                        "Meatwrap",
                        "Dustwich",
                        "Ration Pack",
                        "Splint Kit",
                    }
                )
            )

    def test_uc_captain_keeps_larger_non_drink_missions(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Yamdu",
                "Faction": "United Cities",
                "Job": "Samurai Captain",
                "inventory": [{"name": "Sake", "count": 3}],
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Yamdu",
                giver,
                "give me a task",
                player_context={"money": 500, "inventory": []},
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            self.assertNotEqual([item["name"] for item in mission["requested_items"]], ["Sake"])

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

    def test_trader_task_prefers_bulk_materials_requests(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Quartermaster",
                "Faction": "Traders Guild",
                "Job": "Quartermaster",
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Quartermaster",
                giver,
                "give me a task",
                player_context={
                    "money": 1000,
                    "inventory": [],
                    "environment": {"town_name": "Heng"},
                },
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            self.assertIn(mission["type"], {"delivery", "purchase_order"})
            self.assertTrue(mission["requested_items"])
            self.assertGreaterEqual(len(mission["requested_items"]), 4)
            self.assertLessEqual(len(mission["requested_items"]), 8)
            self.assertTrue(
                all(
                    item["name"]
                    in {
                        "Building Materials",
                        "Iron Plates",
                        "Electrical Components",
                        "Copper Alloy Plates",
                        "Steel Bars",
                        "Chainmail Sheets",
                        "Leather",
                        "Fabric",
                        "Hemp",
                        "Raw Iron",
                        "Luxury Goods",
                    }
                    for item in mission["requested_items"]
                )
            )
            self.assertTrue(all(item["required"] >= 20 for item in mission["requested_items"]))

    def test_town_guard_with_alcohol_prefers_repeatable_bribe_mission(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Gate Guard",
                "Faction": "United Cities",
                "Job": "Guard",
                "inventory": [{"name": "Rum", "count": 2}],
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Gate Guard",
                giver,
                "give me a task",
                player_context={
                    "money": 5000,
                    "inventory": [],
                    "environment": {"town_name": "Heft"},
                },
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["type"], "payment")
            self.assertEqual(mission["requested_items"], [])
            self.assertGreaterEqual(mission["requested_cats"], 500)
            self.assertLessEqual(mission["requested_cats"], 1000)
            self.assertTrue(mission["repeatable"])
            self.assertGreaterEqual(mission["rewards"]["personal_relation"], 5)
            self.assertLessEqual(mission["rewards"]["personal_relation"], 10)

    def test_barkeep_task_prefers_bulk_food_or_drink_requests(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Jonathan",
                "Faction": "The Holy Nation",
                "Job": "Holy Barman",
                "inventory": [{"name": "Grog", "count": 1}],
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Jonathan",
                giver,
                "give me a task",
                player_context={
                    "money": 1000,
                    "inventory": [],
                    "environment": {"town_name": "Stack"},
                },
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["type"], "delivery")
            self.assertTrue(mission["requested_items"])
            self.assertLessEqual(len(mission["requested_items"]), 2)
            self.assertTrue(
                all(
                    item["name"]
                    in {
                        "Gohan",
                        "Foodcube",
                        "Bread",
                        "Dried Meat",
                        "Meatwrap",
                        "Dustwich",
                        "Grog",
                        "Sake",
                        "Cactus Rum",
                        "Rum",
                    }
                    for item in mission["requested_items"]
                )
            )
            self.assertTrue(all(item["required"] >= 20 for item in mission["requested_items"]))

    def test_town_guard_without_alcohol_prefers_single_booze_request(self):
        with tempfile.TemporaryDirectory() as temp_dir:

            def get_campaign_dir():
                return temp_dir

            giver = {
                "Name": "Wall Guard",
                "Faction": "United Cities",
                "Job": "Guard",
                "inventory": [{"name": "Jitte", "count": 1}],
            }
            mission = maybe_create_mission_from_request(
                get_campaign_dir,
                "Wall Guard",
                giver,
                "give me a task",
                player_context={
                    "money": 5000,
                    "inventory": [],
                    "environment": {"town_name": "Heft"},
                },
                relation_score=0,
                faction_stance=0,
                canon_characters={},
            )
            self.assertIsNotNone(mission)
            self.assertEqual(mission["type"], "delivery")
            self.assertEqual(len(mission["requested_items"]), 1)
            self.assertIn(
                mission["requested_items"][0]["name"], {"Rum", "Grog", "Sake", "Cactus Rum"}
            )
            self.assertEqual(mission["requested_items"][0]["required"], 1)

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
                ["[ACTION: TAKE_CATS: 700]"],
                {"money": 1000, "inventory": []},
                player_message="take the 700 cats",
            )
            self.assertEqual(
                actions, ["[ACTION: TAKE_CATS: 700]", "[ACTION: SPAWN_ITEM: String of Cats:70]"]
            )
            self.assertTrue(result["completed"])
            self.assertEqual(result["personal_relation_delta"], 8)
            self.assertEqual(giver["Relation"], 18)

    def test_apply_mission_personal_relation_updates_saved_profile_and_live_context(self):
        saved = {}

        def get_character_data_fn(name, _context, char_id=None, skip_generate=False):
            del skip_generate
            return saved.setdefault(
                char_id or name,
                {
                    "ID": char_id or name,
                    "Name": name,
                    "Relation": 10,
                },
            )

        def save_character_data_fn(storage_id, data):
            saved[storage_id] = dict(data)

        live_contexts = {"Gate Guard": {"name": "Gate Guard"}}

        result = apply_mission_personal_relation(
            get_character_data_fn,
            save_character_data_fn,
            live_contexts,
            "Gate Guard",
            "GateGuard_01",
            6,
            {},
            None,
        )

        self.assertEqual(result, {"old": 10, "new": 16})
        self.assertEqual(saved["GateGuard_01"]["Relation"], 16)
        self.assertEqual(live_contexts["Gate Guard"]["personal_relation"], 16)

    def test_extract_actions_drops_task_tags_in_normal_talk(self):
        actions, judges, per_speaker_actions = extract_actions_and_judgments(
            "I am tired. [TASK: IDLE] [JUDGMENT: 1]",
            "talk",
            {"Name": "Triston", "ConversationHistory": []},
            {"Triston": {"Name": "Triston"}},
            "Triston",
        )
        self.assertEqual(actions, ["[ACTION: JUDGMENT: 1]"])
        self.assertEqual(judges, {"Triston": 1})

    def test_action_guidance_mentions_active_mission_turn_in_rules(self):
        guidance = build_action_guidance(
            "talk",
            player_message="here, take the medkits I promised",
            mission={
                "status": "active",
                "requested_items": [{"name": "First Aid Kit", "required": 3, "delivered": 1}],
                "requested_cats": 500,
                "paid_cats": 0,
            },
        )
        self.assertIn("ACTIVE MISSION", guidance)
        self.assertIn("TAKE_ITEM", guidance)
        self.assertIn("TAKE_CATS", guidance)
        self.assertIn(
            "Do not emit TAKE_ITEM, TAKE_CATS, GIVE_ITEM, GIVE_CATS, SPAWN_ITEM, or FACTION_RELATIONS for mission hand-ins or mission rewards",
            guidance,
        )
        self.assertIn("Valid chains", guidance)
        self.assertIn("[ACTION: MISSION_UPDATE]", guidance)

    def test_action_guidance_lists_useful_actions_even_without_strong_intent(self):
        guidance = build_action_guidance(
            "talk",
            player_message="hello there",
            is_trader=True,
            in_shop=True,
        )
        self.assertIn("[ACTION: JOIN_PARTY]", guidance)
        self.assertIn("[ACTION: FOLLOW_PLAYER]", guidance)
        self.assertIn("[TASK: IDLE]", guidance)
        self.assertIn("[ACTION: STAND_AT_SHOPKEEPER_NODE]", guidance)
        self.assertIn("[ACTION: GIVE_ITEM:Item Name:Count]", guidance)
        self.assertIn("[ACTION: TAKE_CATS:Amount]", guidance)
        self.assertNotIn("[ACTION: FACTION_RELATIONS:Faction:Delta]", guidance)

    def test_action_guidance_allows_concealed_turn_ins_when_explicit(self):
        guidance = build_action_guidance(
            "talk",
            player_message="I will give you the medkits from my pack",
            mission={
                "status": "active",
                "requested_items": [{"name": "First Aid Kit", "required": 2, "delivered": 0}],
            },
        )
        self.assertIn("CONCEALED inventory", guidance)
        self.assertIn("mission resolution -> [ACTION: MISSION_UPDATE]", guidance)

    def test_extract_actions_normalizes_malformed_item_counts(self):
        actions, judges, per_speaker_actions = extract_actions_and_judgments(
            "Take it. [ACTION: TAKE_ITEM:Gohan 10] [ACTION: GIVE_ITEM:Holy Flame]",
            "talk",
            {"Name": "Triston", "ConversationHistory": []},
            {"Triston": {"Name": "Triston"}},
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
            {"Triston": {"Name": "Triston"}},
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

    def test_get_character_data_refreshes_stale_saved_canon_profile(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "Longen.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(
                    """{
  "Name": "Longen",
  "Race": "Unknown",
  "Sex": "Unknown",
  "Faction": "Unknown",
  "OriginFaction": "Unknown",
  "Job": "None",
  "Personality": "A quiet traveler.",
  "Backstory": "Unknown.",
  "ConversationHistory": []
}"""
                )

            data = get_character_data(
                "Longen",
                "",
                None,
                False,
                {
                    "longen": {
                        "Name": "Longen",
                        "Race": "Greenlander",
                        "Sex": "male",
                        "Faction": "Traders Guild",
                        "OriginFaction": "Traders Guild",
                        "Job": "Guild Boss",
                        "Personality": "Sharp and profit-driven.",
                        "Backstory": "Leader of the Traders Guild.",
                    }
                },
                {},
                temp_dir,
                threading.Lock(),
                set(),
                {},
                lambda *_args, **_kwargs: None,
                lambda *_args, **_kwargs: None,
                lambda *_args, **_kwargs: False,
                lambda name, default_text="": (
                    "# KENSHI WORLD LORE\n" if name == "world_lore.txt" else default_text
                ),
            )

            self.assertEqual(data["Faction"], "Traders Guild")
            self.assertEqual(data["Job"], "Guild Boss")
            self.assertEqual(data["Personality"], "Sharp and profit-driven.")
            self.assertEqual(data["Backstory"], "Leader of the Traders Guild.")

    def test_save_character_data_persists_memory_summary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data = {
                "ID": "Ruka",
                "Name": "Ruka",
                "ConversationHistory": [
                    "[Day 1, 10:00] Drifter: Hello there",
                    "[Day 1, 10:01] Ruka: Move along",
                    "[Day 1, 10:02] (Overheard) Beep: Beep!",
                ],
            }
            save_character_data(temp_dir, "Ruka", data)
            self.assertIn("MemorySummary", data)
            self.assertIn("Knowledge", data)
            self.assertIn("HiddenKnowledge", data)
            self.assertIn("Remembered interaction beats", data["MemorySummary"])

    def test_default_knowledge_paragraph_reflects_role_and_place(self):
        paragraph = build_default_knowledge_paragraph(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Captain",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
        )
        self.assertIn("local law", paragraph)
        self.assertIn("Heft", paragraph)
        self.assertIn("United Cities", paragraph)

    def test_resolve_effective_job_prefers_original_generic_role(self):
        self.assertEqual(
            resolve_effective_job("Triston", "None", "Samurai Sergeant"),
            "Samurai Sergeant",
        )

    def test_resolve_effective_job_uses_generic_name_when_job_missing(self):
        self.assertEqual(
            resolve_effective_job("Shop Guard", "None", ""),
            "Shop Guard",
        )

    def test_get_character_data_recovers_missing_job_from_original_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "Devyn",
                {
                    "ID": "Devyn",
                    "Name": "Devyn",
                    "OriginalName": "Samurai Heavy",
                    "Race": "Hive Soldier Drone",
                    "Sex": "male",
                    "Faction": "Traders Guild",
                    "OriginFaction": "Traders Guild",
                    "Job": "None",
                    "OriginalGenericRole": "",
                    "Personality": "A quiet traveler.",
                    "Backstory": "Unknown.",
                    "ConversationHistory": [],
                },
            )

            data = get_character_data(
                "Devyn",
                {"race": "Hive Soldier Drone", "gender": "male", "faction": "Traders Guild"},
                None,
                True,
                {},
                {},
                temp_dir,
                threading.Lock(),
                set(),
                {},
                lambda *_args, **_kwargs: None,
                lambda storage_id, profile: save_character_data(temp_dir, storage_id, profile),
                lambda *_args, **_kwargs: True,
                lambda _name, default_text="": default_text,
            )

            self.assertEqual(data["PreviousIdentity"], "Samurai Heavy")
            self.assertEqual(data["Job"], "Samurai Heavy")

    def test_get_character_data_uses_role_field_when_job_missing(self):
        data = get_character_data(
            "Devyn",
            {
                "race": "Hive Soldier Drone",
                "gender": "male",
                "faction": "Traders Guild",
                "role": "Samurai Heavy",
            },
            None,
            True,
            {},
            {},
            tempfile.gettempdir(),
            threading.Lock(),
            set(),
            {},
            lambda *_args, **_kwargs: None,
            lambda *_args, **_kwargs: None,
            lambda *_args, **_kwargs: False,
            lambda _name, default_text="": default_text,
        )

        self.assertEqual(data["Job"], "Samurai Heavy")

    def test_get_character_data_prefers_existing_named_profile_over_missing_char_id_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "Devyn",
                {
                    "ID": "Devyn",
                    "Name": "Devyn",
                    "Race": "Hive Soldier Drone",
                    "Sex": "male",
                    "Faction": "Traders Guild",
                    "OriginFaction": "Traders Guild",
                    "Job": "Samurai Heavy",
                    "PreviousIdentity": "Samurai Heavy",
                    "Personality": "Silent and disciplined.",
                    "Backstory": "A veteran guard in guild service.",
                    "ConversationHistory": [],
                },
            )

            data = get_character_data(
                "Devyn",
                {"race": "Hive Soldier Drone", "gender": "male", "faction": "Traders Guild"},
                "3592040960",
                True,
                {},
                {},
                temp_dir,
                threading.Lock(),
                set(),
                {},
                lambda *_args, **_kwargs: None,
                lambda storage_id, profile: save_character_data(temp_dir, storage_id, profile),
                lambda *_args, **_kwargs: True,
                lambda _name, default_text="": default_text,
            )

            self.assertEqual(data["Personality"], "Silent and disciplined.")
            self.assertEqual(data["Backstory"], "A veteran guard in guild service.")
            self.assertEqual(data["Job"], "Samurai Heavy")

    def test_seed_renamed_generic_profile_preserves_original_role_as_job(self):
        saved = {}

        def save_character_data_stub(storage_id, data):
            saved[storage_id] = data

        profile = seed_renamed_generic_profile(
            "Izumi",
            "Holy Servant",
            profile_context={"race": "Greenlander", "gender": "female", "faction": "Holy Nation"},
            save_character_data_fn=save_character_data_stub,
            generic_config={},
        )

        self.assertIsNotNone(profile)
        self.assertIn("Izumi", saved)
        self.assertEqual(saved["Izumi"]["Job"], "Holy Servant")
        self.assertEqual(saved["Izumi"]["PreviousIdentity"], "Holy Servant")

    def test_canon_names_do_not_enter_generic_rename_flow(self):
        canon_characters = {"yamdu": {"Name": "Yamdu"}}
        self.assertTrue(is_canon_character_name("Yamdu", canon_characters))

        saved = {}

        def save_character_data_stub(storage_id, data):
            saved[storage_id] = data

        profile = seed_renamed_generic_profile(
            "Markell",
            "Yamdu",
            profile_context={"race": "Hive Prince", "gender": "male", "faction": "Traders Guild"},
            save_character_data_fn=save_character_data_stub,
            generic_config={},
            canon_characters=canon_characters,
        )

        self.assertIsNone(profile)
        self.assertEqual(saved, {})

    def test_generate_unique_lore_name_skips_canon_names(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            name = generate_unique_lore_name(
                "male",
                {"Male": ["Yamdu", "Markell"]},
                temp_dir,
                {"yamdu": {"Name": "Yamdu"}},
            )
            self.assertEqual(name, "Markell")

    def test_rename_character_profile_keeps_canon_identity(self):
        payload, status = rename_character_profile(
            "Yamdu",
            "Markell",
            race="Hive Prince",
            context="",
            get_character_data_fn=lambda *args, **kwargs: {},
            save_character_data_fn=lambda *args, **kwargs: None,
            generic_config={},
            characters_dir=tempfile.gettempdir(),
            canon_characters={"yamdu": {"Name": "Yamdu"}},
        )

        self.assertEqual(status, 200)
        self.assertTrue(payload.get("canon"))
        self.assertEqual(payload.get("name"), "Yamdu")

    def test_seeded_renamed_generic_profile_is_upgraded_on_first_real_load(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            seed_renamed_generic_profile(
                "Botan",
                "Holy Servant",
                profile_context={
                    "race": "Greenlander",
                    "gender": "female",
                    "faction": "Trade Ninjas",
                },
                save_character_data_fn=lambda storage_id, data: save_character_data(
                    temp_dir, storage_id, data
                ),
                generic_config={},
            )

            data = get_character_data(
                "Botan",
                {"race": "Greenlander", "gender": "female", "faction": "Trade Ninjas"},
                None,
                False,
                {},
                {},
                temp_dir,
                threading.Lock(),
                set(),
                {},
                lambda _name, _context: {
                    "Race": "Greenlander",
                    "Faction": "Trade Ninjas",
                    "OriginFaction": "Trade Ninjas",
                    "Job": "Barman",
                    "OriginalGenericRole": "Holy Servant",
                    "Sex": "female",
                    "Personality": "Sharp-eyed and dry-humored.",
                    "Backstory": "Keeps one hand on the bar and one near a hidden blade.",
                    "SpeechQuirks": "Speaks in clipped, practical phrases.",
                },
                lambda storage_id, profile: save_character_data(temp_dir, storage_id, profile),
                lambda _name, _storage_id, _data: True,
                lambda _name, default_text="": default_text,
            )

            self.assertEqual(data["Job"], "Barman")
            self.assertEqual(data["Personality"], "Sharp-eyed and dry-humored.")
            self.assertEqual(
                data["Backstory"], "Keeps one hand on the bar and one near a hidden blade."
            )
            self.assertNotIn("NeedsProfileGeneration", data)

    def test_batch_generation_upgrades_seeded_placeholder_without_losing_role_or_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            seed_renamed_generic_profile(
                "West",
                "Samurai Heavy",
                profile_context={"race": "Shek", "gender": "female", "faction": "Traders Guild"},
                save_character_data_fn=lambda storage_id, data: save_character_data(
                    temp_dir, storage_id, data
                ),
                generic_config={},
            )
            existing = get_character_data(
                "West",
                {"race": "Shek", "gender": "female", "faction": "Traders Guild"},
                None,
                True,
                {},
                {},
                temp_dir,
                threading.Lock(),
                set(),
                {},
                lambda _name, _context: None,
                lambda storage_id, profile: save_character_data(temp_dir, storage_id, profile),
                lambda _name, _storage_id, _data: True,
                lambda _name, default_text="": default_text,
            )
            existing["ConversationHistory"].append("[Day 1, 10:00] Pop: hello")
            save_character_data(temp_dir, "West", existing)

    def test_resolve_existing_storage_id_prefers_named_profile_with_richer_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "West",
                {
                    "ID": "West",
                    "Name": "West",
                    "Race": "Shek",
                    "Faction": "Traders Guild",
                    "Job": "Samurai Heavy",
                    "Personality": "Sharp and guarded.",
                    "Backstory": "A seasoned Guild guard.",
                    "ConversationHistory": ["[Day 1, 10:00] Pop: hello"],
                },
            )
            save_character_data(
                temp_dir,
                "12345",
                {
                    "ID": "12345",
                    "Name": "West",
                    "Race": "Shek",
                    "Faction": "Traders Guild",
                    "Job": "None",
                    "Personality": "A quiet traveler.",
                    "Backstory": "Unknown.",
                    "ConversationHistory": [],
                },
            )

            self.assertEqual(resolve_existing_storage_id(temp_dir, "West", "12345"), "West")

    def test_filter_visible_response_ignores_think_tags(self):
        content = "</think>\nI am fine. The Guild pays for my health. What do you want?"
        visible = filter_visible_response(content, "talk", ["Zackary"], "Tuk-Fro", "Zackary", {})
        self.assertEqual(visible, "I am fine. The Guild pays for my health. What do you want?")

    def test_regenerate_profile_recovers_job_from_original_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "Triston.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(
                    """{
  "Name": "Triston",
  "OriginalName": "Samurai Sergeant",
  "Faction": "United Cities",
  "Race": "Scorchlander",
  "Job": "None",
  "ConversationHistory": ["[Day 1, 10:00] Drip: hello"]
}"""
                )

            server = SimpleNamespace(
                CHARACTERS_DIR=temp_dir,
                LIVE_CONTEXTS={},
                GENERIC_CONFIG={"generic_npcs": ["Samurai Sergeant"]},
                call_llm=lambda *_args, **_kwargs: (
                    '{"Personality":"Test","Backstory":"Test","SpeechQuirks":"None"}'
                ),
                robust_json_parse=lambda text: __import__("json").loads(text),
            )

            payload, status = regenerate_profile(server, {"sid": "Triston"})
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")

            with open(path, encoding="utf-8") as handle:
                data = __import__("json").load(handle)
            self.assertEqual(data["Job"], "Samurai Sergeant")
            self.assertEqual(data["OriginalGenericRole"], "Samurai Sergeant")

    def test_lore_grounded_knowledge_fields_use_world_lore_for_uc_samurai(self):
        fields = build_default_knowledge_fields(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Elite",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
            world_lore="""
## THE UNITED CITIES
The United Cities are a loose empire built around wealth, status, and exploitation.
The empire is ruled by Emperor Tengu, though real power lies with wealthy Noble Lords.
Politics in the United Cities is driven by money. If you are rich, the system protects you. If you are poor, you become property.
United Cities armies are composed of professional soldiers called Samurai Guards and Elite Samurai.

## THE GREAT DESERT
A vast wasteland controlled mostly by the United Cities.
Sandstorms, slavers, and bandits are common.
Trade caravans move constantly between desert settlements.

## SKIMMERS
Large desert insects that burrow under sand.
They ambush travelers and caravans.
""",
        )
        self.assertIn("Emperor Tengu", fields["Knowledge"])
        self.assertIn("Sandstorms", fields["Knowledge"])
        self.assertEqual(fields["FactionRules"], "")
        self.assertIn("property", fields["HiddenKnowledge"].lower())

    def test_lore_grounded_knowledge_fields_include_faction_laws(self):
        fields = build_default_knowledge_fields(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Elite",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
            world_lore="""
## THE UNITED CITIES
Common Knowledge: Wealth determines status in the United Cities. Those without money often become slaves.
Specialist Knowledge: The empire is ruled by Emperor Tengu but real power belongs to wealthy Noble Lords and merchant guilds.
Hidden Knowledge: Political corruption and noble rivalries frequently destabilize the empire.

Faction Laws:
Taxes must be paid to city authorities.
Debt may result in legal enslavement.
Property and wealth define legal status.
Nobles possess broad authority over their territories.
Slavery is legal and heavily integrated into the economy.
""",
        )
        self.assertIn("Taxes must be paid", fields["FactionRules"])
        self.assertIn("Debt may result in legal enslavement", fields["FactionRules"])

    def test_knowledge_layers_include_common_regional_faction_and_role(self):
        layers = build_knowledge_layers(
            race="Greenlander",
            faction="The Holy Nation",
            job="High Paladin",
            context={"environment": {"town_name": "Bad Teeth", "biome": "Okran's Pride"}},
            world_lore="""
## THE CURRENT AGE
Common Knowledge: The world is fractured between factions; outside cities, survival is uncertain.

## THE HOLY NATION
The Holy Nation is a religious human empire.
Common Knowledge: Safe for human males, hostile to Skeletons, Shek, and Hivers.
Regional Knowledge: Gate guards inspect travelers and prayer days are enforced in outposts.
Specialist Knowledge: Leadership includes the Phoenix and High Inquisitors Seta and Valtena.
Hidden Knowledge: The faction relies on indoctrination and fear.
Faction Laws:
Humans must follow Okran.
Non-humans enslaved or purged.

## THE UNITED CITIES
The United Cities is a desert empire.
Common Knowledge: Wealth defines status and poverty leads to slavery.

## THE SHEK KINGDOM
The Shek Kingdom values strength above all.
Common Knowledge: Shek value strength and battle.
""",
            geography_data={
                "locations": [
                    {
                        "name": "Bad Teeth",
                        "region": "Okran's Pride",
                        "controlling_faction": "The Holy Nation",
                        "status": "fortified",
                        "hazards": ["border suspicion"],
                        "known_for": ["frontier garrison"],
                        "notes_regional": "Bad Teeth is a tense border city.",
                    }
                ]
            },
        )
        self.assertIn("United Cities", layers["CommonKnowledge"])
        self.assertIn("Bad Teeth", layers["RegionalKnowledge"])
        self.assertIn("Holy Nation", layers["FactionKnowledge"])
        self.assertIn("patrol", layers["RoleKnowledge"].lower())
        self.assertIn("Okran", layers["FactionRules"])

    def test_geography_lookup_finds_bad_teeth(self):
        entry = get_geography_entry("Bad Teeth", load_geography_data())
        self.assertEqual(entry.get("controlling_faction"), "The Holy Nation")
        self.assertEqual(entry.get("region"), "Okran's Pride")

    def test_memory_prompt_block_uses_summary_and_short_tail(self):
        history = [f"[Day 1, 10:{index:02d}] Ruka: line_{index:02d}" for index in range(15)]
        summary = summarize_conversation_history(history)
        block = build_memory_prompt_block(
            {"ConversationHistory": history, "MemorySummary": summary},
            raw_line_limit=4,
        )
        self.assertIn("[MEMORY SUMMARY]", block)
        self.assertIn("[RECENT EXCHANGES]", block)
        self.assertIn("line_14", block)
        self.assertNotIn("line_01", block)

    def test_build_system_prompt_uses_compact_setting_and_location_context(self):
        prompt = build_system_prompt(
            "Drifter",
            lambda name, default_text="": {
                "npc_base.txt": "You are an NPC in Kenshi.",
                "world_lore.txt": "# HEADER\n\nKenshi is cruel.\n\nAncient ruins fill the land.\n\n## OTHER\n\nIgnore me.",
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
        self.assertNotIn("CORE SETTING", prompt)
        self.assertIn("LOCAL CONTEXT", prompt)
        self.assertIn("Heft", prompt)
        self.assertNotIn("WORLD LORE:", prompt)

    def test_world_state_prompt_block_is_compact(self):
        block = build_world_state_prompt_block(
            {
                "faction_leaders": {
                    "The Holy Nation": "Holy Lord Phoenix",
                    "Slave Traders": "Bound Worker",
                },
                "character_lifecycles": {
                    "holy lord phoenix": {"state": "dead"},
                    "bound worker": {"state": "imprisoned"},
                },
            },
            relevant_factions=["The Holy Nation", "Slave Traders"],
        )
        self.assertIn("WORLD STATE", block)
        self.assertIn("Holy Lord Phoenix", block)
        self.assertIn("dead", block)
        self.assertIn("imprisoned", block)

    def test_world_state_prompt_block_capitalizes_leader_names(self):
        block = build_world_state_prompt_block(
            {
                "faction_leaders": {"The Traders Guild": "longen"},
                "character_lifecycles": {"longen": {"state": "observed"}},
            },
            relevant_factions=["The Traders Guild"],
        )
        self.assertIn("Longen", block)
        self.assertNotIn("primary leader longen", block)

    def test_world_state_note_for_history_uses_lifecycle_state(self):
        note = build_character_world_state_note(
            {
                "character_lifecycles": {
                    "holy lord phoenix": {"name": "Holy Lord Phoenix", "state": "dead"},
                    "captured rebel": {"name": "Captured Rebel", "state": "imprisoned"},
                    "bound worker": {"name": "Bound Worker", "state": "enslaved"},
                }
            },
            "Holy Lord Phoenix",
            "The Holy Nation",
        )
        self.assertIn("WORLD STATE", note)
        self.assertIn("dead", note)

        imprisoned_note = build_character_world_state_note(
            {
                "character_lifecycles": {
                    "captured rebel": {"name": "Captured Rebel", "state": "imprisoned"}
                }
            },
            "Captured Rebel",
            "United Cities",
        )
        enslaved_note = build_character_world_state_note(
            {
                "character_lifecycles": {
                    "bound worker": {"name": "Bound Worker", "state": "enslaved"}
                }
            },
            "Bound Worker",
            "Slave Traders",
        )
        self.assertIn("imprisoned", imprisoned_note)
        self.assertIn("enslaved", enslaved_note)

    def test_build_system_prompt_includes_settlement_intel_for_town_intent(self):
        prompt = build_system_prompt(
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
                "environment": {"town_name": "Heft", "biome": "Great Desert"},
                "inventory": [],
            },
            mode="talk",
            current_topic="Tell me about Bad Teeth",
            relevant_factions=["The Holy Nation"],
        )
        self.assertIn("SETTLEMENT INTEL", prompt)
        self.assertIn("Bad Teeth", prompt)

    def test_build_system_prompt_includes_visible_and_concealed_inventory_tags(self):
        prompt = build_system_prompt(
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
            mode="talk",
            relevant_factions=["Slave Traders"],
        )
        self.assertIn("VISIBLE (Worn/Held):", prompt)
        self.assertIn("CONCEALED (In Bag/Pack):", prompt)
        self.assertIn("Ancient Book", prompt)

    def test_build_system_prompt_hides_concealed_inventory_for_yell(self):
        prompt = build_system_prompt(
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
        self.assertIn("VISIBLE (Worn/Held):", prompt)
        self.assertNotIn("CONCEALED (In Bag/Pack):", prompt)
        self.assertNotIn("Ancient Book", prompt)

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

    def test_action_registry_formats_legacy_and_default_arg_actions(self):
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

    def test_relevant_faction_lore_is_deduped_and_limited(self):
        lore = build_relevant_faction_lore(
            ["Shek Kingdom", "Nameless", "Shek Kingdom", "Mongrel", "United Cities"],
            player_faction_desc="",
            world_lore="""
## THE UNITED CITIES
Common Knowledge: Wealth determines status in the United Cities.
Faction Laws:
Taxes must be paid to city authorities.
Debt may result in legal enslavement.

## THE SHEK KINGDOM
Common Knowledge: Shek respect strength and combat skill above all else.
Faction Laws:
Strength commands respect and authority.
Cowardice brings shame.
""",
            max_factions=3,
        )
        self.assertIn("RELEVANT FACTION LORE", lore)
        self.assertIn("Shek Kingdom", lore)
        self.assertIn("Shek respect strength and combat skill above all else", lore)
        self.assertIn("United Cities", lore)
        self.assertNotIn("The Holy Nation", lore)

    def test_relevant_faction_lore_skips_player_faction_when_custom_desc_exists(self):
        lore = build_relevant_faction_lore(
            ["Nameless", "Shek Kingdom"],
            player_faction_desc="We are the drifters of the Hub.",
            max_factions=4,
        )
        self.assertNotIn("The Player", lore)
        self.assertIn("Shek Kingdom", lore)

    def test_effective_faction_context_prefers_campaign_player_faction_description(self):
        text = get_effective_faction_context(
            "Hiveless Hive",
            {"faction": "Hiveless Hive"},
            lambda name, default_text="": {
                "player_faction_description.txt": "A haven for Hiveless who reject queens and chains.",
                "character_bio.txt": "Drip leads with swagger and ambition.",
            }.get(name, default_text),
            lambda faction_name: f"{faction_name}: fallback",
        )
        self.assertIn("Hiveless Hive", text)
        self.assertIn("reject queens and chains", text)
        self.assertIn("Drip leads", text)

    def test_relevant_events_block_filters_out_irrelevant_local_trade_noise(self):
        block = build_relevant_events_block(
            [
                "- [Day 1, 10:00] [trade] Brooks (Mercenary Guild) -> Shop Counter (Player's Squad: Nameless) @ Heft: Bought Katana",
                "- [Day 1, 10:05] [chat] Oshin (United Cities) -> Drifter @ Heft: Watch your tongue",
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

    def test_build_action_guidance_prefers_basic_catalog_for_plain_talk(self):
        guidance = build_action_guidance(
            "talk", player_message="tell me about this town", is_trader=False, in_shop=False
        )
        self.assertIn("ATTACK", guidance)
        self.assertIn("JOIN_PARTY", guidance)
        self.assertNotIn("[ACTION: GIVE_CATS:Amount]", guidance)
        self.assertIn("For ordinary conversation, prefer no action tag", guidance)

    def test_build_action_guidance_includes_rescue_and_medic_actions(self):
        guidance = build_action_guidance(
            "talk",
            player_message="help me free this prisoner and patch my wounds",
            is_trader=False,
            in_shop=False,
            relation_score=45,
            personality_text="Helpful and loyal",
        )
        self.assertIn("JOB_MEDIC", guidance)
        self.assertIn("FREE_PLAYER", guidance)
        self.assertIn("RELEASE_PRISONER", guidance)
        self.assertIn("Gifts, discounts, healing help", guidance)

    def test_build_action_guidance_includes_movement_and_notify_actions(self):
        guidance = build_action_guidance(
            "talk",
            player_message="go home, warn the guards, then travel to Stack",
            is_trader=False,
            in_shop=False,
        )
        self.assertIn("GO_HOMEBUILDING", guidance)
        self.assertIn("TRAVEL_TO_TARGET_TOWN", guidance)
        self.assertIn("NOTIFY", guidance)

    def test_build_action_guidance_includes_diplomacy_and_raid_actions(self):
        guidance = build_action_guidance(
            "talk",
            player_message="declare war on them and raid the town, wreck their relations with us",
            is_trader=False,
            in_shop=False,
            faction_name="United Cities",
        )
        self.assertIn("RAID_TOWN", guidance)
        self.assertIn("ATTACK_TOWN", guidance)
        self.assertIn("FACTION_RELATIONS", guidance)
        self.assertIn("United Cities", guidance)

    def test_extract_recent_direct_conversation_ignores_stale_lines(self):
        recent = extract_recent_direct_conversation(
            [
                "[Day 1, 10:00] Drifter: We should trade later",
                "[Day 1, 10:10] Ruka: Maybe",
                "[Day 1, 13:20] Drifter: About those supplies",
                "[Day 1, 13:25] Ruka: Fine, show me what you have",
            ],
            player_name="Drifter",
            npc_name="Ruka",
            current_time_prefix="[Day 1, 13:30] ",
        )
        self.assertEqual(
            recent,
            [
                "Drifter: About those supplies",
                "Ruka: Fine, show me what you have",
            ],
        )

    def test_build_action_guidance_uses_recent_direct_trade_context(self):
        guidance = build_action_guidance(
            "talk",
            player_message="yes",
            player_name="Drifter",
            npc_name="Ruka",
            conversation_history=[
                "[Day 1, 10:00] Drifter: I want to buy that ration pack",
                "[Day 1, 10:05] Ruka: Fine, pay me and it is yours",
            ],
            current_time_prefix="[Day 1, 10:10] ",
        )
        self.assertIn("[ACTION: GIVE_ITEM:Item Name:Count]", guidance)
        self.assertIn("[ACTION: TAKE_CATS:Amount]", guidance)
        self.assertIn("Recent direct agreements", guidance)

    def test_build_action_guidance_ignores_stale_recruitment_context(self):
        guidance = build_action_guidance(
            "talk",
            player_message="yes",
            player_name="Drifter",
            npc_name="Ruka",
            conversation_history=[
                "[Day 1, 08:00] Drifter: Join me",
                "[Day 1, 08:01] Ruka: Maybe later",
            ],
            current_time_prefix="[Day 1, 12:30] ",
        )
        self.assertNotIn("Recent direct agreements", guidance)
        self.assertIn("For ordinary conversation, prefer no action tag", guidance)

    def test_all_registered_actions_have_categories(self):
        self.assertEqual(uncategorized_actions(), ())
