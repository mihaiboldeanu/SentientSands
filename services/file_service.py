import json
import logging
import os


def read_json_file(path, default=None, log_label=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception as exc:
        label = log_label or os.path.basename(path)
        logging.error(f"Failed to load {label}: {exc}")
        return default


def load_json_with_defaults(path, default, log_label=None):
    from copy import deepcopy

    if not os.path.exists(path):
        return deepcopy(default)
    data = read_json_file(path, default=None, log_label=log_label or os.path.basename(path))
    if not isinstance(data, dict):
        return deepcopy(default)
    merged = deepcopy(default)
    merged.update(data)
    return merged


def write_json_file(path, data, *, indent=2, ensure_ascii=False, log_label=None):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=indent, ensure_ascii=ensure_ascii)
        return True
    except Exception as exc:
        label = log_label or os.path.basename(path)
        logging.error(f"Failed to save {label}: {exc}")
        return False


def read_text_file(path, default="", *, strip=False, log_label=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        return content.strip() if strip else content
    except Exception as exc:
        label = log_label or os.path.basename(path)
        logging.error(f"Failed to read {label}: {exc}")
        return default


def read_text_lines(path, default=None, *, strip_newlines=False, log_label=None):
    if not os.path.exists(path):
        return [] if default is None else default
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
        if strip_newlines:
            return [line.rstrip("\n") for line in lines]
        return lines
    except Exception as exc:
        label = log_label or os.path.basename(path)
        logging.error(f"Failed to read {label}: {exc}")
        return [] if default is None else default


def write_text_file(path, content, *, log_label=None):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return True
    except Exception as exc:
        label = log_label or os.path.basename(path)
        logging.error(f"Failed to write {label}: {exc}")
        return False


def append_text_file(path, content, *, log_label=None):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(content)
        return True
    except Exception as exc:
        label = log_label or os.path.basename(path)
        logging.error(f"Failed to append {label}: {exc}")
        return False


def load_canon_characters(path):
    canon_characters = read_json_file(path, default={}, log_label="canon_characters.json") or {}
    if not isinstance(canon_characters, dict):
        logging.error("canon_characters.json must contain an object keyed by lowercase names.")
        return {}
    logging.info(f"Loaded {len(canon_characters)} canon characters.")
    return canon_characters


def resolve_mod_file(mode_dir, filename):
    """
    Helper to find a file in the mod directory.
    Normally files are in KENSHI_MOD_DIR (the root of the mod).
    During development they might be in a 'SentientSands_Mod' subdirectory.
    """
    path = os.path.join(mode_dir, filename)
    if os.path.exists(path):
        return path

    dev_path = os.path.join(mode_dir, "SentientSands_Mod", filename)
    if os.path.exists(dev_path):
        return dev_path

    alt_path = os.path.join(os.path.dirname(mode_dir), "SentientSands_Mod", filename)
    if os.path.exists(alt_path):
        return alt_path

    return path
