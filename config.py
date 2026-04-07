import logging
import os

import services.file_service as fs

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
KENSHI_SERVER_DIR = os.path.dirname(SCRIPT_DIR)
KENSHI_MOD_DIR = os.path.dirname(KENSHI_SERVER_DIR)
KENSHI_ROOT = os.path.dirname(os.path.dirname(KENSHI_MOD_DIR))
DATA_DIR = os.path.join(SCRIPT_DIR, "data")
INI_PATH = fs.resolve_mod_file(KENSHI_MOD_DIR, "SentientSands_Config.ini")
MODELS_PATH = os.path.join(KENSHI_SERVER_DIR, "config", "models.json")
PROVIDERS_PATH = os.path.join(KENSHI_SERVER_DIR, "config", "providers.json")
LOCALIZATION_PATH = os.path.join(KENSHI_SERVER_DIR, "config", "localization.json")
CAMPAIGNS_DIR = os.path.join(KENSHI_SERVER_DIR, "campaigns")
NAMES_PATH = os.path.join(DATA_DIR, "names.json")
GENERIC_NAMES_PATH = os.path.join(DATA_DIR, "generic_names.json")
TEMPLATES_DIR = os.path.join(DATA_DIR, "templates")
GEOGRAPHY_PATH = os.path.join(DATA_DIR, "geography.json")
CANON_CHARACTERS_PATH = os.path.join(DATA_DIR, "canon_characters.json")
MISSION_ITEMS_PATH = os.path.join(DATA_DIR, "mission_items.json")
WORLD_LORE_PATH = os.path.join(DATA_DIR, "world_lore.json")
STORY_HOOKS_PATH = os.path.join(DATA_DIR, "story_hooks.json")


def load_runtime_configs(config_dir):
    """Load JSON-backed runtime config blobs used by the server."""
    if not os.path.exists(config_dir):
        os.makedirs(config_dir)

    models = {}
    providers = {}
    names = {}
    generic = {}
    localization = {}

    models = fs.read_json_file(MODELS_PATH, default={}, log_label="models.json") or {}
    providers = fs.read_json_file(PROVIDERS_PATH, default={}, log_label="providers.json") or {}
    names = fs.read_json_file(NAMES_PATH, default={}, log_label="names.json") or {}
    generic = (
        fs.read_json_file(GENERIC_NAMES_PATH, default={}, log_label="generic_names.json") or {}
    )
    localization = (
        fs.read_json_file(LOCALIZATION_PATH, default={}, log_label="localization.json") or {}
    )
    if models:
        logging.debug(f"Loaded {len(models)} models.")
    if providers:
        logging.debug(f"Loaded {len(providers)} providers.")
    if names:
        logging.debug(f"Loaded {len(names)} gender pools from names.json.")
    if generic:
        logging.debug(
            f"Loaded {len(generic.get('prefixes', []))} generic prefixes from generic_names.json."
        )
    if localization:
        logging.debug(f"Loaded {len(localization)} language localizations.")

    return {
        "models": models,
        "providers": providers,
        "names": names,
        "generic": generic,
        "localization": localization,
    }


DEFAULT_SETTINGS = {
    "current_model": "player2-default",
    "current_campaign": "Default",
    "enable_debug_logs": True,
    "enable_ambient": True,
    "radiant_delay": 240,
    "global_events_count": 5,
    "synthesis_interval_minutes": 15,
    "favorites": [],
    "radiant_range": 100,
    "talk_radius": 100,
    "yell_radius": 200,
    "min_faction_relation": -100,
    "max_faction_relation": 100,
    "enable_welcome": True,
    "dialogue_speed_seconds": 5,
    "bubble_life": 5.0,
    "language": "English",
}


ACTION_INTENT_CONFIG = {
    "direct_history_lines": 6,
    "direct_history_age_minutes": 180,
}


AMBIENT_CONFIG = {
    "max_npcs": 12,
    "max_profile_history": 15,
    "max_event_history": 100,
    "max_unique_history": 40,
    "default_player_name": "Drifter",
    "default_personality": "A traveler.",
    "default_faction": "None",
    "batch_prewarm_size": 5,
}


CHAT_CONFIG = {
    "safe_handoff_distance": 10.0,
    "prompt_budget_talk": 15000,
    "prompt_budget_yell": 18000,
    "prompt_budget_animal": 8000,
    "npc_profile_history_lines": 10,
    "system_prompt_max_chars": 8000,
    "system_prompt_min_chars": 2500,
    "npc_profiles_max_chars_single": 4500,
    "npc_profiles_max_chars_multi": 6500,
    "npc_profiles_min_chars_single": 1200,
    "npc_profiles_min_chars_multi": 2200,
    "memory_summary_max_chars": 700,
    "memory_summary_min_chars": 0,
    "recent_history_max_chars": 1500,
    "recent_history_min_chars": 300,
    "action_guidance_max_chars": 2600,
    "action_guidance_min_chars": 250,
    "final_instruction_max_chars": 1200,
    "final_instruction_min_chars": 600,
}


