import os
from functools import lru_cache

from config import DATA_DIR
from services.file_service import read_json_file

FACTIONS_PATH = os.path.join(DATA_DIR, "factions.json")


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
        leader_part = f" (Led by {meta['Leader']})" if meta.get("Leader") else ""
        return f"{clean_name}{leader_part}: {meta['Desc']}"

    return f"{faction_name}: A minor or specialized group in the wasteland."
