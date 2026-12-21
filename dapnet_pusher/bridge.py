from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import __version__
from .config import Config, SubscriberConfig
from .dapnet import Call, DapnetClient, DapnetError, NewsItem
from .notify import Notification, NotifyError, create_notifier, notifier_from_mapping
from .state import StateStore
from .transmitter import PocsagMessage, TransmitterClient, TransmitterError

log = logging.getLogger("dapnet_pusher.bridge")


def fingerprint(*parts: object) -> str:
    digest = hashlib.sha1()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def _iso(timestamp: datetime | None) -> str:
    return timestamp.isoformat() if timestamp else ""


@dataclass
class Subscriber:
    name: str
    rics: set[int] | None
    functions: set[int] | None
    notifier: object
    priority: int = 3

    def matches(self, message: PocsagMessage) -> bool:
        if self.rics is not None and message.ric not in self.rics:
            return False
        if self.functions is not None and message.function not in self.functions:
            return False
        return True


class Bridge:
    def __init__(
        self,
        config: Config,
        client: DapnetClient | None = None,
        notifier=None,
        store: StateStore | None = None,
        now_func=None,
        notifier_factory=None,
    ):
        self.config = config
        self.mode = config.dapnet_mode
        self.client = client or DapnetClient(
            config.dapnet_url,
            config.dapnet_username,
            config.dapnet_password,
            timeout=config.request_timeout,
        )
        self._notifier_factory = notifier_factory or (
            lambda params: notifier_from_mapping(params, timeout=config.request_timeout)
        )
        self.notifier = notifier or create_notifier(config)
        self.store = store or StateStore(config.state_file)
        self._now = now_func or (lambda: datetime.now(timezone.utc))
        self._stop = threading.Event()
        self._transmitter: TransmitterClient | None = None
        self.subscribers: list[Subscriber] = []
        self.store.load()
        if self.mode == "rest":
            if self.store.watermark is None and not config.initial_backlog:
                self.store.advance_watermark(self._now())
                self.store.save()
        else:
            self.subscribers = self._build_subscribers()

    def _build_subscribers(self) -> list[Subscriber]:
        cfg = self.config
        subscribers: list[Subscriber] = []

        def build(sc: SubscriberConfig) -> Subscriber:
            priority = sc.push.get("priority", cfg.default_priority)
            try:
                priority = int(priority)
            except (TypeError, ValueError):
                priority = cfg.default_priority
            return Subscriber(
                name=sc.name,
                rics=set(sc.rics) if sc.rics is not None else None,
                functions=set(sc.functions) if sc.functions is not None else None,
                notifier=self._notifier_factory(sc.push),
                priority=priority,
            )

        if cfg.subscribers:
            for sc in cfg.subscribers:
                subscribers.append(build(sc))
        else:
            subscribers.append(
                Subscriber(
                    name="default",
                    rics=set(cfg.watch_rics) if cfg.watch_rics else None,
                    functions=None,
                    notifier=self.notifier,
                    priority=cfg.default_priority,
                )
            )
        return subscribers

    def stop(self) -> None:
        self._stop.set()
        transmitter = self._transmitter
        if transmitter is not None:
            transmitter.close()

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

    def handle_pocsag(self, message: PocsagMessage) -> int:
        """Route one received POCSAG message to all matching subscribers."""
        cfg = self.config
        now = self._now()
        sent = 0
        for subscriber in self.subscribers:
            if not subscriber.matches(message):
                continue
            fp = fingerprint("pocsag", subscriber.name, message.ric, message.function, message.text)
            if self.store.seen_recently(fp, now, cfg.dedupe_window_seconds):
                continue
            notification = self._pocsag_notification(message, subscriber)
            if self._push_with_retries(subscriber.notifier, notification):
                self.store.mark_seen(fp, now)
                sent += 1
                log.info(
                    "pushed to %s: RIC %d function %d: %s",
                    subscriber.name, message.ric, message.function, notification.title,
                )
            else:
                log.error(
                    "push to %s failed after %d attempt(s); message dropped",
                    subscriber.name, cfg.push_retries,
                )
        self.store.save()
        return sent

    def _push_with_retries(self, notifier, notification: Notification) -> bool:
        cfg = self.config
        for attempt in range(1, cfg.push_retries + 1):
            try:
                notifier.send(notification)
                return True
            except NotifyError as exc:
                log.warning("push attempt %d/%d failed: %s", attempt, cfg.push_retries, exc)
                if attempt < cfg.push_retries:
                    self._stop.wait(cfg.push_retry_backoff * attempt)
            except Exception:
                log.exception("unexpected push error")
                return False
        return False

    def _pocsag_notification(self, message: PocsagMessage, subscriber: Subscriber) -> Notification:
        title = f"DAPNET \u2192 RIC {message.ric}"
        if message.function:
            title += f" (func {message.function})"
        footer = (
            f"RIC {message.ric} \u00b7 function {message.function} \u00b7 "
            f"{message.received_at.strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
        return Notification(
            title=title,
            message=message.text,
            footer=footer,
            priority=subscriber.priority,
            extra={
                "kind": "pocsag",
                "ric": message.ric,
                "function": message.function,
                "speed": message.speed,
                "numeric": message.numeric,
                "seq": message.seq,
                "received_at": message.received_at.isoformat(),
                "subscriber": subscriber.name,
            },
        )

    def run(self) -> None:
        if self.mode == "transmitter":
            self.run_transmitter()
        else:
            self.run_rest()

    def run_rest(self) -> None:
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

    def run_transmitter(self) -> None:
        cfg = self.config
        version = cfg.transmitter_version or __version__
        log.info(
            "transmitter mode: %s:%d as %s, subscribers=%s",
            cfg.transmitter_host,
            cfg.transmitter_port,
            cfg.transmitter_callsign,
            [s.name for s in self.subscribers],
        )
        backoff = cfg.reconnect_min_seconds
        while not self._stop.is_set():
            client = TransmitterClient(
                cfg.transmitter_host,
                cfg.transmitter_port,
                cfg.transmitter_callsign,
                cfg.transmitter_authkey,
                device=cfg.transmitter_device,
                version=version,
                handshake_timeout=cfg.transmitter_handshake_timeout,
            )
            self._transmitter = client
            try:
                client.connect()
                backoff = cfg.reconnect_min_seconds
                while not self._stop.is_set():
                    message = client.read_message(
                        include_numeric=cfg.transmitter_include_numeric
                    )
                    if message is not None:
                        self.handle_pocsag(message)
            except TransmitterError as exc:
                if not self._stop.is_set():
                    log.error("transmitter link error: %s", exc)
            except OSError as exc:
                if not self._stop.is_set():
                    log.error("transmitter socket error: %s", exc)
            except Exception:
                log.exception("unexpected error on transmitter link")
            finally:
                client.close()
                self._transmitter = None
            if self._stop.is_set():
                break
            log.info("reconnecting in %.0f s", backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, cfg.reconnect_max_seconds)
