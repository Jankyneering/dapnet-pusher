from __future__ import annotations

import unittest

from dapnet_pusher.config import Config

from .fakes import make_config


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        cfg = make_config()
        self.assertEqual(cfg.dapnet_url, "http://www.hampager.de:8080")
        self.assertEqual(cfg.poll_interval, 60.0)
        self.assertEqual(cfg.push_target, "webhook")
        self.assertEqual(cfg.watch_callsigns, ["dl1abc"])
        self.assertFalse(cfg.watch_all)
        self.assertEqual(cfg.default_priority, 3)

    def test_list_parsing_trims_and_lowercases(self):
        cfg = make_config(WATCH_CALLSIGNS=" DL1ABC, ,DB0XYZ ,", WATCH_RUBRICS="WX, DapNet")
        self.assertEqual(cfg.watch_callsigns, ["dl1abc", "db0xyz"])
        self.assertEqual(cfg.watch_rubrics, ["wx", "dapnet"])

    def test_bool_parsing(self):
        self.assertTrue(make_config(WATCH_ALL="true").watch_all)
        self.assertTrue(make_config(WATCH_ALL="1").watch_all)
        self.assertFalse(make_config(WATCH_ALL="no").watch_all)
        self.assertTrue(make_config(INITIAL_BACKLOG="yes").initial_backlog)

    def test_missing_credentials_rejected(self):
        with self.assertRaises(ValueError):
            make_config(DAPNET_USERNAME="")
        with self.assertRaises(ValueError):
            make_config(DAPNET_PASSWORD="")

    def test_empty_filter_rejected(self):
        with self.assertRaises(ValueError):
            make_config(WATCH_CALLSIGNS="", WATCH_RUBRICS="", WATCH_ALL="false")

    def test_watch_all_accepted_without_callsigns(self):
        cfg = make_config(WATCH_CALLSIGNS="", WATCH_ALL="true")
        self.assertTrue(cfg.watch_all)

    def test_unknown_target_rejected(self):
        with self.assertRaises(ValueError):
            make_config(PUSH_TARGET="carrier-pigeon")

    def test_target_specific_requirements(self):
        with self.assertRaises(ValueError):
            make_config(PUSH_TARGET="ntfy", NTFY_TOPIC="")
        with self.assertRaises(ValueError):
            make_config(PUSH_TARGET="gotify", GOTIFY_URL="", GOTIFY_TOKEN="")
        with self.assertRaises(ValueError):
            make_config(PUSH_TARGET="pushover", PUSHOVER_TOKEN="", PUSHOVER_USER="")
        with self.assertRaises(ValueError):
            make_config(PUSH_TARGET="telegram", TELEGRAM_TOKEN="", TELEGRAM_CHAT_ID="")
        with self.assertRaises(ValueError):
            make_config(PUSH_TARGET="webhook", WEBHOOK_URL="")
        cfg = make_config(PUSH_TARGET="ntfy", NTFY_TOPIC="my-topic")
        self.assertEqual(cfg.ntfy_topic, "my-topic")

    def test_ntfy_basic_auth_env_mapping(self):
        cfg = make_config(
            PUSH_TARGET="ntfy", NTFY_TOPIC="t", NTFY_USERNAME="dapnet", NTFY_PASSWORD="s3cret"
        )
        params = cfg.push_params()
        self.assertEqual(params["ntfy_username"], "dapnet")
        self.assertEqual(params["ntfy_password"], "s3cret")

    def test_priority_range(self):
        with self.assertRaises(ValueError):
            make_config(PUSH_PRIORITY="0")
        with self.assertRaises(ValueError):
            make_config(PUSH_PRIORITY="6")
        self.assertEqual(make_config(PUSH_PRIORITY="5").default_priority, 5)

    def test_invalid_numbers_rejected(self):
        with self.assertRaises(ValueError):
            make_config(DAPNET_POLL_INTERVAL="abc")
        with self.assertRaises(ValueError):
            make_config(DAPNET_POLL_INTERVAL="0")

    def test_url_trailing_slash_stripped(self):
        cfg = make_config(DAPNET_URL="http://example.org:8080/")
        self.assertEqual(cfg.dapnet_url, "http://example.org:8080")


if __name__ == "__main__":
    unittest.main()
