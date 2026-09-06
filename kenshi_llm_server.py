# Sentient Sands - Kenshi AI Mod
# Copyright (C) 2026 Sentient Sands Team
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

import json
import logging
import logging.handlers
import os
import subprocess
import sys
import time
import traceback

_BOOTSTRAP_LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs")
_BOOTSTRAP_LOG_FILE = os.path.join(_BOOTSTRAP_LOG_DIR, "bootstrap.log")
_BOOTSTRAP_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _bootstrap_log(message):
    try:
        if not os.path.exists(_BOOTSTRAP_LOG_DIR):
            os.makedirs(_BOOTSTRAP_LOG_DIR)
        with open(_BOOTSTRAP_LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message}\n")
    except Exception:
        logging.exception("Failed to write bootstrap log")


if _BOOTSTRAP_SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _BOOTSTRAP_SCRIPT_DIR)
    _bootstrap_log(f"Prepended script dir to sys.path: {_BOOTSTRAP_SCRIPT_DIR}")

try:
    from flask import Flask, jsonify, request
    from werkzeug.exceptions import HTTPException

    from config import (
        CAMPAIGNS_DIR,
        DEFAULT_SETTINGS,
        KENSHI_MOD_DIR,
        KENSHI_SERVER_DIR,
        SCRIPT_DIR,
        SERVER_BOOTSTRAP_CONFIG,
        TEMPLATES_DIR,
    )
    from core.background_tasks import start_background_threads
    from core.initialization import bootstrap_server_runtime
    from core.runtime_context import RuntimeDependencies, ServerRuntime
    from routes.chat_routes import register_chat_routes
    from routes.data_routes import register_data_routes
    from routes.identity_routes import register_identity_routes
    from services.llm_service import LLMService
    from services.pipe_service import push_generic_names_to_dll as push_generic_names_to_dll_service
    from services.pipe_service import send_to_pipe
    from services.settings_store import (
        _save_settings_raw,
        get_config_radii,
        load_settings,
        save_settings,
    )
except Exception as exc:
    _bootstrap_log(f"Fatal import failure: {exc!r}")
    _bootstrap_log(traceback.format_exc())
    raise


TEST_MODE_ENV = SERVER_BOOTSTRAP_CONFIG["test_mode_env"]
SERVER_HOST = SERVER_BOOTSTRAP_CONFIG["default_host"]
SERVER_PORT = SERVER_BOOTSTRAP_CONFIG["default_port"]
_LOGGING_READY = False
_LOG_DIR = os.path.join(SCRIPT_DIR, "..", "logs")
_LOG_FILE = os.path.join(_LOG_DIR, "server.log")
_DEBUG_FILE = os.path.join(KENSHI_SERVER_DIR, "debug.log")


def configure_logging():
    global _LOGGING_READY
    if os.environ.get(TEST_MODE_ENV) == "1":
        return logging.getLogger("kenshi_debug")
    if _LOGGING_READY:
        return logging.getLogger("kenshi_debug")

    log_fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    if not os.path.exists(_LOG_DIR):
        try:
            os.makedirs(_LOG_DIR)
        except Exception:
            logging.exception("Failed to create log directory: %s", _LOG_DIR)

    try:
        file_handler = logging.handlers.RotatingFileHandler(
            _LOG_FILE, maxBytes=512 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(log_fmt)

        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(log_fmt)

        debug_handler = logging.handlers.RotatingFileHandler(
            _DEBUG_FILE, maxBytes=1024 * 1024, backupCount=1, encoding="utf-8"
        )
        debug_handler.setFormatter(log_fmt)
        debug_handler.setLevel(logging.DEBUG)

        logging.basicConfig(
            level=logging.INFO, handlers=[stream_handler, file_handler, debug_handler], force=True
        )

        debug_logger = logging.getLogger("kenshi_debug")
        debug_logger.setLevel(logging.DEBUG)
        debug_logger.handlers = []
        debug_logger.addHandler(debug_handler)
        debug_logger.propagate = False
    except Exception as exc:
        logging.basicConfig(level=logging.INFO, force=True)
        logging.error(f"Failed to initialize file logging: {exc}")
        debug_logger = logging.getLogger("kenshi_debug")

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    _LOGGING_READY = True
    return debug_logger


def kill_old_servers(port=SERVER_PORT):
    """Terminate stale server listeners on our exact port before binding.

    Parses netstat columns strictly: the local-address column must end with
    `:PORT` exactly (`:50001` must not match port 5000), and a malformed line
    is skipped instead of aborting the whole cleanup.
    """
    try:
        result = subprocess.run(["netstat", "-aon"], capture_output=True, text=True, shell=True)
    except Exception as exc:
        logging.warning(f"Port cleanup diagnostic: {exc}")
        return

    target_suffix = f":{port}"
    for line in result.stdout.splitlines():
        try:
            parts = line.split()
            if len(parts) < 4 or "LISTENING" not in line.upper():
                continue
            local_addr = parts[1]
            if not local_addr.upper().endswith(target_suffix.upper()):
                continue
            pid = int(parts[-1])
        except (ValueError, IndexError):
            continue
        if pid <= 0 or pid == os.getpid():
            continue
        try:
            logging.info(f"Terminating old server process (PID {pid}) on port {port}...")
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, shell=True)
            time.sleep(1)
        except Exception as exc:
            logging.warning(f"Could not terminate PID {pid}: {exc}")


