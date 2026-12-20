from __future__ import annotations

import hashlib
import logging
import threading
from datetime import datetime, timedelta, timezone

from .config import Config
from .dapnet import Call, DapnetClient, DapnetError, NewsItem
from .notify import Notification, NotifyError, create_notifier
from .state import StateStore

log = logging.getLogger("dapnet_pusher.bridge")


def fingerprint(*parts: object) -> str:
    digest = hashlib.sha1()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def _iso(timestamp: datetime | None) -> str:
    return timestamp.isoformat() if timestamp else ""


class Bridge:
    def __init__(
        self,
        config: Config,
        client: DapnetClient | None = None,
        notifier=None,
        store: StateStore | None = None,
        now_func=None,
    ):
        self.config = config
        self.client = client or DapnetClient(
            config.dapnet_url,
            config.dapnet_username,
            config.dapnet_password,
            timeout=config.request_timeout,
        )
        self.notifier = notifier or create_notifier(config)
        self.store = store or StateStore(config.state_file)
        self._now = now_func or (lambda: datetime.now(timezone.utc))
        self._stop = threading.Event()
        self.store.load()
        if self.store.watermark is None and not config.initial_backlog:
            self.store.advance_watermark(self._now())
            self.store.save()

    def stop(self) -> None:
        self._stop.set()

    def _wants_calls(self) -> bool:
        return self.config.watch_all or bool(self.config.watch_callsigns)

    def _wants_news(self) -> bool:
        return bool(self.config.watch_rubrics)

    def poll_once(self) -> int:
        cfg = self.config
        watermark = self.store.watermark
        cutoff = (
            watermark - timedelta(seconds=cfg.overlap_seconds) if watermark else None
        )
        pending: list[tuple[datetime, str, Notification]] = []
        max_ts = watermark

        if self._wants_calls():
            for call in self.client.get_calls():
                ts = call.timestamp
                if ts is not None and (max_ts is None or ts > max_ts):
                    max_ts = ts
                if cutoff is not None and ts is not None and ts < cutoff:
                    continue
                matched = self._match_callsigns(call)
                if not matched:
                    continue
                fp = fingerprint(
                    "call", _iso(ts), call.text,
                    ",".join(sorted(call.recipients)), call.owner,
                )
                if self.store.is_seen(fp):
                    continue
                pending.append((ts or self._now(), fp, self._call_notification(call, matched)))

        if self._wants_news():
            for item in self.client.get_news():
                ts = item.timestamp
                if ts is not None and (max_ts is None or ts > max_ts):
                    max_ts = ts
                if cutoff is not None and ts is not None and ts < cutoff:
                    continue
                if item.rubric not in cfg.watch_rubrics:
                    continue
                fp = fingerprint("news", item.rubric, item.number, _iso(ts), item.text)
                if self.store.is_seen(fp):
                    continue
                pending.append((ts or self._now(), fp, self._news_notification(item)))

        pending.sort(key=lambda entry: entry[0])
        sent = 0
        for _, fp, notification in pending:
            try:
                self.notifier.send(notification)
            except NotifyError as exc:
                log.error("push failed, will retry on next poll: %s", exc)
                continue
            self.store.mark_seen(fp, self._now())
            sent += 1
            log.info("pushed notification: %s", notification.title)

        self.store.advance_watermark(max_ts)
        self.store.save()
        return sent

    def _match_callsigns(self, call: Call) -> list[str]:
        if self.config.watch_all:
            return sorted(set(call.recipients))
        wanted = set(self.config.watch_callsigns)
        return sorted(set(call.recipients) & wanted)

    def _call_notification(self, call: Call, matched: list[str]) -> Notification:
        title = "DAPNET \u2192 " + ", ".join(call.upper() for call in matched)
        tags: list[str] = []
        if call.emergency:
            title = "\U0001f6a8 " + title
            tags.append("rotating_light")
        footer_parts = []
        if call.owner:
            footer_parts.append(f"from {call.owner}")
        if call.timestamp:
            footer_parts.append(call.timestamp.strftime("%Y-%m-%d %H:%M UTC"))
        if call.emergency:
            footer_parts.append("EMERGENCY")
        return Notification(
            title=title,
            message=call.text,
            footer=" \u00b7 ".join(footer_parts),
            priority=5 if call.emergency else self.config.default_priority,
            tags=tags,
            extra={
                "kind": "call",
                "from": call.owner,
                "timestamp": _iso(call.timestamp),
                "emergency": call.emergency,
                "recipients": call.recipients,
                "matched": matched,
                "transmitter_groups": call.transmitter_groups,
            },
        )

    def _news_notification(self, item: NewsItem) -> Notification:
        footer_parts = []
        if item.owner:
            footer_parts.append(f"from {item.owner}")
        if item.timestamp:
            footer_parts.append(item.timestamp.strftime("%Y-%m-%d %H:%M UTC"))
        if item.number:
            footer_parts.append(f"#{item.number}")
        return Notification(
            title=f"DAPNET rubric {item.rubric}",
            message=item.text,
            footer=" \u00b7 ".join(footer_parts),
            priority=self.config.default_priority,
            extra={
                "kind": "news",
                "rubric": item.rubric,
                "number": item.number,
                "from": item.owner,
                "timestamp": _iso(item.timestamp),
            },
        )

    def run(self) -> None:
        cfg = self.config
        log.info(
            "watching callsigns=%s rubrics=%s all=%s via %s (poll every %.0fs)",
            cfg.watch_callsigns or "-",
            cfg.watch_rubrics or "-",
            cfg.watch_all,
            cfg.dapnet_url,
            cfg.poll_interval,
        )
        while not self._stop.is_set():
            try:
                sent = self.poll_once()
                if sent:
                    log.info("poll complete: %d new notification(s)", sent)
            except DapnetError as exc:
                log.error("DAPNET poll failed: %s", exc)
            except Exception:
                log.exception("unexpected error during poll")
            self._stop.wait(cfg.poll_interval)
