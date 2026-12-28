from __future__ import annotations

import base64
import json
import unittest
import urllib.parse

from dapnet_pusher.notify import (
    Notification,
    NotifyError,
    create_notifier,
    notifier_from_mapping,
)

from .fakes import FakeOpener, FakeResponse, http_error, make_config


def send_one(cfg, notification, handler=None):
    opener = FakeOpener(handler)
    notifier = create_notifier(cfg, opener=opener)
    notifier.send(notification)
    return opener.requests[0]


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.notification = Notification(
            title="DAPNET \u2192 DL1ABC",
            message="hello world",
            footer="from dl0xyz",
            priority=4,
            tags=["pager"],
            extra={"kind": "call", "from": "dl0xyz"},
        )

    def test_ntfy_json_publish(self):
        cfg = make_config(
            PUSH_TARGET="ntfy", NTFY_URL="https://ntfy.example/", NTFY_TOPIC="mytopic", NTFY_TOKEN="tok"
        )
        request = send_one(cfg, self.notification)
        self.assertEqual(request.full_url, "https://ntfy.example")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.headers["Authorization"], "Bearer tok")
        self.assertEqual(request.headers["Content-type"], "application/json")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["topic"], "mytopic")
        self.assertEqual(payload["title"], "DAPNET \u2192 DL1ABC")
        self.assertEqual(payload["message"], "hello world\n\nfrom dl0xyz")
        self.assertEqual(payload["priority"], 4)
        self.assertEqual(payload["tags"], ["pager"])

    def test_ntfy_priority_clamped(self):
        cfg = make_config(PUSH_TARGET="ntfy", NTFY_TOPIC="t")
        request = send_one(cfg, Notification(title="t", message="m", priority=9))
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["priority"], 5)
        request = send_one(cfg, Notification(title="t", message="m", priority=0))
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["priority"], 1)

    def test_ntfy_without_token_sends_no_auth_header(self):
        cfg = make_config(PUSH_TARGET="ntfy", NTFY_TOPIC="t", NTFY_TOKEN="")
        request = send_one(cfg, self.notification)
        self.assertNotIn("Authorization", request.headers)

    def test_ntfy_basic_auth(self):
        cfg = make_config(
            PUSH_TARGET="ntfy", NTFY_TOPIC="t", NTFY_USERNAME="dapnet", NTFY_PASSWORD="s3cret"
        )
        request = send_one(cfg, self.notification)
        expected = "Basic " + base64.b64encode(b"dapnet:s3cret").decode("ascii")
        self.assertEqual(request.headers["Authorization"], expected)

    def test_ntfy_basic_auth_takes_precedence_over_token(self):
        cfg = make_config(
            PUSH_TARGET="ntfy", NTFY_TOPIC="t", NTFY_TOKEN="tok",
            NTFY_USERNAME="dapnet", NTFY_PASSWORD="s3cret",
        )
        request = send_one(cfg, self.notification)
        self.assertTrue(request.headers["Authorization"].startswith("Basic "))

    def test_ntfy_basic_auth_from_subscriber_mapping(self):
        notifier = notifier_from_mapping(
            {"target": "ntfy", "ntfy_topic": "t", "ntfy_username": "dapnet", "ntfy_password": "pw"}
        )
        self.assertEqual(notifier._username, "dapnet")
        self.assertEqual(notifier._password, "pw")

    def test_gotify(self):
        cfg = make_config(
            PUSH_TARGET="gotify", GOTIFY_URL="https://gotify.example/", GOTIFY_TOKEN="apptoken"
        )
        request = send_one(cfg, self.notification)
        self.assertEqual(
            request.full_url, "https://gotify.example/message?token=apptoken"
        )
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["title"], self.notification.title)
        self.assertEqual(payload["priority"], 8)

    def test_gotify_priority_clamped(self):
        cfg = make_config(PUSH_TARGET="gotify", GOTIFY_URL="https://g.example", GOTIFY_TOKEN="t")
        request = send_one(cfg, Notification(title="t", message="m", priority=5))
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["priority"], 10)

    def test_pushover_form(self):
        cfg = make_config(
            PUSH_TARGET="pushover", PUSHOVER_TOKEN="apptoken", PUSHOVER_USER="userkey"
        )
        request = send_one(cfg, self.notification)
        self.assertEqual(request.full_url, "https://api.pushover.net/1/messages.json")
        self.assertEqual(
            request.headers["Content-type"], "application/x-www-form-urlencoded"
        )
        form = urllib.parse.parse_qs(request.data.decode("utf-8"))
        self.assertEqual(form["token"], ["apptoken"])
        self.assertEqual(form["user"], ["userkey"])
        self.assertEqual(form["title"], [self.notification.title])
        self.assertEqual(form["message"], ["hello world\n\nfrom dl0xyz"])
        self.assertEqual(form["priority"], ["1"])

    def test_pushover_priority_mapping(self):
        cfg = make_config(PUSH_TARGET="pushover", PUSHOVER_TOKEN="t", PUSHOVER_USER="u")
        for priority, expected in ((1, "-1"), (2, "0"), (3, "0"), (4, "1"), (5, "1")):
            request = send_one(cfg, Notification(title="t", message="m", priority=priority))
            form = urllib.parse.parse_qs(request.data.decode("utf-8"))
            self.assertEqual(form["priority"], [expected], f"priority {priority}")

    def test_telegram(self):
        cfg = make_config(
            PUSH_TARGET="telegram", TELEGRAM_TOKEN="bottoken", TELEGRAM_CHAT_ID="12345"
        )
        request = send_one(cfg, self.notification)
        self.assertEqual(
            request.full_url, "https://api.telegram.org/botbottoken/sendMessage"
        )
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["chat_id"], "12345")
        self.assertTrue(payload["text"].startswith("DAPNET \u2192 DL1ABC\n"))
        self.assertIn("hello world", payload["text"])

    def test_webhook_with_custom_header(self):
        cfg = make_config(
            PUSH_TARGET="webhook",
            WEBHOOK_URL="https://hooks.example/dapnet",
            WEBHOOK_HEADER_NAME="X-Api-Key",
            WEBHOOK_HEADER_VALUE="s3cret",
        )
        request = send_one(cfg, self.notification)
        self.assertEqual(request.full_url, "https://hooks.example/dapnet")
        self.assertEqual(request.headers["X-api-key"], "s3cret")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["title"], self.notification.title)
        self.assertEqual(payload["message"], "hello world")
        self.assertEqual(payload["footer"], "from dl0xyz")
        self.assertEqual(payload["priority"], 4)
        self.assertEqual(payload["extra"], {"kind": "call", "from": "dl0xyz"})

    def test_http_error_raises_notify_error(self):
        cfg = make_config(PUSH_TARGET="ntfy", NTFY_TOPIC="t")
        opener = FakeOpener(lambda req: (_ for _ in ()).throw(http_error(req, 500, b"boom")))
        notifier = create_notifier(cfg, opener=opener)
        with self.assertRaises(NotifyError):
            notifier.send(self.notification)

    def test_unreachable_host_raises_notify_error(self):
        import urllib.error

        def handler(req):
            raise urllib.error.URLError("connection refused")

        cfg = make_config(PUSH_TARGET="webhook", WEBHOOK_URL="http://127.0.0.1:1/x")
        opener = FakeOpener(handler)
        notifier = create_notifier(cfg, opener=opener)
        with self.assertRaises(NotifyError):
            notifier.send(self.notification)


