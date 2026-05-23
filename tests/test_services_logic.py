import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from services.action_intent_service import extract_recent_direct_conversation
from services.action_registry import (
    format_action_tag,
    judgment_to_faction_delta,
    resolve_command_alias,
    resolve_parse_alias,
    uncategorized_actions,
)
from services.chat_service import _filter_distance_unsafe_actions
from services.context_render_service import (
    build_detailed_context_string,
    build_memory_prompt_block,
    build_recent_history_messages,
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
from services.memory_service import maybe_rollup_character_memory, render_memory_summary
from services.mission_service import (
    apply_mission_actions,
    create_mission,
    profile_role_haystack,
)
from services.mission_store import load_mission_state, save_mission_state
from services.profile_factory import resolve_id
from services.profile_generation_service import (
    build_generation_context_for_existing_profile,
    get_character_data,
)
from services.profile_identity_service import (
    apply_rename_affixes,
    can_join_group_interaction,
    generate_unique_lore_name,
    is_animal_entity,
    is_canon_character_name,
    is_generated_affix_name,
    is_renamed_generic_profile,
    lookup_live_context,
    merge_live_context_profile,
    prune_live_contexts,
    rename_character_profile,
    resolve_effective_job,
    resolve_generic_identity_source,
    resolve_original_generic_role,
    resolve_profile_context,
    seed_renamed_generic_profile,
    upsert_live_context,
)
from services.profile_store import save_character_data, should_save_profile
from services.prompt_service import (
    budget_prompt_sections,
    build_action_guidance,
    build_chat_prompt_bundle,
    build_relevant_events_block,
    build_relevant_faction_lore,
    build_system_prompt,
    format_player_inventory,
)
from services.query_history import get_history_payload
from services.query_profiles import list_characters_payload, regenerate_profile
from services.utils import dedupe_actions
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
        from services import profile_identity_service as prs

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
        self.assertEqual(LLM_REQUEST_PROFILES["npc_chat"]["max_tokens"], 1024)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_ambient"]["max_tokens"], 256)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile"]["max_tokens"], 2048)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile_batch"]["max_tokens"], 2048)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_profile_regen"]["max_tokens"], 1024)
        self.assertEqual(LLM_REQUEST_PROFILES["npc_memory_summary"]["max_tokens"], 256)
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
            "ConversationHistory": [f"[Day 1, 10:{i:02d}] Pollema: line {i}" for i in range(22)],
            "MemorySummary": "",
        }

        changed = maybe_rollup_character_memory(server, "Antony", char_data)

        self.assertTrue(changed)
        self.assertIn("They argued about supplies and trust.", render_memory_summary(char_data))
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
            )
            self.assertEqual(data["Race"], "Shek")
            self.assertEqual(data["Faction"], "Shek Kingdom")
            self.assertIn("strength", data["Knowledge"].lower())
            self.assertIn("shame", data["FactionRules"].lower())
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
        )
        self.assertEqual(data["Job"], "Animal")
        self.assertEqual(data["Knowledge"], "")
        self.assertTrue(data["_transient"])

    def test_animals_are_never_saved_as_profiles(self):
        self.assertTrue(is_animal_entity("Bonedog", "Bonedog"))
        self.assertFalse(
            should_save_profile("Bonedog", {"Race": "Bonedog", "Personality": "An animal"})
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
                get_character_data=lambda name, context="", id=None: {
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
                    "ConversationHistory": ["[Day 1, 14:10] Drifter: hello"],
                    "Race": "Shek",
                },
            )

            server = SimpleNamespace(
                CHARACTERS_DIR=chars_dir,
                INTERACTIONS_INDEX=set(),
                load_settings=lambda: {"favorites": ["Seeded", "Ira"]},
            )

            payload, status = list_characters_payload(server, {})
            self.assertEqual(status, 200)
            self.assertIn("Ira|Ira", payload["characters"])
            self.assertNotIn("Seeded|Seeded", payload["characters"])
            self.assertEqual(payload["favorites"], ["Ira"])

    def test_list_characters_payload_excludes_overheard_only_profiles(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            chars_dir = os.path.join(temp_dir, "characters")
            os.makedirs(chars_dir, exist_ok=True)

            save_character_data(
                chars_dir,
                "Bard",
                {
                    "ID": "Bard",
                    "Name": "Bard",
                    "ConversationHistory": [
                        "[Day 1, 14:10] (Overheard) Drifter: hello",
                        "[Day 1, 14:10] (Overheard) Ira: State your business clearly.",
                    ],
                    "MemorySummary": "Remembered overheard chatter.",
                    "Race": "Greenlander",
                },
            )
            save_character_data(
                chars_dir,
                "Ira",
                {
                    "ID": "Ira",
                    "Name": "Ira",
                    "ConversationHistory": [
                        "[Day 1, 14:10] Drifter: hello",
                        "[Day 1, 14:10] Ira: State your business clearly.",
                    ],
                    "Race": "Shek",
                },
            )

            server = SimpleNamespace(
                CHARACTERS_DIR=chars_dir,
                INTERACTIONS_INDEX=set(),
                load_settings=lambda: {"favorites": ["Bard", "Ira"]},
            )

            payload, status = list_characters_payload(server, {})
            self.assertEqual(status, 200)
            self.assertIn("Ira|Ira", payload["characters"])
            self.assertNotIn("Bard|Bard", payload["characters"])
            self.assertEqual(payload["favorites"], ["Ira"])

    def test_get_history_payload_hides_duplicate_job_when_name_matches(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            chars_dir = os.path.join(temp_dir, "characters")
            os.makedirs(chars_dir, exist_ok=True)

            save_character_data(
                chars_dir,
                "Captain Jinho",
                {
                    "ID": "Captain Jinho",
                    "Name": "Captain Jinho",
                    "Job": "Captain Jinho",
                    "Faction": "Traders Guild",
                    "Race": "Scorchlander",
                    "ConversationHistory": [],
                },
            )

            server = SimpleNamespace(
                CHARACTERS_DIR=chars_dir,
                LIVE_CONTEXTS={},
                get_character_data=lambda *args, **kwargs: {},
                get_active_mission_for_npc=lambda *_args, **_kwargs: None,
                format_mission_brief=lambda *_args, **_kwargs: "",
                WORLD_STATE={},
                generate_relation_bar=lambda relation: f"RELATION: {relation}",
                new_request_id=lambda prefix="req": f"{prefix}-test",
            )

            payload, status = get_history_payload(server, {"npc": "Captain Jinho"})
            self.assertEqual(status, 200)
            self.assertIn("--- PROFILE: Captain Jinho ---", payload["text"])
            self.assertNotIn("--- PROFILE: Captain Jinho | Captain Jinho ---", payload["text"])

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

    def test_extract_actions_drops_task_tags_in_normal_talk(self):
        actions, judges, per_speaker_actions = extract_actions_and_judgments(
            "I am tired. [TASK: IDLE] [JUDGMENT: 1]",
            "talk",
            {"Name": "Triston", "ConversationHistory": []},
            "Triston",
        )
        self.assertEqual(actions, [])
        self.assertEqual(judges, {"Triston": 1})
        self.assertEqual(per_speaker_actions, [])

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
        self.assertIn("[ACTION: UPDATE_MISSION]", guidance)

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
        self.assertIn("mission hand-in -> [ACTION: UPDATE_MISSION]", guidance)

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
            )

            self.assertEqual(data["Faction"], "Traders Guild")
            self.assertEqual(data["Job"], "Guild Boss")
            self.assertEqual(data["Personality"], "Sharp and profit-driven.")
            self.assertEqual(data["Backstory"], "Leader of the Traders Guild.")

    def test_save_character_data_persists_memory_summary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            conversation_history = []
            for i in range(22):
                conversation_history.append(f"[Day 1, 10:{i:02d}] Drifter: Hello {i}")
                conversation_history.append(f"[Day 1, 10:{i:02d}] Ruka: Response {i}")
            data = {
                "ID": "Ruka",
                "Name": "Ruka",
                "ConversationHistory": conversation_history,
            }
            save_character_data(temp_dir, "Ruka", data)
            self.assertNotIn("MemorySummary", data)
            self.assertIn("Knowledge", data)
            self.assertIn("HiddenKnowledge", data)
            self.assertEqual(render_memory_summary(data), "")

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

    def test_resolve_effective_job_skips_affixed_name_for_renamed_generic_profiles(self):
        self.assertEqual(
            resolve_effective_job(
                "Captain Seokan",
                "Captain Seokan",
                "Samurai Captain",
                is_renamed_generic=True,
            ),
            "Samurai Captain",
        )

    def test_resolve_original_generic_role_uses_canonical_field_before_current_name(self):
        self.assertEqual(
            resolve_original_generic_role(
                "Captain Seokan",
                "Samurai Captain",
                is_renamed_generic=True,
            ),
            "Samurai Captain",
        )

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

    def test_build_generation_context_prefers_existing_canonical_role_over_context(self):
        merged = build_generation_context_for_existing_profile(
            {
                "Name": "Captain Jinho",
                "Job": "Samurai Captain",
                "OriginalGenericRole": "Samurai Captain",
                "IsRenamedGeneric": True,
            },
            {
                "job": "Captain Jinho",
                "original_generic_role": "Captain Jinho",
                "is_renamed_generic": False,
            },
        )

        self.assertEqual(merged["job"], "Samurai Captain")
        self.assertEqual(merged["original_generic_role"], "Samurai Captain")
        self.assertTrue(merged["is_renamed_generic"])

    def test_profile_role_haystack_ignores_visible_name_affixes(self):
        haystack = profile_role_haystack(
            {
                "Name": "Captain Seokan",
                "Job": "None",
                "OriginalGenericRole": "",
            }
        )

        self.assertNotIn("captain seokan", haystack)

    def test_get_character_data_recovers_missing_job_from_original_generic_role(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "Devyn",
                {
                    "ID": "Devyn",
                    "Name": "Devyn",
                    "OriginalGenericRole": "Samurai Heavy",
                    "Race": "Hive Soldier Drone",
                    "Sex": "male",
                    "Faction": "Traders Guild",
                    "OriginFaction": "Traders Guild",
                    "Job": "None",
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
            )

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
        )

        self.assertEqual(data["Job"], "Samurai Heavy")

    def test_get_character_data_uses_title_field_when_job_missing(self):
        data = get_character_data(
            "Devyn",
            {
                "race": "Hive Soldier Drone",
                "gender": "male",
                "faction": "Traders Guild",
                "title": "Samurai Heavy",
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
        )

        self.assertEqual(data["Job"], "Samurai Heavy")

    def test_get_character_data_uses_numeric_id_not_name_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "3592040960",
                {
                    "ID": "3592040960",
                    "Name": "Devyn",
                    "Race": "Hive Soldier Drone",
                    "Sex": "male",
                    "Faction": "Traders Guild",
                    "OriginFaction": "Traders Guild",
                    "Job": "Samurai Heavy",
                    "OriginalGenericRole": "Samurai Heavy",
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
            )

            self.assertEqual(data["Personality"], "Silent and disciplined.")
            self.assertEqual(data["Backstory"], "A veteran guard in guild service.")
            self.assertEqual(data["Job"], "Samurai Heavy")

    def test_get_character_data_honors_custom_generic_config_when_repairing_profile(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "Forge Runner",
                {
                    "ID": "Forge Runner",
                    "Name": "Forge Runner",
                    "Race": "Greenlander",
                    "Sex": "male",
                    "Faction": "Tech Hunters",
                    "OriginFaction": "Tech Hunters",
                    "Job": "None",
                    "Personality": "A quiet traveler.",
                    "Backstory": "Unknown.",
                    "ConversationHistory": [],
                },
            )

            data = get_character_data(
                "Forge Runner",
                {"race": "Greenlander", "gender": "male", "faction": "Tech Hunters"},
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
                generic_config={"prefixes": [], "keywords": ["Runner"]},
            )

            self.assertEqual(data["Job"], "Forge Runner")
            self.assertEqual(data["OriginalGenericRole"], "Forge Runner")

    def test_hive_prince_uses_prince_subcategory_names(self):
        from services import profile_identity_service as pis

        names_config = {
            "Male": {
                "Hive": {
                    "Worker": ["Klik"],
                    "Soldier": ["Kragg"],
                    "Prince": ["Var'eth"],
                }
            }
        }

        pool = pis._resolve_name_pool("male", names_config, race="Hive Prince")
        self.assertEqual(pool, ["Var'eth"])

    def test_generic_hive_uses_merged_hive_subcategory_names(self):
        from services import profile_identity_service as pis

        names_config = {
            "Male": {
                "Hive": {
                    "Worker": ["Klik"],
                    "Soldier": ["Kragg"],
                    "Prince": ["Var'eth"],
                }
            }
        }

        pool = pis._resolve_name_pool("male", names_config, race="Hive")
        self.assertEqual(pool, ["Klik", "Kragg", "Var'eth"])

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
            serial="-123456789",
        )

        self.assertIsNotNone(profile)
        self.assertIn("-123456789", saved)
        self.assertEqual(saved["-123456789"]["Job"], "Holy Servant")
        self.assertEqual(saved["-123456789"]["OriginalGenericRole"], "Holy Servant")
        self.assertTrue(saved["-123456789"]["IsRenamedGeneric"])

    def test_seed_renamed_generic_profile_recovers_role_from_context_when_name_is_affixed(self):
        saved = {}

        def save_character_data_stub(storage_id, data):
            saved[storage_id] = data

        profile = seed_renamed_generic_profile(
            "Boss Jarvis",
            "Boss Jarvis",
            profile_context={
                "race": "Greenlander",
                "gender": "male",
                "faction": "Slave Traders",
                "job": "Slaver Boss",
            },
            save_character_data_fn=save_character_data_stub,
            generic_config={"prefixes": [], "keywords": ["Boss"]},
            names_config={
                "Male": {"Greenlander": ["Jarvis"]},
                "Affixes": [
                    {
                        "key": "boss_prefix",
                        "position": "prefix",
                        "template": "Boss {name}",
                        "priority": 100,
                        "weight": 10,
                        "conditions": {"original_name_contains": ["boss"]},
                    }
                ],
            },
            serial="-987654321",
        )

        self.assertIsNotNone(profile)
        self.assertEqual(saved["-987654321"]["Job"], "Slaver Boss")
        self.assertEqual(saved["-987654321"]["OriginalGenericRole"], "Slaver Boss")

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

    def test_apply_rename_affixes_preserves_matching_prefix(self):
        affixed = apply_rename_affixes(
            "Jin",
            "Samurai Captain",
            names_config={
                "Affixes": [
                    {
                        "key": "captain_prefix",
                        "position": "prefix",
                        "template": "Captain {name}",
                        "priority": 100,
                        "weight": 10,
                        "conditions": {"original_name_contains": ["captain"]},
                    }
                ]
            },
            generic_config={"prefixes": ["Samurai"], "keywords": ["Captain"]},
            profile_context={"job": "Samurai Captain"},
            race="Greenlander",
            gender="Male",
            canon_characters={},
        )
        self.assertEqual(affixed, "Captain Jin")

    def test_is_generated_affix_name_detects_prefix_and_suffix_forms(self):
        names_config = {
            "Male": {"Greenlander": ["Jiwon", "Kubba"]},
            "Affixes": [
                {
                    "key": "captain_prefix",
                    "position": "prefix",
                    "template": "Captain {name}",
                    "priority": 100,
                    "weight": 10,
                    "conditions": {"original_name_contains": ["captain"]},
                },
                {
                    "key": "strong_suffix",
                    "position": "suffix",
                    "template": "{name} the Strong",
                    "priority": 20,
                    "weight": 2,
                },
            ],
        }

        self.assertTrue(is_generated_affix_name("Captain Jiwon", names_config))
        self.assertTrue(is_generated_affix_name("Kubba the Strong", names_config))
        self.assertFalse(is_generated_affix_name("Samurai Captain", names_config))

    def test_resolve_generic_identity_source_prefers_non_affixed_generic_source(self):
        names_config = {
            "Male": {"Greenlander": ["Jarvis"]},
            "Affixes": [
                {
                    "key": "boss_prefix",
                    "position": "prefix",
                    "template": "Boss {name}",
                    "priority": 100,
                    "weight": 10,
                    "conditions": {"original_name_contains": ["boss"]},
                }
            ],
        }

        self.assertEqual(
            resolve_generic_identity_source(
                "Boss Jarvis",
                {"job": "Slaver Boss"},
                generic_config={"prefixes": [], "keywords": ["Boss"]},
                names_config=names_config,
            ),
            "Slaver Boss",
        )

    def test_apply_rename_affixes_adds_deterministic_suffix_when_no_prefix_matches(self):
        names_config = {
            "Affixes": [
                {
                    "key": "strong_suffix",
                    "position": "suffix",
                    "template": "{name} the Strong",
                    "priority": 20,
                    "weight": 2,
                    "conditions": {"race": ["Greenlander"]},
                }
            ],
        }
        generic_config = {"prefixes": [], "keywords": ["Wanderer"]}

        for index in range(5000):
            original_name = f"Wanderer {index}"
            affixed = apply_rename_affixes(
                "Kubba",
                original_name,
                names_config=names_config,
                generic_config=generic_config,
                profile_context={"faction": "Drifters"},
                race="Greenlander",
                gender="Male",
                canon_characters={},
            )
            if affixed != "Kubba":
                self.assertEqual(affixed, "Kubba the Strong")
                repeat = apply_rename_affixes(
                    "Kubba",
                    original_name,
                    names_config=names_config,
                    generic_config=generic_config,
                    profile_context={"faction": "Drifters"},
                    race="Greenlander",
                    gender="Male",
                    canon_characters={},
                )
                self.assertEqual(repeat, affixed)
                break
        else:
            self.fail("Expected at least one deterministic suffix application")

    def test_apply_rename_affixes_skips_canon_and_animals(self):
        names_config = {
            "Affixes": [
                {
                    "key": "captain_prefix",
                    "position": "prefix",
                    "template": "Captain {name}",
                    "priority": 100,
                    "weight": 10,
                    "conditions": {"original_name_contains": ["captain"]},
                },
                {
                    "key": "strong_suffix",
                    "position": "suffix",
                    "template": "{name} the Strong",
                    "priority": 20,
                    "weight": 2,
                    "conditions": {"race": ["Greenlander"]},
                },
            ],
        }
        generic_config = {"prefixes": ["Captain"], "keywords": ["Captain"]}
        self.assertEqual(
            apply_rename_affixes(
                "Jin",
                "Yamdu",
                names_config=names_config,
                generic_config=generic_config,
                profile_context={"faction": "United Cities"},
                race="Hive Prince",
                gender="Male",
                canon_characters={"yamdu": {"Name": "Yamdu"}},
            ),
            "Jin",
        )
        self.assertEqual(
            apply_rename_affixes(
                "Jin",
                "Bonedog",
                names_config=names_config,
                generic_config=generic_config,
                profile_context={"faction": "Animals"},
                race="Bonedog",
                gender="Male",
                canon_characters={},
            ),
            "Jin",
        )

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
        from services import chat_participant_service as cps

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
                serial="-555555555",
            )

            data = get_character_data(
                "Botan",
                {"race": "Greenlander", "gender": "female", "faction": "Trade Ninjas"},
                "-555555555",
                False,
                {},
                {},
                temp_dir,
                threading.Lock(),
                {},
                {},
                lambda _name, _context, **_kwargs: {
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
            )

            self.assertEqual(data["Job"], "Holy Servant")
            self.assertEqual(data["Personality"], "Sharp-eyed and dry-humored.")
            self.assertEqual(
                data["Backstory"], "Keeps one hand on the bar and one near a hidden blade."
            )
            self.assertNotIn("NeedsProfileGeneration", data)

    def test_prepare_existing_character_data_repairs_affixed_name_job_for_renamed_generic(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "Captain Seokan",
                {
                    "ID": "Captain Seokan",
                    "Name": "Captain Seokan",
                    "Race": "Scorchlander",
                    "Sex": "male",
                    "Faction": "Traders Guild",
                    "OriginFaction": "Traders Guild",
                    "Job": "Captain Seokan",
                    "OriginalGenericRole": "Samurai Captain",
                    "IsRenamedGeneric": True,
                    "Personality": "A quiet traveler.",
                    "Backstory": "Unknown.",
                    "ConversationHistory": [],
                },
            )

            data = get_character_data(
                "Captain Seokan",
                {"race": "Scorchlander", "gender": "male", "faction": "Traders Guild"},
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
            )

            self.assertEqual(data["Job"], "Samurai Captain")
            self.assertTrue(is_renamed_generic_profile(data))

    def test_get_character_data_preserves_renamed_generic_role_over_visible_name_job(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "12345",
                {
                    "ID": "12345",
                    "Name": "Captain Jinho",
                    "Race": "Scorchlander",
                    "Sex": "male",
                    "Faction": "United Cities",
                    "OriginFaction": "United Cities",
                    "Job": "Samurai Captain",
                    "OriginalGenericRole": "Samurai Captain",
                    "IsRenamedGeneric": True,
                    "Personality": "A quiet traveler.",
                    "Backstory": "Unknown.",
                    "ConversationHistory": [],
                },
            )

            data = get_character_data(
                "Captain Jinho",
                {
                    "race": "Scorchlander",
                    "gender": "male",
                    "faction": "United Cities",
                    "job": "Captain Jinho",
                },
                "12345",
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
            )

            self.assertEqual(data["Job"], "Samurai Captain")
            self.assertEqual(data["OriginalGenericRole"], "Samurai Captain")
            self.assertTrue(is_renamed_generic_profile(data))

    def test_rename_character_profile_loads_seeded_profile_by_serial(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            seed_renamed_generic_profile(
                "Captain Jinho",
                "Samurai Captain",
                profile_context={
                    "race": "Scorchlander",
                    "gender": "male",
                    "faction": "United Cities",
                },
                save_character_data_fn=lambda storage_id, data: save_character_data(
                    temp_dir, storage_id, data
                ),
                generic_config={},
                serial="12345",
            )

            payload, status = rename_character_profile(
                "Samurai Captain",
                "Captain Jinho",
                race="Scorchlander",
                context={"job": "Samurai Captain", "gender": "male"},
                serial="12345",
                get_character_data_fn=lambda name, context="", id=None, skip_generate=False: (
                    get_character_data(
                        name,
                        context,
                        id,
                        skip_generate,
                        {},
                        {},
                        temp_dir,
                        threading.Lock(),
                        set(),
                        {},
                        lambda *_args, **_kwargs: None,
                        lambda storage_id, profile: save_character_data(
                            temp_dir, storage_id, profile
                        ),
                        lambda *_args, **_kwargs: True,
                    )
                ),
                save_character_data_fn=lambda storage_id, data: save_character_data(
                    temp_dir, storage_id, data
                ),
                generic_config={},
                characters_dir=temp_dir,
                canon_characters={},
            )

            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")
            data = get_character_data(
                "Captain Jinho",
                {"job": "Captain Jinho", "gender": "male"},
                "12345",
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
            )
            self.assertEqual(data["Name"], "Captain Jinho")
            self.assertEqual(data["Job"], "Samurai Captain")
            self.assertEqual(data["OriginalGenericRole"], "Samurai Captain")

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
                lambda _name, _context, **_kwargs: None,
                lambda storage_id, profile: save_character_data(temp_dir, storage_id, profile),
                lambda _name, _storage_id, _data: True,
            )
            existing["ConversationHistory"].append("[Day 1, 10:00] Pop: hello")
            save_character_data(temp_dir, "West", existing)

    def test_resolve_id_prefers_numeric_id(self):
        self.assertEqual(resolve_id("West", "12345"), "12345")

    def test_generate_unique_lore_name_avoids_existing_names(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_character_data(
                temp_dir,
                "Elenora",
                {
                    "ID": "Elenora",
                    "Name": "Elenora",
                    "Race": "Greenlander",
                    "Faction": "United Cities",
                    "Job": "Samurai Guard",
                },
            )

            name = generate_unique_lore_name(
                "Female",
                {"Female": {"Greenlander": ["Elenora", "Camille"]}},
                temp_dir,
                canon_characters={},
                race="Greenlander",
            )
            self.assertEqual(name, "Camille")

    def test_filter_visible_response_ignores_think_tags(self):
        content = "</think>\nI am fine. The Guild pays for my health. What do you want?"
        visible = filter_visible_response(content, "talk", ["Zackary"], "Tuk-Fro", "Zackary", {})
        self.assertEqual(visible, "I am fine. The Guild pays for my health. What do you want?")

    def test_regenerate_profile_recovers_job_from_original_generic_role(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "Triston.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(
                    """{
  "Name": "Triston",
  "OriginalGenericRole": "Samurai Sergeant",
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

    def test_regenerate_profile_preserves_original_role_over_poisoned_live_job(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "12345.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(
                    """{
  "ID": "12345",
  "Name": "Captain Jinho",
  "OriginalGenericRole": "Samurai Captain",
  "IsRenamedGeneric": true,
  "Faction": "United Cities",
  "Race": "Scorchlander",
  "Job": "Samurai Captain",
  "ConversationHistory": ["[Day 1, 10:00] Drip: hello"]
}"""
                )

            server = SimpleNamespace(
                CHARACTERS_DIR=temp_dir,
                LIVE_CONTEXTS={
                    "Captain Jinho": {
                        "job": "Captain Jinho",
                        "original_generic_role": "Captain Jinho",
                        "is_renamed_generic": True,
                    }
                },
                GENERIC_CONFIG={"generic_npcs": ["Samurai Captain"]},
                call_llm=lambda *_args, **_kwargs: (
                    '{"Personality":"Test","Backstory":"Test","SpeechQuirks":"None"}'
                ),
                robust_json_parse=lambda text: __import__("json").loads(text),
            )

            payload, status = regenerate_profile(server, {"sid": "12345"})
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")

            with open(path, encoding="utf-8") as handle:
                data = __import__("json").load(handle)
            self.assertEqual(data["Job"], "Samurai Captain")
            self.assertEqual(data["OriginalGenericRole"], "Samurai Captain")
            self.assertTrue(data["IsRenamedGeneric"])

    def test_build_recent_history_messages_maps_roles_and_groups_yell_lines(self):
        messages = build_recent_history_messages(
            {
                "ConversationHistory": [
                    "[Day 1, 10:00] Drifter [ACTION: ADDRESSES GROUP]: Anyone here?",
                    "[Day 1, 10:01] Ruka: Keep your voice down.",
                    "[Day 1, 10:01] Beep: Beep hears you!",
                ]
            },
            "Drifter",
            raw_line_limit=8,
        )
        self.assertEqual(
            messages,
            [
                {"role": "user", "content": "Drifter [ACTION: ADDRESSES GROUP]: Anyone here?"},
                {
                    "role": "assistant",
                    "content": "Ruka: Keep your voice down.\nBeep: Beep hears you!",
                },
            ],
        )

    def test_build_recent_history_messages_filters_other_npcs_for_direct_talk(self):
        messages = build_recent_history_messages(
            {
                "ConversationHistory": [
                    "[Day 1, 11:33] Boxes [ACTION: ADDRESSES GROUP]: are you dumb",
                    "[Day 1, 11:34] Aelfin: ... [ACTION: JUDGMENT: -3]",
                    "[Day 1, 11:35] Boxes [ACTION: TALKS NORMALLY]: are you good?",
                    "[Day 1, 11:36] Volker: Name's Volker. Keep that club low.",
                ]
            },
            "Boxes",
            raw_line_limit=8,
            primary_npc="Volker",
            mode="talk",
        )
        self.assertEqual(
            messages,
            [
                {
                    "role": "user",
                    "content": (
                        "Boxes [ACTION: ADDRESSES GROUP]: are you dumb\n"
                        "Boxes [ACTION: TALKS NORMALLY]: are you good?"
                    ),
                },
                {"role": "assistant", "content": "Name's Volker. Keep that club low."},
            ],
        )

    def test_build_recent_history_messages_drops_empty_direct_assistant_examples(self):
        messages = build_recent_history_messages(
            {
                "ConversationHistory": [
                    "[Day 1, 11:33] Boxes: your name and your rank",
                    "[Day 1, 11:34] Aelfin: ... [ACTION: JUDGMENT: 0]",
                    "[Day 1, 11:35] Boxes: hey can you speak?",
                ]
            },
            "Boxes",
            raw_line_limit=8,
            primary_npc="Aelfin",
            mode="talk",
        )
        self.assertEqual(
            messages,
            [
                {
                    "role": "user",
                    "content": "Boxes: your name and your rank\nBoxes: hey can you speak?",
                },
            ],
        )

    def test_build_chat_prompt_bundle_keeps_recent_history_out_of_system_prompt(self):
        server = SimpleNamespace(
            LIVE_CONTEXTS={"Ruka": {}},
            ANIMAL_RACES=[],
            GENERIC_CONFIG={},
            CANON_CHARACTERS={},
            EVENT_HISTORY=[],
            PLAYER_CONTEXT={"faction": "Nameless", "environment": {}},
            GEOGRAPHY_DATA={"locations": []},
            WORLD_STATE={},
            KENSHI_SERVER_DIR=tempfile.gettempdir(),
            load_settings=lambda: {
                "language": "English",
                "global_events_count": 5,
                "enable_debug_logs": True,
            },
            load_prompt_component=lambda name, default="": {
                "prompt_chat_template.txt": "[SYSTEM CORE]\n{system_prompt}\n[CURRENT CHARACTER: {primary_npc}]\n{npc_profiles}\n[MEMORY SUMMARY]\n{memory_summary}\n[FINAL INSTRUCTION]\n{final_instruction}",
                "character_bio.txt": "",
                "player_faction_description.txt": "",
                "npc_base.txt": "Base NPC rules.",
                "response_rules.txt": "Respond briefly.",
            }.get(name, default),
            get_campaign_dir=lambda: tempfile.gettempdir(),
            get_faction_info=lambda faction_name: faction_name,
            get_active_mission_for_npc=lambda _name: None,
            format_mission_brief=lambda mission: str(mission),
            get_current_time_prefix=lambda: "[Day 1, 10:10] ",
        )
        participants = SimpleNamespace(
            npcs=["Ruka"],
            char_datas={
                "Ruka": {
                    "Name": "Ruka",
                    "Race": "Shek",
                    "Faction": "Shek Kingdom",
                    "Job": "Warrior",
                    "Personality": "Blunt.",
                    "Backstory": "A fighter.",
                    "ConversationHistory": [
                        "[Day 1, 10:00] Drifter: hello there",
                        "[Day 1, 10:01] Ruka: Speak quickly",
                    ],
                    "MemorySummary": "They spoke once before.",
                    "Relation": 0,
                }
            },
            live_ctx={"Ruka": {}},
            listeners=["Ruka"],
        )
        request = SimpleNamespace(
            request_id="req-1",
            mode="talk",
            primary_npc="Ruka",
            player_name="Drifter",
            player_message="Need a word",
            is_ambient=False,
            context="",
        )

        bundle = build_chat_prompt_bundle(server, request, participants)
        self.assertNotIn("[RECENT EXCHANGES]", bundle.rich_prompt)
        self.assertEqual(bundle.messages[0]["role"], "system")
        self.assertEqual(bundle.messages[1]["role"], "user")
        self.assertEqual(bundle.messages[1]["content"], "Drifter: hello there")
        self.assertEqual(bundle.messages[2]["role"], "assistant")
        self.assertEqual(bundle.messages[2]["content"], "Speak quickly")
        self.assertEqual(bundle.messages[-1]["role"], "user")

    def test_build_chat_prompt_bundle_includes_action_guidance_only_once(self):
        from services.file_service import read_text_file

        server = SimpleNamespace(
            LIVE_CONTEXTS={"Helmar": {"faction": "The Holy Nation"}},
            ANIMAL_RACES=[],
            GENERIC_CONFIG={},
            CANON_CHARACTERS={},
            EVENT_HISTORY=[],
            PLAYER_CONTEXT={
                "faction": "Nameless",
                "environment": {"town_name": "Stack"},
                "inventory": [],
            },
            GEOGRAPHY_DATA={"locations": []},
            WORLD_STATE={},
            KENSHI_SERVER_DIR=tempfile.gettempdir(),
            load_settings=lambda: {
                "language": "English",
                "global_events_count": 5,
                "enable_debug_logs": True,
            },
            load_prompt_component=lambda name, default="": read_text_file(
                f"data/templates/{name}", default=default, log_label=name
            ),
            get_campaign_dir=lambda: tempfile.gettempdir(),
            get_faction_info=lambda faction_name: faction_name,
            get_active_mission_for_npc=lambda _name: None,
            format_mission_brief=lambda mission: str(mission),
            get_current_time_prefix=lambda: "[Day 1, 10:10] ",
        )
        participants = SimpleNamespace(
            npcs=["Helmar"],
            char_datas={
                "Helmar": {
                    "Name": "Helmar",
                    "Race": "Greenlander",
                    "Faction": "The Holy Nation",
                    "Job": "Holy Sentinel",
                    "Personality": "Blunt.",
                    "Backstory": "A guard.",
                    "ConversationHistory": [],
                    "MemorySummary": "",
                    "Relation": 0,
                }
            },
            live_ctx={"Helmar": {"faction": "The Holy Nation"}},
            listeners=["Helmar"],
        )
        request = SimpleNamespace(
            request_id="req-1",
            mode="talk",
            primary_npc="Helmar",
            player_name="Quim",
            player_message="hello",
            is_ambient=False,
            context="",
        )

        bundle = build_chat_prompt_bundle(server, request, participants)
        self.assertEqual(bundle.messages[0]["content"].count("AVAILABLE ACTIONS (optional):"), 1)
        self.assertNotIn("[SYSTEM PROMPT]", bundle.messages[0]["content"])
        self.assertNotIn("[PLAYER-VISIBLE CONTEXT]", bundle.messages[0]["content"])
        self.assertNotIn("[PLAYER CONTEXT:", bundle.messages[0]["content"])
        self.assertIn("[PLAYER CONTEXT]", bundle.messages[0]["content"])
        self.assertIn("[SYSTEM CORE]", bundle.messages[0]["content"])

    def test_build_chat_prompt_bundle_uses_visible_profile_name_for_renamed_generic(self):
        from services.file_service import read_text_file

        server = SimpleNamespace(
            LIVE_CONTEXTS={"Holy Barman": {"faction": "The Holy Nation", "gender": "male"}},
            ANIMAL_RACES=[],
            GENERIC_CONFIG={},
            CANON_CHARACTERS={},
            EVENT_HISTORY=[],
            PLAYER_CONTEXT={
                "faction": "Nameless",
                "environment": {"town_name": "Bad Teeth"},
                "inventory": [],
            },
            GEOGRAPHY_DATA={"locations": []},
            WORLD_STATE={},
            KENSHI_SERVER_DIR=tempfile.gettempdir(),
            load_settings=lambda: {
                "language": "English",
                "global_events_count": 5,
                "enable_debug_logs": True,
            },
            load_prompt_component=lambda name, default="": read_text_file(
                f"data/templates/{name}", default=default, log_label=name
            ),
            get_campaign_dir=lambda: tempfile.gettempdir(),
            get_faction_info=lambda faction_name: faction_name,
            get_active_mission_for_npc=lambda _name: None,
            format_mission_brief=lambda mission: str(mission),
            get_current_time_prefix=lambda: "[Day 1, 10:10] ",
        )
        participants = SimpleNamespace(
            npcs=["Holy Barman"],
            char_datas={
                "Holy Barman": {
                    "ID": "Uwe",
                    "Name": "Uwe",
                    "Race": "Greenlander",
                    "Faction": "The Holy Nation",
                    "Job": "Holy Barman",
                    "OriginalGenericRole": "Holy Barman",
                    "IsRenamedGeneric": True,
                    "Personality": "Blunt.",
                    "Backstory": "A bartender.",
                    "ConversationHistory": [],
                    "MemorySummary": "",
                    "Relation": 0,
                }
            },
            live_ctx={"Holy Barman": {"faction": "The Holy Nation"}},
            listeners=["Holy Barman"],
        )
        request = SimpleNamespace(
            request_id="req-1",
            mode="talk",
            primary_npc="Holy Barman",
            player_name="Naxo",
            player_message="hello",
            is_ambient=False,
            context="",
        )

        bundle = build_chat_prompt_bundle(server, request, participants)
        self.assertIn("Respond ONLY as Uwe.", bundle.messages[0]["content"])
        self.assertIn("[NPC DOSSIER: Uwe]", bundle.messages[0]["content"])
        self.assertIn("CHARACTER: Uwe", bundle.messages[0]["content"])

    def test_lore_grounded_knowledge_fields_use_world_lore_for_uc_samurai(self):
        fields = build_default_knowledge_fields(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Elite",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
            seed=12345,
        )
        self.assertIn("Emperor", fields["Knowledge"])
        self.assertIn("Taxes", fields["FactionRules"])
        self.assertIn("property", fields["HiddenKnowledge"].lower() or "fear")

    def test_lore_grounded_knowledge_fields_include_faction_laws(self):
        fields = build_default_knowledge_fields(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Elite",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
        )
        self.assertIn("Taxes", fields["FactionRules"])
        self.assertIn("Debt", fields["FactionRules"])

    def test_knowledge_layers_include_common_regional_faction_and_role(self):
        layers = build_knowledge_layers(
            race="Greenlander",
            faction="The Holy Nation",
            job="High Paladin",
            context={"environment": {"town_name": "Bad Teeth", "biome": "Okran's Pride"}},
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
        self.assertIn("factions", layers["CommonKnowledge"].lower() or "world")
        self.assertIn("Bad Teeth", layers["RegionalKnowledge"])
        self.assertIn("Okran", layers["FactionKnowledge"])
        self.assertIn("patrol", layers["RoleKnowledge"].lower())
        self.assertIn("Okran", layers["FactionRules"])

    def test_knowledge_fields_format_cleanly_and_use_display_faction_names(self):
        fields = build_default_knowledge_fields(
            race="Greenlander",
            faction="The Holy Nation",
            job="Holy Sentinel",
            context={"environment": {"town_name": "Stack"}},
            seed=12345,
        )
        self.assertNotIn("..", fields["Knowledge"])
        self.assertNotIn("united_cities:", fields["Knowledge"])
        self.assertNotIn("shek_kingdom:", fields["Knowledge"])
        self.assertIn("United Cities:", fields["Knowledge"])
        self.assertIn("Shek Kingdom:", fields["Knowledge"])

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
        self.assertIn("alive", block)

    def test_world_state_prompt_block_defaults_unseen_leader_to_alive(self):
        block = build_world_state_prompt_block(
            {
                "faction_leaders": {"The Holy Nation": "Holy Lord Phoenix"},
                "character_lifecycles": {},
            },
            relevant_factions=["The Holy Nation"],
        )
        self.assertIn("Holy Lord Phoenix", block)
        self.assertIn("alive", block)
        self.assertNotIn("unknown", block)

    def test_seed_canon_characters_prefers_faction_metadata_leader_over_canon_guess(self):
        from services.world_state_service import DEFAULT_WORLD_STATE, seed_canon_characters

        state = dict(DEFAULT_WORLD_STATE)
        seed_canon_characters(
            state,
            {
                "headshot": {
                    "Name": "Headshot",
                    "Faction": "Tech Hunters",
                    "Job": "Leader",
                }
            },
        )
        self.assertNotIn("Tech Hunters", state["faction_leaders"])

    def test_seed_canon_characters_uses_factions_json_for_known_leaders(self):
        from services.world_state_service import DEFAULT_WORLD_STATE, seed_canon_characters

        state = dict(DEFAULT_WORLD_STATE)
        seed_canon_characters(state, {})
        self.assertEqual(state["faction_leaders"].get("Shek Kingdom"), "Esata the Stone Golem")
        self.assertEqual(state["faction_leaders"].get("Slave Traders"), "Slave Master Ruben")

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
            max_factions=3,
        )
        self.assertIn("RELEVANT FACTION LORE", lore)
        self.assertIn("Shek Kingdom", lore)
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
        self.assertIn("Shek value strength and battle above all else", lore)
        self.assertNotIn("The Holy Nation", lore)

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

    def test_build_action_guidance_prefers_basic_catalog_for_plain_talk(self):
        guidance = build_action_guidance(
            "talk", player_message="tell me about this town", is_trader=False, in_shop=False
        )
        self.assertIn("ATTACK", guidance)
        self.assertIn("JOIN_PARTY", guidance)
        self.assertNotIn("[ACTION: GIVE_CATS:Amount]", guidance)
        self.assertIn("For ordinary conversation, prefer no action tag", guidance)

    def test_build_action_guidance_keeps_basic_catalog_in_compact_talk_mode(self):
        guidance = build_action_guidance(
            "talk",
            player_message="tell me about this town",
            is_trader=False,
            in_shop=False,
            compact=True,
        )
        self.assertIn("ATTACK", guidance)
        self.assertIn("JOIN_PARTY", guidance)
        self.assertIn("FOLLOW_PLAYER", guidance)
        self.assertNotIn("GIVE_CATS:Amount", guidance)
        self.assertNotIn("TAKE_ITEM:Item Name:Count", guidance)

    def test_build_action_guidance_compact_trader_stays_on_base_actions(self):
        guidance = build_action_guidance(
            "talk",
            player_message="what are you selling",
            is_trader=True,
            in_shop=True,
            compact=True,
        )
        self.assertIn("ATTACK", guidance)
        self.assertIn("JOIN_PARTY", guidance)
        self.assertNotIn("GIVE_CATS:Amount", guidance)
        self.assertNotIn("TAKE_CATS:Amount", guidance)
        self.assertNotIn("STAND_AT_SHOPKEEPER_NODE", guidance)

    def test_build_action_guidance_compact_can_offer_mission_includes_grant(self):
        guidance = build_action_guidance(
            "talk",
            player_message="any work for me",
            compact=True,
            can_offer_mission=True,
        )
        self.assertIn("GRANT_MISSION", guidance)
        self.assertNotIn("UPDATE_MISSION", guidance)

    def test_build_action_guidance_compact_active_mission_includes_update(self):
        guidance = build_action_guidance(
            "talk",
            player_message="I brought what you asked for",
            compact=True,
            mission={"id": "m1", "title": "Bring supplies"},
        )
        self.assertIn("UPDATE_MISSION", guidance)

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
                "[Day 1, 00:00] Drifter: We should trade later",
                "[Day 1, 00:10] Ruka: Maybe",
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
            current_time_prefix="[Day 2, 14:00] ",
        )
        self.assertNotIn("Recent direct agreements", guidance)
        self.assertIn("For ordinary conversation, prefer no action tag", guidance)

    def test_all_registered_actions_have_categories(self):
        self.assertEqual(uncategorized_actions(), ())
