import os
import threading
from copy import deepcopy

from config import MISSION_ITEMS_PATH
from services.domain_records import normalize_mission_state
from services.file_service import read_json_file, write_json_file

MISSION_STATE_VERSION = 1
DEFAULT_MISSION_STATE = {"version": MISSION_STATE_VERSION, "missions": []}
DEFAULT_MISSION_ITEMS = {
    "version": 1,
    "item_families": {},
    "categories": {},
    "supply_buckets": {},
    "item_values": {},
}
_MISSION_ITEMS_CACHE = None
_MISSION_ITEMS_LOCK = threading.Lock()


def get_missions_path(campaign_dir):
    return os.path.join(campaign_dir, "missions.json")


def ensure_mission_files(campaign_dir):
    os.makedirs(campaign_dir, exist_ok=True)
    path = get_missions_path(campaign_dir)
    if not os.path.exists(path):
        write_json_file(
            path,
            DEFAULT_MISSION_STATE,
            indent=2,
            ensure_ascii=False,
            log_label=os.path.basename(path),
        )


def _load_json_file(path, default):
    if not os.path.exists(path):
        return deepcopy(default)
    data = read_json_file(path, default=None, log_label=os.path.basename(path))
    if isinstance(data, dict):
        merged = deepcopy(default)
        merged.update(data)
        return merged
    return deepcopy(default)


def _save_json_file(path, data):
    write_json_file(path, data, indent=2, ensure_ascii=False, log_label=os.path.basename(path))


def load_mission_items():
    global _MISSION_ITEMS_CACHE
    if _MISSION_ITEMS_CACHE is not None:
        return _MISSION_ITEMS_CACHE

    with _MISSION_ITEMS_LOCK:
        if _MISSION_ITEMS_CACHE is not None:
            return _MISSION_ITEMS_CACHE
        _MISSION_ITEMS_CACHE = _load_json_file(MISSION_ITEMS_PATH, DEFAULT_MISSION_ITEMS)
    return _MISSION_ITEMS_CACHE


def load_mission_state(get_campaign_dir):
    campaign_dir = get_campaign_dir()
    ensure_mission_files(campaign_dir)
    return normalize_mission_state(
        _load_json_file(get_missions_path(campaign_dir), DEFAULT_MISSION_STATE)
    )


def save_mission_state(get_campaign_dir, state):
    campaign_dir = get_campaign_dir()
    ensure_mission_files(campaign_dir)
    _save_json_file(get_missions_path(campaign_dir), normalize_mission_state(state))
