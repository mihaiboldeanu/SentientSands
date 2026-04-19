import os
from copy import deepcopy
from functools import lru_cache

from config import DATA_DIR
from services.domain_records import normalize_faction_state
from services.file_service import read_json_file, write_json_file

FACTIONS_PATH = os.path.join(DATA_DIR, "factions.json")
FACTION_STATE_FILENAME = "faction_state.json"
DEFAULT_FACTION_STATE = {"version": 1, "factions": {}}


@lru_cache(maxsize=1)
def load_faction_metadata(path=FACTIONS_PATH):
    raw = read_json_file(path, default={}, log_label="factions.json")
    return raw if isinstance(raw, dict) else {}


def get_faction_info(faction_name):
    """Return a formatted faction description string for prompts and UI."""
    if not faction_name or faction_name == "Unknown":
        return "Unknown Faction (Remnant or Drifter)"

    metadata = load_faction_metadata()
    clean_name = faction_name
    if "Player" in faction_name or faction_name == "Nameless":
        clean_name = "Nameless"

    meta = metadata.get(clean_name)
    if not meta:
        for key, value in metadata.items():
            if key.lower() in clean_name.lower() or clean_name.lower() in key.lower():
                meta = value
                break

    if meta:
        leader = meta.get("Leader")
        leader_part = f" (Led by {leader})" if leader and leader != "None" else ""
        return f"{clean_name}{leader_part}: {meta['Desc']}"

    return f"{faction_name}: A minor or specialized group in the wasteland."


def get_faction_state_path(campaign_dir):
    return os.path.join(campaign_dir, FACTION_STATE_FILENAME)


def ensure_faction_state_file(campaign_dir):
    os.makedirs(campaign_dir, exist_ok=True)
    path = get_faction_state_path(campaign_dir)
    if not os.path.exists(path):
        write_json_file(
            path,
            DEFAULT_FACTION_STATE,
            indent=2,
            ensure_ascii=False,
            log_label=os.path.basename(path),
        )


def load_faction_state(get_campaign_dir):
    campaign_dir = get_campaign_dir()
    ensure_faction_state_file(campaign_dir)
    path = get_faction_state_path(campaign_dir)
    if not os.path.exists(path):
        return normalize_faction_state(deepcopy(DEFAULT_FACTION_STATE))
    data = read_json_file(path, default=None, log_label=os.path.basename(path))
    if not isinstance(data, dict):
        return normalize_faction_state(deepcopy(DEFAULT_FACTION_STATE))
    merged = deepcopy(DEFAULT_FACTION_STATE)
    merged.update(data)
    return normalize_faction_state(merged)


def save_faction_state(get_campaign_dir, state):
    campaign_dir = get_campaign_dir()
    ensure_faction_state_file(campaign_dir)
    write_json_file(
        get_faction_state_path(campaign_dir),
        normalize_faction_state(state),
        indent=2,
        ensure_ascii=False,
        log_label=FACTION_STATE_FILENAME,
    )
