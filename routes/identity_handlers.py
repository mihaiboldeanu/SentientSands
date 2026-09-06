import logging
import threading

from flask import jsonify, request

from config import UNKNOWN
from services.chat_history_service import persist_profile_lines
from services.identity_resolver_service import (
    is_animal_entity,
    is_canon_character_name,
    is_npc_name_generic,
    is_renamed_generic_profile,
    resolve_character_id,
)
from services.profile_identity_service import (
    apply_rename_affixes,
    generate_unique_lore_name,
    is_generated_affix_name,
    rename_character_profile,
    resolve_generic_identity_source,
    seed_renamed_generic_profile,
)
from services.profile_store import _get_used_names, get_profile_file_status

# Serializes identity assignment (unique, batch, rename): scan, reservation,
# and save must be atomic across overlapping requests or two batches can
# reserve the same generated name. Handlers are fast and non-blocking, and
# save paths use FILE_IO_LOCK underneath, so one consistent order is safe.
_IDENTITY_ASSIGNMENT_LOCK = threading.RLock()


def _seed_generic_identity(
    payload, current_name, source_name, gender, race, server, serial=None, used_names=None
):
    already_affixed = is_generated_affix_name(current_name, names_config=server.NAMES_CONFIG)
    new_name = current_name
    if not already_affixed:
        # Reserve on the FINAL affixed name: the pool holds base names while
        # the used set holds displayed names, so without this retry two NPCs
        # can receive the same "Drifter X" from one shared base name.
        reserved = set() if used_names is None else used_names
        for _ in range(50):
            candidate = generate_unique_lore_name(
                gender,
                server.NAMES_CONFIG,
                server.CHARACTERS_DIR,
                server.CANON_CHARACTERS,
                race=race,
                used_names=reserved,
            )
            affixed = apply_rename_affixes(
                candidate,
                source_name,
                names_config=server.NAMES_CONFIG,
                generic_config=server.GENERIC_CONFIG,
                profile_context=payload,
                race=race,
                gender=gender,
                canon_characters=server.CANON_CHARACTERS,
            )
            if affixed.lower() not in reserved:
                new_name = affixed
                reserved.add(affixed.lower())
                break
            reserved.add(candidate.lower())
        else:
            new_name = affixed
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


def _existing_generic_source(existing_data, payload, current_name, server):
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


def _seed_current_display_for_existing_generic(
    payload, current_name, existing_data, serial, server
):
    source_name = _existing_generic_source(existing_data, payload, current_name, server)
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


def _resolve_identity_result(payload, server, *, include_name_on_ok=False, used_names=None):
    current_name = str(payload.get("name", "Someone")).strip()
    gender = payload.get("gender", "Neutral")
    race = payload.get("race", UNKNOWN)
    serial = payload.get("serial")
    is_generic_client = bool(payload.get("is_generic", False))
    log_prefix = "IDENTITY" if include_name_on_ok else "IDENTITY-BATCH"
    serial_field = {"serial": serial} if serial is not None else {}

    def result(status, **fields):
        kept = {k: v for k, v in fields.items() if v is not None}
        return serial_field | {"status": status} | kept

    if is_animal_entity(current_name, race):
        return (result("ok", name=current_name) if include_name_on_ok else result("ok")), False

    existing = get_profile_file_status(server.CHARACTERS_DIR, current_name, id=serial)
    existing_data = existing.get("data")
    if is_renamed_generic_profile(existing_data):
        stored_name = str(existing_data.get("Name") or "").strip()
        if stored_name and stored_name != current_name:
            return result("rename", new_name=stored_name), True
        return result("ok", name=current_name), False

    if _seed_current_display_for_existing_generic(
        payload, current_name, existing_data, serial, server
    ):
        return (result("ok", name=current_name) if include_name_on_ok else result("ok")), False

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
        return (result("ok", name=current_name) if include_name_on_ok else result("ok")), False

    if is_canon_character_name(current_name, server.CANON_CHARACTERS):
        batch_note = log_prefix.endswith("BATCH")
        serial_note = f" (serial {serial})" if serial is not None and batch_note else ""
        logging.info(
            "%s: Canon character '%s' kept canon identity%s", log_prefix, current_name, serial_note
        )
        return result("ok", name=current_name), False

    source_name = canonical_source or current_name
    new_name, already_affixed = _seed_generic_identity(
        payload, current_name, source_name, gender, race, server, serial=serial,
        used_names=used_names,
    )
    if already_affixed:
        if include_name_on_ok:
            logging.info("%s: Seeding already-renamed generic NPC '%s' with canonical role '%s'",
                         log_prefix, current_name, source_name)
        return result("ok", name=current_name), False

    serial_note = f" (serial {serial})" if serial is not None and not include_name_on_ok else ""
    logging.info(
        "%s: Assigning unique%s name '%s' to generic NPC '%s'%s",
        log_prefix,
        f" {gender}" if include_name_on_ok else "",
        new_name,
        current_name,
        serial_note,
    )
    return result("rename", new_name=new_name), True


