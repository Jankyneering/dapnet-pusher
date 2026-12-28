from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from dapnet_pusher.bridge import Bridge
from dapnet_pusher.notify import NotifyError
from dapnet_pusher.state import StateStore
from dapnet_pusher.transmitter import PocsagMessage

from .fakes import Clock, make_config

T0 = datetime.now(timezone.utc)


def make_message(ric=1004, function=3, text="hi", seq=0, numeric=False, received_at=T0):
    return PocsagMessage(
        seq=seq, ric=ric, function=function, speed=1, text=text,
        numeric=numeric, received_at=received_at,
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


class SubscriberRoutingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dapnet-pusher-subs-")
        self.state_path = os.path.join(self.dir, "state.json")
        self.clock = Clock(T0)
        self.notifiers = {}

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
            "PUSH_RETRIES": "2",
            "PUSH_RETRY_BACKOFF": "0",
        }
        env.update({key: str(value) for key, value in overrides.items()})
        cfg = make_config(**env)
        self.default_notifier = FakeNotifier("default")
        return Bridge(
            cfg,
            store=StateStore(self.state_path),
            now_func=self.clock,
            notifier=self.default_notifier,
            notifier_factory=self.factory,
        )

    def test_allowlist_routing(self):
        subscribers = [
            {"name": "alice", "rics": [1004],
             "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
            {"name": "bob",
             "push": {"target": "webhook", "webhook_url": "http://push.local/bob"}},
        ]
        bridge = self.make_bridge(SUBSCRIBERS=json.dumps(subscribers))
        alice = self.notifiers["http://push.local/alice"]
        bob = self.notifiers["http://push.local/bob"]

        self.assertEqual(bridge.handle_pocsag(make_message(ric=1004)), 2)
        self.assertEqual(len(alice.sent), 1)
        self.assertEqual(len(bob.sent), 1)

        self.assertEqual(bridge.handle_pocsag(make_message(ric=9999, text="other")), 1)
        self.assertEqual(len(alice.sent), 1)
        self.assertEqual(len(bob.sent), 2)

    def test_function_filter(self):
        subscribers = [
            {"name": "alice", "rics": [1004], "functions": [3],
             "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
        ]
        bridge = self.make_bridge(SUBSCRIBERS=json.dumps(subscribers))
        alice = self.notifiers["http://push.local/alice"]
        self.assertEqual(bridge.handle_pocsag(make_message(function=0)), 0)
        self.assertEqual(bridge.handle_pocsag(make_message(function=3, text="f3")), 1)
        self.assertEqual(len(alice.sent), 1)

    def test_dedupe_window(self):
        bridge = self.make_bridge()
        default = bridge.subscribers[0]
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 1)
        self.clock.advance(60)
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 0)
        self.clock.advance(601)
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 1)

    def test_state_save_failure_does_not_drop_push_or_link(self):
        class FailingStore(StateStore):
            def save(self):
                raise OSError(13, "Permission denied")

        bridge = self.make_bridge()
        bridge.store = FailingStore(self.state_path)
        # a disk error must not escape into the transmitter loop (which would
        # reconnect a healthy link): the push still happens...
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 1)
        self.assertEqual(len(self.default_notifier.sent), 1)
        # ...and in-memory dedupe keeps working within the process
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 0)
        self.assertEqual(len(default.notifier.sent), 2)

    def test_per_subscriber_dedupe_is_independent(self):
        subscribers = [
            {"name": "alice", "push": {"target": "webhook", "webhook_url": "http://push.local/alice"}},
            {"name": "bob", "push": {"target": "webhook", "webhook_url": "http://push.local/bob"}},
        ]
        bridge = self.make_bridge(SUBSCRIBERS=json.dumps(subscribers))
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 2)
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 0)
        self.assertEqual(len(self.notifiers["http://push.local/alice"].sent), 1)
        self.assertEqual(len(self.notifiers["http://push.local/bob"].sent), 1)

    def test_failed_push_is_retried_and_not_marked_seen(self):
        bridge = self.make_bridge()
        default = bridge.subscribers[0]
        default.notifier.fail = True
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 0)
        self.assertEqual(default.notifier.attempts, 2)
        default.notifier.fail = False
        self.assertEqual(bridge.handle_pocsag(make_message(text="hi")), 1)
        self.assertEqual(len(default.notifier.sent), 1)

    def test_default_subscriber_uses_watch_rics(self):
        bridge = self.make_bridge(WATCH_RICS="1004, 0x11A8")
        default = bridge.subscribers[0]
        self.assertEqual(default.rics, {1004, 4520})
        self.assertEqual(bridge.handle_pocsag(make_message(ric=1004, text="a")), 1)
        self.assertEqual(bridge.handle_pocsag(make_message(ric=9999, text="b")), 0)
        self.assertEqual(len(default.notifier.sent), 1)

    def test_default_subscriber_without_rics_receives_everything(self):
        bridge = self.make_bridge(WATCH_RICS="")
        default = bridge.subscribers[0]
        self.assertIsNone(default.rics)
        self.assertEqual(bridge.handle_pocsag(make_message(ric=1, text="a")), 1)
        self.assertEqual(bridge.handle_pocsag(make_message(ric=2097151, text="b")), 1)

    def test_notification_content(self):
        subscribers = [
            {"name": "alice", "rics": [1004],
             "push": {"target": "webhook", "webhook_url": "http://push.local/alice", "priority": 5}},
        ]
        bridge = self.make_bridge(SUBSCRIBERS=json.dumps(subscribers))
        bridge.handle_pocsag(make_message(ric=1004, function=3, text="meet at 18:00"))
        notification = self.notifiers["http://push.local/alice"].sent[0]
        self.assertEqual(notification.title, "DAPNET \u2192 RIC 1004 (func 3)")
        self.assertEqual(notification.message, "meet at 18:00")
        self.assertEqual(notification.priority, 5)
        self.assertIn("RIC 1004", notification.footer)
        self.assertEqual(notification.extra["kind"], "pocsag")
        self.assertEqual(notification.extra["ric"], 1004)
        self.assertEqual(notification.extra["function"], 3)
        self.assertEqual(notification.extra["subscriber"], "alice")


if __name__ == "__main__":
    unittest.main()
