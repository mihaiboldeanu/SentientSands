import os
import tempfile
import threading
import unittest

from services.event_service import generate_global_narrative_thread, record_event_to_history
from services.world_state_service import (
    build_character_world_state_note,
    build_world_state_prompt_block,
    faction_has_living_leader,
    load_world_state,
    reconcile_world_state,
    record_world_observation,
    save_world_state,
)


class WorldEventsTests(unittest.TestCase):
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
                    (
                        "[Day 1, 10:00] [CHAT] Ruka (Shek Kingdom) -> Dri"
                        "fter (Player's Squad: Nameless) @ Hub: Move."
                    ),
                    (
                        "[Day 1, 10:05] [CHAT] Beep (Mongrel) -> Drifter "
                        "(Player's Squad: Nameless) @ Hub: Beep."
                    ),
                    (
                        "[Day 1, 10:10] [CHAT] Guard (Holy Nation) -> Dri"
                        "fter (Player's Squad: Nameless) @ Stack: Halt."
                    ),
                    (
                        "[Day 1, 10:15] [CHAT] Trader (United Cities) -> "
                        "Drifter (Player's Squad: Nameless) @ Heng: Buy."
                    ),
                    (
                        "[Day 1, 10:20] [CHAT] Bandit (None) -> Drifter ("
                        "Player's Squad: Nameless) @ Hub: Hand it over."
                    ),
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


class WorldLifecycleDialogueTests(unittest.TestCase):
    def _alpha_state(self):
        return {
            "important_characters": {"alpha": {"name": "Alpha"}},
            "faction_leaders": {"Test Faction": "Alpha"},
            "character_lifecycles": {},
            "observations": [],
            "version": 1,
        }

    def test_chat_about_death_does_not_kill_target(self):
        from services.world_state_service import classify_world_observation, get_lifecycle

        state = self._alpha_state()
        result = classify_world_observation(
            state, "CHAT", "Drifter", "Alpha", "Is the bandit leader dead?"
        )
        self.assertNotEqual(result.get("state"), "dead")
        record_world_observation(state, "CHAT", "Drifter", "Alpha", "Is the bandit leader dead?")
        self.assertNotEqual(get_lifecycle(state, "Alpha").get("state"), "dead")

    def test_chat_after_death_keeps_dead_and_leader_not_living(self):
        from services.world_state_service import get_lifecycle

        state = self._alpha_state()
        record_world_observation(state, "DEATH", "X", "Alpha", "Alpha died")
        self.assertEqual(get_lifecycle(state, "Alpha").get("state"), "dead")
        record_world_observation(state, "CHAT", "Drifter", "Alpha", "Hello there.")
        self.assertEqual(get_lifecycle(state, "Alpha").get("state"), "dead")
        self.assertFalse(faction_has_living_leader(state, "Test Faction"))
