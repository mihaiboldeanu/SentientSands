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
    "debug_commands": False,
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
    "prompt_budget_talk": 18000,
    "prompt_budget_yell": 18000,
    "prompt_budget_animal": 8000,
    "npc_profile_history_lines": 10,
    "system_prompt_max_chars": 8000,
    "system_prompt_min_chars": 2500,
    "npc_profiles_max_chars_single": 8000,
    "npc_profiles_max_chars_multi": 10000,
    "npc_profiles_min_chars_single": 1200,
    "npc_profiles_min_chars_multi": 2200,
    "memory_summary_max_chars": 700,
    "memory_summary_min_chars": 0,
    "recent_history_max_chars": 1500,
    "recent_history_min_chars": 300,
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
    "profile_generation_timeout_seconds": 60,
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
    "debug_commands": "EnableDebugCommands",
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


_GENERIC_NAME_DATA = (
    fs.read_json_file(GENERIC_NAMES_PATH, default={}, log_label="generic_names.json") or {}
)
_NAME_DATA = fs.read_json_file(NAMES_PATH, default={}, log_label="names.json") or {}
ANIMAL_RACES = _GENERIC_NAME_DATA.get("ANIMAL_RACES", [])
GENERIC_NAMES = _GENERIC_NAME_DATA.get("GENERIC_NAMES", [])
GENERIC_PREFIXES = _GENERIC_NAME_DATA.get("prefixes", [])
GENERIC_KEYWORDS = _GENERIC_NAME_DATA.get("keywords", [])
KENSHI_NAME_POOL = _GENERIC_NAME_DATA.get("KENSHI_NAME_POOL", [])
NAME_AFFIXES = _NAME_DATA.get("Affixes", [])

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

# ============================================================================
# UNIFIED ROLE DETECTION TOKENS (consolidated from all sources)
# ============================================================================

ROLE_TOKENS = {
    "leader": frozenset(
        [
            "emperor",
            "phoenix",
            "queen",
            "king",
            "lord",
            "lady",
            "noble",
            "commander",
            "captain",
            "general",
            "inquisitor",
            "paladin",
            "priest",
            "boss",
            "leader",
            "warden",
            "chief",
            "archon",
            "head",
            "high paladin",
        ]
    ),
    "guard": frozenset(
        [
            "guard",
            "sentinel",
            "watch",
            "patrol",
            "militia",
            "soldier",
            "trooper",
            "samurai",
            "police",
            "high paladin",
            "hundred guardians",
            "shek warrior",
            "shek scout",
            "kamikaze",
            "officer",
        ]
    ),
    "trader": frozenset(
        [
            "trader",
            "merchant",
            "shopkeeper",
            "vendor",
            "seller",
            "dealer",
            "market",
            "caravan",
            "smuggler",
            "guild",
            "quartermaster",
        ]
    ),
    "barkeep": frozenset(
        [
            "barkeep",
            "bartender",
            "barman",
            "tender",
            "pub",
            "innkeeper",
            "host",
            "bar keep",
            "bar-keep",
            "tavern",
        ]
    ),
    "medic": frozenset(["medic", "doctor", "surgeon"]),
    "specialist": frozenset(["tech hunter", "machinist", "scholar", "engineer", "samurai"]),
    "labor": frozenset(
        [
            "slave",
            "worker",
            "laborer",
            "peasant",
            "serf",
            "drone",
            "convict",
            "servant",
            "labor",
            "farmer",
        ]
    ),
    "combat": frozenset(
        [
            "guard",
            "soldier",
            "captain",
            "mercenary",
            "hunter",
            "scout",
            "warrior",
            "fighter",
            "ranger",
            "assassin",
        ]
    ),
    "wanderer": frozenset(["hunter", "mercenary", "scout", "drifter", "wanderer"]),
}

IMPORTANT_BACKSTORY_KEYWORDS = tuple(
    {"unique", "leader", "leaders", "leading", "commands", "commander"} | ROLE_TOKENS["leader"]
)

# ============================================================================
# MISSION SYSTEM (from mission_rules)
# ============================================================================

MISSION_GIVER_DISALLOWED_KEYWORDS = frozenset(
    [
        "bandit",
        "citizen",
        "peasant",
        "drifter",
        "wanderer",
        "vagrant",
        "slave",
        "worker",
        "farmer",
        "thug",
        "outlaw",
        "cannibal",
        "fogman",
        "animal",
    ]
)

MISSION_GIVER_ALLOWED_KEYWORDS = frozenset(
    ROLE_TOKENS["guard"]
    | ROLE_TOKENS["trader"]
    | ROLE_TOKENS["barkeep"]
    | ROLE_TOKENS["medic"]
    | ROLE_TOKENS["leader"]
)

