"""Ordered, bounded delivery to the fixed Windows named-pipe protocol."""

import ctypes
import logging
import os
import queue
import threading
from ctypes import wintypes

from config import PIPE_PATH

PIPE_SEND_TIMEOUT_SECONDS = 2.0
_PIPE_QUEUE = queue.Queue(maxsize=64)
_PIPE_WRITER_LOCK = threading.Lock()
_PIPE_WRITER_STARTED = False
_PIPE_PENDING = None


def _reap_pending_write():
    global _PIPE_PENDING
    if _PIPE_PENDING is None:
        return True
    kernel, handle, event, *_buffers = _PIPE_PENDING
    if kernel.WaitForSingleObject(event, 0) != 0:
        return False
    kernel.CloseHandle(event)
    kernel.CloseHandle(handle)
    _PIPE_PENDING = None
    return True


def _normalize_pipe_command(cmd):
    prefixes = ("CMD:", "NPC_", "PLAYER_", "SHOW_HISTORY", "NOTIFY:")
    return cmd if cmd.startswith(prefixes) else "CMD: " + cmd


def write_pipe_message(cmd, pipe_path=PIPE_PATH):
    """Use cancellable overlapped I/O; neither connection nor writing waits forever."""
    global _PIPE_PENDING
    if os.name != "nt" or not _reap_pending_write():
        return False
    payload = cmd.encode("utf-8")
    if len(payload) > 65535:
        logging.error("Pipe message exceeds the DLL's 64KB buffer")
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    signatures = {
        "WaitNamedPipeW": ([wintypes.LPCWSTR, wintypes.DWORD], wintypes.BOOL),
        "CreateFileW": (
            [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ],
            wintypes.HANDLE,
        ),
        "CreateEventW": (
            [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR],
            wintypes.HANDLE,
        ),
        "WriteFile": (
            [
                wintypes.HANDLE,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(Overlapped),
            ],
            wintypes.BOOL,
        ),
        "WaitForSingleObject": ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
        "CancelIoEx": ([wintypes.HANDLE, ctypes.POINTER(Overlapped)], wintypes.BOOL),
        "GetOverlappedResult": (
            [
                wintypes.HANDLE,
                ctypes.POINTER(Overlapped),
                ctypes.POINTER(wintypes.DWORD),
                wintypes.BOOL,
            ],
            wintypes.BOOL,
        ),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (args, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    timeout = int(PIPE_SEND_TIMEOUT_SECONDS * 1000)
    if not kernel.WaitNamedPipeW(pipe_path, timeout):
        return False
    handle = kernel.CreateFileW(pipe_path, 0x40000000, 0, None, 3, 0x40000000, None)
    if handle == ctypes.c_void_p(-1).value:
        return False
    event = kernel.CreateEventW(None, True, False, None)
    try:
        if not event:
            return False
        overlapped = Overlapped(hEvent=event)
        written = wintypes.DWORD()
        buffer = ctypes.create_string_buffer(payload)
        done = kernel.WriteFile(
            handle, buffer, len(payload), ctypes.byref(written), ctypes.byref(overlapped)
        )
        if not done:
            if ctypes.get_last_error() != 997:  # ERROR_IO_PENDING
                return False
            if kernel.WaitForSingleObject(event, timeout) != 0:
                kernel.CancelIoEx(handle, ctypes.byref(overlapped))
                if kernel.WaitForSingleObject(event, timeout) != 0:
                    # Keep at most one operation's memory alive until cancellation finishes.
                    _PIPE_PENDING = (kernel, handle, event, overlapped, buffer, written)
                    handle = event = None
                return False
            done = kernel.GetOverlappedResult(
                handle, ctypes.byref(overlapped), ctypes.byref(written), False
            )
        return bool(done) and written.value == len(payload)
    finally:
        if event:
            kernel.CloseHandle(event)
        if handle:
            kernel.CloseHandle(handle)


def _pipe_writer_loop():
    while True:
        cmd, path, retries = _PIPE_QUEUE.get()
        try:
            if not write_pipe_message(cmd, path):
                if retries:
                    threading.Event().wait(0.2)
                    _PIPE_QUEUE.put_nowait((cmd, path, retries - 1))
                else:
                    logging.warning("Pipe delivery failed: %s", cmd[:80])
        except Exception:
            logging.exception("Pipe delivery failed")
        finally:
            _PIPE_QUEUE.task_done()


def send_to_pipe(cmd, pipe_path=PIPE_PATH):
    global _PIPE_WRITER_STARTED
    if os.name != "nt":
        return False
    cmd = _normalize_pipe_command(str(cmd))
    with _PIPE_WRITER_LOCK:
        if not _PIPE_WRITER_STARTED:
            threading.Thread(target=_pipe_writer_loop, name="pipe-writer", daemon=True).start()
            _PIPE_WRITER_STARTED = True
    try:
        _PIPE_QUEUE.put_nowait((cmd, pipe_path, 14 if "POPULATE_GENERIC:" in cmd else 0))
        return True
    except queue.Full:
        logging.warning("Pipe queue full: %s", cmd[:80])
        return False


def push_generic_names_to_dll(generic_config, send_func=send_to_pipe):
    prefixes = ",".join(generic_config.get("prefixes", []))
    keywords = ",".join(generic_config.get("keywords", []))
    return send_func(f"POPULATE_GENERIC: {prefixes}|{keywords}")
