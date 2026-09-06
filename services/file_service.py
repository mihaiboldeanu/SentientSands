import json
import logging
import os
import tempfile
import threading
from functools import wraps

# Callers hold this lock across read/modify/write transactions; writers also acquire it.
FILE_IO_LOCK = threading.RLock()


def _atomic_write(path, write_op, binary=False):
    """Write via temp file + os.replace so readers never see partial content."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=parent or ".", prefix=".tmp_", suffix=os.path.basename(path) + ".bak"
    )
    try:
        with os.fdopen(fd, "wb" if binary else "w", encoding=None if binary else "utf-8") as handle:
            write_op(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        return True
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def read_json_file(path, default=None, log_label=None, *, expected_type=None):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read {log_label or path}: {exc}") from exc
    if expected_type and not isinstance(data, expected_type):
        raise ValueError(f"{log_label or path} must contain {expected_type.__name__}")
    return data


def load_json_with_defaults(path, default, log_label=None):
    from copy import deepcopy

    if not os.path.exists(path):
        return deepcopy(default)
    data = read_json_file(path, default=None, log_label=log_label or os.path.basename(path))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain an object")
    merged = deepcopy(default)
    merged.update(data)
    return merged


def write_json_file(path, data, *, indent=2, ensure_ascii=False, log_label=None):
    with FILE_IO_LOCK:
        return _atomic_write(
            path, lambda handle: json.dump(data, handle, indent=indent, ensure_ascii=ensure_ascii)
        )


def read_text_file(path, default="", *, strip=False, log_label=None):
    try:
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        return content.strip() if strip else content
    except FileNotFoundError:
        return default


def read_text_lines(path, default=None, *, strip_newlines=False, log_label=None):
    content = read_text_file(path, default=None, log_label=log_label)
    if content is None:
        return [] if default is None else default
    return content.splitlines(keepends=not strip_newlines)


def write_text_file(path, content, *, log_label=None):
    with FILE_IO_LOCK:
        return _atomic_write(path, lambda handle: handle.write(content))


def append_text_file(path, content, *, log_label=None):
    with FILE_IO_LOCK:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(content)
        return True


def load_canon_characters(path):
    canon_characters = read_json_file(path, default={}, log_label="canon_characters.json") or {}
    if not isinstance(canon_characters, dict):
        logging.error("canon_characters.json must contain an object keyed by lowercase names.")
        return {}
    logging.info(f"Loaded {len(canon_characters)} canon characters.")
    return canon_characters


def file_transaction(function):
    """Serialize a small disk transaction, never an LLM call."""

    @wraps(function)
    def locked(*args, **kwargs):
        with FILE_IO_LOCK:
            return function(*args, **kwargs)

    return locked
