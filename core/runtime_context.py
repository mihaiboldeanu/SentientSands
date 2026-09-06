import logging
import os
import threading
from collections.abc import Callable
from copy import copy, deepcopy
from dataclasses import dataclass, field
from itertools import count

from config import ANIMAL_RACES, CANON_CHARACTERS_PATH
from core.background_tasks import BackgroundWork
from core.initialization import ensure_campaign_seeded as ensure_campaign_seeded_core
from core.initialization import init_server_state as init_server_state_core
from core.initialization import load_campaign_config as load_campaign_config_core
from core.initialization import load_configs as load_configs_core
from core.initialization import update_world_index as update_world_index_core
from services.chat_history_service import maybe_rollup_character_memory
from services.event_service import (
    generate_global_narrative_thread as generate_global_narrative_thread_service,
)
from services.event_service import record_event_to_history as record_event_to_history_service
from services.event_service import save_campaign_history as save_campaign_history_service
from services.file_service import FILE_IO_LOCK, read_json_file
from services.file_service import load_canon_characters as load_canon_characters_file
from services.live_context_service import lookup_live_context
from services.mission_service import format_mission_brief as format_mission_brief_service
from services.mission_service import (
    get_active_mission_for_npc as get_active_mission_for_npc_service,
)
from services.mission_service_actions import apply_mission_actions as apply_mission_actions_service
from services.profile_generation_service import (
    generate_character_profile as generate_character_profile_service,
)
from services.profile_generation_service import get_character_data as get_character_data_service
from services.profile_generation_service import (
    profile_needs_direct_generation,
)
from services.profile_store import save_character_data as save_character_data_service
from services.profile_store import should_save_profile as should_save_profile_service
from services.prompt_service import load_prompt_component as load_prompt_component_service
from services.utils import build_profile_path
from services.world_places import get_faction_info, load_geography_data
from services.world_state_service import (
    classify_world_observation as classify_world_observation_service,
)
from services.world_state_service import (
    load_world_state as load_world_state_service,
)
from services.world_state_service import (
    reconcile_world_state as reconcile_world_state_service,
)
from services.world_state_service import (
    record_world_observation as record_world_observation_service,
)
from services.world_state_service import (
    save_world_state as save_world_state_service,
)


@dataclass
class RuntimeDependencies:
    CAMPAIGNS_DIR: str
    KENSHI_MOD_DIR: str
    TEMPLATES_DIR: str
    push_generic_names_to_dll_service: Callable
    send_to_pipe: Callable
    save_settings_raw: Callable
    get_config_radii: Callable
    load_settings: Callable
    save_settings: Callable
    debug_logger: object = None


@dataclass
class RuntimeState:
    MODELS_CONFIG: dict = field(default_factory=dict)
    PROVIDERS_CONFIG: dict = field(default_factory=dict)
    NAMES_CONFIG: dict = field(default_factory=dict)
    GENERIC_CONFIG: dict = field(default_factory=dict)
    LOCALIZATION_CONFIG: dict = field(default_factory=dict)
    CAMPAIGN_REVISIONS: dict = field(default_factory=dict)
    CURRENT_MODEL_KEY: str = ""
    ACTIVE_CAMPAIGN: str = "Default"
    CHARACTERS_DIR: str = ""
    EVENT_HISTORY: list = field(default_factory=list)
    PROFILES_IN_PROGRESS: dict = field(default_factory=dict)
    LIVE_CONTEXTS: dict = field(default_factory=dict)
    PLAYER_CONTEXT: dict = field(default_factory=dict)
    LAST_NPC_NAME: str = None
    EVENT_THROTTLE: dict = field(default_factory=dict)
    LAST_STATE_LOG: dict = field(default_factory=dict)
    SYNTHESIS_STATUS: dict = field(default_factory=lambda: {"elapsed": 0, "interval": 60})
    WORLD_INDEX: dict = field(default_factory=dict)
    CANON_CHARACTERS: dict = field(default_factory=dict)
    GEOGRAPHY_DATA: dict = field(default_factory=dict)
    WORLD_STATE: dict = field(default_factory=dict)
    PROMPT_COMPONENT_CACHE: dict = field(default_factory=dict)


