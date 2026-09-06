import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from services.llm_service import _post_completion


@pytest.mark.parametrize("mode", ["normal", "body", "headers"])
def test_real_http_response_and_trickle_deadline(mode):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body = json.dumps({"echo": data}).encode()
            try:
                if mode == "headers":
                    for byte in b"HTTP/1.0 200 OK\r\nContent-Length: 1\r\n\r\nx":
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(0.08)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if mode == "body":
                    for byte in body:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(0.08)
                else:
                    self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    try:
        server = HTTPServer(("127.0.0.1", 0), Handler)
    except PermissionError:
        pytest.skip("Sandbox blocks loopback sockets; run this file with socket permission")
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    started = time.monotonic()
    try:
        try:
            status, body = _post_completion(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                {"Content-Type": "application/json"},
                {"test": "value"},
                (0.2, 0.3),
            )
            if mode == "normal":
                assert status == 200 and json.loads(body) == {"echo": {"test": "value"}}
            else:
                # A deadline can terminate a body read as EOF; JSON parsing rejects the fragment.
                with pytest.raises(ValueError):
                    json.loads(body)
        except (OSError, http.client.HTTPException):
            assert mode != "normal"
        assert time.monotonic() - started < 1.2
    finally:
        server.server_close()
        thread.join(timeout=2)
