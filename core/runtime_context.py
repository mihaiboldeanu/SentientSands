import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count

from config import ANIMAL_RACES, CANON_CHARACTERS_PATH
from core.initialization import ensure_campaign_seeded as ensure_campaign_seeded_core
from core.initialization import init_server_state as init_server_state_core
from core.initialization import load_campaign_config as load_campaign_config_core
from core.initialization import load_configs as load_configs_core
from core.initialization import migrate_to_campaigns as migrate_to_campaigns_core
from core.initialization import refresh_world_index as refresh_world_index_core
from services.event_service import (
    generate_global_narrative_thread as generate_global_narrative_thread_service,
)
from services.event_service import record_event_to_history as record_event_to_history_service
from services.event_service import save_campaign_history as save_campaign_history_service
from services.faction_service import get_faction_info
from services.file_service import load_canon_characters as load_canon_characters_file
from services.lore_geography_service import load_geography_data
from services.mission_rules import cancel_mission as cancel_mission_service
from services.mission_rules import create_mission as create_mission_service
from services.mission_rules import format_mission_brief as format_mission_brief_service
from services.mission_rules import get_active_mission_for_npc as get_active_mission_for_npc_service
from services.mission_rules import list_missions as list_missions_service
from services.mission_rules import (
    maybe_create_mission_from_request as maybe_create_mission_from_request_service,
)
from services.mission_runtime_action_service import (
    apply_mission_actions as apply_mission_actions_service,
)
from services.mission_runtime_action_service import (
    apply_mission_personal_relation as apply_mission_personal_relation_service,
)
from services.mission_runtime_action_service import (
    reconcile_pending_mission_transfers as reconcile_pending_mission_transfers_service,
)
from services.profile_access_service import (
    generate_character_profile as generate_character_profile_service,
)
from services.profile_access_service import get_character_data as get_character_data_service
from services.profile_persistence_service import save_character_data as save_character_data_service
from services.profile_persistence_service import should_save_profile as should_save_profile_service
from services.prompt_context_service import (
    load_prompt_component as load_prompt_component_service,
)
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
    CURRENT_MODEL_KEY: str = ""
    ACTIVE_CAMPAIGN: str = "Default"
    CHARACTERS_DIR: str = ""
    EVENT_HISTORY: list = field(default_factory=list)
    PROFILES_IN_PROGRESS: set = field(default_factory=set)
    LIVE_CONTEXTS: dict = field(default_factory=dict)
    PLAYER_CONTEXT: dict = field(default_factory=dict)
    LAST_NPC_NAME: str = None
    EVENT_THROTTLE: dict = field(default_factory=dict)
    LAST_STATE_LOG: dict = field(default_factory=dict)
    SYNTHESIS_STATUS: dict = field(default_factory=lambda: {"elapsed": 0, "interval": 60})
    GLOBAL_EVENT_COUNTER: int = 0
    WORLD_INDEX: dict = field(default_factory=dict)
    CANON_CHARACTERS: dict = field(default_factory=dict)
    GEOGRAPHY_DATA: dict = field(default_factory=dict)
    WORLD_STATE: dict = field(default_factory=dict)
    PROMPT_COMPONENT_CACHE: dict = field(default_factory=dict)


STATE_FIELD_NAMES = frozenset(RuntimeState.__dataclass_fields__.keys())


