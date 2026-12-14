#!/usr/bin/env python3
# =============================================================================
# mlx/tests/fixtures/fake_mlx_serve.py
#
# Standard-library fake mlx-serve for gateway process-lifecycle tests.
# Behavior is selected by FAKE_MLX_MODE; the PID and full argv are written to
# FAKE_MLX_PID_FILE and FAKE_MLX_ARGV_FILE. It binds only the requested
# loopback address and never touches model weights, Metal or the real cache.
# =============================================================================

import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = os.environ.get("FAKE_MLX_MODE", "normal")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            if MODE == "delay-health":
                time.sleep(30)
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw)

        if self.path == "/v1/load-model":
            if MODE == "fail-load":
                self._json(503, {"error": "load failed"})
            elif MODE == "malformed-mgmt":
                self._json(200, {"garbage": True})
            else:
                self._json(200, {"model": {"id": body.get("model"), "loaded": True}})
        elif self.path == "/v1/unload-model":
            self._json(200, {"model": {"id": body.get("model"), "loaded": False}})
        elif self.path == "/v1/models":
            self._json(200, {"object": "list", "data": []})
        elif self.path == "/v1/chat/completions" and MODE == "hang-stream":
            self._hang_stream()
        else:
            self._json(200, {"choices": []})

    def _json(self, status: int, payload: object) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _hang_stream(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        try:
            while True:
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def log_message(self, fmt, *args):  # noqa: ANN001, ANN201
        sys.stderr.write("fake-mlx %s\n" % (fmt % args))


def main() -> None:
    argv = sys.argv[1:]
    host = "127.0.0.1"
    port = 0

    if "--host" in argv:
        host = argv[argv.index("--host") + 1]
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])

    pid_file = os.environ.get("FAKE_MLX_PID_FILE")
    argv_file = os.environ.get("FAKE_MLX_ARGV_FILE")

    if pid_file:
        with open(pid_file, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))

    if argv_file:
        with open(argv_file, "w", encoding="utf-8") as handle:
            json.dump(sys.argv, handle)

    if MODE == "exit-immediately":
        sys.exit(3)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True

    if MODE == "ignore-sigterm":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    else:

        def stop(signum: int, frame: object) -> None:
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)

    server.serve_forever()
    server.server_close()


if __name__ == "__main__":
    main()
