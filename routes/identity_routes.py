import logging

from flask import jsonify, request

from config import UNKNOWN
from services.profile_identity_service import (
    apply_rename_affixes,
    generate_unique_lore_name,
    is_animal_entity,
    is_canon_character_name,
    is_generated_affix_name,
    is_npc_name_generic,
    is_renamed_generic_profile,
    rename_character_profile,
    resolve_character_id,
    resolve_generic_identity_source,
    seed_renamed_generic_profile,
)
from services.profile_store import get_profile_file_status
from services.utils import append_history_line


def register_identity_routes(app, server):
    def _seed_generic_identity(payload, current_name, source_name, gender, race, serial=None):
        already_affixed = is_generated_affix_name(current_name, names_config=server.NAMES_CONFIG)
        new_name = current_name
        if not already_affixed:
            new_name = generate_unique_lore_name(
                gender,
                server.NAMES_CONFIG,
                server.CHARACTERS_DIR,
                server.CANON_CHARACTERS,
                race=race,
            )
            new_name = apply_rename_affixes(
                new_name,
                source_name,
                names_config=server.NAMES_CONFIG,
                generic_config=server.GENERIC_CONFIG,
                profile_context=payload,
                race=race,
                gender=gender,
                canon_characters=server.CANON_CHARACTERS,
            )
        seeded_profile = seed_renamed_generic_profile(
            new_name,
            source_name,
            profile_context={**payload, "original_generic_role": source_name},
            save_character_data_fn=server.save_character_data,
            generic_config=server.GENERIC_CONFIG,
            names_config=server.NAMES_CONFIG,
            canon_characters=server.CANON_CHARACTERS,
            serial=serial,
            characters_dir=server.CHARACTERS_DIR,
        )
        if isinstance(seeded_profile, dict) and seeded_profile.get("Name"):
            new_name = seeded_profile["Name"]
        return new_name, already_affixed

    def _existing_generic_source(existing_data, payload, current_name):
        if not isinstance(existing_data, dict):
            return ""
        for candidate in (
            existing_data.get("OriginalGenericRole", ""),
            payload.get("original_generic_role", ""),
            payload.get("job", ""),
            existing_data.get("Job", ""),
            existing_data.get("Name", ""),
        ):
            candidate = str(candidate or "").strip()
            if not candidate or candidate == current_name:
                continue
            if is_generated_affix_name(candidate, names_config=server.NAMES_CONFIG):
                continue
            if is_npc_name_generic(candidate, server.GENERIC_CONFIG):
                return candidate
        return ""

    def _seed_current_display_for_existing_generic(payload, current_name, existing_data, serial):
        source_name = _existing_generic_source(existing_data, payload, current_name)
        if not (source_name and serial and current_name and current_name != source_name):
            return False
        seeded_profile = seed_renamed_generic_profile(
            current_name,
            source_name,
            profile_context={**payload, "original_generic_role": source_name},
            save_character_data_fn=server.save_character_data,
            generic_config=server.GENERIC_CONFIG,
            names_config=server.NAMES_CONFIG,
            canon_characters=server.CANON_CHARACTERS,
            serial=serial,
            characters_dir=server.CHARACTERS_DIR,
        )
        return bool(seeded_profile)

    def _resolve_identity_result(payload, *, include_name_on_ok=False):
        current_name = str(payload.get("name", "Someone")).strip()
        gender = payload.get("gender", "Neutral")
        race = payload.get("race", UNKNOWN)
        serial = payload.get("serial")
        is_generic_client = bool(payload.get("is_generic", False))
        log_prefix = "IDENTITY" if include_name_on_ok else "IDENTITY-BATCH"
        serial_field = {"serial": serial} if serial is not None else {}

        def result(status, **fields):
            return serial_field | {"status": status} | {
                key: value for key, value in fields.items() if value is not None
            }

        if is_animal_entity(current_name, race):
            return (
                result("ok", name=current_name)
                if include_name_on_ok
                else result("ok")
            ), False

        existing = get_profile_file_status(server.CHARACTERS_DIR, current_name, id=serial)
        existing_data = existing.get("data")
        if is_renamed_generic_profile(existing_data):
            stored_name = str(existing_data.get("Name") or "").strip()
            if stored_name and stored_name != current_name:
                return result("rename", new_name=stored_name), True
            return result("ok", name=current_name), False

        if _seed_current_display_for_existing_generic(
            payload,
            current_name,
            existing_data,
            serial,
        ):
            return (
                result("ok", name=current_name)
                if include_name_on_ok
                else result("ok")
            ), False

        canonical_source = resolve_generic_identity_source(
            current_name,
            payload,
            generic_config=server.GENERIC_CONFIG,
            names_config=server.NAMES_CONFIG,
        )
        is_generic = (
            bool(canonical_source)
            or is_generic_client
            or is_npc_name_generic(current_name, server.GENERIC_CONFIG)
        )

        if not is_generic:
            return (
                result("ok", name=current_name)
                if include_name_on_ok
                else result("ok")
            ), False

        if is_canon_character_name(current_name, server.CANON_CHARACTERS):
            logging.info(
                "%s: Canon character '%s' kept canon identity%s",
                log_prefix,
                current_name,
                f" (serial {serial})"
                if serial is not None and log_prefix.endswith("BATCH")
                else "",
            )
            return result("ok", name=current_name), False

        source_name = canonical_source or current_name
        new_name, already_affixed = _seed_generic_identity(
            payload,
            current_name,
            source_name,
            gender,
            race,
            serial=serial,
        )
        if already_affixed:
            if include_name_on_ok:
                logging.info(
                    "%s: Seeding already-renamed generic NPC '%s' with canonical role '%s'",
                    log_prefix,
                    current_name,
                    source_name,
                )
            return result("ok", name=current_name), False

        logging.info(
            "%s: Assigning unique%s name '%s' to generic NPC '%s'%s",
            log_prefix,
            f" {gender}" if include_name_on_ok else "",
            new_name,
            current_name,
            f" (serial {serial})" if serial is not None and not include_name_on_ok else "",
        )
        return result("rename", new_name=new_name), True

    @app.route("/log", methods=["POST"])
    def log_dialogue():
        data = request.json
        if not data:
            return jsonify({"status": "error"}), 400

        npc_name = data.get("npc", "Someone")
        clean_npc_name = npc_name.split("|")[0] if "|" in npc_name else npc_name
        npc_id_token = (
            npc_name.split("|")[1] if "|" in npc_name and len(npc_name.split("|")) > 1 else None
        )
        player_name = data.get("player", "Drifter")
        player_message = data.get("message", "")
        npc_response = data.get("response", "")
        context = data.get("context", "")
        npc_id = resolve_character_id(
            clean_npc_name,
            context=context,
            token=npc_id_token,
            live_contexts=getattr(server, "LIVE_CONTEXTS", {}),
        )

        char_data = server.get_character_data(npc_name, context, id=npc_id)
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

        result, _renamed = _resolve_identity_result(data, include_name_on_ok=True)
        return jsonify(result)

    @app.route("/get_batch_identities", methods=["POST"])
    def get_batch_identities():
        batch = request.json
        if not batch or not isinstance(batch, list):
            return jsonify({"status": "error", "message": "Invalid batch format"}), 400

        results = []
        rename_count = 0
        for item in batch:
            result, renamed = _resolve_identity_result(item)
            results.append(result)
            if renamed:
                rename_count += 1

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
            race=data.get("race", UNKNOWN),
            context=data.get("context", ""),
            serial=data.get("serial"),
            get_character_data_fn=server.get_character_data,
            save_character_data_fn=server.save_character_data,
            generic_config=server.GENERIC_CONFIG,
            characters_dir=server.CHARACTERS_DIR,
            canon_characters=server.CANON_CHARACTERS,
            names_config=server.NAMES_CONFIG,
        )
        return jsonify(payload), status