def _build_runtime_dependencies(debug_logger):
    return RuntimeDependencies(
        CAMPAIGNS_DIR=CAMPAIGNS_DIR,
        KENSHI_MOD_DIR=KENSHI_MOD_DIR,
        TEMPLATES_DIR=TEMPLATES_DIR,
        push_generic_names_to_dll_service=push_generic_names_to_dll_service,
        send_to_pipe=send_to_pipe,
        save_settings_raw=_save_settings_raw,
        get_config_radii=get_config_radii,
        load_settings=load_settings,
        save_settings=save_settings,
        debug_logger=debug_logger,
    )


def build_runtime(debug_logger=None):
    debug_logger = debug_logger or configure_logging()
    llm_service = LLMService(debug_logger=debug_logger)
    return ServerRuntime(
        llm_service,
        DEFAULT_SETTINGS,
        KENSHI_SERVER_DIR,
        _build_runtime_dependencies(debug_logger),
    )


def register_error_handler(app, debug_logger):
    @app.errorhandler(Exception)
    def handle_exception(exc):
        if isinstance(exc, HTTPException):
            return exc
        logging.error(f"UNHANDLED SERVER EXCEPTION: {str(exc)}")
        debug_logger.error(f"UNHANDLED SERVER EXCEPTION STACK:\n{traceback.format_exc()}")
        try:
            if request.json:
                debug_logger.debug(f"Offending Request JSON: {json.dumps(request.json, indent=2)}")
        except Exception:
            debug_logger.exception("Failed to log offending request JSON")
        return jsonify({"error": str(exc), "status": "error"}), 500


def create_app(runtime=None, start_background=False, cleanup_port=False, bootstrap_runtime=True):
    debug_logger = configure_logging()
    if cleanup_port:
        kill_old_servers()

    app = Flask(__name__, template_folder=os.path.join(KENSHI_SERVER_DIR, "templates"))
    app.config["JSON_AS_ASCII"] = True
    register_error_handler(app, debug_logger)

    runtime = runtime or build_runtime(debug_logger=debug_logger)
    if bootstrap_runtime:
        bootstrap_server_runtime(runtime)

    register_identity_routes(app, runtime)
    register_chat_routes(app, runtime)
    register_data_routes(app, runtime)

    if start_background:
        start_background_threads(runtime)

    return app, runtime


TEST_MODE = os.environ.get(TEST_MODE_ENV) == "1"
app, runtime = create_app(
    start_background=not TEST_MODE,
    cleanup_port=not TEST_MODE,
    bootstrap_runtime=not TEST_MODE,
)


if __name__ == "__main__":
    logging.info(f"Kenshi LLM Server Starting on port {SERVER_PORT}...")
    for bind_attempt in range(5):
        try:
            app.run(host=SERVER_HOST, port=SERVER_PORT, threaded=True)
            break
        except OSError as exc:
            _bootstrap_log(
                f"Bind failed (attempt {bind_attempt + 1}/5) on port {SERVER_PORT}: {exc}"
            )
            kill_old_servers()
            time.sleep(2)
    else:
        _bootstrap_log(f"Giving up binding port {SERVER_PORT} after 5 attempts")
        raise SystemExit(1)
