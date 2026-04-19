import logging
import os
import re
import shutil

from config import load_runtime_configs
from services.file_service import (
    read_json_file,
    read_text_lines,
    write_text_file,
)
from services.save_reader import build_world_index


def load_event_history_from_log(event_history, get_campaign_dir, server_dir):
    log_path = os.path.join(get_campaign_dir(), "logs", "global_events.log")
    if not os.path.exists(log_path):
        log_path = os.path.join(server_dir, "logs", "global_events.log")
        if not os.path.exists(log_path):
            return

    for line in read_text_lines(
        log_path, default=[], strip_newlines=True, log_label="global_events.log"
    ):
        line = line.strip()
        bracket = line.find("][")
        if bracket != -1:
            line = line[bracket + 1 :]
        if line and line not in event_history:
            event_history.append(line)
    logging.info(f"Loaded {len(event_history)} events from global_events.log")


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
    try:
        characters_dir = os.path.join(campaign_dir, "characters")
        if not os.path.exists(characters_dir):
            os.makedirs(characters_dir)

        for component in ["character_bio.txt", "player_faction_description.txt"]:
            src = os.path.join(server.TEMPLATES_DIR, component)
            dst = os.path.join(campaign_dir, component)
            if os.path.exists(src) and not os.path.exists(dst):
                shutil.copy2(src, dst)
                logging.info(
                    f"CAMPAIGN: Seeded '{os.path.basename(campaign_dir)}' with {component}"
                )

        world_events_path = os.path.join(campaign_dir, "world_events.txt")
        if not os.path.exists(world_events_path):
            write_text_file(
                world_events_path,
                "# Dynamic rumors generated for this campaign\n",
                log_label="world_events.txt",
            )
        from services.faction_service import ensure_faction_state_file
        from services.mission_store import ensure_mission_files

        ensure_mission_files(campaign_dir)
        ensure_faction_state_file(campaign_dir)
    except Exception as exc:
        logging.error(f"Failed to seed campaign directory {campaign_dir}: {exc}")


def migrate_to_campaigns(server):
    try:
        if not os.path.exists(server.CAMPAIGNS_DIR):
            os.makedirs(server.CAMPAIGNS_DIR)

        default_dir = os.path.join(server.CAMPAIGNS_DIR, "Default")
        if not os.path.exists(default_dir):
            os.makedirs(default_dir)
            logging.info("MIGRATION: Created Default campaign folder")

        old_chars = os.path.join(server.KENSHI_SERVER_DIR, "characters")
        new_chars = os.path.join(default_dir, "characters")
        if os.path.exists(old_chars) and not os.path.exists(new_chars):
            try:
                shutil.move(old_chars, new_chars)
                logging.info("MIGRATION: Moved legacy characters to campaigns/Default")
            except Exception as exc:
                logging.error(f"MIGRATION ERROR (Characters): {exc}")

        old_registry = os.path.join(server.KENSHI_MOD_DIR, "kenshi_ai_registry")
        if not os.path.exists(old_registry):
            old_registry = os.path.join(server.KENSHI_MOD_DIR, "sentient_sands_registry")

        new_registry = os.path.join(default_dir, "sentient_sands_registry")
        if os.path.exists(old_registry) and not os.path.exists(new_registry):
            try:
                shutil.move(old_registry, new_registry)
                logging.info("MIGRATION: Moved legacy registry to campaigns/Default")
            except Exception as exc:
                logging.error(f"MIGRATION ERROR (Registry): {exc}")

        old_events = os.path.join(server.KENSHI_SERVER_DIR, "world_events.txt")
        new_events = os.path.join(default_dir, "world_events.txt")
        if os.path.exists(old_events) and not os.path.exists(new_events):
            try:
                shutil.move(old_events, new_events)
                logging.info("MIGRATION: Moved legacy world_events.txt to campaigns/Default")
            except Exception as exc:
                logging.error(f"MIGRATION ERROR (World Events): {exc}")

        old_history = os.path.join(server.KENSHI_SERVER_DIR, "event_history.json")
        new_history = os.path.join(default_dir, "event_history.json")
        if os.path.exists(old_history) and not os.path.exists(new_history):
            try:
                shutil.move(old_history, new_history)
                logging.info("MIGRATION: Moved legacy event_history.json to campaigns/Default")
            except Exception as exc:
                logging.error(f"MIGRATION ERROR (History): {exc}")

        ensure_campaign_seeded(server, default_dir)
    except Exception as exc:
        logging.error(f"MIGRATION: Critical failure in migration logic: {exc}")


def load_campaign_config(server):
    try:
        campaign_dir = server.get_campaign_dir()
        server.CHARACTERS_DIR = os.path.join(campaign_dir, "characters")
        if not os.path.exists(server.CHARACTERS_DIR):
            os.makedirs(server.CHARACTERS_DIR)

        history_path = os.path.join(campaign_dir, "event_history.json")
        if os.path.exists(history_path):
            try:
                server.EVENT_HISTORY = (
                    read_json_file(history_path, default=[], log_label="event_history.json") or []
                )
                logging.info(
                    f"CAMPAIGN: Loaded {len(server.EVENT_HISTORY)} events "
                    f"for '{server.ACTIVE_CAMPAIGN}'"
                )
            except Exception as exc:
                logging.error(f"Failed to load event history: {exc}")
                server.EVENT_HISTORY = []
        else:
            server.EVENT_HISTORY = []

        server.push_generic_names_to_dll_service(server.GENERIC_CONFIG, server.send_to_pipe)
    except Exception as exc:
        logging.error(f"CAMPAIGN: Critical failure loading config: {exc}")


def init_server_state(server):
    try:
        settings = server.load_settings()
        server.ACTIVE_CAMPAIGN = settings.get("current_campaign", "Default")
        server.CURRENT_MODEL_KEY = settings.get("current_model", "wizardlm-2")
        logging.info(
            f"INIT: Active Campaign: {server.ACTIVE_CAMPAIGN}, Model: {server.CURRENT_MODEL_KEY}"
        )

        server._save_settings_raw(settings)
        migrate_to_campaigns(server)
        load_campaign_config(server)
        load_event_history_from_log(
            server.EVENT_HISTORY, server.get_campaign_dir, server.KENSHI_SERVER_DIR
        )
    except Exception as exc:
        logging.error(f"INIT: Critical state init failure: {exc}")


def seed_interactions_index(server):
    """Scan characters directory at startup to populate INTERACTIONS_INDEX.
    This ensures old campaigns don't start empty."""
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
    if hasattr(server, "load_world_state"):
        server.load_world_state()
        if hasattr(server, "reconcile_world_state"):
            server.reconcile_world_state()

    # Seed the interactions index from disk (for old campaigns)
    seed_interactions_index(server)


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
