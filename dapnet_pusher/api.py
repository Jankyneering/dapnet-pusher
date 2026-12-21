from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

log = logging.getLogger("dapnet_pusher.api")

MAX_BODY = 65536
RATE_LIMIT_WINDOW = 300.0
RATE_LIMIT_MAX_FAILURES = 10

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
UI_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class ManagementAPI:
    """Optional HTTP API + mini web UI for subscriber self-service.

    Enabled by setting API_KEY (transmitter mode only). Hardened for
    deliberate remote exposure: strong-key enforcement and a remote-binding
    interlock are validated in config, failed logins are rate-limited per
    client IP, responses carry security headers, the UI is served with a
    strict CSP, and optional built-in TLS (API_TLS_CERT/API_TLS_KEY) is
    available. Loopback binding remains the default.
    """

    def __init__(
        self,
        bridge,
        host: str,
        port: int,
        api_key: str,
        tls_cert: str = "",
        tls_key: str = "",
    ):
        self.bridge = bridge
        self.host = host
        self.port = port
        self.api_key = api_key
        self.tls_cert = tls_cert
        self.tls_key = tls_key
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self._failures: dict[str, list[float]] = {}
        self._rate_lock = threading.Lock()

    @property
    def bound_port(self) -> int | None:
        return self.server.server_address[1] if self.server else None

    @property
    def scheme(self) -> str:
        return "https" if self.tls_cert else "http"

    def start(self) -> None:
        if self.server is not None:
            return
        self.server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self.server.daemon_threads = True
        if self.tls_cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(self.tls_cert, self.tls_key)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        log.info(
            "management API + web UI listening on %s://%s:%d (X-API-Key required)",
            self.scheme, self.host, self.bound_port,
        )
        if self.host.lower() not in LOOPBACK_HOSTS:
            log.warning(
                "management API is bound to a non-loopback address (%s) — "
                "ensure API_KEY is strong and consider TLS or a VPN",
                self.host,
            )

    def stop(self) -> None:
        server = self.server
        self.server = None
        if server is not None:
            server.shutdown()
            server.server_close()
            log.info("management API stopped")

    def _record_failure(self, client_ip: str) -> None:
        with self._rate_lock:
            now = time.monotonic()
            self._failures = {
                ip: entry for ip, entry in self._failures.items()
                if now - entry[1] < RATE_LIMIT_WINDOW
            }
            entry = self._failures.get(client_ip)
            if entry is None:
                entry = [0, now]
                self._failures[client_ip] = entry
            entry[0] += 1
            if entry[0] > RATE_LIMIT_MAX_FAILURES:
                log.warning("rate limiting API auth failures from %s", client_ip)
                raise ApiError(429, "too many failed authentication attempts; try again later")

    def _record_success(self, client_ip: str) -> None:
        with self._rate_lock:
            self._failures.pop(client_ip, None)

    def _serve_ui_file(self, handler, filename: str) -> None:
        content_type = UI_FILES.get(filename)
        if content_type is None:
            raise ApiError(404, "not found")
        path = os.path.join(UI_DIR, filename)
        try:
            with open(path, "rb") as handle:
                body = handle.read()
        except OSError:
            raise ApiError(404, "not found")
        handler._send_bytes(200, body, content_type, extra_headers={"Content-Security-Policy": CSP} if filename.endswith(".html") else None)

    def _make_handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 30

            def log_message(self, *args):
                pass

            def _send_bytes(self, status: int, body: bytes, content_type: str, extra_headers=None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for name, value in SECURITY_HEADERS.items():
                    self.send_header(name, value)
                for name, value in (extra_headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def _send(self, status: int, obj) -> None:
                self._send_bytes(status, json.dumps(obj).encode("utf-8"), "application/json")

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
                client_ip = self.client_address[0]
                key = self._key()
                if not key:
                    api._record_failure(client_ip)
                    raise ApiError(401, "missing API key (X-API-Key or Authorization: Bearer header)")
                if api.api_key and hmac.compare_digest(key, api.api_key):
                    api._record_success(client_ip)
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
                            api._record_success(client_ip)
                            return
                api._record_failure(client_ip)
                raise ApiError(403, "invalid API key")

            def _handle(self, method: str) -> None:
                try:
                    path = urlsplit(self.path).path.rstrip("/") or "/"
                    if method == "GET" and path in ("/", "/index.html"):
                        api._serve_ui_file(self, "index.html")
                        return
                    if method == "GET" and path.startswith("/ui/"):
                        api._serve_ui_file(self, unquote(path[len("/ui/"):]))
                        return
                    if method == "GET" and path == "/health":
                        self._send(200, {"status": "ok", "mode": api.bridge.mode})
                        return
                    if method == "GET" and path == "/status":
                        self._authorize()
                        self._send(200, api.bridge.status())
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
                        parts = unquote(path[len("/subscribers/"):]).split("/")
                        if len(parts) == 2 and parts[0] and parts[1] == "test" and method == "POST":
                            self._authorize(parts[0])
                            api.bridge.send_test_notification(parts[0])
                            self._send(200, {"sent": True, "subscriber": parts[0]})
                            return
                        if len(parts) != 1 or not parts[0]:
                            raise ApiError(404, "not found")
                        name = parts[0]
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
