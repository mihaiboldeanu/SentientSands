import logging
import os
import re

from services.event_service import rebuild_world_state
from services.file_service import (
    file_transaction,
    read_json_file,
    read_text_lines,
    write_json_file,
    write_text_file,
)
from services.live_context_service import clear_live_contexts
from services.mission_data import load_mission_state, rewind_missions, save_mission_state
from services.profile_store import save_character_data
from services.utils import game_time_minutes, parse_game_timestamp, sanitize_name
from services.world_places import load_faction_state, save_faction_state
from services.world_state_service import save_world_state


def list_campaigns_payload(server):
    if not os.path.exists(server.CAMPAIGNS_DIR):
        os.makedirs(server.CAMPAIGNS_DIR)
    default_dir = os.path.join(server.CAMPAIGNS_DIR, "Default")
    if not os.path.exists(default_dir):
        os.makedirs(default_dir)

    campaigns = [
        directory
        for directory in os.listdir(server.CAMPAIGNS_DIR)
        if os.path.isdir(os.path.join(server.CAMPAIGNS_DIR, directory))
    ]
    return {"status": "ok", "campaigns": campaigns, "current": server.ACTIVE_CAMPAIGN}, 200


def create_campaign(server, data):
    name = (data or {}).get("name")
    if not name:
        return {"status": "error", "message": "Missing name"}, 400

    safe_name = "".join(
        [char for char in name if char.isalnum() or char in (" ", "_", "-")]
    ).strip()
    if not safe_name:
        return {"status": "error", "message": "Invalid name"}, 400

    campaign_dir = os.path.join(server.CAMPAIGNS_DIR, safe_name)
    if os.path.exists(campaign_dir):
        return {"status": "error", "message": "Campaign already exists"}, 400

    os.makedirs(campaign_dir)
    server.ensure_campaign_seeded(campaign_dir)
    server.switch_campaign(safe_name)
    logging.info(f"CAMPAIGN: Created and switched to new campaign '{safe_name}'")
    return {"status": "ok", "name": safe_name, "current": server.ACTIVE_CAMPAIGN}, 200


def switch_campaign(server, data):
    name = (data or {}).get("name")
    if not name:
        return {"status": "error", "message": "Missing name"}, 400
    if server.switch_campaign(name):
        return {"status": "ok", "current": server.ACTIVE_CAMPAIGN}, 200
    return {"status": "error", "message": "Campaign not found"}, 404


@file_transaction
def cull_campaign(server):
    cutoff = game_time_minutes(server.PLAYER_CONTEXT)
    campaign_dir = server.get_campaign_dir()

    def retained(line):
        stamp = parse_game_timestamp(line)
        return stamp is None or stamp <= cutoff

    characters = {}
    for filename in os.listdir(server.CHARACTERS_DIR):
        if filename.endswith(".json"):
            characters[filename[:-5]] = read_json_file(
                os.path.join(server.CHARACTERS_DIR, filename), expected_type=dict
            )
    events_path = os.path.join(campaign_dir, "event_history.json")
    events = [
        line
        for line in read_json_file(events_path, default=[], expected_type=list)
        if retained(line)
    ]
    rumors_path = os.path.join(campaign_dir, "world_events.txt")
    rumors = [line for line in read_text_lines(rumors_path) if retained(line)]
    original_missions = load_mission_state(server.get_campaign_dir)
    missions = rewind_missions(original_missions, cutoff)
    factions = load_faction_state(server.get_campaign_dir)
    retained_rewards = {m["id"] for m in missions["missions"] if m.get("reward_claimed")}
    for mission in original_missions["missions"]:
        if mission.get("reward_claimed") and mission["id"] not in retained_rewards:
            entry = factions.get("factions", {}).get(mission.get("giver_faction"), {})
            flag = f"mission_reward:{mission['id']}"
            if flag in entry.get("favor_flags", []):
                entry["favor_flags"].remove(flag)
                entry["player_favor"] -= int(mission.get("rewards", {}).get("faction_relation", 0))
    observation_path = os.path.join(campaign_dir, "logs", "global_events.log")
    observations = [
        line for line in read_text_lines(observation_path, strip_newlines=True) if retained(line)
    ]
    world = rebuild_world_state(observations, server.CANON_CHARACTERS)
    # Invalidate running/queued work before writing a rewound timeline.
    revisions = server.CAMPAIGN_REVISIONS
    revisions[server.ACTIVE_CAMPAIGN] = revisions.get(server.ACTIVE_CAMPAIGN, 0) + 1
    for sid, profile in characters.items():
        profile["ConversationHistory"] = [
            line for line in profile.get("ConversationHistory", []) if retained(line)
        ]
        changes = profile.get("relation_history", [])
        future_delta = sum(change["delta"] for change in changes if change["at"] > cutoff)
        profile["Relation"] = max(-100, min(100, int(profile.get("Relation", 0)) - future_delta))
        profile["relation_history"] = [change for change in changes if change["at"] <= cutoff]
        profile.pop("memories", None)  # Rebuild summaries from retained exchanges.
        profile["_profile_revision"] = int(profile.get("_profile_revision", 0)) + 1
        save_character_data(server.CHARACTERS_DIR, sid, profile)
    write_json_file(events_path, events)
    write_text_file(rumors_path, "".join(rumors))
    write_text_file(observation_path, "".join(line + "\n" for line in observations))
    save_mission_state(server.get_campaign_dir, missions)
    save_faction_state(server.get_campaign_dir, factions)
    save_world_state(server.get_campaign_dir, world)
    server.EVENT_HISTORY[:] = events
    server.WORLD_STATE.clear()
    server.WORLD_STATE.update(world)
    clear_live_contexts(server.LIVE_CONTEXTS)
    server.EVENT_THROTTLE.clear()
    server.LAST_STATE_LOG.clear()
    return {"status": "ok"}, 200


