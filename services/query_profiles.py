import logging
import os

from config import (
    NONE_VALUE,
    UNKNOWN,
)
from services.file_service import FILE_IO_LOCK, read_json_file, write_text_file
from services.identity_resolver_service import (
    is_renamed_generic_profile,
    preserve_canonical_profile_identity,
)
from services.live_context_service import lookup_live_context
from services.llm_service import robust_json_parse
from services.profile_store import (
    commit_generated_profile,
    save_character_data,
)
from services.utils import (
    build_profile_path,
    extract_speaker_and_text,
)


def list_characters_payload(server, data):
    sort_mode = data.get("sort", "alphabetical")
    player_name = data.get("player", "Drifter")
    settings = server.load_settings()
    favorites = settings.get("favorites", [])

    if not os.path.exists(server.CHARACTERS_DIR):
        return {"status": "ok", "characters": ""}, 200

    interacted_ids = server.INTERACTIONS_INDEX
    npc_list = []
    for storage_id in interacted_ids:
        try:
            file_path = os.path.join(server.CHARACTERS_DIR, storage_id + ".json")
            if not os.path.exists(file_path):
                continue
            mtime = os.path.getmtime(file_path)
            char_data = read_json_file(file_path, default={}, log_label=storage_id) or {}
            history = char_data.get("ConversationHistory", [])
            player_lower = player_name.lower()
            has_direct = isinstance(history, list) and any(
                isinstance(line, str)
                and (speaker := extract_speaker_and_text(line)[0])
                and speaker.lower() == player_lower
                and "(overheard)" not in line.lower()
                for line in history
            )
            if not has_direct:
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


def _load_profile_for_regen(path, sid):
    char_data = read_json_file(path, default=None, log_label=f"profile:{sid}")
    if not isinstance(char_data, dict):
        raise ValueError("Profile not found or invalid")
    return char_data


def _refresh_profile_identity_for_regen(server, char_data, sid):
    live_ctx = lookup_live_context(server.LIVE_CONTEXTS, char_data.get("Name", sid), id=sid) or {}
    repaired = preserve_canonical_profile_identity(char_data, live_ctx)
    if is_renamed_generic_profile(repaired) and repaired.get("OriginalGenericRole"):
        char_data["OriginalGenericRole"] = repaired["OriginalGenericRole"]
        char_data["IsRenamedGeneric"] = True
    if repaired.get("Job") not in (None, "", NONE_VALUE, UNKNOWN):
        char_data["Job"] = repaired["Job"]


def _build_regen_messages(server, char_data, history, sid):
    name = char_data.get("Name", sid)
    logging.info(
        "REGEN: Evolving profile for %s based on %s lines of memory...",
        name,
        len(history),
    )
    system_msg = server.load_prompt_component("prompt_profile_regen_system.txt", "")
    user_template = server.load_prompt_component("prompt_profile_regen_user.txt", "")
    user_msg = user_template.format(
        name=name,
        personality=char_data.get("Personality", UNKNOWN),
        backstory=char_data.get("Backstory", UNKNOWN),
        race=char_data.get("Race", UNKNOWN),
        faction=char_data.get("Faction", UNKNOWN),
        job=char_data.get("Job", NONE_VALUE),
        history_text="\n".join(history),
    )
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def regenerate_profile(server, data):
    server = server.snapshot()
    sid = (data or {}).get("sid")
    if not sid:
        return {"status": "error", "message": "Missing NPC ID (sid)"}, 400

    path = build_profile_path(server.CHARACTERS_DIR, sid)
    if not os.path.exists(path):
        logging.error("REGEN: Profile not found at %s", path)
        return {"status": "error", "message": "Profile not found"}, 404

    try:
        with FILE_IO_LOCK:
            char_data = _load_profile_for_regen(path, sid)
            _refresh_profile_identity_for_regen(server, char_data, sid)
            save_character_data(server.CHARACTERS_DIR, sid, char_data)
        history = char_data.get("ConversationHistory", [])
        if not history:
            logging.warning("REGEN: No history for %s", sid)
            return {
                "status": "error",
                "message": "No conversation history to build from. Talk to the NPC first!",
            }, 400

        response_text = server.call_llm(
            _build_regen_messages(server, char_data, history, sid),
            request_type="npc_profile_regen",
        )
        if not response_text:
            logging.error("REGEN: LLM returned empty/null response for %s.", sid)
            return {
                "status": "error",
                "message": (
                    "LLM returned an empty response. The model may have run out of "
                    "tokens. Try again or use an NPC with fewer memories."
                ),
            }, 500

        result = robust_json_parse(response_text)
        if not result:
            logging.error(
                "REGEN: JSON parse failed for %s. Raw response: %s", sid, response_text[:300]
            )
            return {
                "status": "error",
                "message": "LLM response was not valid JSON. Try again.",
            }, 500

        char_data = commit_generated_profile(
            server.CHARACTERS_DIR,
            sid,
            result,
            char_data,
            server.save_character_data,
        )
        logging.info("REGEN: Successfully evolved profile for %s.", char_data.get("Name", sid))
        return {
            "status": "ok",
            "message": f"Successfully evolved {char_data.get('Name', sid)}'s profile.",
        }, 200
    except Exception as exc:
        logging.error("REGEN: Failed for %s: %s", sid, exc)
        return {"status": "error", "message": str(exc)}, 500
