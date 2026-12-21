from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

from .dapnet import parse_timestamp

log = logging.getLogger("dapnet_pusher.state")


class StateStore:
    def __init__(self, path: str, max_seen: int = 5000, ttl_seconds: float = 7 * 24 * 3600):
        self.path = path
        self.max_seen = max_seen
        self.ttl_seconds = ttl_seconds
        self.watermark: datetime | None = None
        self._seen: dict[str, float] = {}

    def load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            log.warning("could not read state file %s (%s); starting fresh", self.path, exc)
            return
        if not isinstance(data, dict):
            return
        self.watermark = parse_timestamp(data.get("watermark"))
        seen = data.get("seen")
        if isinstance(seen, dict):
            for key, value in seen.items():
                try:
                    self._seen[str(key)] = float(value)
                except (TypeError, ValueError):
                    continue

    def save(self) -> None:
        self._prune()
        payload = {
            "watermark": self.watermark.isoformat() if self.watermark else None,
            "seen": self._seen,
        }
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp_path = self.path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp_path, self.path)

    def is_seen(self, fingerprint: str) -> bool:
        return fingerprint in self._seen

    def seen_recently(self, fingerprint: str, now: datetime, window_seconds: float) -> bool:
        timestamp = self._seen.get(fingerprint)
        if timestamp is None:
            return False
        return (now.timestamp() - timestamp) < window_seconds

    def mark_seen(self, fingerprint: str, now: datetime) -> None:
        self._seen[fingerprint] = now.timestamp()

    def advance_watermark(self, timestamp: datetime | None) -> None:
        if timestamp is None:
            return
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        if self.watermark is None or timestamp > self.watermark:
            self.watermark = timestamp

    def _prune(self) -> None:
        now = datetime.now(timezone.utc).timestamp()
        self._seen = {
            key: ts for key, ts in self._seen.items() if now - ts < self.ttl_seconds
        }
        if len(self._seen) > self.max_seen:
            oldest = sorted(self._seen.items(), key=lambda item: item[1])[: len(self._seen) - self.max_seen]
            for key, _ in oldest:
                del self._seen[key]

    def __len__(self) -> int:
        return len(self._seen)