class ServerRuntime(RuntimeState):
    def __init__(
        self,
        llm_service,
        default_settings,
        kenshi_server_dir,
        dependencies,
    ):
        self.llm_service = llm_service
        self.dependencies = dependencies
        super().__init__(
            CURRENT_MODEL_KEY=default_settings["current_model"],
            ACTIVE_CAMPAIGN=default_settings["current_campaign"],
            CHARACTERS_DIR=os.path.join(kenshi_server_dir, "characters"),
            CANON_CHARACTERS=load_canon_characters_file(CANON_CHARACTERS_PATH),
            GEOGRAPHY_DATA=load_geography_data(),
        )
        self.background = BackgroundWork()
        self.PROGRESS_LOCK = threading.Lock()
        self.THROTTLE_LOCK = threading.Lock()
        # State and save transactions share a lock; mission callbacks cannot invert them.
        self.STATE_LOCK = FILE_IO_LOCK
        self.PROMPT_CACHE_LOCK = FILE_IO_LOCK
        self.REQUEST_ID_LOCK = threading.Lock()
        self.REQUEST_ID_COUNTER = count(1)

        # Interactions index for fast conversation history lookup
        self.INTERACTIONS_INDEX = set()

        # Expose immutable config and service dependencies directly so route code
        # can keep using the same names without depending on module globals.
        self.ANIMAL_RACES = ANIMAL_RACES
        self.CAMPAIGNS_DIR = dependencies.CAMPAIGNS_DIR
        self.KENSHI_MOD_DIR = dependencies.KENSHI_MOD_DIR
        self.KENSHI_SERVER_DIR = kenshi_server_dir
        self.TEMPLATES_DIR = dependencies.TEMPLATES_DIR
        self.push_generic_names_to_dll_service = dependencies.push_generic_names_to_dll_service
        self.send_to_pipe = dependencies.send_to_pipe
        self._save_settings_raw = dependencies.save_settings_raw
        self.get_config_radii = dependencies.get_config_radii
        self.load_settings = dependencies.load_settings
        self.save_settings = dependencies.save_settings
        self.get_faction_info = get_faction_info
        self.debug_logger = dependencies.debug_logger or logging.getLogger("kenshi_debug")

    def load_configs(self):
        load_configs_core(self)

    def new_request_id(self, prefix="req"):
        with self.REQUEST_ID_LOCK:
            return f"{prefix}-{next(self.REQUEST_ID_COUNTER):05d}"

    def get_campaign_dir(self):
        if not os.path.exists(self.CAMPAIGNS_DIR):
            os.makedirs(self.CAMPAIGNS_DIR)
            logging.info(f"Created base campaigns directory: {self.CAMPAIGNS_DIR}")

        campaign_dir = os.path.join(self.CAMPAIGNS_DIR, self.ACTIVE_CAMPAIGN)
        if not os.path.exists(campaign_dir):
            os.makedirs(campaign_dir)
            logging.info(f"Created campaign directory: {campaign_dir}")
            self.ensure_campaign_seeded(campaign_dir)
        return campaign_dir

    def ensure_campaign_seeded(self, campaign_dir):
        ensure_campaign_seeded_core(self, campaign_dir)

    def load_campaign_config(self):
        load_campaign_config_core(self)

    def get_current_time_prefix(self):
        if self.PLAYER_CONTEXT:
            day = self.PLAYER_CONTEXT.get("day", 0)
            hour = int(self.PLAYER_CONTEXT.get("hour", 0))
            minute = int(self.PLAYER_CONTEXT.get("minute", 0))
            return f"[Day {day}, {hour:02d}:{minute:02d}] "
        return ""

    def generate_relation_bar(self, relation):
        try:
            relation = int(relation)
        except Exception:
            relation = 0

        pos = int((relation + 100) / 10)
        pos = max(0, min(20, pos))
        bar = list("---------------------")
        bar[pos] = "X"
        bar_str = "".join(bar)

        label = "NEUTRAL"
        if relation <= -90:
            label = "ARCH-ENEMY"
        elif relation <= -60:
            label = "HOSTILE"
        elif relation <= -25:
            label = "UNFRIENDLY"
        elif relation >= 90:
            label = "SOUL-MATE"
        elif relation >= 60:
            label = "ALLIED"
        elif relation >= 25:
            label = "FRIENDLY"

        return f"RELATION: [{label}] [{bar_str}] ({relation:+} pts)"

    def get_active_mission_for_npc(self, giver_name):
        ctx = lookup_live_context(self.LIVE_CONTEXTS, giver_name)
        return get_active_mission_for_npc_service(self.get_campaign_dir, giver_name, ctx.get("id"))

    def format_mission_brief(self, mission, heading="CURRENT MISSION STATE"):
        return format_mission_brief_service(mission, heading=heading)

    def update_world_index(self):
        self.WORLD_INDEX = update_world_index_core()
        return self.WORLD_INDEX

    def apply_mission_actions(
        self, primary_npc, primary_data, actions, player_message=None, request_id=None
    ):
        return apply_mission_actions_service(
            self.get_campaign_dir,
            primary_npc,
            primary_data,
            actions,
            self.PLAYER_CONTEXT,
            player_message=player_message,
            canon_characters=self.CANON_CHARACTERS,
            record_event_fn=self.record_event_to_history,
            get_current_time_prefix=self.get_current_time_prefix,
            live_contexts=self.LIVE_CONTEXTS,
            request_id=request_id,
        )

    def init_server_state(self):
        init_server_state_core(self)

    def load_prompt_component(self, filename, default_text=""):
        with self.PROMPT_CACHE_LOCK:
            campaign_path = os.path.join(self.get_campaign_dir(), filename)
            template_path = os.path.join(self.TEMPLATES_DIR, filename)
            campaign_mtime = (
                os.path.getmtime(campaign_path) if os.path.exists(campaign_path) else None
            )
            template_mtime = (
                os.path.getmtime(template_path) if os.path.exists(template_path) else None
            )
            cache_key = (self.ACTIVE_CAMPAIGN, filename, str(default_text))
            cached = self.PROMPT_COMPONENT_CACHE.get(cache_key)
            if (
                cached
                and cached.get("campaign_mtime") == campaign_mtime
                and cached.get("template_mtime") == template_mtime
            ):
                return cached.get("content", default_text)

            content = load_prompt_component_service(
                filename,
                default_text,
                self.get_campaign_dir,
                self.ACTIVE_CAMPAIGN,
                self.TEMPLATES_DIR,
            )
            self.PROMPT_COMPONENT_CACHE[cache_key] = {
                "campaign_mtime": campaign_mtime,
                "template_mtime": template_mtime,
                "content": content,
            }
            return content

    def call_llm(
        self,
        messages,
        *,
        request_type="npc_chat",
        max_tokens=None,
        temperature=None,
        top_p=None,
        top_k=None,
        enable_thinking=None,
    ):
        self.check_revision()
        result = self.llm_service.call_llm(
            messages,
            self.CURRENT_MODEL_KEY,
            self.MODELS_CONFIG,
            self.PROVIDERS_CONFIG,
            request_type=request_type,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            enable_thinking=enable_thinking,
        )

        self.check_revision()
        return result

    def generate_character_profile(self, name, context="", existing_profile=None, request_id=None):
        return generate_character_profile_service(
            name,
            context,
            self.LIVE_CONTEXTS,
            self.CANON_CHARACTERS,
            self.PLAYER_CONTEXT,
            self.load_prompt_component,
            self.load_settings,
            self.call_llm,
            self.get_faction_info,
            self.GENERIC_CONFIG,
            existing_profile=existing_profile,
            request_id=request_id,
        )

    def snapshot(self):
        """Capture a campaign for work that may finish after the player switches saves."""
        with self.STATE_LOCK:
            snapshot = copy(self)
            # Campaign collections stay shared until switch_campaign replaces them.
            # Only the request's player location/time needs a stable copy.
            snapshot.PLAYER_CONTEXT = deepcopy(self.PLAYER_CONTEXT)
            snapshot._campaign_revision = getattr(
                self, "_campaign_revision", self.CAMPAIGN_REVISIONS.get(self.ACTIVE_CAMPAIGN, 0)
            )
            return snapshot

    def check_revision(self):
        current = self.CAMPAIGN_REVISIONS.get(self.ACTIVE_CAMPAIGN, 0)
        if getattr(self, "_campaign_revision", current) != current:
            raise ValueError("Campaign was rewound; discard this request and retry")

    def get_character_data(self, name, context="", id=None, skip_generate=False, request_id=None):
        owner = self.snapshot()
        data = owner._load_character(name, context, id, True, request_id)
        if not skip_generate and profile_needs_direct_generation(data):
            owner.background.submit(
                (owner.ACTIVE_CAMPAIGN, "profile", data["ID"]),
                lambda: owner._load_character(name, context, data["ID"], False, request_id),
            )
        return data

    def _load_character(self, name, context, id, skip_generate, request_id):
        self.check_revision()
        return get_character_data_service(
            name,
            context,
            id,
            skip_generate,
            self.CANON_CHARACTERS,
            self.LIVE_CONTEXTS,
            self.CHARACTERS_DIR,
            self.PROGRESS_LOCK,
            self.PROFILES_IN_PROGRESS,
            self.WORLD_INDEX,
            self.generate_character_profile,
            self.save_character_data,
            self.should_save_profile,
            request_id=request_id,
            generic_config=self.GENERIC_CONFIG,
        )

    def schedule_memory(self, name, storage_id, request_id=None):
        owner = self.snapshot()

        def summarize():
            owner.check_revision()
            path = build_profile_path(owner.CHARACTERS_DIR, storage_id)
            data = read_json_file(path, default={})
            history = list(data.get("ConversationHistory", []))
            if not maybe_rollup_character_memory(owner, name, data, request_id=request_id):
                return
            with FILE_IO_LOCK:
                owner.check_revision()
                latest = read_json_file(path, default={})
                # If history was trimmed or culled during inference, try again next turn.
                if latest.get("ConversationHistory", [])[: len(history)] != history:
                    return
                latest["memories"] = data["memories"]
                owner.save_character_data(storage_id, latest)
                from config import MEMORY_CONFIG

                remaining = len(latest.get("ConversationHistory", [])) - int(
                    latest["memories"].get("summary_cursor", 0)
                )
                if (
                    remaining
                    >= MEMORY_CONFIG["summary_tail_lines"] + MEMORY_CONFIG["summary_chunk_lines"]
                ):
                    return summarize

        return self.background.submit((owner.ACTIVE_CAMPAIGN, "memory", storage_id), summarize)

    def should_save_profile(self, name, storage_id, data):
        return should_save_profile_service(name, data)

    def save_character_data(self, storage_id, data, mode=None):
        self.check_revision()
        save_character_data_service(self.CHARACTERS_DIR, storage_id, data)
        # Update interactions index (for fast conversation history lookup)
        # Only add to index for direct conversations (talk/whisper), not yelling or overheard
        if data.get("ConversationHistory") and mode in ("talk", "whisper"):
            self.INTERACTIONS_INDEX.add(storage_id)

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
        with self.STATE_LOCK:
            self.check_revision()
            record_event_to_history_service(
                etype,
                actor,
                target,
                msg,
                actor_faction,
                target_faction,
                self.PLAYER_CONTEXT,
                self.EVENT_HISTORY,
                self.EVENT_THROTTLE,
                self.LAST_STATE_LOG,
                self.STATE_LOCK,
                self.THROTTLE_LOCK,
                self.get_current_time_prefix,
                self.get_campaign_dir,
                lambda: save_campaign_history_service(self.EVENT_HISTORY, self.get_campaign_dir),
                0,
                world_state_update_fn=self.update_world_state_from_event,
                request_id=request_id,
            )

    def load_world_state(self):
        self.WORLD_STATE = load_world_state_service(self.get_campaign_dir)
        return self.WORLD_STATE

    def save_world_state(self):
        return save_world_state_service(self.get_campaign_dir, self.WORLD_STATE)

    def reconcile_world_state(self):
        self.WORLD_STATE = reconcile_world_state_service(
            self.WORLD_STATE,
            self.CANON_CHARACTERS,
            self.LIVE_CONTEXTS,
        )
        return self.WORLD_STATE

    def update_world_state_from_event(
        self, etype, actor, target, msg, actor_faction="None", target_faction="None"
    ):
        with self.STATE_LOCK:
            self.check_revision()
            # Apply to the current persisted state, not a possibly detached
            # in-memory dict: a stale snapshot then merges its observation
            # instead of overwriting newer lifecycles (A->B->A).
            state = load_world_state_service(self.get_campaign_dir)
            classification = classify_world_observation_service(
                state,
                etype,
                actor,
                target,
                msg,
                actor_faction=actor_faction,
                target_faction=target_faction,
            )
            if classification.get("applied") and record_world_observation_service(
                state,
                etype,
                actor,
                target,
                msg,
                actor_faction=actor_faction,
                target_faction=target_faction,
            ):
                save_world_state_service(self.get_campaign_dir, state)
            self.WORLD_STATE = state
            return classification
        return classification

    def generate_global_narrative_thread(self, request_id=None):
        self = self.snapshot()
        return generate_global_narrative_thread_service(
            self.EVENT_HISTORY,
            self.PLAYER_CONTEXT,
            self.load_settings,
            self.get_campaign_dir,
            self.load_prompt_component,
            self.call_llm,
            self.get_current_time_prefix,
            self.send_to_pipe,
            request_id=request_id,
            check_revision_fn=self.check_revision,
        )

    def switch_campaign(self, name):
        if not name or os.path.basename(name) != name or name in {".", ".."}:
            return False
        campaign_dir = os.path.join(self.CAMPAIGNS_DIR, name)
        if not os.path.isdir(campaign_dir):
            return False
        with self.STATE_LOCK:
            previous = {
                key: getattr(self, key)
                for key in (
                    "ACTIVE_CAMPAIGN",
                    "CHARACTERS_DIR",
                    "PROMPT_COMPONENT_CACHE",
                    "LIVE_CONTEXTS",
                    "PLAYER_CONTEXT",
                    "EVENT_HISTORY",
                    "EVENT_THROTTLE",
                    "LAST_STATE_LOG",
                    "PROFILES_IN_PROGRESS",
                    "INTERACTIONS_INDEX",
                    "LAST_NPC_NAME",
                    "WORLD_STATE",
                    "WORLD_INDEX",
                )
            }
            try:
                self.ACTIVE_CAMPAIGN = name
                self.CHARACTERS_DIR = os.path.join(campaign_dir, "characters")
                self.PROMPT_COMPONENT_CACHE = {}
                self.LIVE_CONTEXTS = {}
                self.PLAYER_CONTEXT = {}
                self.EVENT_HISTORY = []
                self.EVENT_THROTTLE = {}
                self.LAST_STATE_LOG = {}
                self.PROFILES_IN_PROGRESS = {}
                self.INTERACTIONS_INDEX = set()
                self.LAST_NPC_NAME = None
                self.load_campaign_config()
                self.update_world_index()
                self.load_world_state()
                self.reconcile_world_state()
                self.save_settings({"current_campaign": name})
            except Exception as exc:
                # A rejected switch must leave the previous campaign usable:
                # restore everything published above instead of half-switching.
                for key, value in previous.items():
                    setattr(self, key, value)
                logging.error(
                    "CAMPAIGN: Switch to %s failed, restored %s: %s",
                    name,
                    previous["ACTIVE_CAMPAIGN"],
                    exc,
                )
                return False
        return True
