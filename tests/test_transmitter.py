from __future__ import annotations

import socket
import threading
import time
import unittest

from dapnet_pusher.transmitter import TransmitterClient, TransmitterError


def read_line(handle) -> str:
    line = handle.readline()
    if not line:
        raise AssertionError("unexpected EOF from client")
    return line.decode("ascii").rstrip("\r\n")


def send_line(handle, line: str) -> None:
    handle.write(line.encode("ascii") + b"\n")
    handle.flush()


def do_handshake(handle, loops: int = 5, device: str = "testdev", version: str = "9.9",
                 callsign: str = "dl1abc", key: str = "KEY123") -> None:
    auth = read_line(handle)
    assert auth == f"[{device} v{version} {callsign} {key}]", auth
    for index in range(loops):
        stamp = f"{0x6100 + index:04X}"
        send_line(handle, f"2:{stamp}")
        assert read_line(handle) == f"2:{stamp}:0000"
        assert read_line(handle) == "+"
    send_line(handle, "3:+0000")
    assert read_line(handle) == "+"
    send_line(handle, "4:0189")
    assert read_line(handle) == "+"


class MasterScript:
    def __init__(self, handler):
        self.handler = handler
        self.errors: list[Exception] = []
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            conn, _ = self.srv.accept()
            with conn:
                handle = conn.makefile("rwb")
                self.handler(handle)
        except Exception as exc:
            self.errors.append(exc)
        finally:
            self.srv.close()

    def join(self, timeout: float = 5.0) -> None:
        self.thread.join(timeout)


def make_client(port: int, **kwargs) -> TransmitterClient:
    kwargs.setdefault("handshake_timeout", 5.0)
    return TransmitterClient("127.0.0.1", port, "dl1abc", "KEY123", **kwargs)


