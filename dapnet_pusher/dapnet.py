from __future__ import annotations

import base64
import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

log = logging.getLogger("dapnet_pusher.dapnet")

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_LEGACY_TS = re.compile(
    r"^([A-Za-z]{3})\w*\s+(\d{1,2}),\s+(\d{4})\s+(\d{1,2}):(\d{2}):(\d{2})\s*([AP]M)$",
    re.IGNORECASE,
)


class DapnetError(Exception):
    pass


def parse_timestamp(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_timestamp(int(text))
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        dt = None
    if dt is not None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    match = _LEGACY_TS.match(text)
    if match:
        month_name, day, year, hour, minute, second, ampm = match.groups()
        month = _MONTHS.get(month_name[:3].lower())
        if month:
            hour = int(hour) % 12 + (12 if ampm.upper() == "PM" else 0)
            try:
                return datetime(
                    int(year), month, int(day), hour, int(minute), int(second),
                    tzinfo=timezone.utc,
                )
            except ValueError:
                return None
    return None


@dataclass
class Call:
    text: str
    recipients: list[str]
    transmitter_groups: list[str]
    emergency: bool
    timestamp: datetime | None
    owner: str
    raw: dict = field(default_factory=dict)


@dataclass
class NewsItem:
    rubric: str
    number: int
    text: str
    timestamp: datetime | None
    owner: str
    raw: dict = field(default_factory=dict)


def _string_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip().lower() for item in value if str(item).strip()]


class DapnetClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = 15.0,
        opener=None,
        user_agent: str = "dapnet-pusher/1.0",
    ):
        self._base = base_url.rstrip("/")
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self._headers = {
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "User-Agent": user_agent,
        }
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def _get_json(self, path: str):
        request = urllib.request.Request(self._base + path, headers=self._headers)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read()[:200].decode("utf-8", "replace")
            except Exception:
                pass
            raise DapnetError(
                f"GET {path} failed: HTTP {exc.code} {detail}".strip()
            ) from exc
        except urllib.error.URLError as exc:
            raise DapnetError(f"GET {path} failed: {exc.reason}") from exc
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise DapnetError(f"GET {path} returned invalid JSON: {exc}") from exc

    def get_calls(self) -> list[Call]:
        data = self._get_json("/calls")
        if isinstance(data, dict):
            data = data.get("calls", [])
        if not isinstance(data, list):
            raise DapnetError(f"GET /calls returned unexpected shape: {type(data).__name__}")
        calls: list[Call] = []
        for raw in data:
            if not isinstance(raw, dict):
                continue
            timestamp = parse_timestamp(raw.get("timestamp"))
            if raw.get("timestamp") is not None and timestamp is None:
                log.warning("skipping call with unparseable timestamp: %r", raw.get("timestamp"))
            calls.append(
                Call(
                    text=str(raw.get("text") or ""),
                    recipients=_string_list(raw.get("callSignNames")),
                    transmitter_groups=_string_list(raw.get("transmitterGroupNames")),
                    emergency=bool(raw.get("emergency")),
                    timestamp=timestamp,
                    owner=str(raw.get("ownerName") or "").strip().lower(),
                    raw=raw,
                )
            )
        return calls

    def get_news(self) -> list[NewsItem]:
        data = self._get_json("/news")
        if not isinstance(data, dict):
            raise DapnetError(f"GET /news returned unexpected shape: {type(data).__name__}")
        items: list[NewsItem] = []
        for rubric, entry in data.items():
            for raw in _news_entries(entry):
                timestamp = parse_timestamp(raw.get("timestamp"))
                items.append(
                    NewsItem(
                        rubric=str(raw.get("rubricName") or rubric).strip().lower(),
                        number=_as_int(raw.get("number")),
                        text=str(raw.get("text") or ""),
                        timestamp=timestamp,
                        owner=str(raw.get("ownerName") or "").strip().lower(),
                        raw=raw,
                    )
                )
        return items


def _as_int(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _news_entries(entry: object) -> list[dict]:
    if isinstance(entry, dict):
        slots = entry.get("slots")
        if isinstance(slots, list):
            return [item for item in slots if isinstance(item, dict)]
        if "text" in entry:
            return [entry]
        return []
    if isinstance(entry, list):
        return [item for item in entry if isinstance(item, dict)]
    return []
