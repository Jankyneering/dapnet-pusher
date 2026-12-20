from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .config import Config


class NotifyError(Exception):
    pass


@dataclass
class Notification:
    title: str
    message: str
    footer: str = ""
    priority: int = 3
    tags: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    def body(self) -> str:
        if self.footer:
            return f"{self.message}\n\n{self.footer}"
        return self.message


def _post(opener, url: str, data: bytes, headers: dict, timeout: float) -> bytes:
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            body = response.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read()[:300].decode("utf-8", "replace")
        except Exception:
            detail = ""
        raise NotifyError(f"POST {url} failed: HTTP {exc.code} {detail}".strip()) from exc
    except urllib.error.URLError as exc:
        raise NotifyError(f"POST {url} failed: {exc.reason}") from exc
    if status >= 400:
        raise NotifyError(f"POST {url} failed: HTTP {status} {body[:300]!r}")
    return body


def _post_json(opener, url: str, payload: dict, headers: dict, timeout: float) -> bytes:
    merged = {"Content-Type": "application/json", "Accept": "application/json"}
    merged.update(headers)
    return _post(opener, url, json.dumps(payload).encode("utf-8"), merged, timeout)


class NtfyTarget:
    def __init__(self, base_url: str, topic: str, token: str = "", timeout: float = 15.0, opener=None):
        self._url = f"{base_url.rstrip('/')}"
        self._topic = topic
        self._token = token
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def send(self, notification: Notification) -> None:
        headers = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        payload = {
            "topic": self._topic,
            "title": notification.title,
            "message": notification.body(),
            "priority": max(1, min(5, notification.priority)),
            "tags": notification.tags,
        }
        _post_json(self._opener, self._url, payload, headers, self._timeout)


class GotifyTarget:
    def __init__(self, base_url: str, token: str, timeout: float = 15.0, opener=None):
        self._url = f"{base_url.rstrip('/')}/message?token={urllib.parse.quote(token)}"
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def send(self, notification: Notification) -> None:
        payload = {
            "title": notification.title,
            "message": notification.body(),
            "priority": max(0, min(10, notification.priority * 2)),
        }
        _post_json(self._opener, self._url, payload, {}, self._timeout)


class PushoverTarget:
    _PRIORITY_MAP = {1: -1, 2: 0, 3: 0, 4: 1, 5: 1}

    def __init__(self, url: str, token: str, user: str, timeout: float = 15.0, opener=None):
        self._url = url
        self._token = token
        self._user = user
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def send(self, notification: Notification) -> None:
        form = {
            "token": self._token,
            "user": self._user,
            "title": notification.title,
            "message": notification.body(),
            "priority": str(self._PRIORITY_MAP.get(notification.priority, 0)),
        }
        data = urllib.parse.urlencode(form).encode("utf-8")
        _post(
            self._opener,
            self._url,
            data,
            {"Content-Type": "application/x-www-form-urlencoded"},
            self._timeout,
        )


class TelegramTarget:
    def __init__(self, base_url: str, token: str, chat_id: str, timeout: float = 15.0, opener=None):
        self._url = f"{base_url.rstrip('/')}/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def send(self, notification: Notification) -> None:
        payload = {
            "chat_id": self._chat_id,
            "text": f"{notification.title}\n{notification.body()}",
            "disable_web_page_preview": True,
        }
        _post_json(self._opener, self._url, payload, {}, self._timeout)


class WebhookTarget:
    def __init__(
        self,
        url: str,
        header_name: str = "",
        header_value: str = "",
        timeout: float = 15.0,
        opener=None,
    ):
        self._url = url
        self._headers = {header_name: header_value} if header_name else {}
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def send(self, notification: Notification) -> None:
        payload = {
            "title": notification.title,
            "message": notification.message,
            "footer": notification.footer,
            "priority": notification.priority,
            "tags": notification.tags,
            "extra": notification.extra,
        }
        _post_json(self._opener, self._url, payload, self._headers, self._timeout)


def create_notifier(config: Config, opener=None):
    timeout = config.request_timeout
    target = config.push_target
    if target == "ntfy":
        return NtfyTarget(config.ntfy_url, config.ntfy_topic, config.ntfy_token, timeout, opener)
    if target == "gotify":
        return GotifyTarget(config.gotify_url, config.gotify_token, timeout, opener)
    if target == "pushover":
        return PushoverTarget(config.pushover_url, config.pushover_token, config.pushover_user, timeout, opener)
    if target == "telegram":
        return TelegramTarget(config.telegram_url, config.telegram_token, config.telegram_chat_id, timeout, opener)
    if target == "webhook":
        return WebhookTarget(
            config.webhook_url,
            config.webhook_header_name,
            config.webhook_header_value,
            timeout,
            opener,
        )
    raise ValueError(f"unknown push target: {target!r}")
