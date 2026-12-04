"""A tiny in-process stand-in for the Slack Web API, used by the integration tests."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


class FakeSlack:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[str, str] = {}
        self._ts = 1700000000
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode()
                ctype = self.headers.get("Content-Type", "")
                if "json" in ctype:
                    params = json.loads(raw or "{}")
                else:
                    params = {k: v[0] for k, v in parse_qs(raw).items()}
                for key in ("blocks", "view"):
                    if isinstance(params.get(key), str):
                        params[key] = json.loads(params[key])
                method = self.path.rsplit("/", 1)[-1] if self.path.startswith("/api/") else "response_url"
                body = fake.handle(method, params)
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def api_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/"

    @property
    def response_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/response/abc"

    def handle(self, method: str, params: dict) -> dict:
        with self._lock:
            self.calls.append((method, params))
            if method in self.fail:
                return {"ok": False, "error": self.fail[method]}
            if method == "auth.test":
                return {"ok": True, "user_id": "UBOT", "user": "tally", "bot_id": "BBOT"}
            if method == "chat.postMessage":
                self._ts += 1
                return {"ok": True, "channel": params.get("channel"), "ts": f"{self._ts}.000100"}
            return {"ok": True}

    def of(self, method: str) -> list[dict]:
        with self._lock:
            return [p for m, p in self.calls if m == method]

    def wait_for(self, method: str, count: int = 1, timeout: float = 5.0) -> list[dict]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = self.of(method)
            if len(found) >= count:
                return found
            time.sleep(0.02)
        raise AssertionError(f"expected {count} call(s) to {method}, got {len(self.of(method))}: {self.calls}")

    def reset(self) -> None:
        with self._lock:
            self.calls.clear()
            self.fail.clear()

    def close(self) -> None:
        self.server.shutdown()