class NotifierFromMappingTest(unittest.TestCase):
    def test_ntfy_from_dict(self):
        opener = FakeOpener()
        notifier = notifier_from_mapping(
            {"target": "ntfy", "ntfy_url": "https://ntfy.example/", "ntfy_topic": "topic", "ntfy_token": "tok"},
            opener=opener,
        )
        notifier.send(Notification(title="t", message="m"))
        request = opener.requests[0]
        self.assertEqual(request.full_url, "https://ntfy.example")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["topic"], "topic")
        self.assertEqual(request.headers["Authorization"], "Bearer tok")

    def test_webhook_from_dict_with_defaults(self):
        opener = FakeOpener()
        notifier = notifier_from_mapping(
            {"target": "webhook", "webhook_url": "http://push.local/hook"}, opener=opener
        )
        notifier.send(Notification(title="t", message="m", extra={"kind": "pocsag"}))
        request = opener.requests[0]
        self.assertEqual(request.full_url, "http://push.local/hook")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["extra"], {"kind": "pocsag"})

    def test_unknown_target_raises(self):
        with self.assertRaises(ValueError):
            notifier_from_mapping({"target": "nope"})

    def test_missing_target_defaults_to_ntfy(self):
        opener = FakeOpener()
        notifier = notifier_from_mapping({"ntfy_topic": "t"}, opener=opener)
        notifier.send(Notification(title="t", message="m"))
        self.assertEqual(opener.requests[0].full_url, "https://ntfy.sh")


if __name__ == "__main__":
    unittest.main()
