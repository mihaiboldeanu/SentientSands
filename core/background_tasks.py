import ctypes
import logging
import os
import queue
import threading
import time


def start_background_threads(server):
    threading.Thread(target=lambda: _synthesis_loop(server), daemon=True).start()
    threading.Thread(target=lambda: _player2_ping_loop(server), daemon=True).start()
    threading.Thread(target=lambda: _monitor_kenshi_process(server), daemon=True).start()


def _synthesis_loop(server):
    logging.info("NARRATIVE: Synthesis background loop started.")
    elapsed_minutes = 0
    while True:
        try:
            settings = server.load_settings()
            interval = settings.get("synthesis_interval_minutes", 60)
            if interval < 1:
                interval = 1

            server.SYNTHESIS_STATUS["interval"] = interval

            if elapsed_minutes >= interval:
                logging.info(f"NARRATIVE: Interval shortened ({interval}m). Triggering synthesis.")
                server.generate_global_narrative_thread()
                elapsed_minutes = 0
                server.SYNTHESIS_STATUS["elapsed"] = 0
                continue

            for _ in range(6):
                time.sleep(10)

            speed = server.PLAYER_CONTEXT.get("gamespeed", 1.0)
            if speed > 0.1:
                elapsed_minutes += 1
                server.SYNTHESIS_STATUS["elapsed"] = elapsed_minutes
                if elapsed_minutes % 10 == 0:
                    logging.info(
                        f"NARRATIVE: Timer progress: {elapsed_minutes}/{interval} minutes."
                    )

            if elapsed_minutes >= interval:
                logging.info(
                    f"NARRATIVE: Timer reached ({interval}m). Triggering periodic synthesis."
                )
                server.generate_global_narrative_thread()
                elapsed_minutes = 0
                server.SYNTHESIS_STATUS["elapsed"] = 0

        except Exception as exc:
            logging.error(f"Error in synthesis loop: {exc}")
            time.sleep(60)


def _player2_ping_loop(server):
    logging.debug("HEALTH: Player2 background thread initialized.")
    while True:
        try:
            model_entry = server.MODELS_CONFIG.get(server.CURRENT_MODEL_KEY)
            if model_entry and model_entry.get("provider") == "player2":
                if (
                    not server.llm_service.player2_session_key
                    and server.llm_service.refresh_player2_session()
                ):
                    logging.info("HEALTH: Player2 session authorized at startup.")
                server.llm_service.ping_player2_health(server.PROVIDERS_CONFIG)
        except Exception as exc:
            logging.error(f"Error in player2 background thread: {exc}")

        time.sleep(60)


def _monitor_kenshi_process(server):
    try:
        ppid = os.getppid()
        if ppid <= 1:
            logging.info("SYSTEM: Parent PID is 0 or 1, skipping auto-shutdown monitor.")
            return

        logging.info(f"SYSTEM: Monitoring parent process (PID {ppid}) for auto-shutdown.")
        process_query_information = 0x0400
        still_active = 259
        kernel32 = ctypes.windll.kernel32

        while True:
            handle = kernel32.OpenProcess(process_query_information, False, ppid)
            if not handle:
                logging.info(
                    f"SYSTEM: Parent Kenshi process (PID {ppid}) no longer found."
                    " Shutting down server."
                )
                os._exit(0)

            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                if exit_code.value != still_active:
                    kernel32.CloseHandle(handle)
                    logging.info(
                        f"SYSTEM: Parent Kenshi process (PID {ppid}) has exited."
                        " Shutting down server."
                    )
                    os._exit(0)
            else:
                kernel32.CloseHandle(handle)
                logging.info(
                    "SYSTEM: Failed to query parent process state. Assuming it closed."
                    " Shutting down server."
                )
                os._exit(0)

            kernel32.CloseHandle(handle)
            time.sleep(5)

    except Exception as exc:
        logging.error(f"SYSTEM: Error in kenshi process monitor: {exc}")


class BackgroundWork:
    """One bounded worker; duplicate pending work for an NPC is coalesced."""

    def __init__(self):
        self.queue = queue.Queue(maxsize=32)
        self.pending = set()
        self.lock = threading.Lock()
        self.started = False

    def submit(self, key, function):
        with self.lock:
            if key in self.pending:
                return False
            try:
                self.queue.put_nowait((key, function))
            except queue.Full:
                logging.warning("Background queue full; deferring %s", key)
                return False
            self.pending.add(key)
            if not self.started:
                threading.Thread(target=self.run, name="npc-background", daemon=True).start()
                self.started = True
        return True

    def run(self):
        while True:
            key, function = self.queue.get()
            continuation = None
            try:
                continuation = function()
            except Exception:
                logging.exception("Background work failed: %s", key)
            finally:
                with self.lock:
                    self.pending.discard(key)
                self.queue.task_done()
            if callable(continuation):
                self.submit(key, continuation)
