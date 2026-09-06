import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from services.chat_history_service import render_memory_summary
from services.domain_records import (
    normalize_character_record,
    normalize_faction_state,
    normalize_mission_state,
)
from services.identity_resolver_service import (
    is_animal_entity,
)
from services.profile_generation_service import (
    build_generation_context_for_existing_profile,
    get_character_data,
)
from services.profile_identity_service import (
    seed_renamed_generic_profile,
)
from services.profile_store import save_character_data, should_save_profile
from services.query_profiles import regenerate_profile


class ProfileLifecycleTests(unittest.TestCase):
    def test_domain_records_preserve_current_fields_and_extras(self):
        character = normalize_character_record(
            {
                "ID": "Ruka",
                "Name": "Ruka",
                "Race": "Shek",
                "ConversationHistory": ["hello"],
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

    def test_get_character_data_seeds_canon_identity_without_inference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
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

    def test_profile_save_leaves_summarization_to_memory_worker(self):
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
            self.assertIn("Knowledge", data)
            self.assertIn("HiddenKnowledge", data)
            self.assertEqual(render_memory_summary(data), "")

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

            server.snapshot = lambda: server
            server.load_prompt_component = lambda name, default_text="": default_text
            server.save_character_data = lambda sid, profile: save_character_data(
                temp_dir, sid, profile
            )
            payload, status = regenerate_profile(server, {"sid": "12345"})
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")

            with open(path, encoding="utf-8") as handle:
                data = __import__("json").load(handle)
            self.assertEqual(data["Job"], "Samurai Captain")
            self.assertEqual(data["OriginalGenericRole"], "Samurai Captain")
            self.assertTrue(data["IsRenamedGeneric"])
