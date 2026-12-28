from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Mapping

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
    def __init__(self, base_url: str, topic: str, token: str = "", username: str = "", password: str = "", timeout: float = 15.0, opener=None):
        self._url = f"{base_url.rstrip('/')}"
        self._topic = topic
        self._token = token
        self._username = username
        self._password = password
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def send(self, notification: Notification) -> None:
        headers = {}
        if self._username:
            credentials = f"{self._username}:{self._password}".encode("utf-8")
            headers["Authorization"] = "Basic " + base64.b64encode(credentials).decode("ascii")
        elif self._token:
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


def notifier_from_mapping(params: Mapping[str, object], opener=None, timeout: float = 15.0):
    def get(key: str, default: str = "") -> str:
        value = params.get(key, default)
        if value is None:
            return default
        return str(value).strip()

    target = get("target", "ntfy").lower()
    if target == "ntfy":
        return NtfyTarget(
            get("ntfy_url", "https://ntfy.sh").rstrip("/"),
            get("ntfy_topic"),
            get("ntfy_token"),
            get("ntfy_username"),
            get("ntfy_password"),
            timeout,
            opener,
        )
    if target == "gotify":
        return GotifyTarget(get("gotify_url").rstrip("/"), get("gotify_token"), timeout, opener)
    if target == "pushover":
        return PushoverTarget(
            get("pushover_url", "https://api.pushover.net/1/messages.json"),
            get("pushover_token"),
            get("pushover_user"),
            timeout,
            opener,
        )
    if target == "telegram":
        return TelegramTarget(
            get("telegram_url", "https://api.telegram.org").rstrip("/"),
            get("telegram_token"),
            get("telegram_chat_id"),
            timeout,
            opener,
        )
    if target == "webhook":
        return WebhookTarget(
            get("webhook_url"),
            get("webhook_header_name"),
            get("webhook_header_value"),
            timeout,
            opener,
        )
    raise ValueError(f"unknown push target: {target!r}")


def create_notifier(config: Config, opener=None):
    return notifier_from_mapping(config.push_params(), opener=opener, timeout=config.request_timeout)