MISSION_TYPES = frozenset(["delivery", "purchase_order", "information", "elimination", "rescue"])

MISSION_TRIGGER_ACTIONS = frozenset(
    [
        "GRANT_MISSION",
        "UPDATE_MISSION",
    ]
)

# ============================================================================
# RELATIONS & THRESHOLDS (from context_render)
# ============================================================================

FACTION_RELATION_THRESHOLDS = {
    "allied": 50,
    "friendly": 0,
    "neutral": 0,
    "unfriendly": -30,
    "hostile": -30,
}

PERSONAL_RELATION_THRESHOLDS = {
    "warm": 60,
    "cooperative": 20,
    "guarded": -10,
    "cold": -40,
    "hostile": -40,
}

# ============================================================================
# RAW NPC STATS (confirmed from /context payloads)
# ============================================================================

SUPPORTED_NPC_STATS = (
    "strength",
    "dexterity",
    "toughness",
    "perception",
    "melee_attack",
    "melee_defence",
    "athletics",
)

# ============================================================================
# EVENT SYSTEM (from event_service, world_state)
# ============================================================================

EVENT_CONFIG = {
    "max_history": 500,
    "max_state_log": 2000,
    "max_throttle_entries": 1000,
    "throttle_seconds": 30,
    "min_events_for_synthesis": 5,
    "min_rumor_length": 10,
    "ignored_event_types": frozenset(["looting"]),
}

EVENT_TYPES = frozenset(["combat", "death", "imprisonment", "looting", "rumor", "banter", "chat"])

EVENT_KEYWORDS = {
    "dead": (
        "died",
        "was killed",
        "was slain",
        "was executed",
        "murdered",
        "dead",
        "death",
        "killing",
    ),
    "imprisoned": (
        "imprison",
        "captured",
        "arrested",
        "jailed",
        "prison",
        "captive",
        "detained",
        "cell",
        "cage",
        "imprisonment",
    ),
    "enslaved": (
        "enslav",
        "slavery",
        "slave",
        "shackled",
        "bondage",
        "forced into slavery",
    ),
    "missing": ("missing", "disappeared", "fled", "flee", "escaped"),
    "unconscious": ("unconscious", "knocked out", "incapacitated", "knocked unconscious"),
}

EVENT_STATE_RULES = [
    ("dead", EVENT_KEYWORDS["dead"]),
    ("unconscious", EVENT_KEYWORDS["unconscious"]),
    ("imprisoned", EVENT_KEYWORDS["imprisoned"]),
    ("enslaved", EVENT_KEYWORDS["enslaved"]),
]

STATE_NOTE_TEMPLATES = {
    "dead": "{name}{faction} is recorded as dead.",
    "missing": "{name}{faction} is recorded as missing.",
    "unconscious": "{name}{faction} is currently unconscious.",
    "imprisoned": "{name}{faction} is currently imprisoned.",
    "enslaved": "{name}{faction} is currently enslaved.",
    "escaped-slave": "{name}{faction} is an escaped slave.",
    "observed": "{name}{faction} was recently observed.",
}

# ============================================================================
# AMBIENT SYSTEM (from ambient_service)
# ============================================================================

AMBIENT_EVENT_TYPES = frozenset(["BANTER", "CHAT"])

# ============================================================================
# PROMPT SYSTEM (from prompt_service)
# ============================================================================

PROMPT_MODES = frozenset(["talk", "whisper", "yell"])

MODE_CONFIG = {
    "talk": {"include_concealed": True, "compact": True, "max_sentences": 3},
    "whisper": {"include_concealed": True, "compact": True, "max_sentences": 2},
    "yell": {"include_concealed": False, "compact": False, "max_sentences": 10},
}

# ============================================================================
# PROFILE SYSTEM (from profile_persistence, profile_identity)
# ============================================================================

PROFILE_FIELDS = {
    "REQUIRED": ["Name", "Race", "Faction", "Job"],
    "KNOWLEDGE": [
        "Knowledge",
        "CommonKnowledge",
        "RegionalKnowledge",
        "FactionKnowledge",
        "RoleKnowledge",
        "HiddenKnowledge",
    ],
    "METADATA": ["ConversationHistory", "MemorySummary", "Relation", "ProfileTier"],
    "RESERVED": ["ConversationHistory", "MemorySummary", "_profile_source"],
}

PROFILE_SOURCES = frozenset(["fallback", "llm", "deterministic"])

PROFILE_GENERATION_FLAGS = frozenset(["NeedsProfileGeneration"])

