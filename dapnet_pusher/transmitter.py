from __future__ import annotations

import logging
import re
import socket
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger("dapnet_pusher.transmitter")

MAX_LINE = 2048
MULTILINE_QUIET_SECONDS = 0.1


class TransmitterError(Exception):
    pass


@dataclass
class PocsagMessage:
    seq: int
    ric: int
    function: int
    speed: int
    text: str
    numeric: bool
    received_at: datetime


CALL_PATTERN = re.compile(
    r"^#([0-9A-Fa-f]{2}) (\d):([0-9A-Fa-f]+):([0-9A-Fa-f]+):(\d):(.*)$",
    re.DOTALL,
)

MT_NUMERIC = 5
MT_ALPHANUM = 6


class TransmitterClient:
    """Client for the legacy DAPNET transmitter TCP protocol (port 43434).

    Speaks the client side of the protocol implemented by the DAPNET core's
    transmission.ServerHandler: auth line, time-sync loops, timeslot ack,
    then a stream of ``#<seq> <type>:<speed>:<ric-hex>:<function>:<text>``
    call lines that must be acknowledged with ``#<seq+1> +``.
    """

    def __init__(
        self,
        host: str,
        port: int,
        callsign: str,
        authkey: str,
        device: str = "dapnet-pusher",
        version: str = "1.1.0",
        handshake_timeout: float = 30.0,
        sock: socket.socket | None = None,
    ):
        self.host = host
        self.port = port
        self.callsign = callsign
        self.authkey = authkey
        self.device = device
        self.version = version
        self.handshake_timeout = handshake_timeout
        self._sock = sock
        self._buffer = b""

    def _ensure_sock(self) -> socket.socket:
        if self._sock is None:
            try:
                self._sock = socket.create_connection(
                    (self.host, self.port), timeout=self.handshake_timeout
                )
            except OSError as exc:
                raise TransmitterError(
                    f"cannot connect to {self.host}:{self.port}: {exc}"
                ) from exc
            self._set_keepalive()
        return self._sock

    def _set_keepalive(self) -> None:
        sock = self._sock
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
                if hasattr(socket, name):
                    try:
                        sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
                    except OSError:
                        pass
        except OSError:
            pass

    def _send(self, text: str) -> None:
        try:
            self._sock.sendall(text.encode("ascii", "replace"))
        except OSError as exc:
            raise TransmitterError(f"send failed: {exc}") from exc

    def _readline(self) -> str:
        while b"\n" not in self._buffer:
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout as exc:
                raise TransmitterError("timed out waiting for master") from exc
            except OSError as exc:
                raise TransmitterError(f"receive failed: {exc}") from exc
            if not chunk:
                raise TransmitterError("connection closed by master")
            self._buffer += chunk
            if len(self._buffer) > 16 * MAX_LINE:
                raise TransmitterError("unterminated line too long")
        line, self._buffer = self._buffer.split(b"\n", 1)
        return line.decode("ascii", "replace").rstrip("\r")

    def _read_call_text(self, first_line: str) -> str:
        lines = [first_line]
        sock = self._sock
        previous_timeout = sock.gettimeout()
        sock.settimeout(MULTILINE_QUIET_SECONDS)
        try:
            while True:
                try:
                    line = self._readline()
                except TransmitterError as exc:
                    if not isinstance(exc.__cause__, socket.timeout):
                        raise
                    if self._buffer:
                        raise TransmitterError("timed out during a fragmented call") from exc
                    break
                if line.startswith(("+", "-", "7 ")) or CALL_PATTERN.match(line):
                    self._buffer = line.encode("ascii", "replace") + b"\n" + self._buffer
                    break
                lines.append(line)
        finally:
            sock.settimeout(previous_timeout)
        return "\n".join(lines)

    def connect(self) -> None:
        """Run the login handshake; returns once the link is ONLINE.

        Matches the reference client (G4KLX DAPNETGateway): the callsign is
        sent lowercased and all lines end with CRLF.
        """
        sock = self._ensure_sock()
        sock.settimeout(self.handshake_timeout)
        self._send(f"[{self.device} v{self.version} {self.callsign.lower()} {self.authkey}]\r\n")
        while True:
            line = self._readline()
            if line.startswith("7 "):
                raise TransmitterError(f"login failed: {line[2:]}")
            if line.startswith("2:"):
                self._send(f"{line}:0000\r\n+\r\n")
            elif line.startswith("3:"):
                self._send("+\r\n")
            elif line.startswith("4:"):
                self._send("+\r\n")
                sock.settimeout(None)
                log.info("handshake complete, link ONLINE (timeslots %s)", line[2:])
                return
            else:
                raise TransmitterError(f"unexpected handshake line: {line!r}")

    def read_message(self, include_numeric: bool = False) -> PocsagMessage | None:
        """Block for the next call line, ack it, and return the parsed message.

        Numeric (type 5) messages such as pager time synchronisation are
        acknowledged but skipped unless ``include_numeric`` is true.
        """
        while True:
            line = self._readline()
            if line.startswith("7 "):
                raise TransmitterError(f"master error: {line[2:]}")
            if line.startswith("+"):
                log.debug("master ack/keepalive: %r", line)
                continue
            if line.startswith("-"):
                log.warning("master reported an error: %r", line)
                continue
            match = CALL_PATTERN.match(line)
            if not match:
                if line.startswith("#") and len(line) >= 3:
                    try:
                        seq = int(line[1:3], 16)
                        self._send(f"#{(seq + 1) & 0xFF:02X} -\r\n")
                    except ValueError:
                        pass
                log.warning("ignoring unexpected line from master: %r", line)
                continue
            seq = int(match.group(1), 16)
            mtype = int(match.group(2))
            speed = int(match.group(3), 16)
            ric = int(match.group(4), 16)
            function = int(match.group(5))
            text = self._read_call_text(match.group(6))
            self._send(f"#{(seq + 1) & 0xFF:02X} +\r\n")
            if mtype == MT_NUMERIC and not include_numeric:
                log.debug("acknowledged and skipped numeric message seq=%d ric=%d", seq, ric)
                continue
            if mtype not in (MT_NUMERIC, MT_ALPHANUM):
                log.debug("acknowledged and skipped message type %d seq=%d", mtype, seq)
                continue
            return PocsagMessage(
                seq=seq,
                ric=ric,
                function=function,
                speed=speed,
                text=text,
                numeric=(mtype == MT_NUMERIC),
                received_at=datetime.now(timezone.utc),
            )

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        self._buffer = b""
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
