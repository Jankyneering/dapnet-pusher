from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from dapnet_pusher.bridge import Bridge, fingerprint
from dapnet_pusher.dapnet import Call, NewsItem
from dapnet_pusher.notify import NotifyError
from dapnet_pusher.state import StateStore

from .fakes import Clock, make_config

T0 = datetime.now(timezone.utc)


def make_call(
    text="hello",
    recipients=("dl1abc",),
    owner="dl0xyz",
    timestamp=T0,
    emergency=False,
    groups=("dl-all",),
) -> Call:
    return Call(
        text=text,
        recipients=[r.lower() for r in recipients],
        transmitter_groups=[g.lower() for g in groups],
        emergency=emergency,
        timestamp=timestamp,
        owner=owner,
    )


def make_news(rubric="wx", text="storm", number=1, timestamp=T0, owner="dl9xyz") -> NewsItem:
    return NewsItem(rubric=rubric, number=number, text=text, timestamp=timestamp, owner=owner)


class FakeClient:
    def __init__(self, calls=None, news=None):
        self.calls = list(calls or [])
        self.news = list(news or [])

    def get_calls(self):
        return list(self.calls)

    def get_news(self):
        return list(self.news)


class FakeNotifier:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send(self, notification):
        if self.fail:
            raise NotifyError("push target down")
        self.sent.append(notification)


class BridgeTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dapnet-pusher-bridge-")
        self.state_path = os.path.join(self.dir, "state.json")
        self.clock = Clock(T0)

    def make_bridge(self, client, notifier, **env):
        env.setdefault("STATE_FILE", self.state_path)
        cfg = make_config(**env)
        store = StateStore(self.state_path)
        return Bridge(cfg, client=client, notifier=notifier, store=store, now_func=self.clock)


class BridgeTest(BridgeTestBase):
    def test_first_run_skips_existing_backlog(self):
        client = FakeClient(calls=[make_call(timestamp=T0 - timedelta(hours=1))])
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier)
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(notifier.sent, [])
        self.assertEqual(bridge.store.watermark, T0)

    def test_initial_backlog_processes_existing_calls(self):
        client = FakeClient(calls=[make_call(timestamp=T0 - timedelta(hours=1))])
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier, INITIAL_BACKLOG="true")
        self.assertEqual(bridge.poll_once(), 1)
        self.assertEqual(len(notifier.sent), 1)

    def test_new_matching_call_is_pushed(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier)
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(text="meet at 18:00", recipients=("DL1ABC",), timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 1)
        notification = notifier.sent[0]
        self.assertEqual(notification.title, "DAPNET \u2192 DL1ABC")
        self.assertEqual(notification.message, "meet at 18:00")
        self.assertEqual(notification.priority, 3)
        self.assertIn("from dl0xyz", notification.footer)
        self.assertEqual(notification.extra["kind"], "call")
        self.assertEqual(notification.extra["from"], "dl0xyz")
        self.assertEqual(notification.extra["matched"], ["dl1abc"])

    def test_emergency_call_gets_high_priority_and_alarm(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier)
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(emergency=True, timestamp=self.clock()))
        bridge.poll_once()
        notification = notifier.sent[0]
        self.assertEqual(notification.priority, 5)
        self.assertTrue(notification.title.startswith("\U0001f6a8"))
        self.assertIn("rotating_light", notification.tags)
        self.assertIn("EMERGENCY", notification.footer)

    def test_duplicate_call_not_pushed_twice(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier)
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 1)
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(len(notifier.sent), 1)

    def test_non_matching_recipient_skipped_but_advances_watermark(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier)
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(recipients=("db0xyz",), timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(notifier.sent, [])
        self.assertEqual(bridge.store.watermark, self.clock())

    def test_multiple_watch_callsigns(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier, WATCH_CALLSIGNS="dl1abc, db0xyz")
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(recipients=("db0xyz", "dl9xyz"), timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 1)
        self.assertEqual(notifier.sent[0].title, "DAPNET \u2192 DB0XYZ")

    def test_watch_all_matches_everything(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier, WATCH_CALLSIGNS="", WATCH_ALL="true")
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(recipients=("db0xyz", "dl9xyz"), timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 1)
        self.assertEqual(notifier.sent[0].extra["matched"], ["db0xyz", "dl9xyz"])

    def test_rubric_news_pushed_and_filtered(self):
        client = FakeClient(
            news=[
                make_news(rubric="wx", timestamp=T0 - timedelta(hours=1)),
                make_news(rubric="other", text="nope", timestamp=T0 - timedelta(hours=1)),
            ]
        )
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier, WATCH_RUBRICS="wx")
        self.assertEqual(bridge.poll_once(), 0)
        self.clock.advance(60)
        client.news = [
            make_news(rubric="wx", text="new storm", timestamp=self.clock()),
            make_news(rubric="other", text="nope", timestamp=self.clock()),
        ]
        self.assertEqual(bridge.poll_once(), 1)
        notification = notifier.sent[0]
        self.assertEqual(notification.title, "DAPNET rubric wx")
        self.assertEqual(notification.message, "new storm")
        self.assertEqual(notification.extra["kind"], "news")

    def test_calls_before_cutoff_skipped(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier, OVERLAP_SECONDS="300")
        bridge.poll_once()
        self.clock.advance(60)
        old = self.clock() - timedelta(seconds=400)
        client.calls.append(make_call(timestamp=old))
        self.assertEqual(bridge.poll_once(), 0)

    def test_failed_push_is_retried_next_poll(self):
        client = FakeClient()
        notifier = FakeNotifier(fail=True)
        bridge = self.make_bridge(client, notifier)
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(notifier.sent, [])
        notifier.fail = False
        self.assertEqual(bridge.poll_once(), 1)
        self.assertEqual(len(notifier.sent), 1)

    def test_state_survives_restart(self):
        client = FakeClient()
        notifier = FakeNotifier()
        bridge = self.make_bridge(client, notifier)
        bridge.poll_once()
        self.clock.advance(60)
        client.calls.append(make_call(timestamp=self.clock()))
        self.assertEqual(bridge.poll_once(), 1)

        notifier2 = FakeNotifier()
        bridge2 = self.make_bridge(client, notifier2)
        self.assertEqual(bridge2.poll_once(), 0)
        self.assertEqual(notifier2.sent, [])

    def test_fingerprint_is_stable_and_sensitive(self):
        self.assertEqual(fingerprint("a", 1), fingerprint("a", 1))
        self.assertNotEqual(fingerprint("a", 1), fingerprint("a", 2))
        self.assertNotEqual(fingerprint("a", "b"), fingerprint("ab"))


if __name__ == "__main__":
    unittest.main()
