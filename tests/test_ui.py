from __future__ import annotations

import json
import os
import ssl
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

from dapnet_pusher.bridge import Bridge
from dapnet_pusher.state import StateStore

from .fakes import make_config
from .test_api import ApiTestBase, OPERATOR_KEY

REMOTE_KEY = "remote-operator-key-0123456789"  # 31 chars, >= 24 for remote exposure


class UiTestBase(ApiTestBase):
    def raw_request(self, method, path, key=None, body=None, tls=False):
        scheme = "https" if tls else "http"
        url = f"{scheme}://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        if key:
            request.add_header("X-API-Key", key)
        context = None
        if tls:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        try:
            with urllib.request.urlopen(request, timeout=5, context=context) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()


class WebUiTest(UiTestBase):
    def test_ui_served_with_security_headers(self):
        self.make_bridge()
        status, headers, body = self.raw_request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"dapnet-pusher", body)
        self.assertIn(b"/ui/app.js", body)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertIn("default-src 'self'", headers.get("Content-Security-Policy", ""))
        self.assertIn("frame-ancestors 'none'", headers.get("Content-Security-Policy", ""))

    def test_ui_assets_served_and_traversal_blocked(self):
        self.make_bridge()
        status, headers, body = self.raw_request("GET", "/ui/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        self.assertIn(b"X-API-Key", body)
        status, _, _ = self.raw_request("GET", "/ui/style.css")
        self.assertEqual(status, 200)
        status, _, _ = self.raw_request("GET", "/ui/evil.js")
        self.assertEqual(status, 404)
        status, _, _ = self.raw_request("GET", "/ui/../config.py")
        self.assertEqual(status, 404)
        status, _, _ = self.raw_request("GET", "/ui/%2e%2e/%2e%2e/config.py")
        self.assertEqual(status, 404)

    def test_status_endpoint(self):
        bridge = self.make_bridge()
        status, _, _ = self.raw_request("GET", "/status")
        self.assertEqual(status, 401)
        status, _, body = self.raw_request("GET", "/status", key=OPERATOR_KEY)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "transmitter")
        self.assertEqual(data["link"], "offline")  # no transmitter loop running in tests
        self.assertEqual(data["subscribers"], 1)   # default subscriber
        self.assertIn("version", data)
        self.assertIn("uptime_seconds", data)

    def test_test_push_endpoint(self):
        bridge = self.make_bridge()
        status, response = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "alice", "rics": [1004],
                  "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
        )
        self.assertEqual(status, 201)
        auth_key = response["auth_key"]

        status, _, _ = self.raw_request("POST", "/subscribers/alice/test")
        self.assertEqual(status, 401)
        status, _, body = self.raw_request("POST", "/subscribers/alice/test", key=auth_key)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["sent"])
        alice = self.notifiers["http://push.local/alice"]
        self.assertEqual(len(alice.sent), 1)
        self.assertEqual(alice.sent[0].extra["kind"], "test")
        self.assertEqual(alice.sent[0].extra["subscriber"], "alice")

        status, _, _ = self.raw_request("POST", "/subscribers/ghost/test", key=OPERATOR_KEY)
        self.assertEqual(status, 404)

    def test_failed_logins_are_rate_limited(self):
        self.make_bridge()
        statuses = []
        for _ in range(12):
            status, _, _ = self.raw_request("GET", "/subscribers", key="wrong-key-" + "x" * 20)
            statuses.append(status)
        self.assertEqual(statuses[:10], [403] * 10)
        self.assertEqual(statuses[10], 429)
        self.assertEqual(statuses[11], 429)
        # a correct key still works (failures reset on success)
        status, _, _ = self.raw_request("GET", "/subscribers", key=OPERATOR_KEY)
        self.assertEqual(status, 200)

    def test_security_headers_on_api_responses(self):
        self.make_bridge()
        status, headers, _ = self.raw_request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Cache-Control"), "no-store")


class TlsTest(UiTestBase):
    def setUp(self):
        super().setUp()
        self.tls_dir = tempfile.mkdtemp(prefix="dapnet-pusher-tls-")
        self.cert = os.path.join(self.tls_dir, "cert.pem")
        self.key = os.path.join(self.tls_dir, "key.pem")
        result = subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", self.key, "-out", self.cert, "-days", "1",
             "-subj", "/CN=localhost"],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            self.skipTest("openssl not available: " + result.stderr)

    def test_https_serving(self):
        self.make_bridge(API_TLS_CERT=self.cert, API_TLS_KEY=self.key)
        status, _, body = self.raw_request("GET", "/health", tls=True)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")
        status, headers, body = self.raw_request("GET", "/", tls=True)
        self.assertEqual(status, 200)
        self.assertIn(b"dapnet-pusher", body)
        # plain HTTP against the TLS port must not work
        with self.assertRaises(Exception):
            self.raw_request("GET", "/health", tls=False)


class ExposureConfigTest(unittest.TestCase):
    TX = {
        "DAPNET_MODE": "transmitter",
        "TRANSMITTER_HOST": "h",
        "TRANSMITTER_CALLSIGN": "c",
        "TRANSMITTER_AUTHKEY": "k",
    }

    def test_short_api_key_rejected(self):
        with self.assertRaises(ValueError):
            make_config(**self.TX, API_KEY="short")

    def test_loopback_binding_needs_no_extra_flag(self):
        cfg = make_config(**self.TX, API_KEY="sixteen-chars-key", API_HOST="127.0.0.1")
        self.assertFalse(cfg.api_allow_remote)

    def test_remote_binding_requires_explicit_opt_in(self):
        with self.assertRaises(ValueError):
            make_config(**self.TX, API_KEY=REMOTE_KEY, API_HOST="0.0.0.0")
        cfg = make_config(**self.TX, API_KEY=REMOTE_KEY, API_HOST="0.0.0.0", API_ALLOW_REMOTE="true")
        self.assertTrue(cfg.api_allow_remote)

    def test_remote_binding_requires_longer_key(self):
        with self.assertRaises(ValueError):
            make_config(**self.TX, API_KEY="sixteen-chars-key", API_HOST="0.0.0.0", API_ALLOW_REMOTE="true")

    def test_tls_cert_and_key_must_be_pair(self):
        with self.assertRaises(ValueError):
            make_config(**self.TX, API_KEY="sixteen-chars-key", API_TLS_CERT="/tmp/cert.pem")
        with self.assertRaises(ValueError):
            make_config(**self.TX, API_KEY="sixteen-chars-key", API_TLS_KEY="/tmp/key.pem")


if __name__ == "__main__":
    unittest.main()
