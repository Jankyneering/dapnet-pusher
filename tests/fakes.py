from __future__ import annotations

import io
import urllib.error

from dapnet_pusher.config import Config

BASE_ENV = {
    "DAPNET_USERNAME": "dl1abc",
    "DAPNET_PASSWORD": "secret",
    "WATCH_CALLSIGNS": "dl1abc",
    "PUSH_TARGET": "webhook",
    "WEBHOOK_URL": "http://127.0.0.1:9/hook",
    "STATE_FILE": "/tmp/dapnet-pusher-test-state.json",
}


def make_config(**overrides) -> Config:
    env = {key: str(value) for key, value in {**BASE_ENV, **overrides}.items()}
    return Config.from_env(env)


class FakeResponse:
    def __init__(self, status: int = 200, body: bytes | str = b""):
        self.status = status
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args) -> bool:
        return False


class FakeOpener:
    def __init__(self, handler=None):
        self.handler = handler or (lambda request: FakeResponse(200, b"{}"))
        self.requests = []

    def open(self, request, timeout=None) -> FakeResponse:
        self.requests.append(request)
        return self.handler(request)


def http_error(request, code: int, body: bytes = b"error") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        request.full_url, code, "error", {}, io.BytesIO(body)
    )


class Clock:
    def __init__(self, start):
        self._now = start

    def __call__(self):
        return self._now

    def advance(self, seconds: float) -> None:
        from datetime import timedelta

        self._now = self._now + timedelta(seconds=seconds)

    def set(self, moment) -> None:
        self._now = moment
