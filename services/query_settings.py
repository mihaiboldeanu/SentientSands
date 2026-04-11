import json
import logging
import os


def build_settings_payload(server):
    settings = server.load_settings()
    radiant_radius, talk_radius, yell_radius = server.get_config_radii()
    campaigns = []
    if os.path.exists(server.CAMPAIGNS_DIR):
        campaigns = [
            directory
            for directory in os.listdir(server.CAMPAIGNS_DIR)
            if os.path.isdir(os.path.join(server.CAMPAIGNS_DIR, directory))
        ]

    models_by_provider = {}
    for key, value in server.MODELS_CONFIG.items():
        provider = value.get("provider", "unknown")
        models_by_provider.setdefault(provider, []).append(key)

    current_provider = server.MODELS_CONFIG.get(server.CURRENT_MODEL_KEY, {}).get(
        "provider", "unknown"
    )
    return {
        "status": "ok",
        "models": models_by_provider,
        "all_models": server.MODELS_CONFIG,
        "providers": list(server.PROVIDERS_CONFIG.keys()),
        "current": server.CURRENT_MODEL_KEY,
        "current_provider": current_provider,
        "campaigns": campaigns,
        "current_campaign": server.ACTIVE_CAMPAIGN,
        "enable_ambient": settings.get("enable_ambient", True),
        "ambient_timer": settings.get("radiant_delay", 240),
        "synthesis_timer": settings.get("synthesis_interval_minutes", 15),
        "global_events_count": settings.get("global_events_count", 5),
        "dialogue_speed": settings.get("dialogue_speed_seconds", 5),
        "bubble_life": settings.get("bubble_life", 5),
        "radii": {
            "radiant": settings.get("radiant_range", radiant_radius),
            "talk": settings.get("talk_radius", talk_radius),
            "yell": settings.get("yell_radius", yell_radius),
        },
        "language": settings.get("language", "English"),
        "enable_debug_logs": settings.get("enable_debug_logs", True),
        "debug_commands": settings.get("debug_commands", False),
        "supported_languages": list(server.LOCALIZATION_CONFIG.keys()),
        "ui_translation": server.LOCALIZATION_CONFIG.get(settings.get("language", "English"), {}),
    }, 200


def apply_settings_update(server, data):
    logging.info(f"Received settings update request: {json.dumps(data)}")
    changes = {}

    new_model = data.get("current_model")
    if new_model and new_model in server.MODELS_CONFIG:
        server.CURRENT_MODEL_KEY = new_model
        changes["current_model"] = server.CURRENT_MODEL_KEY
        logging.info(f"Model switched to: {server.CURRENT_MODEL_KEY}")

    enable_ambient = data.get("enable_ambient")
    if enable_ambient is not None:
        changes["enable_ambient"] = enable_ambient
        server.send_to_pipe(f"SET_CONFIG: g_enableAmbient: {'1' if enable_ambient else '0'}")
        logging.info(f"Ambient enabled set to: {enable_ambient}")

    debug_commands = data.get("debug_commands")
    if debug_commands is not None:
        changes["debug_commands"] = bool(debug_commands)
        logging.info(f"Debug commands enabled set to: {bool(debug_commands)}")

    ambient_timer = data.get("ambient_timer")
    if ambient_timer is not None:
        value = int(ambient_timer)
        changes["radiant_delay"] = value
        server.send_to_pipe(f"SET_CONFIG: g_ambientIntervalSeconds: {value}")
        logging.info(f"Radiant delay set to: {value}")

    radii = data.get("radii")
    if radii:
        radiant = radii.get("radiant")
        talk = radii.get("talk")
        yell = radii.get("yell")
        if radiant is not None:
            server.send_to_pipe(f"SET_CONFIG: g_radiantRange: {radiant}")
        if talk is not None:
            server.send_to_pipe(f"SET_CONFIG: g_proximityRadius: {talk}")
        if yell is not None:
            server.send_to_pipe(f"SET_CONFIG: g_yellRadius: {yell}")
        changes["radii"] = radii

    min_rel = data.get("min_faction_relation")
    if min_rel is not None:
        server.send_to_pipe(f"SET_CONFIG: g_minFactionRelation: {min_rel}")
        changes["min_faction_relation"] = min_rel

    lang = data.get("language")
    if lang is not None:
        changes["language"] = lang
        logging.info(f"Language set to: {lang}")

    max_rel = data.get("max_faction_relation")
    if max_rel is not None:
        server.send_to_pipe(f"SET_CONFIG: g_maxFactionRelation: {max_rel}")
        changes["max_faction_relation"] = max_rel

    global_events_count = data.get("global_events_count")
    if global_events_count is not None:
        try:
            value = int(global_events_count)
            changes["global_events_count"] = value
            logging.info(f"Global events count set to: {value}")
        except Exception:
            pass

    synthesis_timer = data.get("synthesis_timer")
    if synthesis_timer is not None:
        try:
            value = int(synthesis_timer)
            changes["synthesis_interval_minutes"] = value
            logging.info(f"Synthesis timer set to: {value} minutes")
        except Exception:
            pass

    dialogue_speed = data.get("dialogue_speed")
    if dialogue_speed is not None:
        try:
            value = int(dialogue_speed)
            changes["dialogue_speed_seconds"] = value
            server.send_to_pipe(f"SET_CONFIG: g_dialogueSpeedSeconds: {value}")
            logging.info(f"Dialogue speed set to: {value} seconds")
        except Exception:
            pass

    bubble_life = data.get("bubble_life")
    if bubble_life is not None:
        try:
            value = float(bubble_life)
            changes["bubble_life"] = value
            server.send_to_pipe(f"SET_CONFIG: g_speechBubbleLife: {value}")
            logging.info(f"Bubble life set to: {value} seconds")
        except Exception:
            pass

    campaign = data.get("current_campaign")
    if campaign and server.switch_campaign(campaign):
        changes["current_campaign"] = server.ACTIVE_CAMPAIGN
        logging.info(f"Campaign switched to: {server.ACTIVE_CAMPAIGN}")

    if changes:
        server.save_settings(changes)
        logging.info(f"Successfully saved {len(changes)} setting changes.")
        return {"status": "ok", **changes}, 200

    return {"status": "error", "message": "No valid settings provided"}, 400


def get_models_payload(server):
    server.load_configs()
    settings = server.load_settings()
    return {
        "status": "ok",
        "models": server.MODELS_CONFIG,
        "providers": list(server.PROVIDERS_CONFIG.keys()),
        "current": server.CURRENT_MODEL_KEY,
        "enable_ambient": settings.get("enable_ambient", True),
    }, 200


__all__ = [
    "apply_settings_update",
    "build_settings_payload",
    "get_models_payload",
]
