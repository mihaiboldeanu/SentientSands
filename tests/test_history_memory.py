import os
import tempfile
import unittest
from types import SimpleNamespace

from core.initialization import seed_interactions_index
from services.chat_history_service import (
    build_memory_prompt_sections,
    build_recent_history_messages,
    maybe_rollup_character_memory,
    render_memory_summary,
)
from services.profile_store import save_character_data
from services.prompt_service import (
    build_chat_prompt_bundle,
)
from services.query_history import get_history_payload
from services.query_profiles import list_characters_payload


class HistoryMemoryTests(unittest.TestCase):
    def test_memory_rollup_summarizes_overflow_history(self):
        class FakeServer:
            def load_prompt_component(self, name, default_text=""):
                return default_text

            def __init__(self):
                self.calls = []

            def call_llm(self, messages, request_type="npc_memory_summary"):
                self.calls.append((request_type, messages))
                return (
                    '{"SummaryBullet":"They argued about supplies and'
                    ' trust.","ShortTermMemories":[1],'
                    '"LongTermMemories":[6]}'
                )

        server = FakeServer()
        char_data = {
            "Name": "Antony",
            "Race": "Greenlander",
            "Faction": "The Holy Nation",
            "Job": "Barman",
            "ConversationHistory": [f"[Day 1, 10:{i:02d}] Pollema: line {i}" for i in range(22)],
        }

        changed = maybe_rollup_character_memory(server, "Antony", char_data)

        self.assertTrue(changed)
        self.assertIn("They argued about supplies and trust.", render_memory_summary(char_data))
        self.assertEqual(char_data["memories"]["short_term"], [1])
        self.assertEqual(char_data["memories"]["long_term"], [6])
        self.assertEqual(char_data["memories"]["summary_cursor"], 10)
        self.assertEqual(len(server.calls), 1)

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

            seed_interactions_index(server)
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
                    "memories": {"summary_bullets": ["Remembered overheard chatter."]},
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

            seed_interactions_index(server)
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
                "prompt_chat_template.txt": (
                    "[SYSTEM CORE]\n{system_prompt}\n[CURRENT CHARACTER"
                    ": {primary_npc}]\n{npc_profiles}\n[MEMORY SUMMARY]"
                    "\n{memory_summary}\n[FINAL INSTRUCTION]\n{final_ins"
                    "truction}"
                ),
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
                    "memories": {"summary_bullets": ["They spoke once before."]},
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

    def test_memory_prompt_sections_uses_summary_and_short_tail(self):
        history = [f"[Day 1, 10:{index:02d}] Ruka: line_{index:02d}" for index in range(15)]
        sections = build_memory_prompt_sections(
            {
                "ConversationHistory": history,
                "memories": {"summary_bullets": ["Ruka said: line_00"]},
            },
            raw_line_limit=4,
        )
        self.assertIn("Ruka said: line_00", sections["summary"])
        self.assertIn("[RECENT EXCHANGES]", sections["recent"])
        self.assertIn("line_14", sections["recent"])
        self.assertNotIn("line_01", sections["recent"])
