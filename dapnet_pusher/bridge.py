from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import __version__
from .api import ApiError, ManagementAPI
from .config import MAX_RIC, Config, SubscriberConfig, _int_list, validate_push
from .dapnet import Call, DapnetClient, DapnetError, NewsItem
from .notify import Notification, NotifyError, create_notifier, notifier_from_mapping
from .state import StateStore
from .transmitter import PocsagMessage, TransmitterClient, TransmitterError

log = logging.getLogger("dapnet_pusher.bridge")

NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def fingerprint(*parts: object) -> str:
    digest = hashlib.sha1()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def _iso(timestamp: datetime | None) -> str:
    return timestamp.isoformat() if timestamp else ""


def _parse_int_list(value, what: str, lo: int, hi: int) -> list[int] | None:
    try:
        result = _int_list(value, what)
    except ValueError as exc:
        raise ApiError(400, str(exc)) from exc
    if result is not None:
        for number in result:
            if not lo <= number <= hi:
                raise ApiError(400, f"{what} value {number} out of range {lo}..{hi}")
    return result


def _parse_priority(value, default: int) -> int:
    if value is None:
        return default
    try:
        priority = int(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "priority must be an integer 1..5") from exc
    if not 1 <= priority <= 5:
        raise ApiError(400, "priority must be 1..5")
    return priority


