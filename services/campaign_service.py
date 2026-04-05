import logging
import os

from core.initialization import refresh_world_index as refresh_world_index_core
from services.file_service import read_json_file, read_text_lines, write_json_file, write_text_file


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


def cull_campaign(server):
    current_day = int(server.PLAYER_CONTEXT.get("day", 0))
    current_hour = int(server.PLAYER_CONTEXT.get("hour", 0))
    current_minute = int(server.PLAYER_CONTEXT.get("minute", 0))
    campaign_dir = server.get_campaign_dir()
    logging.info(
        f"CULL: Starting cull for [Day {current_day}, {current_hour:02d}:{current_minute:02d}]"
        f" in {campaign_dir}"
    )

    character_dir = os.path.join(campaign_dir, "characters")
    if os.path.exists(character_dir):
        for filename in os.listdir(character_dir):
            if not filename.endswith(".json"):
                continue
            file_path = os.path.join(character_dir, filename)
            try:
                char_data = read_json_file(file_path, default=None, log_label=filename)
                if not isinstance(char_data, dict):
                    continue
                history = char_data.get("ConversationHistory", [])
                new_history = [
                    line
                    for line in history
                    if not server.is_future_timestamp(
                        line, current_day, current_hour, current_minute
                    )
                ]
                if len(new_history) != len(history):
                    char_data["ConversationHistory"] = new_history
                    write_json_file(
                        file_path, char_data, indent=2, ensure_ascii=False, log_label=filename
                    )
                    logging.info(
                        f"CULL: Culled {len(history) - len(new_history)} lines from {filename}"
                    )
            except Exception as exc:
                logging.exception(f"Failed to cull character file {filename}: {exc}")

    event_history_path = os.path.join(campaign_dir, "event_history.json")
    if os.path.exists(event_history_path):
        try:
            event_data = (
                read_json_file(event_history_path, default=[], log_label="event_history.json") or []
            )
            new_event_data = [
                line
                for line in event_data
                if not server.is_future_timestamp(line, current_day, current_hour, current_minute)
            ]
            if len(new_event_data) != len(event_data):
                write_json_file(
                    event_history_path,
                    new_event_data,
                    indent=2,
                    ensure_ascii=False,
                    log_label="event_history.json",
                )
                server.EVENT_HISTORY = new_event_data
                logging.info(
                    f"CULL: Culled {len(event_data) - len(new_event_data)} "
                    f"events from event_history.json"
                )
        except Exception as exc:
            logging.exception(f"Failed to cull event history: {exc}")

    world_events_path = os.path.join(campaign_dir, "world_events.txt")
    if os.path.exists(world_events_path):
        try:
            lines = read_text_lines(world_events_path, default=[], log_label="world_events.txt")
            new_lines = [
                line
                for line in lines
                if not server.is_future_timestamp(line, current_day, current_hour, current_minute)
            ]
            if len(new_lines) != len(lines):
                write_text_file(world_events_path, "".join(new_lines), log_label="world_events.txt")
                logging.info(
                    f"CULL: Culled {len(lines) - len(new_lines)} lines from world_events.txt"
                )
        except Exception as exc:
            logging.exception(f"Failed to cull world events: {exc}")

    return {"status": "ok"}, 200


def reset_server_state(server):
    logging.info("Resetting server state...")
    try:
        server.LIVE_CONTEXTS.clear()
        server.load_configs()
        server.WORLD_INDEX = refresh_world_index_core(server)
        logging.info("Server reset complete (Cache cleared, configs reloaded).")
        return "NOTIFY: Server Reset Complete (Identity cache cleared and configs reloaded).", 200
    except Exception as exc:
        return f"NOTIFY: Reset failed: {str(exc)}", 200
