from __future__ import annotations

import base64
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dapnet_pusher import __version__
from dapnet_pusher.bridge import Bridge
from dapnet_pusher.dapnet import DapnetError

from .fakes import make_config


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


class CoreHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/core/version":
            self._json(200, {"core": "1.1.5.5", "api": "1.1.5"})
            return
        if self.headers.get("Authorization") != self.server.expected_auth:
            self._json(403, {"error": "forbidden"})
            return
        if self.path.startswith("/calls"):
            self._json(200, self.server.calls)
            return
        if self.path.startswith("/news"):
            self._json(200, self.server.news)
            return
        self._json(404, {})

    def _json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class PushHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.received.append(
            {"path": self.path, "body": body, "headers": dict(self.headers)}
        )
        status = self.server.response_status
        payload = b"{}" if status < 400 else b"boom"
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def start_server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        self.core = start_server(CoreHandler)
        self.core.expected_auth = "Basic " + base64.b64encode(b"dl1abc:secret").decode()
        self.core.calls = []
        self.core.news = {}
        self.push = start_server(PushHandler)
        self.push.received = []
        self.push.response_status = 200
        self.dir = tempfile.mkdtemp(prefix="dapnet-pusher-it-")
        self.state_path = os.path.join(self.dir, "state.json")
        self.now = datetime.now(timezone.utc)

    def tearDown(self):
        self.core.shutdown()
        self.core.server_close()
        self.push.shutdown()
        self.push.server_close()

    def make_bridge(self, **overrides):
        env = {
            "DAPNET_URL": f"http://127.0.0.1:{self.core.server_address[1]}",
            "STATE_FILE": self.state_path,
            "WEBHOOK_URL": f"http://127.0.0.1:{self.push.server_address[1]}/hook",
            "WATCH_CALLSIGNS": "dl1abc",
            "WATCH_RUBRICS": "wx",
        }
        env.update({key: str(value) for key, value in overrides.items()})
        return Bridge(make_config(**env))

    def add_call(self, **fields):
        call = {
            "text": "hello world",
            "callSignNames": ["DL1ABC"],
            "transmitterGroupNames": ["dl-all"],
            "emergency": False,
            "timestamp": iso(self.now),
            "ownerName": "DL0XYZ",
        }
        call.update(fields)
        self.core.calls.append(call)
        return call

    def received_payloads(self):
        return [json.loads(item["body"].decode("utf-8")) for item in self.push.received]

    def test_end_to_end_flow(self):
        self.add_call(timestamp=iso(self.now - timedelta(hours=1)))
        bridge = self.make_bridge()
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(self.push.received, [])

        self.now = datetime.now(timezone.utc)
        self.add_call(text="meet at 18:00")
        self.assertEqual(bridge.poll_once(), 1)
        payloads = self.received_payloads()
        self.assertEqual(len(payloads), 1)
        payload = payloads[0]
        self.assertEqual(payload["title"], "DAPNET \u2192 DL1ABC")
        self.assertEqual(payload["message"], "meet at 18:00")
        self.assertEqual(payload["extra"]["kind"], "call")
        self.assertEqual(payload["extra"]["from"], "dl0xyz")
        self.assertEqual(payload["extra"]["matched"], ["dl1abc"])
        self.assertEqual(self.push.received[0]["path"], "/hook")

        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(len(self.push.received), 1)

        self.add_call(callSignNames=["DB0XYZ"], text="not for me")
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(len(self.push.received), 1)

        self.core.news = {
            "wx": {
                "slots": [
                    {
                        "text": "storm warning",
                        "rubricName": "wx",
                        "number": 1,
                        "timestamp": iso(datetime.now(timezone.utc)),
                        "ownerName": "DL9XYZ",
                    },
                    None,
                ]
            }
        }
        self.assertEqual(bridge.poll_once(), 1)
        payloads = self.received_payloads()
        self.assertEqual(payloads[-1]["title"], "DAPNET rubric wx")
        self.assertEqual(payloads[-1]["message"], "storm warning")

        bridge2 = self.make_bridge()
        self.assertEqual(bridge2.poll_once(), 0)
        self.assertEqual(len(self.push.received), 2)

    def test_wrong_password_raises_dapnet_error(self):
        bridge = self.make_bridge(DAPNET_PASSWORD="wrong")
        with self.assertRaises(DapnetError):
            bridge.poll_once()

    def test_push_failure_is_retried(self):
        bridge = self.make_bridge()
        bridge.poll_once()
        self.push.response_status = 500
        self.add_call(text="retry me")
        self.assertEqual(bridge.poll_once(), 0)
        self.assertEqual(len(self.push.received), 1)
        self.push.response_status = 200
        self.assertEqual(bridge.poll_once(), 1)
        payloads = self.received_payloads()
        self.assertEqual(payloads[-1]["message"], "retry me")

    def test_emergency_call_priority(self):
        bridge = self.make_bridge()
        bridge.poll_once()
        self.add_call(emergency=True, text="emergency page")
        self.assertEqual(bridge.poll_once(), 1)
        payload = self.received_payloads()[-1]
        self.assertEqual(payload["priority"], 5)
        self.assertTrue(payload["title"].startswith("\U0001f6a8"))
        self.assertTrue(payload["extra"]["emergency"])


class TransmitterIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.push = start_server(PushHandler)
        self.push.received = []
        self.push.response_status = 200
        self.dir = tempfile.mkdtemp(prefix="dapnet-pusher-tx-it-")
        self.state_path = os.path.join(self.dir, "state.json")
        self.master_errors: list[Exception] = []
        self.master = socket.socket()
        self.master.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.master.bind(("127.0.0.1", 0))
        self.master.listen(1)
        self.master_port = self.master.getsockname()[1]
        self.master_acked = threading.Event()
        self.master_thread = threading.Thread(target=self._run_master, daemon=True)
        self.master_thread.start()

    def tearDown(self):
        self.push.shutdown()
        self.push.server_close()
        self.master.close()

    def _run_master(self):
        try:
            conn, _ = self.master.accept()
            with conn:
                handle = conn.makefile("rwb")

                def read_line():
                    line = handle.readline()
                    if not line:
                        raise AssertionError("unexpected EOF from client")
                    return line.decode("ascii").rstrip("\r\n")

                def send_line(line):
                    handle.write(line.encode("ascii") + b"\n")
                    handle.flush()

                auth = read_line()
                assert auth == f"[dapnet-pusher v{__version__} dl1abc KEY123]", auth
                for index in range(2):
                    stamp = f"{0x6100 + index:04X}"
                    send_line(f"2:{stamp}")
                    assert read_line() == f"2:{stamp}:0000"
                    assert read_line() == "+"
                send_line("4:0189")
                assert read_line() == "+"
                send_line("#00 6:1:3EC:3:hello alice")
                assert read_line() == "#01 +"
                send_line("#01 6:1:11A8:3:hello bob")
                assert read_line() == "#02 +"
                send_line("#02 6:1:3EC:3:hello alice")
                assert read_line() == "#03 +"
                self.master_acked.set()
                time.sleep(1.0)
        except Exception as exc:
            self.master_errors.append(exc)
        finally:
            self.master_acked.set()
            self.master.close()

    def test_transmitter_mode_end_to_end(self):
        subscribers = [
            {"name": "alice", "rics": [1004],
             "push": {"target": "webhook",
                      "webhook_url": f"http://127.0.0.1:{self.push.server_address[1]}/alice"}},
            {"name": "bob",
             "push": {"target": "webhook",
                      "webhook_url": f"http://127.0.0.1:{self.push.server_address[1]}/bob"}},
        ]
        env = {
            "DAPNET_MODE": "transmitter",
            "TRANSMITTER_HOST": "127.0.0.1",
            "TRANSMITTER_PORT": str(self.master_port),
            "TRANSMITTER_CALLSIGN": "dl1abc",
            "TRANSMITTER_AUTHKEY": "KEY123",
            "STATE_FILE": self.state_path,
            "SUBSCRIBERS": json.dumps(subscribers),
            "PUSH_RETRIES": "1",
            "PUSH_RETRY_BACKOFF": "0.01",
            "RECONNECT_MIN_SECONDS": "0.1",
            "RECONNECT_MAX_SECONDS": "0.2",
        }
        bridge = Bridge(make_config(**env))
        thread = threading.Thread(target=bridge.run, daemon=True)
        thread.start()

        deadline = time.time() + 10
        while len(self.push.received) < 3 and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.master_acked.wait(timeout=5))
        bridge.stop()
        thread.join(timeout=5)

        by_path = {}
        for item in self.push.received:
            by_path.setdefault(item["path"], []).append(json.loads(item["body"].decode("utf-8")))
        self.assertEqual(len(by_path.get("/alice", [])), 1)
        self.assertEqual(len(by_path.get("/bob", [])), 2)

        alice = by_path["/alice"][0]
        self.assertEqual(alice["title"], "DAPNET \u2192 RIC 1004 (func 3)")
        self.assertEqual(alice["message"], "hello alice")
        self.assertEqual(alice["extra"]["kind"], "pocsag")
        self.assertEqual(alice["extra"]["ric"], 1004)
        self.assertEqual(alice["extra"]["subscriber"], "alice")

        bob_texts = sorted(payload["message"] for payload in by_path["/bob"])
        self.assertEqual(bob_texts, ["hello alice", "hello bob"])
        self.assertEqual(self.master_errors, [])


if __name__ == "__main__":
    unittest.main()
