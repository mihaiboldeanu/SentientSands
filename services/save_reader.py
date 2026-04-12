import logging
import os
import re
from services.utils import sanitize_storage_name


def get_save_root(local_app_data=None):
    local_app_data = local_app_data or os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None

    save_root = os.path.join(local_app_data, "kenshi", "save")
    if not os.path.exists(save_root):
        return None
    return save_root


def get_latest_save_dir(save_root=None, local_app_data=None):
    save_root = save_root or get_save_root(local_app_data=local_app_data)
    if not save_root:
        return None

    saves = [
        os.path.join(save_root, directory)
        for directory in os.listdir(save_root)
        if os.path.isdir(os.path.join(save_root, directory))
    ]
    if not saves:
        return None

    saves.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    return saves[0]


def scan_platoon_for_characters(platoon_path):
    try:
        with open(platoon_path, "rb") as handle:
            data = handle.read()

        matches = re.findall(b"([A-Z][a-z]{2,15})", data)
        names = []
        for match in matches:
            name = match.decode("utf-8")
            if name in ["The", "And", "But", "For", "With", "From", "This"]:
                continue
            names.append(name)
        return list(set(names))
    except Exception as exc:
        logging.error(f"Error scanning {platoon_path}: {exc}")
        return []


def build_world_index_from_save(save_dir):
    if not save_dir:
        return {}

    logging.info(f"Scanning save: {save_dir}")
    platoon_dir = os.path.join(save_dir, "platoon")
    if not os.path.exists(platoon_dir):
        return {}

    index = {}
    for filename in os.listdir(platoon_dir):
        if not filename.endswith(".platoon"):
            continue

        platoon_path = os.path.join(platoon_dir, filename)
        chars = scan_platoon_for_characters(platoon_path)
        for name in chars:
            index.setdefault(name, []).append(filename)
    return index


def build_world_index():
    latest = get_latest_save_dir()
    if not latest:
        logging.warning("No Kenshi saves found.")
        return {}
    return build_world_index_from_save(latest)


def resolve_registry_dir(mod_dir=None):
    if not mod_dir:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        mod_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))

    registry_dir = os.path.join(mod_dir, "sentient_sands_registry")
    if not os.path.exists(registry_dir):
        dev_registry = os.path.join(mod_dir, "SentientSands_Mod", "sentient_sands_registry")
        if os.path.exists(dev_registry):
            registry_dir = dev_registry

    if not os.path.exists(registry_dir):
        os.makedirs(registry_dir)
    return registry_dir


def ensure_registry_entries_for_index(index, registry_dir):
    if not registry_dir:
        return

    if not os.path.exists(registry_dir):
        os.makedirs(registry_dir)

    for name, platoons in index.items():
        clean_name = sanitize_storage_name(name)
        if not clean_name:
            continue

        reg_file = os.path.join(registry_dir, f"{clean_name.replace(' ', '_')}_init.txt")
        if not os.path.exists(reg_file):
            with open(reg_file, "w", encoding="utf-8") as handle:
                handle.write(
                    f"Registry: {name} initialized from save persistence ({platoons[0]}).\n"
                )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    idx = build_world_index()
    ensure_registry_entries_for_index(idx, resolve_registry_dir())
    for name, files in list(idx.items())[:10]:
        print(f"{name}: {files}")
