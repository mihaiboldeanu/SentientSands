import logging
import os
import re
import shutil

from config import load_runtime_configs
from services.campaign_service import build_world_index
from services.file_service import (
    read_json_file,
    write_text_file,
)


def load_configs(server):
    logging.debug("Checking configurations...")
    config_dir = os.path.join(server.KENSHI_SERVER_DIR, "config")
    loaded = load_runtime_configs(config_dir)
    server.MODELS_CONFIG = loaded["models"]
    server.PROVIDERS_CONFIG = loaded["providers"]
    server.NAMES_CONFIG = loaded["names"]
    server.GENERIC_CONFIG = loaded["generic"]
    server.LOCALIZATION_CONFIG = loaded["localization"]


def ensure_campaign_seeded(server, campaign_dir):
    characters_dir = os.path.join(campaign_dir, "characters")
    if not os.path.exists(characters_dir):
        os.makedirs(characters_dir)

    for component in ["character_bio.txt", "player_faction_description.txt"]:
        src = os.path.join(server.TEMPLATES_DIR, component)
        dst = os.path.join(campaign_dir, component)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)
            logging.info(f"CAMPAIGN: Seeded '{os.path.basename(campaign_dir)}' with {component}")

    world_events_path = os.path.join(campaign_dir, "world_events.txt")
    if not os.path.exists(world_events_path):
        write_text_file(
            world_events_path,
            "# Dynamic rumors generated for this campaign\n",
            log_label="world_events.txt",
        )
    from services.mission_data import ensure_mission_files
    from services.world_places import ensure_faction_state_file

    ensure_mission_files(campaign_dir)
    ensure_faction_state_file(campaign_dir)


def load_campaign_config(server):
    campaign_dir = server.get_campaign_dir()
    server.CHARACTERS_DIR = os.path.join(campaign_dir, "characters")
    os.makedirs(server.CHARACTERS_DIR, exist_ok=True)
    server.EVENT_HISTORY = read_json_file(
        os.path.join(campaign_dir, "event_history.json"), default=[], expected_type=list
    )
    seed_interactions_index(server)
    server.push_generic_names_to_dll_service(server.GENERIC_CONFIG)


def init_server_state(server):
    settings = server.load_settings()
    server.ACTIVE_CAMPAIGN = settings.get("current_campaign", "Default")
    server.CURRENT_MODEL_KEY = settings.get("current_model", "wizardlm-2")
    logging.info(
        f"INIT: Active Campaign: {server.ACTIVE_CAMPAIGN}, Model: {server.CURRENT_MODEL_KEY}"
    )
    ensure_campaign_seeded(server, server.get_campaign_dir())
    load_campaign_config(server)


def seed_interactions_index(server):
    """Rebuild the in-memory interaction index when opening a campaign."""
    server.INTERACTIONS_INDEX.clear()
    characters_dir = hasattr(server, "CHARACTERS_DIR") and server.CHARACTERS_DIR
    if not characters_dir or not os.path.exists(characters_dir):
        return

    interacted_count = 0
    for filename in os.listdir(characters_dir):
        if not filename.endswith(".json"):
            continue
        storage_id = filename.replace(".json", "")
        try:
            file_path = os.path.join(characters_dir, filename)
            from services.file_service import read_json_file

            char_data = read_json_file(file_path, default={}, log_label=filename) or {}
            if char_data.get("ConversationHistory"):
                server.INTERACTIONS_INDEX.add(storage_id)
                interacted_count += 1
        except Exception:
            logging.exception("Failed to load character file for interaction index: %s", filename)
    logging.info(f"SEED: Loaded {interacted_count} interactions from disk into index.")


def bootstrap_server_runtime(server):
    """Run the standard startup sequence in one place."""
    load_configs(server)
    init_server_state(server)
    server.WORLD_INDEX = update_world_index()
    populate_initial_registry(server.WORLD_INDEX, server.get_campaign_dir)
    server.load_world_state()
    server.reconcile_world_state()


def update_world_index():
    try:
        world_index = build_world_index()
        logging.info(f"World Index Updated: {len(world_index)} names indexed from latest save.")
        return world_index
    except Exception as exc:
        logging.error(f"Failed to update world index: {exc}")
        return {}


def populate_initial_registry(world_index, get_campaign_dir):
    registry_dir = os.path.join(get_campaign_dir(), "sentient_sands_registry")
    if not os.path.exists(registry_dir):
        os.makedirs(registry_dir)

    for name, platoons in world_index.items():
        clean_name = re.sub(r"[^\w\s-]", "", name).strip().replace(" ", "_")
        if not clean_name:
            continue
        reg_file = os.path.join(registry_dir, f"{clean_name}_init.txt")
        if not os.path.exists(reg_file):
            location = platoons[0] if platoons else "Unknown"
            write_text_file(
                reg_file,
                f"Registry: {name} initialized. Location: {location}\n",
                log_label=os.path.basename(reg_file),
            )