class TransmitterProtocolTest(unittest.TestCase):
    def test_full_session_handshake_acks_and_parsing(self):
        def script(handle):
            do_handshake(handle)
            send_line(handle, "#00 6:1:3EC:3:hello world")
            assert read_line(handle) == "#01 +"
            send_line(handle, "#FF 6:1:11A8:0:wrap test")
            assert read_line(handle) == "#00 +"
            send_line(handle, "#01 5:1:9C8:0:193500 161018")
            assert read_line(handle) == "#02 +"
            send_line(handle, "#02 6:1:3EC:3:DX de DL4MFF: 7133.0 EA5FIV")
            assert read_line(handle) == "#03 +"
            time.sleep(0.3)

        master = MasterScript(script)
        client = make_client(master.port, device="testdev", version="9.9")
        client.connect()

        first = client.read_message()
        self.assertEqual(first.ric, 0x3EC)
        self.assertEqual(first.ric, 1004)
        self.assertEqual(first.function, 3)
        self.assertEqual(first.speed, 1)
        self.assertEqual(first.text, "hello world")
        self.assertFalse(first.numeric)
        self.assertEqual(first.seq, 0)

        second = client.read_message()
        self.assertEqual(second.ric, 0x11A8)
        self.assertEqual(second.ric, 4520)
        self.assertEqual(second.function, 0)
        self.assertEqual(second.text, "wrap test")
        self.assertEqual(second.seq, 0xFF)

        third = client.read_message()
        self.assertEqual(third.text, "DX de DL4MFF: 7133.0 EA5FIV")
        self.assertEqual(third.ric, 1004)

        client.close()
        master.join()
        self.assertEqual(master.errors, [])

    def test_numeric_messages_returned_when_enabled(self):
        def script(handle):
            do_handshake(handle, loops=2)
            send_line(handle, "#00 5:1:9C8:0:193500 161018")
            assert read_line(handle) == "#01 +"
            time.sleep(0.2)

        master = MasterScript(script)
        client = make_client(master.port, device="testdev", version="9.9")
        client.connect()
        message = client.read_message(include_numeric=True)
        self.assertTrue(message.numeric)
        self.assertEqual(message.ric, 0x9C8)
        self.assertEqual(message.text, "193500 161018")
        client.close()
        master.join()
        self.assertEqual(master.errors, [])

    def test_login_failure_raises(self):
        def script(handle):
            read_line(handle)
            send_line(handle, "7 Invalid credentials")

        master = MasterScript(script)
        client = make_client(master.port, device="testdev", version="9.9")
        with self.assertRaises(TransmitterError) as ctx:
            client.connect()
        self.assertIn("Invalid credentials", str(ctx.exception))
        client.close()
        master.join()

    def test_unexpected_handshake_line_raises(self):
        def script(handle):
            read_line(handle)
            send_line(handle, "9:bogus")

        master = MasterScript(script)
        client = make_client(master.port, device="testdev", version="9.9")
        with self.assertRaises(TransmitterError) as ctx:
            client.connect()
        self.assertIn("unexpected handshake line", str(ctx.exception))
        client.close()
        master.join()

    def test_eof_after_handshake_raises_on_read(self):
        def script(handle):
            do_handshake(handle, loops=1)

        master = MasterScript(script)
        client = make_client(master.port, device="testdev", version="9.9")
        client.connect()
        with self.assertRaises(TransmitterError) as ctx:
            client.read_message()
        self.assertIn("connection closed", str(ctx.exception))
        client.close()
        master.join()

    def test_connection_refused_raises(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        client = make_client(port, device="testdev", version="9.9")
        with self.assertRaises(TransmitterError) as ctx:
            client.connect()
        self.assertIn("cannot connect", str(ctx.exception))


class FakeSock:
    """Minimal socket stand-in capturing sent bytes (wire-format tests)."""

    def __init__(self, incoming: bytes = b""):
        self.incoming = bytearray(incoming)
        self.sent = bytearray()
        self.timeout = None

    def sendall(self, data) -> None:
        self.sent += data

    def recv(self, n: int) -> bytes:
        if not self.incoming:
            raise socket.timeout()
        chunk = bytes(self.incoming[:n])
        del self.incoming[:n]
        return chunk

    def settimeout(self, timeout) -> None:
        self.timeout = timeout

    def gettimeout(self):
        return self.timeout

    def setsockopt(self, *args) -> None:
        pass

    def close(self) -> None:
        pass


class WireFormatTest(unittest.TestCase):
    """Interop with the reference client (G4KLX DAPNETGateway): lowercased
    callsign and CRLF line endings on the wire."""

    def test_login_lowercases_callsign_and_uses_crlf(self):
        sock = FakeSock(b"4:0369C\r\n")
        client = TransmitterClient("example.org", 43434, "ON4PFD", "KEY123",
                                   device="testdev", version="9.9", sock=sock)
        client.connect()
        self.assertEqual(bytes(sock.sent), b"[testdev v9.9 on4pfd KEY123]\r\n+\r\n")

    def test_read_message_skips_keepalive_and_acks_with_crlf(self):
        sock = FakeSock(b"+\r\n#00 6:1:3EC:3:hello\r\n")
        client = TransmitterClient("example.org", 43434, "on4pfd", "KEY123", sock=sock)
        message = client.read_message()
        self.assertEqual(message.text, "hello")
        self.assertEqual(message.ric, 1004)
        self.assertEqual(bytes(sock.sent), b"#01 +\r\n")

    def test_read_message_preserves_multiline_text(self):
        sock = FakeSock(
            b"#00 6:1:3EC:3:first line\r\nsecond line\r\nthird line\r\n"
        )
        client = TransmitterClient("example.org", 43434, "on4pfd", "KEY123", sock=sock)
        message = client.read_message()
        self.assertEqual(message.text, "first line\nsecond line\nthird line")
        self.assertEqual(bytes(sock.sent), b"#01 +\r\n")

    def test_read_message_reassembles_fragmented_multiline_text(self):
        def script(handle):
            do_handshake(handle, loops=1)
            handle.write(b"#00 6:1:3EC:3:first line\nsec")
            handle.flush()
            time.sleep(0.01)
            handle.write(b"ond line\nthird line\n")
            handle.flush()
            assert read_line(handle) == "#01 +"
            send_line(handle, "#01 6:1:11A8:0:next call")
            assert read_line(handle) == "#02 +"
            time.sleep(0.1)

        master = MasterScript(script)
        client = make_client(master.port, device="testdev", version="9.9")
        client.connect()
        first = client.read_message()
        self.assertEqual(first.text, "first line\nsecond line\nthird line")
        second = client.read_message()
        self.assertEqual(second.text, "next call")
        self.assertEqual(second.ric, 4520)
        client.close()
        master.join()
        self.assertEqual(master.errors, [])

    def test_malformed_call_line_gets_minus_ack(self):
        sock = FakeSock(b"#00 garbage\r\n#01 6:1:3EC:3:ok\r\n")
        client = TransmitterClient("example.org", 43434, "on4pfd", "KEY123", sock=sock)
        message = client.read_message()
        self.assertEqual(message.text, "ok")
        self.assertEqual(bytes(sock.sent), b"#01 -\r\n#02 +\r\n")


if __name__ == "__main__":
    unittest.main()