def handle_log_dialogue(server):
    data = request.json
    if not data:
        return jsonify({"status": "error"}), 400

    # One campaign owner for the whole handler: identity lookup, event
    # recording, and history persistence must all target the campaign this
    # turn started in, even if the player switches saves mid-flight.
    server = server.snapshot()

    npc_name = data.get("npc", "Someone")
    name_parts = str(npc_name).split("|")
    clean_npc_name = name_parts[0]
    npc_id_token = name_parts[1] if len(name_parts) > 1 else None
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

    # /log is fire-and-forget with a 5s DLL timeout: never allow LLM profile
    # generation here or the thread just burns until the DLL gives up.
    char_data = server.get_character_data(npc_name, context, id=npc_id, skip_generate=True)
    storage_id = char_data.get("ID") or npc_name
    time_prefix = server.get_current_time_prefix()

    # Merge through persist_profile_lines: it re-reads the latest file under
    # FILE_IO_LOCK, so a concurrent chat persist landing in between is kept.
    # A read-append-save here would silently clobber it.
    lines = []
    if player_message:
        lines.append(f"{time_prefix}{player_name}: {player_message}")
        server.record_event_to_history("DIALOGUE", player_name, npc_name, player_message)

    if npc_response:
        lines.append(f"{time_prefix}{npc_name}: {npc_response}")
        server.record_event_to_history("DIALOGUE", npc_name, player_name, npc_response)

    if lines:
        try:
            server.check_revision()
        except ValueError:
            return jsonify({"status": "error", "reason": "campaign changed"}), 400
        # /log carries spoken dialogue lines, so it counts as direct
        # conversation: the character listing only shows indexed IDs.
        persist_profile_lines(server, storage_id, char_data, lines, mode="talk")
    logging.info(f"LOG [{npc_name} ({storage_id})]: {npc_response}")
    return jsonify({"status": "ok"})


def handle_get_unique_identity(server):
    data = request.json
    if not data:
        return jsonify({"status": "error"}), 400
    server = server.snapshot()  # One campaign owner for the whole request.
    with _IDENTITY_ASSIGNMENT_LOCK:
        try:
            result, _ = _resolve_identity_result(data, server, include_name_on_ok=True)
        except Exception:
            logging.exception("IDENTITY: Failed to resolve identity for %s", data.get("name"))
            return jsonify({"status": "ok", "name": str(data.get("name", "Someone"))})
    return jsonify(result)


def handle_get_batch_identities(server):
    batch = request.json
    if not batch or not isinstance(batch, list):
        return jsonify([])
    server = server.snapshot()  # One campaign owner: scan, items, and saves.
    results = []
    rename_count = 0
    with _IDENTITY_ASSIGNMENT_LOCK:
        used_names = _get_used_names(server.CHARACTERS_DIR)
        for item in batch:
            if not isinstance(item, dict):
                continue
            try:
                result, renamed = _resolve_identity_result(item, server, used_names=used_names)
            except Exception:
                # Never abort the batch: omit this serial so the DLL keeps it
                # pending and retries on a later scan instead of losing up to
                # 100 renames on a global 500.
                logging.exception(
                    "IDENTITY-BATCH: Failed to resolve item serial=%s name=%s",
                    item.get("serial"),
                    item.get("name"),
                )
                continue
            results.append(result)
            if renamed:
                rename_count += 1
            assigned = result.get("new_name") or result.get("name")
            if assigned:
                used_names.add(str(assigned).strip().lower())
    if results:
        logging.info(f"IDENTITY: Batch processed {len(results)} items. Renamed: {rename_count}")
    return jsonify(results)


def handle_rename_character(server):
    data = request.json
    if not data:
        return jsonify({"status": "error"}), 400
    server = server.snapshot()  # One campaign owner for the whole request.
    with _IDENTITY_ASSIGNMENT_LOCK:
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
