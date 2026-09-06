import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from services.identity_resolver_service import (
    is_canon_character_name,
    is_renamed_generic_profile,
    resolve_effective_job,
    resolve_original_generic_role,
)
from services.mission_service import profile_role_haystack
from services.profile_generation_service import (
    get_character_data,
)
from services.profile_identity_service import (
    apply_rename_affixes,
    is_generated_affix_name,
    rename_character_profile,
    resolve_generic_identity_source,
    seed_renamed_generic_profile,
)
from services.profile_store import generate_unique_lore_name, save_character_data
from services.prompt_service import (
    build_chat_prompt_bundle,
)
from services.query_profiles import regenerate_profile
from services.utils import resolve_id


class ProfileIdentityTests(unittest.TestCase):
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
        from services import profile_store as pf

        names_config = {
            "Male": {
                "Hive": {
                    "Worker": ["Klik"],
                    "Soldier": ["Kragg"],
                    "Prince": ["Var'eth"],
                }
            }
        }

        pool = pf._resolve_name_pool("male", names_config, race="Hive Prince")
        self.assertEqual(pool, ["Var'eth"])

    def test_generic_hive_uses_merged_hive_subcategory_names(self):
        from services import profile_store as pf

        names_config = {
            "Male": {
                "Hive": {
                    "Worker": ["Klik"],
                    "Soldier": ["Kragg"],
                    "Prince": ["Var'eth"],
                }
            }
        }

        pool = pf._resolve_name_pool("male", names_config, race="Hive")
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

            server.snapshot = lambda: server
            server.load_prompt_component = lambda name, default_text="": default_text
            server.save_character_data = lambda sid, profile: save_character_data(
                temp_dir, sid, profile
            )
            payload, status = regenerate_profile(server, {"sid": "Triston"})
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")

            with open(path, encoding="utf-8") as handle:
                data = __import__("json").load(handle)
            self.assertEqual(data["Job"], "Samurai Sergeant")
            self.assertEqual(data["OriginalGenericRole"], "Samurai Sergeant")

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
        self.assertIn("Respond as Uwe to the player", bundle.messages[0]["content"])
        self.assertIn("[NPC DOSSIER: Uwe]", bundle.messages[0]["content"])
        self.assertIn("CHARACTER: Uwe", bundle.messages[0]["content"])


def test_concurrent_batches_never_assign_the_same_name(runtime, monkeypatch):
    """Overlapping batches must serialize scan/reserve/save (item 18)."""
    import random as _random
    import time as _time

    from flask import Flask

    import routes.identity_handlers as handlers
    from services.profile_identity_service import (
        seed_renamed_generic_profile as real_seed,
    )

    monkeypatch.setattr(_random, "choice", lambda seq: list(seq)[0])
    real_seed_fn = real_seed

    def slow_seed(*args, **kwargs):
        _time.sleep(0.5)
        return real_seed_fn(*args, **kwargs)

    monkeypatch.setattr(handlers, "seed_renamed_generic_profile", slow_seed)
    app = Flask(__name__)
    results, errors = [], []

    def run_batch(start_serial):
        try:
            batch = [
                {
                    "name": "Drifter",
                    "serial": start_serial + index,
                    "is_generic": True,
                    "gender": "Male",
                    "race": "Greenlander",
                }
                for index in range(3)
            ]
            with app.test_request_context(json=batch):
                response = handlers.handle_get_batch_identities(runtime)
            results.extend(response.get_json())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    first = threading.Thread(target=lambda: run_batch(100))
    second = threading.Thread(target=lambda: run_batch(200))
    first.start()
    second.start()
    first.join(15)
    second.join(15)
    assert not errors
    names = [item.get("new_name") or item.get("name") for item in results]
    assert len(names) == 6
    assert len(set(names)) == 6, names
