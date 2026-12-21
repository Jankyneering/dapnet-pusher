from __future__ import annotations

import json
import os
import tempfile
import unittest

from dapnet_pusher.config import Config

from .fakes import make_config

TX_ENV = {
    "DAPNET_MODE": "transmitter",
    "TRANSMITTER_HOST": "dapnet.example.org",
    "TRANSMITTER_CALLSIGN": "dl1abc",
    "TRANSMITTER_AUTHKEY": "KEY123",
}


class TransmitterConfigTest(unittest.TestCase):
    def test_default_mode_is_rest(self):
        self.assertEqual(make_config().dapnet_mode, "rest")

    def test_transmitter_mode_accepted(self):
        cfg = make_config(**TX_ENV)
        self.assertEqual(cfg.dapnet_mode, "transmitter")
        self.assertEqual(cfg.transmitter_port, 43434)
        self.assertEqual(cfg.transmitter_host, "dapnet.example.org")

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            make_config(DAPNET_MODE="carrier-pigeon")

    def test_transmitter_required_fields(self):
        for key in ("TRANSMITTER_HOST", "TRANSMITTER_CALLSIGN", "TRANSMITTER_AUTHKEY"):
            env = dict(TX_ENV)
            env[key] = ""
            with self.assertRaises(ValueError, msg=key):
                make_config(**env)

    def test_rest_mode_still_requires_user_credentials(self):
        with self.assertRaises(ValueError):
            make_config(DAPNET_MODE="rest", DAPNET_USERNAME="", DAPNET_PASSWORD="")

    def test_transmitter_mode_without_subscribers_needs_push_target(self):
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, PUSH_TARGET="ntfy", NTFY_TOPIC="")
        cfg = make_config(**TX_ENV, PUSH_TARGET="ntfy", NTFY_TOPIC="my-topic")
        self.assertEqual(cfg.push_target, "ntfy")

    def test_subscribers_json_parsing(self):
        subscribers = [
            {"name": "alice", "rics": [1004, 4520], "functions": [3],
             "push": {"target": "ntfy", "ntfy_topic": "alice-pages"}},
            {"push": {"target": "webhook", "webhook_url": "http://push.local/x"}},
        ]
        cfg = make_config(**TX_ENV, SUBSCRIBERS=json.dumps(subscribers))
        self.assertEqual(len(cfg.subscribers), 2)
        alice, default_name = cfg.subscribers
        self.assertEqual(alice.name, "alice")
        self.assertEqual(alice.rics, [1004, 4520])
        self.assertEqual(alice.functions, [3])
        self.assertEqual(alice.push["ntfy_topic"], "alice-pages")
        self.assertEqual(default_name.name, "subscriber-2")
        self.assertIsNone(default_name.rics)

    def test_subscribers_invalid_json_rejected(self):
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, SUBSCRIBERS="{not json")
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, SUBSCRIBERS='{"name": "not-a-list"}')

    def test_subscriber_push_validation(self):
        bad = [{"name": "alice", "push": {"target": "ntfy"}}]
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, SUBSCRIBERS=json.dumps(bad))
        bad_target = [{"name": "alice", "push": {"target": "nope"}}]
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, SUBSCRIBERS=json.dumps(bad_target))

    def test_subscriber_ric_and_function_ranges(self):
        bad_ric = [{"name": "a", "rics": [99999999], "push": {"target": "webhook", "webhook_url": "http://x/"}}]
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, SUBSCRIBERS=json.dumps(bad_ric))
        bad_func = [{"name": "a", "functions": [7], "push": {"target": "webhook", "webhook_url": "http://x/"}}]
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, SUBSCRIBERS=json.dumps(bad_func))

    def test_subscribers_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "subscribers.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump([{"name": "alice", "rics": [1004],
                            "push": {"target": "webhook", "webhook_url": "http://push.local/a"}}], handle)
            cfg = make_config(**TX_ENV, SUBSCRIBERS="", SUBSCRIBERS_FILE=path)
            self.assertEqual(len(cfg.subscribers), 1)
            self.assertEqual(cfg.subscribers[0].name, "alice")
            with self.assertRaises(ValueError):
                make_config(**TX_ENV, SUBSCRIBERS_FILE=os.path.join(directory, "missing.json"))

    def test_watch_rics_parsing(self):
        cfg = make_config(**TX_ENV, WATCH_RICS="1004, 0x11A8,4520")
        self.assertEqual(cfg.watch_rics, [1004, 4520, 4520])
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, WATCH_RICS="abc")
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, WATCH_RICS="99999999")

    def test_transmitter_tuning_defaults(self):
        cfg = make_config(**TX_ENV)
        self.assertEqual(cfg.transmitter_device, "dapnet-pusher")
        self.assertEqual(cfg.transmitter_handshake_timeout, 30.0)
        self.assertFalse(cfg.transmitter_include_numeric)
        self.assertEqual(cfg.reconnect_min_seconds, 5.0)
        self.assertEqual(cfg.reconnect_max_seconds, 300.0)
        self.assertEqual(cfg.dedupe_window_seconds, 600.0)
        self.assertEqual(cfg.push_retries, 3)
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, RECONNECT_MAX_SECONDS="1", RECONNECT_MIN_SECONDS="5")
        with self.assertRaises(ValueError):
            make_config(**TX_ENV, PUSH_RETRIES="0")


if __name__ == "__main__":
    unittest.main()
