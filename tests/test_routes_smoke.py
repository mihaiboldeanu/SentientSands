import json
import os
import tempfile
import threading
import unittest
import uuid

try:
    from flask import Flask

    HAS_FLASK = True
except Exception:
    Flask = None
    HAS_FLASK = False

if HAS_FLASK:
    from routes.chat_routes import register_chat_routes
    from routes.data_routes import register_data_routes
else:
    register_chat_routes = None
    register_data_routes = None

from services.mission_runtime_action_service import apply_mission_actions
from services.mission_rules import create_mission
from services.mission_rules import format_mission_brief
from services.mission_rules import get_active_mission_for_npc
from services.mission_rules import list_missions
from services.mission_rules import maybe_create_mission_from_request


class _DummyLogger:
    def debug(self, *_args, **_kwargs):
        return None

    def error(self, *_args, **_kwargs):
        return None


class FakeRuntime:
    def __init__(self, root_dir):
        self.debug_logger = _DummyLogger()
        self.root_dir = root_dir
        self.KENSHI_SERVER_DIR = root_dir
        self.CAMPAIGNS_DIR = os.path.join(root_dir, "campaigns")
        self.ACTIVE_CAMPAIGN = "Default"
        self.campaign_dir = os.path.join(self.CAMPAIGNS_DIR, self.ACTIVE_CAMPAIGN)
        self.CHARACTERS_DIR = os.path.join(self.campaign_dir, "characters")
        self.LIVE_CONTEXTS = {}
        self.PLAYER_CONTEXT = {
            "faction": "Nameless",
            "day": 1,
            "hour": 10,
            "minute": 0,
            "environment": {"town_name": "Hub"},
            "inventory": [{"name": "Bread"}],
        }
        self.EVENT_HISTORY = []
        self.PROFILES_IN_PROGRESS = set()
        self.PROGRESS_LOCK = threading.Lock()
        self.STATE_LOCK = threading.Lock()
        self.LAST_STATE_LOG = {}
        self.EVENT_THROTTLE = {}
        self.LAST_NPC_NAME = None
        self.SYNTHESIS_STATUS = {"elapsed": 0, "interval": 60}
        self.CANON_CHARACTERS = {}
        self.ANIMAL_RACES = []
        self.MODELS_CONFIG = {"player2-default": {"provider": "stub", "model": "stub-model"}}
        self.PROVIDERS_CONFIG = {"stub": {"base_url": "http://example.invalid"}}
        self.LOCALIZATION_CONFIG = {"English": {"title": "Debugger"}}
        self.CURRENT_MODEL_KEY = "player2-default"
        self.GENERIC_CONFIG = {}
        self.NAMES_CONFIG = {"Neutral": ["Ruka", "Beep"]}
        self.character_store = {}
        self.saved_settings = {
            "enable_ambient": True,
            "radiant_delay": 240,
            "synthesis_interval_minutes": 15,
            "global_events_count": 5,
            "dialogue_speed_seconds": 5,
            "bubble_life": 5.0,
            "language": "English",
            "favorites": [],
            "radiant_range": 100,
            "talk_radius": 100,
            "yell_radius": 200,
        }
        self.sent_commands = []
        self.WORLD_INDEX = {}
        self.GEOGRAPHY_DATA = {}
        self.WORLD_STATE = {
            "character_lifecycles": {},
            "important_characters": {},
            "observations": [],
            "version": 1,
        }
        self.PROMPT_COMPONENT_CACHE = {}

        os.makedirs(os.path.join(self.KENSHI_SERVER_DIR, "logs"), exist_ok=True)
        os.makedirs(self.CHARACTERS_DIR, exist_ok=True)
        os.makedirs(self.campaign_dir, exist_ok=True)
        os.makedirs(self.CAMPAIGNS_DIR, exist_ok=True)

    def load_configs(self):
        return None

    def load_settings(self):
        return dict(self.saved_settings)

    def save_settings(self, changes):
        if "radii" in changes:
            radii = changes["radii"]
            if "radiant" in radii:
                self.saved_settings["radiant_range"] = radii["radiant"]
            if "talk" in radii:
                self.saved_settings["talk_radius"] = radii["talk"]
            if "yell" in radii:
                self.saved_settings["yell_radius"] = radii["yell"]
        self.saved_settings.update({k: v for k, v in changes.items() if k != "radii"})

    def get_config_radii(self):
        return (
            float(self.saved_settings["radiant_range"]),
            float(self.saved_settings["talk_radius"]),
            float(self.saved_settings["yell_radius"]),
        )

    def get_campaign_dir(self):
        return self.campaign_dir

    def ensure_campaign_seeded(self, campaign_dir):
        os.makedirs(os.path.join(campaign_dir, "characters"), exist_ok=True)
        self.CHARACTERS_DIR = os.path.join(campaign_dir, "characters")

    def switch_campaign(self, name):
        campaign_dir = os.path.join(self.CAMPAIGNS_DIR, name)
        if not os.path.exists(campaign_dir):
            return False
        self.ACTIVE_CAMPAIGN = name
        self.campaign_dir = campaign_dir
        self.CHARACTERS_DIR = os.path.join(campaign_dir, "characters")
        os.makedirs(self.CHARACTERS_DIR, exist_ok=True)
        return True

    def update_world_index(self):
        self.WORLD_INDEX = {"Ruka": ["platoon_1.platoon"]}

    def new_request_id(self, prefix="req"):
        return f"{prefix}-{uuid.uuid4().hex[:8]}"

    def generate_global_narrative_thread(self):
        return "- [Day 1, 10:00] [RUMOR: Dust bandits were seen near the Hub.]"

    def load_prompt_component(self, _filename, default_text=""):
        return default_text or "stub"

    def call_llm(self, messages, *args, **kwargs):
        user_text = messages[-1]["content"]
        if "Keep your response extremely short" in user_text:
            return "Success"
        if "radiant interaction" in user_text.lower():
            return "Ruka|123: Dust again.\nBeep|456: Still breathing.\nRuka|123: Barely.\nBeep|456: Good enough."
        return "Ruka: Fine. [JUDGMENT: 1]"

    def _default_character(self, name):
        return {
            "ID": name,
            "Name": name,
            "Race": "Shek",
            "Sex": "Female",
            "Faction": "Shek Kingdom",
            "OriginFaction": "Shek Kingdom",
            "Job": "Warrior",
            "Personality": "Blunt but practical.",
            "Backstory": "A veteran of too many skirmishes.",
            "SpeechQuirks": "",
            "ConversationHistory": [],
            "Relation": 0,
        }

    def get_character_data(self, name, context="", char_id=None, skip_generate=False):
        clean = name.split("|")[0]
        data = self.character_store.setdefault(clean, self._default_character(clean))
        if char_id and not data.get("ID"):
            data["ID"] = char_id
        if skip_generate:
            return data
        return data

    def save_character_data(self, storage_id, data):
        self.character_store[storage_id] = data
        path = os.path.join(self.CHARACTERS_DIR, f"{storage_id}.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)

    def should_save_profile(self, _name, _storage_id, _data):
        return True

    def record_event_to_history(
        self,
        etype,
        actor,
        target,
        msg,
        actor_faction="None",
        target_faction="None",
        request_id=None,
    ):
        self.EVENT_HISTORY.append(f"[{etype}] {actor}->{target}: {msg}")

    def get_character_data(
        self, name, context="", char_id=None, skip_generate=False, request_id=None
    ):
        clean = name.split("|")[0]
        data = self.character_store.setdefault(clean, self._default_character(clean))
        if char_id and not data.get("ID"):
            data["ID"] = char_id
        if skip_generate:
            return data
        return data

    def get_current_time_prefix(self):
        return "[Day 1, 10:00] "

    def get_faction_info(self, faction):
        return faction or "Unknown"

    def generate_relation_bar(self, relation):
        return f"RELATION: {relation}"

    def get_active_mission_for_npc(self, _name):
        return get_active_mission_for_npc(lambda: self.campaign_dir, _name)

    def format_mission_brief(self, mission, heading="CURRENT MISSION"):
        return format_mission_brief(mission, heading=heading)

    def create_mission(self, giver_name, giver_profile, **kwargs):
        return create_mission(
            lambda: self.campaign_dir,
            giver_name,
            giver_profile,
            player_context=self.PLAYER_CONTEXT,
            canon_characters=self.CANON_CHARACTERS,
            **kwargs,
        )

    def maybe_create_mission_from_request(
        self, giver_name, giver_profile, player_message, **kwargs
    ):
        return maybe_create_mission_from_request(
            lambda: self.campaign_dir,
            giver_name,
            giver_profile,
            player_message,
            player_context=self.PLAYER_CONTEXT,
            canon_characters=self.CANON_CHARACTERS,
            **kwargs,
        )

    def list_missions(self, status=None):
        return list_missions(lambda: self.campaign_dir, status=status)

    def apply_mission_actions(
        self, primary_npc, primary_data, actions, player_message=None, request_id=None
    ):
        return apply_mission_actions(
            lambda: self.campaign_dir,
            primary_npc,
            primary_data,
            actions,
            self.PLAYER_CONTEXT,
            player_message=player_message,
            canon_characters=self.CANON_CHARACTERS,
            live_contexts=self.LIVE_CONTEXTS,
            request_id=request_id,
        )

    def reconcile_pending_mission_transfers(self):
        from services.mission_runtime_action_service import reconcile_pending_mission_transfers

        return reconcile_pending_mission_transfers(
            lambda: self.campaign_dir,
            self.PLAYER_CONTEXT,
            live_contexts=self.LIVE_CONTEXTS,
            canon_characters=self.CANON_CHARACTERS,
        )

    def robust_json_parse(self, text):
        try:
            return json.loads(text)
        except Exception:
            return None

    def send_to_pipe(self, cmd):
        self.sent_commands.append(cmd)


@unittest.skipUnless(HAS_FLASK, "Flask is not installed in this environment")
class RouteSmokeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.runtime = FakeRuntime(self.temp_dir.name)
        self.app = Flask(__name__)
        register_chat_routes(self.app, self.runtime)
        register_data_routes(self.app, self.runtime)
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_chat_route_smoke(self):
        response = self.client.post(
            "/chat",
            json={
                "npc": "Ruka",
                "player": "Drifter",
                "message": "Hello there",
                "context": json.dumps({"id": "Ruka", "race": "Shek", "faction": "Shek Kingdom"}),
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("text", payload)
        self.assertIn("actions", payload)

    def test_chat_route_can_create_mission_from_work_request(self):
        response = self.client.post(
            "/chat",
            json={
                "npc": "Ruka",
                "player": "Drifter",
                "message": "Do you have any work for me?",
                "context": json.dumps(
                    {"id": "Ruka", "race": "Shek", "faction": "Shek Kingdom", "job": "Guard"}
                ),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.runtime.list_missions()), 1)

    def test_ambient_route_smoke(self):
        response = self.client.post(
            "/ambient",
            json={
                "player": "Drifter",
                "npcs": [
                    {
                        "name": "Ruka",
                        "id": 123,
                        "gender": "Female",
                        "race": "Shek",
                        "faction": "Shek Kingdom",
                    },
                    {
                        "name": "Beep",
                        "id": 456,
                        "gender": "Male",
                        "race": "Hive Prince",
                        "faction": "Mongrel",
                    },
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ok")

    def test_settings_models_context_history_and_campaign_routes(self):
        self.assertEqual(self.client.get("/settings").status_code, 200)
        self.assertEqual(self.client.get("/models").status_code, 200)

        update_response = self.client.post(
            "/context",
            json={"type": "player", "name": "Drifter", "is_paused": False, "gamespeed": 1.0},
        )
        self.assertEqual(update_response.status_code, 200)
        context_response = self.client.get("/context")
        self.assertEqual(context_response.status_code, 200)
        self.assertEqual(context_response.get_json()["status"], "ok")

        self.runtime.save_character_data("Ruka", self.runtime.get_character_data("Ruka"))
        history_response = self.client.post("/history", json={"npc": "Ruka"})
        self.assertEqual(history_response.status_code, 200)
        self.assertIn("PROFILE", history_response.get_json()["text"])

        campaigns_response = self.client.get("/campaigns/list")
        self.assertEqual(campaigns_response.status_code, 200)
        self.assertIn("Default", campaigns_response.get_json()["campaigns"])

        reset_response = self.client.post("/reset")
        self.assertEqual(reset_response.status_code, 200)
        self.assertIn("Server Reset Complete", reset_response.get_data(as_text=True))
