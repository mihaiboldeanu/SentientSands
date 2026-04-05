import configparser
import logging
import os

from config import DEFAULT_SETTINGS, INI_KEY_MAP, INI_PATH


def _normalize_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _normalize_list(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


def _normalize_value(value, default_value):
    if isinstance(default_value, bool):
        return _normalize_bool(value)
    if isinstance(default_value, int) and not isinstance(default_value, bool):
        try:
            return int(value)
        except Exception:
            return default_value
    if isinstance(default_value, float):
        try:
            return float(value)
        except Exception:
            return default_value
    if isinstance(default_value, list):
        return _normalize_list(value)
    if value is None:
        return default_value
    return value


def normalize_settings_dict(values, defaults=None):
    defaults = defaults or DEFAULT_SETTINGS
    normalized = {}
    for key, value in values.items():
        if key not in defaults:
            normalized[key] = value
            continue
        normalized[key] = _normalize_value(value, defaults[key])
    return normalized


def flatten_settings_changes(new_settings):
    flat_changes = {}
    for key, value in new_settings.items():
        if key == "radii" and isinstance(value, dict):
            if "radiant" in value:
                flat_changes["radiant_range"] = value["radiant"]
            if "talk" in value:
                flat_changes["talk_radius"] = value["talk"]
            if "yell" in value:
                flat_changes["yell_radius"] = value["yell"]
            continue
        flat_changes[key] = value
    return normalize_settings_dict(flat_changes)


def _save_settings_raw(settings):
    try:
        config = configparser.ConfigParser()
        if os.path.exists(INI_PATH):
            config.read(INI_PATH)

        if "Settings" not in config:
            config["Settings"] = {}

        normalized = normalize_settings_dict(settings)
        for key, value in normalized.items():
            ini_key = INI_KEY_MAP.get(key)
            if not ini_key:
                continue
            if isinstance(value, list):
                config["Settings"][ini_key] = ",".join(value)
            elif isinstance(value, bool):
                config["Settings"][ini_key] = "1" if value else "0"
            else:
                config["Settings"][ini_key] = str(value)

        with open(INI_PATH, "w", encoding="utf-8") as handle:
            config.write(handle)
    except Exception as exc:
        logging.error(f"Error saving Settings to INI at {INI_PATH}: {exc}")


def load_settings():
    settings = DEFAULT_SETTINGS.copy()
    if os.path.exists(INI_PATH):
        try:
            config = configparser.ConfigParser()
            config.read(INI_PATH)
            if "Settings" in config:
                for key, default_value in DEFAULT_SETTINGS.items():
                    ini_key = INI_KEY_MAP.get(key)
                    if not ini_key or ini_key not in config["Settings"]:
                        continue
                    settings[key] = _normalize_value(config["Settings"][ini_key], default_value)
        except Exception as exc:
            logging.error(f"Error loading settings from INI: {exc}")

    return settings


def save_settings(new_settings):
    settings = load_settings()
    settings.update(flatten_settings_changes(new_settings))
    _save_settings_raw(settings)


def get_config_radii():
    settings = load_settings()
    return (
        float(settings.get("radiant_range", 100.0)),
        float(settings.get("talk_radius", 100.0)),
        float(settings.get("yell_radius", 200.0)),
    )