MEMORY_CONFIG = {
    "summary_chunk_lines": 10,
    "summary_tail_lines": 8,
    "summary_bullet_limit": 5,
}


LIVE_CONTEXT_CONFIG = {
    "max_noncanon_entries": 400,
    "stale_after_game_days": 2,
}


CHARACTER_PROFILE_CONFIG = {
    "max_conversation_history": 250,
    "max_batch_profile_npcs": 5,
    "placeholder_personalities": {
        "",
        "a quiet traveler.",
        "a quiet traveler who keeps to themselves.",
    },
    "placeholder_backstories": {
        "",
        "unknown.",
        "their past is unclear.",
    },
}


LLM_REQUEST_PROFILES = {
    "npc_chat": {
        "max_tokens": 512,
        "temperature": 0.6,
        "top_p": 0.95,
        "top_k": 20,
        "enable_thinking": False,
    },
    "npc_ambient": {
        "max_tokens": 256,
        "temperature": 0.7,
        "top_p": 0.94,
        "top_k": 30,
        "enable_thinking": False,
    },
    "npc_profile": {
        "max_tokens": 768,
        "temperature": 0.7,
        "top_p": 0.95,
        "top_k": 40,
        "enable_thinking": True,
    },
    "npc_profile_batch": {
        "max_tokens": 2048,
        "temperature": 0.7,
        "top_p": 0.95,
        "top_k": 40,
        "enable_thinking": True,
    },
    "npc_profile_regen": {
        "max_tokens": 1024,
        "temperature": 0.7,
        "top_p": 0.95,
        "top_k": 40,
        "enable_thinking": True,
    },
    "world_rumor": {
        "max_tokens": 512,
        "temperature": 0.8,
        "top_p": 0.97,
        "top_k": 40,
        "enable_thinking": True,
    },
    "npc_memory_summary": {
        "max_tokens": 220,
        "temperature": 0.2,
        "top_p": 0.9,
        "top_k": 20,
        "enable_thinking": False,
    },
    "test_connection": {
        "max_tokens": 20,
        "temperature": 0.7,
        "top_p": 0.9,
        "top_k": 20,
        "enable_thinking": False,
    },
    "test_chat": {
        "max_tokens": 10,
        "temperature": 0.7,
        "top_p": 0.9,
        "top_k": 20,
        "enable_thinking": False,
    },
}


SERVER_BOOTSTRAP_CONFIG = {
    "test_mode_env": "SENTIENT_SANDS_TEST_MODE",
    "default_host": "127.0.0.1",
    "default_port": 5000,
}


INI_KEY_MAP = {
    "current_model": "CurrentModel",
    "current_campaign": "ActiveCampaign",
    "enable_debug_logs": "EnableDebugLogs",
    "enable_ambient": "EnableAmbientConversations",
    "radiant_delay": "RadiantDelay",
    "global_events_count": "GlobalEventsCount",
    "synthesis_interval_minutes": "SynthesisIntervalMinutes",
    "favorites": "Favorites",
    "radiant_range": "RadiantRange",
    "talk_radius": "TalkRadius",
    "yell_radius": "YellRadius",
    "min_faction_relation": "MinFactionRelation",
    "max_faction_relation": "MaxFactionRelation",
    "enable_welcome": "EnableWelcomePopup",
    "dialogue_speed_seconds": "DialogueSpeed",
    "bubble_life": "SpeechBubbleLife",
    "language": "Language",
}


ANIMAL_RACES = fs.read_json_file(GENERIC_NAMES_PATH)["ANIMAL_RACES"]
GENERIC_NAMES = fs.read_json_file(GENERIC_NAMES_PATH)["GENERIC_NAMES"]
KENSHI_NAME_POOL = fs.read_json_file(GENERIC_NAMES_PATH)["KENSHI_NAME_POOL"]

SHORT_TERM_MEM = {
    1: "INTRUDER",
    2: "AGGRESSOR",
    3: "TEMPORARY_ALLY",
    4: "TEMPORARY_ENEMY",
    5: "PRISONER",
    6: "HAS_BEEN_LOOTED",
    7: "CRIMINAL",
}


LONG_TERM_MEM = {
    1: "MY_INTRUDER",
    2: "MY_LIFESAVER",
    3: "FREED_ME",
    4: "STOLE_FROM_ME",
    5: "MY_CAPTOR",
    6: "FRIENDLY_AQUAINTANCE",
    7: "DEFEATED_MY_SQUAD_ONCE",
    8: "SQUAD_LOST_TO_ME_ONCE",
    14: "KILLED_MY_FRIEND",
    15: "I_SCREWED_THIS_GUY",
}