@dataclass
class Subscriber:
    name: str
    rics: set[int] | None
    functions: set[int] | None
    notifier: object
    priority: int = 3
    push: dict = field(default_factory=dict)
    auth_hash: str = ""
    managed: str = "static"  # "static" (config file) or "api" (self-service)

    def matches(self, message: PocsagMessage) -> bool:
        if self.rics is not None and message.ric not in self.rics:
            return False
        if self.functions is not None and message.function not in self.functions:
            return False
        return True

    def public(self) -> dict:
        return {
            "name": self.name,
            "rics": sorted(self.rics) if self.rics is not None else None,
            "functions": sorted(self.functions) if self.functions is not None else None,
            "priority": self.priority,
            "managed": self.managed,
            "push": dict(self.push),
        }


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
        self._api: ManagementAPI | None = None
        self._link_online = False
        self._started_at = time.monotonic()
        self._subs_lock = threading.RLock()
        self._subscribers: dict[str, Subscriber] = {}
        self.store.load()
        if self.mode == "rest":
            if self.store.watermark is None and not config.initial_backlog:
                self.store.advance_watermark(self._now())
                self._save_state()
        else:
            self._init_subscribers()
            self._load_runtime_subscribers()

    @property
    def api(self) -> ManagementAPI | None:
        return self._api

    @property
    def subscribers(self) -> list[Subscriber]:
        return self.snapshot_subscribers()

    def snapshot_subscribers(self) -> list[Subscriber]:
        with self._subs_lock:
            return list(self._subscribers.values())

    def get_subscriber_entry(self, name: str) -> Subscriber | None:
        with self._subs_lock:
            return self._subscribers.get(name)

    def _runtime_path(self) -> str:
        if self.config.subscribers_state_file:
            return self.config.subscribers_state_file
        directory = os.path.dirname(self.config.state_file)
        return os.path.join(directory or ".", "subscribers.runtime.json")

    def _init_subscribers(self) -> None:
        cfg = self.config
        with self._subs_lock:
            if cfg.subscribers:
                for sc in cfg.subscribers:
                    self._subscribers[sc.name] = self._build_subscriber(sc)
            else:
                self._subscribers["default"] = Subscriber(
                    name="default",
                    rics=set(cfg.watch_rics) if cfg.watch_rics else None,
                    functions=None,
                    notifier=self.notifier,
                    priority=cfg.default_priority,
                    push=cfg.push_params(),
                    managed="static",
                )

    def _build_subscriber(self, sc: SubscriberConfig) -> Subscriber:
        priority = sc.push.get("priority", self.config.default_priority)
        try:
            priority = int(priority)
        except (TypeError, ValueError):
            priority = self.config.default_priority
        return Subscriber(
            name=sc.name,
            rics=set(sc.rics) if sc.rics is not None else None,
            functions=set(sc.functions) if sc.functions is not None else None,
            notifier=self._notifier_factory(sc.push),
            priority=priority,
            push=dict(sc.push),
            managed="static",
        )

    def _load_runtime_subscribers(self) -> None:
        path = self._runtime_path()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            log.warning("could not read runtime subscribers %s (%s); ignoring", path, exc)
            return
        entries = data.get("subscribers") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            return
        with self._subs_lock:
            for entry in entries:
                try:
                    name = str(entry.get("name") or "")
                    if not NAME_PATTERN.match(name):
                        raise ValueError(f"invalid name {name!r}")
                    push = entry.get("push") or {}
                    subscriber = Subscriber(
                        name=name,
                        rics=set(entry["rics"]) if entry.get("rics") is not None else None,
                        functions=set(entry["functions"]) if entry.get("functions") is not None else None,
                        notifier=self._notifier_factory(push),
                        priority=int(entry.get("priority") or self.config.default_priority),
                        push=dict(push),
                        auth_hash=str(entry.get("auth_hash") or ""),
                        managed="api",
                    )
                except Exception as exc:
                    log.error("skipping invalid runtime subscriber entry in %s: %s", path, exc)
                    continue
                self._subscribers[name] = subscriber
                log.info("loaded API subscriber %r from %s", name, path)

    def _save_runtime_subscribers_locked(self) -> None:
        path = self._runtime_path()
        payload = {
            "subscribers": [
                {
                    "name": subscriber.name,
                    "rics": sorted(subscriber.rics) if subscriber.rics is not None else None,
                    "functions": sorted(subscriber.functions) if subscriber.functions is not None else None,
                    "push": subscriber.push,
                    "priority": subscriber.priority,
                    "auth_hash": subscriber.auth_hash,
                }
                for subscriber in self._subscribers.values()
                if subscriber.managed == "api"
            ]
        }
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp_path, path)

    def list_subscribers(self) -> list[dict]:
        with self._subs_lock:
            return [subscriber.public() for subscriber in self._subscribers.values()]

    def get_subscriber(self, name: str) -> dict:
        with self._subs_lock:
            subscriber = self._subscribers.get(name)
            if subscriber is None:
                raise ApiError(404, f"subscriber {name!r} not found")
            return subscriber.public()

    def create_subscriber(self, body) -> tuple[dict, str]:
        if not isinstance(body, dict):
            raise ApiError(400, "JSON object body expected")
        name = str(body.get("name") or "").strip()
        if not NAME_PATTERN.match(name):
            raise ApiError(400, f"invalid subscriber name {name!r} (use letters, digits, ., _, -)")
        rics = _parse_int_list(body.get("rics"), "rics", 1, MAX_RIC)
        functions = _parse_int_list(body.get("functions"), "functions", 0, 3)
        push = body.get("push")
        if not isinstance(push, dict):
            raise ApiError(400, "a push object is required")
        push = {str(key): value for key, value in push.items()}
        push.setdefault("target", "ntfy")
        problems: list[str] = []
        validate_push(problems, str(push.get("target", "ntfy")), push)
        if problems:
            raise ApiError(400, "; ".join(problems))
        priority = _parse_priority(body.get("priority", push.get("priority")), self.config.default_priority)
        auth_key = str(body.get("auth_key") or "").strip()
        if auth_key and len(auth_key) < 16:
            raise ApiError(400, "auth_key must be at least 16 characters (or omit it to auto-generate)")
        if not auth_key:
            auth_key = secrets.token_urlsafe(24)
        try:
            notifier = self._notifier_factory(push)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        subscriber = Subscriber(
            name=name,
            rics=set(rics) if rics is not None else None,
            functions=set(functions) if functions is not None else None,
            notifier=notifier,
            priority=priority,
            push=dict(push),
            auth_hash=hashlib.sha256(auth_key.encode("utf-8")).hexdigest(),
            managed="api",
        )
        with self._subs_lock:
            if name in self._subscribers:
                raise ApiError(409, f"subscriber {name!r} already exists")
            self._subscribers[name] = subscriber
            self._save_runtime_subscribers_locked()
        log.info("API subscriber %r registered (rics=%s)", name, subscriber.public()["rics"])
        return subscriber.public(), auth_key

    def update_subscriber(self, name: str, body) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "JSON object body expected")
        with self._subs_lock:
            subscriber = self._subscribers.get(name)
            if subscriber is None:
                raise ApiError(404, f"subscriber {name!r} not found")
            if subscriber.managed != "api":
                raise ApiError(409, f"subscriber {name!r} is statically configured; edit SUBSCRIBERS_FILE instead")
            if "rics" in body:
                rics = _parse_int_list(body.get("rics"), "rics", 1, MAX_RIC)
                subscriber.rics = set(rics) if rics is not None else None
            if "functions" in body:
                functions = _parse_int_list(body.get("functions"), "functions", 0, 3)
                subscriber.functions = set(functions) if functions is not None else None
            if "push" in body:
                push = body.get("push")
                if not isinstance(push, dict):
                    raise ApiError(400, "push must be an object")
                push = {str(key): value for key, value in push.items()}
                push.setdefault("target", str(subscriber.push.get("target", "ntfy")))
                problems: list[str] = []
                validate_push(problems, str(push.get("target", "ntfy")), push)
                if problems:
                    raise ApiError(400, "; ".join(problems))
                try:
                    subscriber.notifier = self._notifier_factory(push)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                subscriber.push = dict(push)
            if "priority" in body:
                subscriber.priority = _parse_priority(body.get("priority"), subscriber.priority)
            self._save_runtime_subscribers_locked()
            log.info("API subscriber %r updated: %s", name, subscriber.public())
            return subscriber.public()

    def delete_subscriber(self, name: str) -> None:
        with self._subs_lock:
            subscriber = self._subscribers.get(name)
            if subscriber is None:
                raise ApiError(404, f"subscriber {name!r} not found")
            if subscriber.managed != "api":
                raise ApiError(409, f"subscriber {name!r} is statically configured; edit SUBSCRIBERS_FILE instead")
            del self._subscribers[name]
            self._save_runtime_subscribers_locked()
        log.info("API subscriber %r deleted", name)

    def start_api(self) -> None:
        if self.mode != "transmitter" or not self.config.api_key or self._api is not None:
            return
        api = ManagementAPI(
            self,
            self.config.api_host,
            self.config.api_port,
            self.config.api_key,
            tls_cert=self.config.api_tls_cert,
            tls_key=self.config.api_tls_key,
        )
        try:
            api.start()
        except OSError as exc:
            log.error(
                "management API failed to start on %s:%d: %s (bridge continues without API)",
                self.config.api_host, self.config.api_port, exc,
            )
            return
        self._api = api

    def stop_api(self) -> None:
        api = self._api
        self._api = None
        if api is not None:
            api.stop()

    def status(self) -> dict:
        subscribers = self.snapshot_subscribers()
        return {
            "mode": self.mode,
            "version": __version__,
            "link": ("online" if self._link_online else "offline") if self.mode == "transmitter" else "rest",
            "subscribers": len(subscribers),
            "api_subscribers": sum(1 for subscriber in subscribers if subscriber.managed == "api"),
            "uptime_seconds": int(time.monotonic() - self._started_at),
        }

    def send_test_notification(self, name: str) -> None:
        with self._subs_lock:
            subscriber = self._subscribers.get(name)
            if subscriber is None:
                raise ApiError(404, f"subscriber {name!r} not found")
        notification = Notification(
            title="DAPNET test",
            message=f"Test notification for subscriber {name}",
            footer="sent from the dapnet-pusher web UI / API",
            priority=subscriber.priority,
            extra={"kind": "test", "subscriber": name},
        )
        if not self._push_with_retries(subscriber.notifier, notification):
            raise ApiError(502, f"test push to {name!r} failed")
        log.info("sent test notification to %r", name)

    def _save_state(self) -> None:
        """Persist dedupe state; a disk error must never kill the DAPNET link."""
        try:
            self.store.save()
        except OSError as exc:
            log.error(
                "could not persist state to %s: %s (dedupe will not survive restarts; "
                "make sure the state directory is writable by the container user, uid 10001)",
                self.store.path, exc,
            )

    def stop(self) -> None:
        self._stop.set()
        transmitter = self._transmitter
        if transmitter is not None:
            transmitter.close()
        self.stop_api()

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
        self._save_state()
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
        for subscriber in self.snapshot_subscribers():
            if not subscriber.matches(message):
                continue
            fp = fingerprint("pocsag", subscriber.name, message.ric, message.function, message.text)
            if self.store.seen_recently(fp, now, cfg.dedupe_window_seconds):
                log.debug("dedupe: suppressing duplicate for %s (ric=%d func=%d fp=%s)",
                          subscriber.name, message.ric, message.function, fp[:12])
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
        self._save_state()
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
            self.start_api()
            try:
                self.run_transmitter()
            finally:
                self.stop_api()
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
            [subscriber.name for subscriber in self.snapshot_subscribers()],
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
                self._link_online = True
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
                self._link_online = False
                client.close()
                self._transmitter = None
            if self._stop.is_set():
                break
            log.info("reconnecting in %.0f s", backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, cfg.reconnect_max_seconds)
