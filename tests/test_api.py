from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone

from dapnet_pusher.bridge import Bridge
from dapnet_pusher.notify import NotifyError
from dapnet_pusher.state import StateStore
from dapnet_pusher.transmitter import PocsagMessage

from .fakes import Clock, make_config

T0 = datetime.now(timezone.utc)
OPERATOR_KEY = "operator-secret-key-123"


def make_message(ric=1004, function=3, text="hi", seq=0):
    return PocsagMessage(
        seq=seq, ric=ric, function=function, speed=1, text=text,
        numeric=False, received_at=T0,
    )


class FakeNotifier:
    def __init__(self, tag="", fail=False):
        self.tag = tag
        self.fail = fail
        self.sent = []
        self.attempts = 0

    def send(self, notification):
        self.attempts += 1
        if self.fail:
            raise NotifyError("target down")
        self.sent.append(notification)


class ApiTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dapnet-pusher-api-")
        self.state_path = os.path.join(self.dir, "state.json")
        self.runtime_path = os.path.join(self.dir, "subscribers.runtime.json")
        self.clock = Clock(T0)
        self.notifiers: dict[str, FakeNotifier] = {}
        self.bridge: Bridge | None = None

    def tearDown(self):
        if self.bridge is not None:
            self.bridge.stop()

    def factory(self, params):
        notifier = FakeNotifier(tag=params.get("webhook_url", ""))
        self.notifiers[notifier.tag] = notifier
        return notifier

    def make_bridge(self, **overrides):
        env = {
            "DAPNET_MODE": "transmitter",
            "TRANSMITTER_HOST": "127.0.0.1",
            "TRANSMITTER_CALLSIGN": "dl1abc",
            "TRANSMITTER_AUTHKEY": "KEY123",
            "STATE_FILE": self.state_path,
            "SUBSCRIBERS_STATE_FILE": self.runtime_path,
            "API_KEY": OPERATOR_KEY,
            "API_HOST": "127.0.0.1",
            "API_PORT": "0",
            "WATCH_RICS": "777777",
            "PUSH_RETRIES": "1",
            "PUSH_RETRY_BACKOFF": "0",
        }
        env.update({key: str(value) for key, value in overrides.items()})
        cfg = make_config(**env)
        self.bridge = Bridge(
            cfg,
            store=StateStore(self.state_path),
            now_func=self.clock,
            notifier=FakeNotifier("default"),
            notifier_factory=self.factory,
        )
        self.bridge.start_api()
        self.port = self.bridge.api.bound_port
        return self.bridge

    def request(self, method, path, key=None, body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if key:
            request.add_header("X-API-Key", key)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


class ManagementApiTest(ApiTestBase):
    def test_health_without_auth(self):
        self.make_bridge()
        status, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["mode"], "transmitter")

    def test_enroll_requires_operator_key(self):
        self.make_bridge()
        body = {"name": "alice", "rics": [1004],
                "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}}
        status, _ = self.request("POST", "/subscribers", body=body)
        self.assertEqual(status, 401)
        status, _ = self.request("POST", "/subscribers", key="wrong", body=body)
        self.assertEqual(status, 403)

    def test_enroll_and_route(self):
        bridge = self.make_bridge()
        body = {"name": "alice", "rics": [1004],
                "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}}
        status, response = self.request("POST", "/subscribers", key=OPERATOR_KEY, body=body)
        self.assertEqual(status, 201)
        self.assertEqual(response["subscriber"]["name"], "alice")
        self.assertEqual(response["subscriber"]["managed"], "api")
        self.assertEqual(response["subscriber"]["rics"], [1004])
        auth_key = response["auth_key"]
        self.assertTrue(auth_key)

        entry = bridge.get_subscriber_entry("alice")
        self.assertEqual(entry.auth_hash, hashlib.sha256(auth_key.encode()).hexdigest())

        self.assertEqual(bridge.handle_pocsag(make_message(ric=1004, text="for alice")), 1)
        self.assertEqual(bridge.handle_pocsag(make_message(ric=9999, text="not for alice")), 0)
        alice = self.notifiers["http://push.local/alice"]
        self.assertEqual(len(alice.sent), 1)
        self.assertEqual(alice.sent[0].extra["subscriber"], "alice")

    def test_list_requires_operator_key(self):
        self.make_bridge()
        status, _ = self.request("GET", "/subscribers")
        self.assertEqual(status, 401)
        status, body = self.request("GET", "/subscribers", key=OPERATOR_KEY)
        self.assertEqual(status, 200)
        names = [subscriber["name"] for subscriber in body["subscribers"]]
        self.assertIn("default", names)

    def test_subscriber_manages_own_watchlist(self):
        self.make_bridge()
        status, response = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "alice", "rics": [1004],
                  "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
        )
        auth_key = response["auth_key"]

        status, body = self.request("GET", "/subscribers/alice", key=auth_key)
        self.assertEqual(status, 200)
        self.assertEqual(body["rics"], [1004])

        status, _ = self.request("GET", "/subscribers/alice", key="someone-else")
        self.assertEqual(status, 403)
        status, _ = self.request("GET", "/subscribers/default", key=auth_key)
        self.assertEqual(status, 403)

        status, body = self.request(
            "PUT", "/subscribers/alice", key=auth_key, body={"rics": [2001, 2002]}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["rics"], [2001, 2002])

        status, _ = self.request("PUT", "/subscribers/alice", key="someone-else", body={"rics": [1]})
        self.assertEqual(status, 403)

        status, _ = self.request("DELETE", "/subscribers/alice", key=auth_key)
        self.assertEqual(status, 200)
        status, _ = self.request("GET", "/subscribers/alice", key=OPERATOR_KEY)
        self.assertEqual(status, 404)

    def test_static_subscribers_are_read_only_via_api(self):
        bridge = self.make_bridge(
            SUBSCRIBERS=json.dumps([
                {"name": "static-bob", "rics": [4520],
                 "push": {"target": "webhook", "webhook_url": "http://push.local/bob"}}
            ])
        )
        status, body = self.request("GET", "/subscribers/static-bob", key=OPERATOR_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(body["managed"], "static")
        status, body = self.request(
            "PUT", "/subscribers/static-bob", key=OPERATOR_KEY, body={"rics": [1]}
        )
        self.assertEqual(status, 409)
        status, _ = self.request("DELETE", "/subscribers/static-bob", key=OPERATOR_KEY)
        self.assertEqual(status, 409)
        status, _ = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "static-bob", "push": {"target": "webhook", "webhook_url": "http://x/"}},
        )
        self.assertEqual(status, 409)

    def test_validation_errors(self):
        self.make_bridge()
        def post(body):
            return self.request("POST", "/subscribers", key=OPERATOR_KEY, body=body)[0]
        self.assertEqual(post({"name": "a/b", "push": {"target": "webhook", "webhook_url": "http://x/"}}), 400)
        self.assertEqual(post({"name": "ok", "rics": [99999999], "push": {"target": "webhook", "webhook_url": "http://x/"}}), 400)
        self.assertEqual(post({"name": "ok", "functions": [7], "push": {"target": "webhook", "webhook_url": "http://x/"}}), 400)
        self.assertEqual(post({"name": "ok", "push": {"target": "nope"}}), 400)
        self.assertEqual(post({"name": "ok"}), 400)
        self.assertEqual(post({"name": "ok", "push": {"target": "ntfy"}}), 400)
        self.assertEqual(post({"name": "ok", "priority": 9, "push": {"target": "webhook", "webhook_url": "http://x/"}}), 400)
        status, _ = self.request("POST", "/subscribers", key=OPERATOR_KEY, body={"name": "dup", "push": {"target": "webhook", "webhook_url": "http://x/"}})
        self.assertEqual(status, 201)
        status, _ = self.request("POST", "/subscribers", key=OPERATOR_KEY, body={"name": "dup", "push": {"target": "webhook", "webhook_url": "http://x/"}})
        self.assertEqual(status, 409)
        status, _ = self.request("GET", "/nope", key=OPERATOR_KEY)
        self.assertEqual(status, 404)

    def test_custom_auth_key_and_bearer_header(self):
        self.make_bridge()
        status, response = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "alice", "auth_key": "alice-own-key-12345", "rics": [1004],
                  "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
        )
        self.assertEqual(status, 201)
        self.assertEqual(response["auth_key"], "alice-own-key-12345")

        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/subscribers/alice", method="GET"
        )
        request.add_header("Authorization", "Bearer alice-own-key-12345")
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)

    def test_short_custom_auth_key_rejected(self):
        self.make_bridge()
        status, body = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "alice", "auth_key": "short", "rics": [1004],
                  "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
        )
        self.assertEqual(status, 400)
        self.assertIn("auth_key", body["error"])

    def test_registrations_persist_across_restarts(self):
        bridge = self.make_bridge()
        status, response = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "alice", "rics": [1004],
                  "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
        )
        self.assertEqual(status, 201)
        auth_key = response["auth_key"]
        bridge.stop()
        self.bridge = None

        with open(self.runtime_path, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["subscribers"][0]["name"], "alice")
        self.assertNotIn("auth_key", json.dumps(saved))

        bridge2 = self.make_bridge()
        entry = bridge2.get_subscriber_entry("alice")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.managed, "api")
        self.assertEqual(entry.rics, {1004})
        self.assertEqual(entry.auth_hash, hashlib.sha256(auth_key.encode()).hexdigest())
        status, body = self.request("GET", "/subscribers/alice", key=auth_key)
        self.assertEqual(status, 200)
        self.assertEqual(body["rics"], [1004])

    def test_update_push_target(self):
        bridge = self.make_bridge()
        status, response = self.request(
            "POST", "/subscribers", key=OPERATOR_KEY,
            body={"name": "alice", "rics": [1004],
                  "push": {"target": "webhook", "webhook_url": "http://push.local/old"}},
        )
        auth_key = response["auth_key"]
        status, body = self.request(
            "PUT", "/subscribers/alice", key=auth_key,
            body={"push": {"target": "webhook", "webhook_url": "http://push.local/new"}},
        )
        self.assertEqual(status, 200)
        bridge.handle_pocsag(make_message(ric=1004, text="moved"))
        self.assertEqual(len(self.notifiers["http://push.local/new"].sent), 1)
        self.assertEqual(len(self.notifiers["http://push.local/old"].sent), 0)


class ApiConfigTest(unittest.TestCase):
    def test_api_key_requires_transmitter_mode(self):
        with self.assertRaises(ValueError):
            make_config(API_KEY="secret")  # default mode is rest

    def test_api_defaults(self):
        cfg = make_config(
            DAPNET_MODE="transmitter", TRANSMITTER_HOST="h",
            TRANSMITTER_CALLSIGN="c", TRANSMITTER_AUTHKEY="k",
        )
        self.assertEqual(cfg.api_key, "")
        self.assertEqual(cfg.api_host, "127.0.0.1")
        self.assertEqual(cfg.api_port, 8080)
        self.assertEqual(cfg.subscribers_state_file, "")

    def test_api_port_range(self):
        with self.assertRaises(ValueError):
            make_config(
                DAPNET_MODE="transmitter", TRANSMITTER_HOST="h",
                TRANSMITTER_CALLSIGN="c", TRANSMITTER_AUTHKEY="k",
                API_KEY="x", API_PORT="70000",
            )


if __name__ == "__main__":
    unittest.main()