NONE_VALUE = "None"

UNKNOWN = "Unknown"

# ============================================================================
# STATE & LIFECYCLE (from world_state, context_render)
# ============================================================================

LIFECYCLE_STATES = frozenset(["alive", "dead", "missing", "imprisoned", "enslaved", "unconscious"])

WORLD_STATE_BLOCKED_LIFECYCLES = frozenset(["dead", "missing", "imprisoned", "enslaved"])

STATE_LABELS = {
    "imprisoned": "CRITICAL: {npc_name} is currently IMPRISONED. "
    "They are locked up and cannot move freely. "
    "They should speak with desperation, resignation, or defiance.",
    "enslaved": "CRITICAL: {npc_name} is ENSLAVED and wearing shackles. "
    "They are bound to a master. They should speak with fear, exhaustion, or suppressed rage.",
    "escaped-slave": "CRITICAL: {npc_name} is an ESCAPED SLAVE - no longer chained but hunted. "
    "They should be paranoid, guarded, and desperate.",
    "unconscious": "CRITICAL: {npc_name} is UNCONSCIOUS and cannot speak.",
    "dead": "CRITICAL: {npc_name} is DEAD.",
}

# ============================================================================
# MEMORY & HISTORY LIMITS (from context_render, prompt_service)
# ============================================================================

MEMORY_LIMITS = {
    "max_history_points": 6,
    "max_conversation_lines": 20,
    "max_memory_summary_chars": 1000,
    "max_conversation_history": 250,
}

# ============================================================================
# DISTANCE & RADIUS CONFIG (extends CHAT_CONFIG)
# ============================================================================

DISTANCE_CONFIG = {
    "safe_handoff_distance": 10.0,
    "ambient_range": 100,
    "talk_radius": 100,
    "yell_radius": 200,
    "immediate_handoff_threshold": 2.5,
    "close_handoff_threshold": 6.0,
}

# ============================================================================
# LORE & FACTION SYSTEM (from lore_knowledge_service)
# ============================================================================


def _normalize_faction_label(text: str) -> str:
    return str(text or "").lower().replace("the ", "").strip().replace("'", "")


FACTION_DISPLAY_MAP = {
    "holy_nation": "The Holy Nation",
    "united_cities": "United Cities",
    "traders_guild": "Traders Guild",
    "shek_kingdom": "Shek Kingdom",
    "hive": "Hive",
    "skeletons": "Skeletons",
    "flotsam_ninjas": "Flotsam Ninjas",
    "southern_hive": "Southern Hive",
}

FACTION_KEY_MAP = {
    _normalize_faction_label(display): json_key for json_key, display in FACTION_DISPLAY_MAP.items()
}

FACTION_OPPOSITION_MAP = {
    "holy_nation": ["skeletons", "hive", "shek_kingdom", "flotsam_ninjas"],
    "united_cities": ["holy_nation", "bandits", "rebels"],
    "shek_kingdom": ["holy_nation"],
    "hive": ["holy_nation", "southern_hive"],
    "skeletons": ["holy_nation"],
    "traders_guild": ["bandits", "raiders"],
}

FACTION_OPPOSITION_MAP_DISPLAY = {
    "holy nation": ["United Cities", "Shek Kingdom", "The Hive", "Flotsam Ninjas"],
    "united cities": ["Holy Nation", "Dust Bandits", "Red Sabre"],
    "shek kingdom": ["Holy Nation"],
    "hive": ["Holy Nation"],
    "skeletons": ["Holy Nation"],
    "traders guild": ["Dust Bandits", "Stone Rats"],
}

# ============================================================================
# CONTEXT RENDER OPTIONS (from context_render)
# ============================================================================

CONTEXT_RENDER_OPTIONS = {
    "talk": {
        "include_stats": False,
        "include_memories": True,
        "include_inventory": False,
        "include_nearby": False,
        "inventory_limit": 12,
        "nearby_limit": 8,
        "skill_limit": 0,
    },
    "whisper": {
        "include_stats": False,
        "include_memories": True,
        "include_inventory": False,
        "include_nearby": False,
        "inventory_limit": 12,
        "nearby_limit": 8,
        "skill_limit": 0,
    },
    "yell": {
        "include_stats": False,
        "include_memories": True,
        "include_inventory": False,
        "include_nearby": True,
        "inventory_limit": 12,
        "nearby_limit": 3,
        "skill_limit": 0,
    },
    "default": {
        "include_stats": True,
        "include_memories": True,
        "include_inventory": True,
        "include_nearby": True,
        "inventory_limit": 12,
        "nearby_limit": 8,
        "skill_limit": 12,
    },
}
