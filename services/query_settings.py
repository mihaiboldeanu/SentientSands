import json
import logging
import os

from services.utils import clean_string, coerce_bool, coerce_float, coerce_int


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

    # Special cases
    new_model = data.get("current_model")
    if new_model and new_model in server.MODELS_CONFIG:
        server.CURRENT_MODEL_KEY = new_model
        changes["current_model"] = server.CURRENT_MODEL_KEY
        logging.info(f"Model switched to: {server.CURRENT_MODEL_KEY}")

    campaign = data.get("current_campaign")
    if campaign and server.switch_campaign(campaign):
        changes["current_campaign"] = server.ACTIVE_CAMPAIGN
        logging.info(f"Campaign switched to: {server.ACTIVE_CAMPAIGN}")

    radii = data.get("radii")
    if radii and isinstance(radii, dict):
        for key, pipe_var in {
            "radiant": "g_radiantRange",
            "talk": "g_proximityRadius",
            "yell": "g_yellRadius",
        }.items():
            val = radii.get(key)
            if val is not None:
                server.send_to_pipe(f"SET_CONFIG: {pipe_var}: {val}")
        changes["radii"] = radii

    # Mapped settings
    settings_map = {
        "enable_ambient": ("enable_ambient", coerce_bool, "g_enableAmbient"),
        "debug_commands": ("debug_commands", coerce_bool, None),
        "ambient_timer": ("radiant_delay", coerce_int, "g_ambientIntervalSeconds"),
        "min_faction_relation": ("min_faction_relation", coerce_int, "g_minFactionRelation"),
        "max_faction_relation": ("max_faction_relation", coerce_int, "g_maxFactionRelation"),
        "global_events_count": ("global_events_count", coerce_int, None),
        "synthesis_timer": ("synthesis_interval_minutes", coerce_int, None),
        "dialogue_speed": ("dialogue_speed_seconds", coerce_int, "g_dialogueSpeedSeconds"),
        "bubble_life": ("bubble_life", coerce_float, "g_speechBubbleLife"),
        "language": ("language", clean_string, None),
    }

    for key, (target_key, coerce_fn, pipe_var) in settings_map.items():
        val = data.get(key)
        if val is not None:
            try:
                coerced = coerce_fn(val)
                changes[target_key] = coerced
                if pipe_var:
                    pipe_val = (
                        "1"
                        if isinstance(coerced, bool) and coerced
                        else ("0" if isinstance(coerced, bool) else coerced)
                    )
                    server.send_to_pipe(f"SET_CONFIG: {pipe_var}: {pipe_val}")
                logging.info(f"{key} set to: {coerced}")
            except Exception as exc:
                logging.warning(f"Failed to coerce {key}: {exc}")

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
