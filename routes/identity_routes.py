import logging

from flask import jsonify, request

from services.conversation_support import append_history_line
from services.profile_access_service import (
    rename_character_profile,
    seed_renamed_generic_profile,
)
from services.profile_identity_service import (
    generate_unique_lore_name,
    is_animal_entity,
    is_canon_character_name,
    is_npc_name_generic,
)
from services.profile_persistence_service import (
    extract_id_from_context,
)


def register_identity_routes(app, server):
    @app.route("/log", methods=["POST"])
    def log_dialogue():
        data = request.json
        if not data:
            return jsonify({"status": "error"}), 400

        npc_name = data.get("npc", "Someone")
        player_name = data.get("player", "Drifter")
        player_message = data.get("message", "")
        npc_response = data.get("response", "")
        context = data.get("context", "")
        npc_id = extract_id_from_context(context)

        char_data = server.get_character_data(npc_name, context, char_id=npc_id)
        storage_id = char_data.get("ID") or npc_name
        time_prefix = server.get_current_time_prefix()

        if player_message:
            append_history_line(char_data, f"{time_prefix}{player_name}: {player_message}")
            server.record_event_to_history("DIALOGUE", player_name, npc_name, player_message)

        if npc_response:
            append_history_line(char_data, f"{time_prefix}{npc_name}: {npc_response}")
            server.record_event_to_history("DIALOGUE", npc_name, player_name, npc_response)

        if server.should_save_profile(npc_name, storage_id, char_data):
            server.save_character_data(storage_id, char_data)
        logging.info(f"LOG [{npc_name} ({storage_id})]: {npc_response}")
        return jsonify({"status": "ok"})

    @app.route("/get_unique_identity", methods=["POST"])
    def get_unique_identity():
        data = request.json
        if not data:
            return jsonify({"status": "error"}), 400

        current_name = data.get("name", "Someone")
        gender = data.get("gender", "Neutral")
        race = data.get("race", "Unknown")
        job = data.get("job", None)
        if is_animal_entity(current_name, race):
            return jsonify({"status": "ok", "name": current_name})
        is_generic = is_npc_name_generic(current_name, server.GENERIC_CONFIG)

        if is_generic:
            if is_canon_character_name(current_name, server.CANON_CHARACTERS):
                logging.info(
                    "IDENTITY: Canon character '%s' requested generic rename;"
                    " keeping canon identity",
                    current_name,
                )
                return jsonify({"status": "ok", "name": current_name})
            new_name = generate_unique_lore_name(
                gender,
                server.NAMES_CONFIG,
                server.CHARACTERS_DIR,
                server.CANON_CHARACTERS,
                race=race,
            )
            seed_renamed_generic_profile(
                new_name,
                current_name,
                profile_context=data,
                save_character_data_fn=server.save_character_data,
                generic_config=server.GENERIC_CONFIG,
                canon_characters=server.CANON_CHARACTERS,
            )
            logging.info(
                f"IDENTITY: Assigning unique {gender} name '{new_name}' to"
                f" generic NPC '{current_name}'"
            )
            return jsonify({"status": "rename", "new_name": new_name})

        return jsonify({"status": "ok", "name": current_name})

    @app.route("/get_batch_identities", methods=["POST"])
    def get_batch_identities():
        batch = request.json
        if not batch or not isinstance(batch, list):
            return jsonify({"status": "error", "message": "Invalid batch format"}), 400

        results = []
        rename_count = 0
        for item in batch:
            serial = item.get("serial")
            current_name = str(item.get("name", "Someone")).strip()
            gender = item.get("gender", "Neutral")
            race = item.get("race", "Unknown")
            job = item.get("job", None)
            is_generic_client = item.get("is_generic", False)
            if is_animal_entity(current_name, race):
                results.append({"serial": serial, "status": "ok"})
                continue
            is_generic = is_generic_client or is_npc_name_generic(
                current_name, server.GENERIC_CONFIG
            )

            if is_generic:
                if is_canon_character_name(current_name, server.CANON_CHARACTERS):
                    results.append({"serial": serial, "status": "ok", "name": current_name})
                    logging.info(
                        "IDENTITY-BATCH: Canon character '%s' kept canon identity (serial %s)",
                        current_name,
                        serial,
                    )
                    continue
                new_name = generate_unique_lore_name(
                    gender,
                    server.NAMES_CONFIG,
                    server.CHARACTERS_DIR,
                    server.CANON_CHARACTERS,
                    race=race,
                )
                seed_renamed_generic_profile(
                    new_name,
                    current_name,
                    profile_context=item,
                    save_character_data_fn=server.save_character_data,
                    generic_config=server.GENERIC_CONFIG,
                    canon_characters=server.CANON_CHARACTERS,
                )
                results.append({"serial": serial, "status": "rename", "new_name": new_name})
                logging.info(
                    f"IDENTITY-BATCH: Assigning unique name '{new_name}' to"
                    f" generic NPC '{current_name}' (serial {serial})"
                )
                rename_count += 1
            else:
                results.append({"serial": serial, "status": "ok"})

        if results:
            logging.info(f"IDENTITY: Batch processed {len(results)} items. Renamed: {rename_count}")
        return jsonify(results)

    @app.route("/rename", methods=["POST"])
    def rename_character():
        data = request.json
        if not data:
            return jsonify({"status": "error"}), 400

        payload, status = rename_character_profile(
            data.get("old_name"),
            data.get("new_name"),
            race=data.get("race", "Unknown"),
            context=data.get("context", ""),
            get_character_data_fn=server.get_character_data,
            save_character_data_fn=server.save_character_data,
            generic_config=server.GENERIC_CONFIG,
            characters_dir=server.CHARACTERS_DIR,
            canon_characters=server.CANON_CHARACTERS,
        )
        return jsonify(payload), status
