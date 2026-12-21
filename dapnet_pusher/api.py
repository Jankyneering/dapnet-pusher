from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

log = logging.getLogger("dapnet_pusher.api")

MAX_BODY = 65536


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class ManagementAPI:
    """Optional HTTP API for subscriber self-service (transmitter mode only).

    Enabled by setting API_KEY. The operator key enrolls new subscribers
    (POST /subscribers); each subscriber then manages its own watch list with
    the personal auth_key returned at enrollment. Static subscribers from
    SUBSCRIBERS/SUBSCRIBERS_FILE are read-only through this API.
    """

    def __init__(self, bridge, host: str, port: int, api_key: str):
        self.bridge = bridge
        self.host = host
        self.port = port
        self.api_key = api_key
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int | None:
        return self.server.server_address[1] if self.server else None

    def start(self) -> None:
        if self.server is not None:
            return
        self.server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        log.info(
            "management API listening on http://%s:%d (X-API-Key required)",
            self.host, self.bound_port,
        )

    def stop(self) -> None:
        server = self.server
        self.server = None
        if server is not None:
            server.shutdown()
            server.server_close()
            log.info("management API stopped")

    def _make_handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, obj) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise ApiError(413, "request body too large")
                raw = self.rfile.read(length) if length else b""
                try:
                    return json.loads(raw or b"{}")
                except ValueError as exc:
                    raise ApiError(400, f"invalid JSON body: {exc}") from exc

            def _key(self) -> str:
                authorization = self.headers.get("Authorization") or ""
                if authorization.startswith("Bearer "):
                    return authorization[len("Bearer "):].strip()
                return (self.headers.get("X-API-Key") or "").strip()

            def _authorize(self, name: str | None = None) -> None:
                key = self._key()
                if not key:
                    raise ApiError(401, "missing API key (X-API-Key or Authorization: Bearer header)")
                if api.api_key and hmac.compare_digest(key, api.api_key):
                    return
                if name:
                    subscriber = api.bridge.get_subscriber_entry(name)
                    if (
                        subscriber is not None
                        and subscriber.managed == "api"
                        and subscriber.auth_hash
                    ):
                        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
                        if hmac.compare_digest(digest, subscriber.auth_hash):
                            return
                raise ApiError(403, "invalid API key")

            def _handle(self, method: str) -> None:
                try:
                    path = urlsplit(self.path).path.rstrip("/") or "/"
                    if method == "GET" and path == "/health":
                        self._send(200, {"status": "ok", "mode": api.bridge.mode})
                        return
                    if path == "/subscribers":
                        if method == "GET":
                            self._authorize()
                            self._send(200, {"subscribers": api.bridge.list_subscribers()})
                            return
                        if method == "POST":
                            self._authorize()
                            subscriber, auth_key = api.bridge.create_subscriber(self._body())
                            self._send(201, {
                                "subscriber": subscriber,
                                "auth_key": auth_key,
                                "note": "store this auth_key; it is shown only once",
                            })
                            return
                        raise ApiError(405, "method not allowed")
                    if path.startswith("/subscribers/"):
                        name = unquote(path[len("/subscribers/"):])
                        if not name or "/" in name:
                            raise ApiError(404, "not found")
                        if method == "GET":
                            self._authorize(name)
                            self._send(200, api.bridge.get_subscriber(name))
                            return
                        if method == "PUT":
                            self._authorize(name)
                            self._send(200, api.bridge.update_subscriber(name, self._body()))
                            return
                        if method == "DELETE":
                            self._authorize(name)
                            api.bridge.delete_subscriber(name)
                            self._send(200, {"deleted": name})
                            return
                        raise ApiError(405, "method not allowed")
                    raise ApiError(404, "not found")
                except ApiError as exc:
                    self._send(exc.status, {"error": exc.message})
                except Exception:
                    log.exception("management API error")
                    self._send(500, {"error": "internal error"})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

            def do_DELETE(self):
                self._handle("DELETE")

        return Handler
