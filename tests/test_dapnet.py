from __future__ import annotations

import base64
import json
import unittest
from datetime import datetime, timezone

from dapnet_pusher.dapnet import DapnetClient, DapnetError, parse_timestamp

from .fakes import FakeOpener, FakeResponse, http_error


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class ParseTimestampTest(unittest.TestCase):
    def test_iso8601_zulu(self):
        self.assertEqual(
            parse_timestamp("2018-02-26T18:07:34.187Z"),
            datetime(2018, 2, 26, 18, 7, 34, 187000, tzinfo=timezone.utc),
        )

    def test_iso8601_offset(self):
        self.assertEqual(
            parse_timestamp("2019-08-24T14:15:22+02:00"),
            datetime(2019, 8, 24, 12, 15, 22, tzinfo=timezone.utc),
        )

    def test_iso8601_naive_assumed_utc(self):
        self.assertEqual(
            parse_timestamp("2019-08-24T14:15:22"),
            datetime(2019, 8, 24, 14, 15, 22, tzinfo=timezone.utc),
        )

    def test_legacy_core_format_am(self):
        self.assertEqual(
            parse_timestamp("Jul 30, 2015 10:57:45 AM"),
            datetime(2015, 7, 30, 10, 57, 45, tzinfo=timezone.utc),
        )

    def test_legacy_core_format_pm(self):
        self.assertEqual(
            parse_timestamp("Dec 24, 2015 1:37:31 PM"),
            datetime(2015, 12, 24, 13, 37, 31, tzinfo=timezone.utc),
        )

    def test_epoch_seconds_and_millis(self):
        self.assertEqual(parse_timestamp(1535047654), utc(2018, 8, 23, 18, 7, 34))
        self.assertEqual(parse_timestamp(1535047654000), utc(2018, 8, 23, 18, 7, 34))
        self.assertEqual(parse_timestamp("1535047654"), utc(2018, 8, 23, 18, 7, 34))

    def test_invalid_values(self):
        for value in (None, "", "not a timestamp", "2018-13-45T99:99:99Z", True):
            self.assertIsNone(parse_timestamp(value), repr(value))


class DapnetClientTest(unittest.TestCase):
    def _client(self, handler):
        opener = FakeOpener(handler)
        client = DapnetClient("http://core.example:8080", "dl1abc", "secret", opener=opener)
        return client, opener

    def test_get_calls_normalizes_payload(self):
        payload = [
            {
                "text": "hello world",
                "callSignNames": ["DL1ABC", "db0xyz"],
                "transmitterGroupNames": ["DL-ALL"],
                "emergency": True,
                "timestamp": "2024-05-01T12:00:00Z",
                "ownerName": "DL0XYZ",
            }
        ]
        client, opener = self._client(lambda req: FakeResponse(200, json.dumps(payload)))
        calls = client.get_calls()
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call.text, "hello world")
        self.assertEqual(call.recipients, ["dl1abc", "db0xyz"])
        self.assertEqual(call.transmitter_groups, ["dl-all"])
        self.assertTrue(call.emergency)
        self.assertEqual(call.owner, "dl0xyz")
        self.assertEqual(call.timestamp, utc(2024, 5, 1, 12, 0, 0))
        request = opener.requests[0]
        self.assertEqual(request.full_url, "http://core.example:8080/calls")
        expected = base64.b64encode(b"dl1abc:secret").decode()
        self.assertEqual(request.headers["Authorization"], f"Basic {expected}")

    def test_get_calls_accepts_wrapped_dict(self):
        client, _ = self._client(
            lambda req: FakeResponse(200, json.dumps({"calls": [{"text": "x", "callSignNames": ["dl1abc"]}]}))
        )
        self.assertEqual(len(client.get_calls()), 1)

    def test_get_calls_http_error_raises(self):
        client, _ = self._client(lambda req: (_ for _ in ()).throw(http_error(req, 403)))
        with self.assertRaises(DapnetError):
            client.get_calls()

    def test_get_calls_invalid_json_raises(self):
        client, _ = self._client(lambda req: FakeResponse(200, "<html>nope</html>"))
        with self.assertRaises(DapnetError):
            client.get_calls()

    def test_get_calls_unexpected_shape_raises(self):
        client, _ = self._client(lambda req: FakeResponse(200, json.dumps(42)))
        with self.assertRaises(DapnetError):
            client.get_calls()

    def test_get_news_slots_format(self):
        payload = {
            "wx": {
                "slots": [
                    {
                        "text": "storm warning",
                        "rubricName": "wx",
                        "number": 3,
                        "timestamp": "2024-05-01T12:00:00Z",
                        "ownerName": "DL9XYZ",
                    },
                    None,
                    {
                        "text": "older news",
                        "rubricName": "wx",
                        "number": 2,
                        "timestamp": "2024-05-01T11:00:00Z",
                        "ownerName": "DL9XYZ",
                    },
                ]
            },
            "empty": {"slots": [None, None]},
        }
        client, opener = self._client(lambda req: FakeResponse(200, json.dumps(payload)))
        items = client.get_news()
        self.assertEqual(len(items), 2)
        self.assertEqual([item.text for item in items], ["storm warning", "older news"])
        self.assertEqual(items[0].rubric, "wx")
        self.assertEqual(items[0].number, 3)
        self.assertEqual(items[0].owner, "dl9xyz")
        self.assertEqual(opener.requests[0].full_url, "http://core.example:8080/news")

    def test_get_news_list_and_single_dict_forms(self):
        payload = {
            "wx": [{"text": "a", "timestamp": "2024-05-01T12:00:00Z"}],
            "dapnet": {"text": "b", "rubricName": "dapnet", "timestamp": "2024-05-01T12:00:00Z"},
        }
        client, _ = self._client(lambda req: FakeResponse(200, json.dumps(payload)))
        items = client.get_news()
        self.assertEqual(sorted(item.rubric for item in items), ["dapnet", "wx"])


if __name__ == "__main__":
    unittest.main()