class ServerRuntime:
    def __init__(
        self,
        llm_service,
        default_settings,
        kenshi_server_dir,
        dependencies,
    ):
        self.llm_service = llm_service
        self.dependencies = dependencies
        self.state = RuntimeState(
            CURRENT_MODEL_KEY=default_settings["current_model"],
            ACTIVE_CAMPAIGN=default_settings["current_campaign"],
            CHARACTERS_DIR=os.path.join(kenshi_server_dir, "characters"),
            CANON_CHARACTERS=load_canon_characters_file(CANON_CHARACTERS_PATH),
            GEOGRAPHY_DATA=load_geography_data(),
        )
        self.LLM_DEBUG_LOG = os.path.join(kenshi_server_dir, "logs", "llm_debug.log")
        self.PROGRESS_LOCK = threading.Lock()
        self.THROTTLE_LOCK = threading.Lock()
        self.STATE_LOCK = threading.Lock()
        self.PROMPT_CACHE_LOCK = threading.Lock()
        self.REQUEST_ID_LOCK = threading.Lock()
        self.REQUEST_ID_COUNTER = count(1)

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

    def __getattr__(self, name):
        state = self.__dict__.get("state")
        if state is not None and name in STATE_FIELD_NAMES:
            return getattr(state, name)
        raise AttributeError(f"{self.__class__.__name__!s} has no attribute {name!r}")

    def __setattr__(self, name, value):
        state = self.__dict__.get("state")
        if state is not None and name in STATE_FIELD_NAMES:
            setattr(state, name, value)
            return
        object.__setattr__(self, name, value)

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

    def migrate_to_campaigns(self):
        migrate_to_campaigns_core(self)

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

    def list_missions(self, status=None):
        return list_missions_service(self.get_campaign_dir, status=status)

    def get_active_mission_for_npc(self, giver_name):
        return get_active_mission_for_npc_service(self.get_campaign_dir, giver_name)

    def format_mission_brief(self, mission, heading="CURRENT MISSION STATE"):
        return format_mission_brief_service(mission, heading=heading)

    def create_mission(self, giver_name, giver_profile, **kwargs):
        return create_mission_service(
            self.get_campaign_dir,
            giver_name,
            giver_profile,
            player_context=self.PLAYER_CONTEXT,
            canon_characters=self.CANON_CHARACTERS,
            world_state=self.WORLD_STATE,
            **kwargs,
        )

    def maybe_create_mission_from_request(
        self, giver_name, giver_profile, player_message, **kwargs
    ):
        return maybe_create_mission_from_request_service(
            self.get_campaign_dir,
            giver_name,
            giver_profile,
            player_message,
            player_context=self.PLAYER_CONTEXT,
            canon_characters=self.CANON_CHARACTERS,
            world_state=self.WORLD_STATE,
            **kwargs,
        )

    def cancel_mission(self, mission_id, reason="cancelled"):
        return cancel_mission_service(self.get_campaign_dir, mission_id, reason=reason)

    def apply_mission_personal_relation(self, giver_name, giver_storage_id, delta, _mission=None):
        return apply_mission_personal_relation_service(
            self.get_character_data,
            self.save_character_data,
            self.LIVE_CONTEXTS,
            giver_name,
            giver_storage_id,
            delta,
            self.GENERIC_CONFIG,
            _mission,
        )

    def reconcile_pending_mission_transfers(self):
        return reconcile_pending_mission_transfers_service(
            self.get_campaign_dir,
            self.PLAYER_CONTEXT,
            live_contexts=self.LIVE_CONTEXTS,
            canon_characters=self.CANON_CHARACTERS,
            apply_personal_relation_fn=self.apply_mission_personal_relation,
        )

    def update_world_index(self):
        self.WORLD_INDEX = refresh_world_index_core(self)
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

    def is_future_timestamp(self, line, cur_day, cur_hour, cur_minute):
        match = re.search(r"\[Day (\d+)(?:, (\d+):(\d+))?\]", line)
        if not match:
            return False
        day = int(match.group(1))
        hour = int(match.group(2)) if match.group(2) else 0
        minute = int(match.group(3)) if match.group(3) else 0
        if day > cur_day:
            return True
        if day < cur_day:
            return False
        if hour > cur_hour:
            return True
        if hour < cur_hour:
            return False
        return minute > cur_minute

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
        return self.llm_service.call_llm(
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
            debug_log=self.LLM_DEBUG_LOG,
            existing_profile=existing_profile,
            request_id=request_id,
        )

    def get_character_data(
        self, name, context="", char_id=None, skip_generate=False, request_id=None
    ):
        return get_character_data_service(
            name,
            context,
            char_id,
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
            self.load_prompt_component,
            request_id=request_id,
        )

    def should_save_profile(self, name, storage_id, data):
        return should_save_profile_service(name, storage_id, data)

    def save_character_data(self, storage_id, data):
        save_character_data_service(
            self.CHARACTERS_DIR, storage_id, data, debug_log=self.LLM_DEBUG_LOG
        )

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
        self.GLOBAL_EVENT_COUNTER = record_event_to_history_service(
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
            self.GLOBAL_EVENT_COUNTER,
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
        classification = classify_world_observation_service(
            self.WORLD_STATE,
            etype,
            actor,
            target,
            msg,
            actor_faction=actor_faction,
            target_faction=target_faction,
        )
        if classification.get("applied") and record_world_observation_service(
            self.WORLD_STATE,
            etype,
            actor,
            target,
            msg,
            actor_faction=actor_faction,
            target_faction=target_faction,
        ):
            self.save_world_state()
        return classification

    def generate_global_narrative_thread(self, request_id=None):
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
        )

    def switch_campaign(self, name):
        campaign_dir = os.path.join(self.CAMPAIGNS_DIR, name)
        if os.path.exists(campaign_dir):
            self.ACTIVE_CAMPAIGN = name
            self.PROMPT_COMPONENT_CACHE.clear()
            self.save_settings({"current_campaign": name})
            self.LIVE_CONTEXTS.clear()
            self.EVENT_HISTORY = []
            self.load_campaign_config()
            self.WORLD_INDEX = refresh_world_index_core(self)
            self.load_world_state()
            self.reconcile_world_state()
            return True
        return False