def reset_server_state(server):
    logging.info("Resetting server state...")
    try:
        clear_live_contexts(server.LIVE_CONTEXTS)
        server.load_configs()
        server.update_world_index()
        logging.info("Server reset complete (Cache cleared, configs reloaded).")
        return "NOTIFY: Server Reset Complete (Identity cache cleared and configs reloaded).", 200
    except Exception as exc:
        return f"NOTIFY: Reset failed: {str(exc)}", 200


def get_save_root(local_app_data=None):
    local_app_data = local_app_data or os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None

    save_root = os.path.join(local_app_data, "kenshi", "save")
    if not os.path.exists(save_root):
        return None
    return save_root


def get_latest_save_dir(save_root=None, local_app_data=None):
    save_root = save_root or get_save_root(local_app_data=local_app_data)
    if not save_root:
        return None

    saves = [
        os.path.join(save_root, directory)
        for directory in os.listdir(save_root)
        if os.path.isdir(os.path.join(save_root, directory))
    ]
    if not saves:
        return None

    saves.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    return saves[0]


def scan_platoon_for_characters(platoon_path):
    try:
        with open(platoon_path, "rb") as handle:
            data = handle.read()

        matches = re.findall(b"([A-Z][a-z]{2,15})", data)
        names = []
        for match in matches:
            name = match.decode("utf-8")
            if name in ["The", "And", "But", "For", "With", "From", "This"]:
                continue
            names.append(name)
        return list(set(names))
    except Exception as exc:
        logging.error(f"Error scanning {platoon_path}: {exc}")
        return []


def build_world_index_from_save(save_dir):
    if not save_dir:
        return {}

    logging.info(f"Scanning save: {save_dir}")
    platoon_dir = os.path.join(save_dir, "platoon")
    if not os.path.exists(platoon_dir):
        return {}

    index = {}
    for filename in os.listdir(platoon_dir):
        if not filename.endswith(".platoon"):
            continue

        platoon_path = os.path.join(platoon_dir, filename)
        chars = scan_platoon_for_characters(platoon_path)
        for name in chars:
            index.setdefault(name, []).append(filename)
    return index


def build_world_index():
    latest = get_latest_save_dir()
    if not latest:
        logging.warning("No Kenshi saves found.")
        return {}
    return build_world_index_from_save(latest)


def ensure_registry_entries_for_index(index, registry_dir):
    if not registry_dir:
        return

    if not os.path.exists(registry_dir):
        os.makedirs(registry_dir)

    for name, platoons in index.items():
        clean_name = sanitize_name(name)
        if not clean_name:
            continue

        reg_file = os.path.join(registry_dir, f"{clean_name.replace(' ', '_')}_init.txt")
        if not os.path.exists(reg_file):
            with open(reg_file, "w", encoding="utf-8") as handle:
                handle.write(
                    f"Registry: {name} initialized from save persistence ({platoons[0]}).\n"
                )
