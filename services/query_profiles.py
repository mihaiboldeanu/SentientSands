import logging
import os

from services.file_service import read_json_file, write_text_file
from services.profile_generation_service import regenerate_profile
from services.utils import extract_speaker_and_text


def list_characters_payload(server, data):
    sort_mode = data.get("sort", "alphabetical")
    player_name = data.get("player", "Drifter")
    settings = server.load_settings()
    favorites = settings.get("favorites", [])

    if not os.path.exists(server.CHARACTERS_DIR):
        return {"status": "ok", "characters": ""}, 200

    # Use INTERACTIONS_INDEX (in-memory set) instead of scanning directory
    # This is 100x faster: no disk I/O for files without conversation history
    interacted_ids = server.INTERACTIONS_INDEX
    if not interacted_ids:
        interacted_ids = set()
        for filename in os.listdir(server.CHARACTERS_DIR):
            if filename.endswith(".json"):
                interacted_ids.add(filename[:-5])

    npc_list = []
    for storage_id in interacted_ids:
        try:
            file_path = os.path.join(server.CHARACTERS_DIR, storage_id + ".json")
            if not os.path.exists(file_path):
                continue
            mtime = os.path.getmtime(file_path)
            char_data = read_json_file(file_path, default={}, log_label=storage_id) or {}
            if not _has_direct_conversation(char_data, player_name):
                continue
            npc_list.append(
                {
                    "display": char_data.get("Name", storage_id),
                    "sid": storage_id,
                    "mtime": mtime,
                    "is_fav": storage_id in favorites,
                }
            )
        except Exception:
            logging.exception(f"Error processing character file: {storage_id}")
            npc_list.append(
                {
                    "display": storage_id,
                    "sid": storage_id,
                    "mtime": 0,
                    "is_fav": storage_id in favorites,
                }
            )

    npc_list.sort(
        key=lambda item: item["mtime"] if sort_mode == "latest" else item["display"].lower(),
        reverse=(sort_mode == "latest"),
    )

    visible_ids = {npc["sid"] for npc in npc_list}
    favorites = [sid for sid in favorites if sid in visible_ids]
    favs = [npc for npc in npc_list if npc["is_fav"]]
    others = [npc for npc in npc_list if not npc["is_fav"]]
    names = [f"{npc['display']}|{npc['sid']}" for npc in favs + others]
    return {
        "status": "ok",
        "characters": ",".join(names),
        "names": ",".join(names),
        "favorites": favorites,
    }, 200


def _has_direct_conversation(char_data, player_name="Drifter"):
    if not isinstance(char_data, dict):
        return False

    history = char_data.get("ConversationHistory", [])
    if not isinstance(history, list) or len(history) == 0:
        return False

    player_lower = player_name.lower()
    for line in history:
        if not isinstance(line, str):
            continue
        speaker, _ = extract_speaker_and_text(line)
        if not speaker:
            continue
        if speaker.lower() != player_lower:
            continue
        if "(overheard)" in line.lower():
            continue
        return True
    return False


def toggle_favorite_payload(server, data):
    sid = data.get("sid")
    if not sid:
        return {"status": "error"}, 400

    settings = server.load_settings()
    favorites = settings.get("favorites", [])
    if sid in favorites:
        favorites.remove(sid)
        state = "removed"
    else:
        favorites.append(sid)
        state = "added"
    settings["favorites"] = favorites
    server.save_settings(settings)
    return {"status": "ok", "state": state}, 200


def get_player_profile_payload(server):
    bio = server.load_prompt_component("character_bio.txt", "A mysterious drifter.")
    faction = server.load_prompt_component("player_faction_description.txt", "")
    return {
        "status": "ok",
        "character_bio": bio,
        "bio": bio,
        "player_faction": faction,
        "player_faction_description": faction,
        "faction_description": faction,
    }, 200


def save_player_profile(server, data):
    bio = data.get("character_bio")
    if bio is None:
        bio = data.get("bio")

    faction = data.get("player_faction")
    if faction is None:
        faction = data.get("player_faction_description")
    if faction is None:
        faction = data.get("faction_description")
    campaign_dir = server.get_campaign_dir()
    if bio is not None:
        write_text_file(
            os.path.join(campaign_dir, "character_bio.txt"), bio, log_label="character_bio.txt"
        )
    if faction is not None:
        write_text_file(
            os.path.join(campaign_dir, "player_faction_description.txt"),
            faction,
            log_label="player_faction_description.txt",
        )
    logging.info("PROMPT: Player profile updated via UI.")
    return {"status": "ok"}, 200


__all__ = [
    "get_player_profile_payload",
    "list_characters_payload",
    "regenerate_profile",
    "save_player_profile",
    "toggle_favorite_payload",
]
