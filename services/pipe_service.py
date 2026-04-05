import logging

PIPE_PATH = r"\\.\pipe\SentientSands"


def send_to_pipe(cmd, pipe_path=PIPE_PATH):
    """Robust pipe transmission. Prepends CMD: if not already present."""
    if not (
        cmd.startswith("CMD:")
        or cmd.startswith("NPC_")
        or cmd.startswith("PLAYER_")
        or cmd.startswith("SHOW_HISTORY")
        or cmd.startswith("NOTIFY:")
    ):
        cmd = "CMD: " + cmd

    try:
        with open(pipe_path, "wb") as handle:
            handle.write(cmd.encode("utf-8"))
    except Exception as exc:
        logging.exception(f"Failed to send to pipe: {exc}")


def push_generic_names_to_dll(generic_config, send_func=send_to_pipe):
    """Sync generic name lists to the C++ renamer via pipe."""
    try:
        prefixes = generic_config.get("prefixes", [])
        keywords = generic_config.get("keywords", [])
        send_func(f"POPULATE_GENERIC: {','.join(prefixes)}|{','.join(keywords)}")
        logging.info("PIPE: Synced generic name lists to DLL")
    except Exception as exc:
        logging.error(f"Failed to sync generic names to DLL: {exc}")
