"""HTTP layer. Standard library only, loopback only.

Any web page open in the same browser can send requests to 127.0.0.1, so every
request must name this server in ``Host`` (blocks DNS rebinding) and every POST
must carry the per-run token that only the served page knows.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .chat import Backend
from .gate import Gate, GateError

BIND_HOST = "127.0.0.1"
MAX_BODY = 8192
STATIC = Path(__file__).parent / "static"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
CSP = (
    "default-src 'self'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def build_server(
    port: int,
    gate: Gate,
    backend: Backend,
    backend_name: str,
    read_state: Callable[[], dict[str, Any]],
) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # seconds a silent connection may hold a thread

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Any) -> None:
            self._reply(status, json.dumps(data).encode(), "application/json")

        def _host_ok(self) -> bool:
            port_now = self.connection.getsockname()[1]
            return self.headers.get("Host") in (f"127.0.0.1:{port_now}", f"localhost:{port_now}")

        def do_GET(self) -> None:
            if not self._host_ok():
                self._json(403, {"error": "Wrong host."})
            elif self.path == "/api/state":
                self._json(200, {**read_state(), "pending": gate.pending(), "chat": backend_name})
            elif self.path in FILES:
                name, content_type = FILES[self.path]
                body = (STATIC / name).read_bytes().replace(b"__TOKEN__", token.encode())
                self._reply(200, body, content_type)
            else:
                self._json(404, {"error": "Not found."})

        def do_POST(self) -> None:
            origin = self.headers.get("Origin")
            if (
                not self._host_ok()
                or (origin is not None and origin != f"http://{self.headers.get('Host')}")
                or self.headers.get("Content-Type") != "application/json"
                or not secrets.compare_digest(
                    self.headers.get("X-Token", "").encode(), token.encode()
                )
            ):
                self._json(403, {"error": "Refused. Reload the page."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                self._json(400, {"error": "Bad request."})
                return

            try:
                if self.path == "/api/chat":
                    self._json(200, self._chat(str(body.get("message", ""))[:1000]))
                elif self.path == "/api/confirm":
                    self._json(200, gate.confirm(str(body.get("id", ""))))
                elif self.path == "/api/cancel":
                    self._json(200, {"cancelled": gate.cancel(str(body.get("id", "")))})
                else:
                    self._json(404, {"error": "Not found."})
            except GateError as exc:
                self._json(409, {"error": str(exc)})

        def _chat(self, message: str) -> dict[str, Any]:
            plan = backend(message, gate.tools(), read_state()["console"])
            actions = []
            for call in plan.calls:
                try:
                    actions.append(gate.propose(call.get("tool", ""), call.get("arguments", {})))
                except (GateError, AttributeError) as exc:
                    actions.append({"status": "refused", "error": str(exc)})
            return {"reply": plan.reply, "actions": actions}

    return ThreadingHTTPServer((BIND_HOST, port), Handler)
