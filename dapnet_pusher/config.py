from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Mapping

PUSH_TARGETS = ("ntfy", "gotify", "pushover", "telegram", "webhook")
MODES = ("rest", "transmitter")
MAX_RIC = 0x1FFFFF

PUSH_REQUIRED = {
    "ntfy": ("ntfy_topic",),
    "gotify": ("gotify_url", "gotify_token"),
    "pushover": ("pushover_token", "pushover_user"),
    "telegram": ("telegram_token", "telegram_chat_id"),
    "webhook": ("webhook_url",),
}

_PUSH_KEYS = (
    "target",
    "ntfy_url",
    "ntfy_topic",
    "ntfy_token",
    "ntfy_username",
    "ntfy_password",
    "gotify_url",
    "gotify_token",
    "pushover_url",
    "pushover_token",
    "pushover_user",
    "telegram_url",
    "telegram_token",
    "telegram_chat_id",
    "webhook_url",
    "webhook_header_name",
    "webhook_header_value",
)


def _list(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip().lower() for item in value.split(",") if item.strip()]


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _float(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"invalid numeric value: {value!r}") from exc


def _int(value: str | None, default: int) -> int:
    return int(_float(value, float(default)))


def _rics(value: str | None) -> list[int]:
    if not value:
        return []
    rics: list[int] = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            ric = int(item, 0)
        except ValueError as exc:
            raise ValueError(f"invalid RIC {item!r} in WATCH_RICS (decimal or 0x-hex expected)") from exc
        if not 0 < ric <= MAX_RIC:
            raise ValueError(f"RIC {ric} out of range 1..{MAX_RIC}")
        rics.append(ric)
    return rics


def validate_push(problems: list[str], target: str, params: Mapping[str, object], prefix: str = "") -> None:
    target = (target or "").strip().lower()
    if target not in PUSH_TARGETS:
        problems.append(
            f"{prefix}push target must be one of {', '.join(PUSH_TARGETS)} (got {target!r})"
        )
        return
    for key in PUSH_REQUIRED[target]:
        value = params.get(key)
        if value is None or not str(value).strip():
            problems.append(f"{prefix}{key.upper()} is required for push target {target}")


@dataclass
class SubscriberConfig:
    name: str
    rics: list[int] | None = None
    functions: list[int] | None = None
    push: dict = field(default_factory=dict)


def _int_list(value: object, what: str) -> list[int] | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = [item for item in value.split(",") if item.strip()]
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"subscriber {what} must be a list of integers or null")
    result: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"subscriber {what} contains a non-integer: {item!r}") from exc
        result.append(number)
    return result


def load_subscribers(env: Mapping[str, str]) -> list[SubscriberConfig]:
    raw = env.get("SUBSCRIBERS", "").strip()
    path = env.get("SUBSCRIBERS_FILE", "").strip()
    if not raw and path:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError as exc:
            raise ValueError(f"cannot read SUBSCRIBERS_FILE {path}: {exc}") from exc
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"SUBSCRIBERS is not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError("SUBSCRIBERS must be a JSON array of subscriber objects")
    subscribers: list[SubscriberConfig] = []
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ValueError(f"subscriber #{index + 1} must be a JSON object")
        name = str(entry.get("name") or f"subscriber-{index + 1}").strip()
        rics = _int_list(entry.get("rics"), "rics")
        if rics is not None:
            for ric in rics:
                if not 0 < ric <= MAX_RIC:
                    raise ValueError(f"subscriber {name!r}: RIC {ric} out of range 1..{MAX_RIC}")
        functions = _int_list(entry.get("functions"), "functions")
        if functions is not None:
            for function in functions:
                if not 0 <= function <= 3:
                    raise ValueError(f"subscriber {name!r}: function {function} out of range 0..3")
        push = entry.get("push") or {}
        if not isinstance(push, dict):
            raise ValueError(f"subscriber {name!r}: push must be a JSON object")
        push = {str(key): value for key, value in push.items()}
        push.setdefault("target", "ntfy")
        subscribers.append(SubscriberConfig(name=name, rics=rics, functions=functions, push=push))
    return subscribers


@dataclass
class Config:
    dapnet_mode: str = "rest"
    dapnet_url: str = "http://www.hampager.de:8080"
    dapnet_username: str = ""
    dapnet_password: str = ""
    poll_interval: float = 60.0
    request_timeout: float = 15.0
    overlap_seconds: float = 300.0
    watch_callsigns: list[str] = field(default_factory=list)
    watch_rubrics: list[str] = field(default_factory=list)
    watch_rics: list[int] = field(default_factory=list)
    watch_all: bool = False
    initial_backlog: bool = False
    state_file: str = "/data/state.json"
    push_target: str = "ntfy"
    default_priority: int = 3
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
    ntfy_username: str = ""
    ntfy_password: str = ""
    gotify_url: str = ""
    gotify_token: str = ""
    pushover_url: str = "https://api.pushover.net/1/messages.json"
    pushover_token: str = ""
    pushover_user: str = ""
    telegram_url: str = "https://api.telegram.org"
    telegram_token: str = ""
    telegram_chat_id: str = ""
    webhook_url: str = ""
    webhook_header_name: str = ""
    webhook_header_value: str = ""
    transmitter_host: str = ""
    transmitter_port: int = 43434
    transmitter_callsign: str = ""
    transmitter_authkey: str = ""
    transmitter_device: str = "dapnet-pusher"
    transmitter_version: str = ""
    transmitter_handshake_timeout: float = 30.0
    transmitter_include_numeric: bool = False
    reconnect_min_seconds: float = 5.0
    reconnect_max_seconds: float = 300.0
    subscribers: list[SubscriberConfig] = field(default_factory=list)
    subscribers_state_file: str = ""
    api_key: str = ""
    api_host: str = "127.0.0.1"
    api_port: int = 8080
    api_allow_remote: bool = False
    api_tls_cert: str = ""
    api_tls_key: str = ""
    dedupe_window_seconds: float = 600.0
    push_retries: int = 3
    push_retry_backoff: float = 2.0
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        cfg = cls(
            dapnet_mode=env.get("DAPNET_MODE", cls.dapnet_mode).strip().lower(),
            dapnet_url=env.get("DAPNET_URL", cls.dapnet_url).rstrip("/"),
            dapnet_username=env.get("DAPNET_USERNAME", "").strip(),
            dapnet_password=env.get("DAPNET_PASSWORD", ""),
            poll_interval=_float(env.get("DAPNET_POLL_INTERVAL"), cls.poll_interval),
            request_timeout=_float(env.get("DAPNET_TIMEOUT"), cls.request_timeout),
            overlap_seconds=_float(env.get("OVERLAP_SECONDS"), cls.overlap_seconds),
            watch_callsigns=_list(env.get("WATCH_CALLSIGNS")),
            watch_rubrics=_list(env.get("WATCH_RUBRICS")),
            watch_rics=_rics(env.get("WATCH_RICS")),
            watch_all=_bool(env.get("WATCH_ALL")),
            initial_backlog=_bool(env.get("INITIAL_BACKLOG")),
            state_file=env.get("STATE_FILE", cls.state_file),
            push_target=env.get("PUSH_TARGET", cls.push_target).strip().lower(),
            default_priority=_int(env.get("PUSH_PRIORITY"), cls.default_priority),
            ntfy_url=env.get("NTFY_URL", cls.ntfy_url).rstrip("/"),
            ntfy_topic=env.get("NTFY_TOPIC", "").strip(),
            ntfy_token=env.get("NTFY_TOKEN", "").strip(),
            ntfy_username=env.get("NTFY_USERNAME", "").strip(),
            ntfy_password=env.get("NTFY_PASSWORD", ""),
            gotify_url=env.get("GOTIFY_URL", "").rstrip("/"),
            gotify_token=env.get("GOTIFY_TOKEN", "").strip(),
            pushover_url=env.get("PUSHOVER_URL", cls.pushover_url),
            pushover_token=env.get("PUSHOVER_TOKEN", "").strip(),
            pushover_user=env.get("PUSHOVER_USER", "").strip(),
            telegram_url=env.get("TELEGRAM_URL", cls.telegram_url).rstrip("/"),
            telegram_token=env.get("TELEGRAM_TOKEN", "").strip(),
            telegram_chat_id=env.get("TELEGRAM_CHAT_ID", "").strip(),
            webhook_url=env.get("WEBHOOK_URL", "").strip(),
            webhook_header_name=env.get("WEBHOOK_HEADER_NAME", "").strip(),
            webhook_header_value=env.get("WEBHOOK_HEADER_VALUE", ""),
            transmitter_host=env.get("TRANSMITTER_HOST", "").strip(),
            transmitter_port=_int(env.get("TRANSMITTER_PORT"), cls.transmitter_port),
            transmitter_callsign=env.get("TRANSMITTER_CALLSIGN", "").strip(),
            transmitter_authkey=env.get("TRANSMITTER_AUTHKEY", ""),
            transmitter_device=env.get("TRANSMITTER_DEVICE", cls.transmitter_device).strip(),
            transmitter_version=env.get("TRANSMITTER_VERSION", "").strip(),
            transmitter_handshake_timeout=_float(
                env.get("TRANSMITTER_HANDSHAKE_TIMEOUT"), cls.transmitter_handshake_timeout
            ),
            transmitter_include_numeric=_bool(env.get("TRANSMITTER_INCLUDE_NUMERIC")),
            reconnect_min_seconds=_float(env.get("RECONNECT_MIN_SECONDS"), cls.reconnect_min_seconds),
            reconnect_max_seconds=_float(env.get("RECONNECT_MAX_SECONDS"), cls.reconnect_max_seconds),
            subscribers=load_subscribers(env),
            subscribers_state_file=env.get("SUBSCRIBERS_STATE_FILE", "").strip(),
            api_key=env.get("API_KEY", ""),
            api_host=env.get("API_HOST", cls.api_host).strip(),
            api_port=_int(env.get("API_PORT"), cls.api_port),
            api_allow_remote=_bool(env.get("API_ALLOW_REMOTE")),
            api_tls_cert=env.get("API_TLS_CERT", "").strip(),
            api_tls_key=env.get("API_TLS_KEY", "").strip(),
            dedupe_window_seconds=_float(env.get("DEDUPE_WINDOW_SECONDS"), cls.dedupe_window_seconds),
            push_retries=_int(env.get("PUSH_RETRIES"), cls.push_retries),
            push_retry_backoff=_float(env.get("PUSH_RETRY_BACKOFF"), cls.push_retry_backoff),
            log_level=env.get("LOG_LEVEL", cls.log_level).strip().upper(),
        )
        cfg.validate()
        return cfg

    def push_params(self) -> dict:
        return {
            "target": self.push_target,
            "ntfy_url": self.ntfy_url,
            "ntfy_topic": self.ntfy_topic,
            "ntfy_token": self.ntfy_token,
            "ntfy_username": self.ntfy_username,
            "ntfy_password": self.ntfy_password,
            "gotify_url": self.gotify_url,
            "gotify_token": self.gotify_token,
            "pushover_url": self.pushover_url,
            "pushover_token": self.pushover_token,
            "pushover_user": self.pushover_user,
            "telegram_url": self.telegram_url,
            "telegram_token": self.telegram_token,
            "telegram_chat_id": self.telegram_chat_id,
            "webhook_url": self.webhook_url,
            "webhook_header_name": self.webhook_header_name,
            "webhook_header_value": self.webhook_header_value,
        }

    def validate(self) -> None:
        problems: list[str] = []
        if self.dapnet_mode not in MODES:
            problems.append(f"DAPNET_MODE must be one of {', '.join(MODES)} (got {self.dapnet_mode!r})")
        if self.request_timeout <= 0:
            problems.append("DAPNET_TIMEOUT must be > 0")
        if not 1 <= self.default_priority <= 5:
            problems.append("PUSH_PRIORITY must be between 1 and 5")
        if self.dedupe_window_seconds <= 0:
            problems.append("DEDUPE_WINDOW_SECONDS must be > 0")
        if self.push_retries < 1:
            problems.append("PUSH_RETRIES must be >= 1")
        if self.push_retry_backoff < 0:
            problems.append("PUSH_RETRY_BACKOFF must be >= 0")
        if not 0 <= self.api_port <= 65535:
            problems.append("API_PORT must be 0..65535 (0 = ephemeral port)")
        if self.api_key and self.dapnet_mode != "transmitter":
            problems.append("API_KEY requires DAPNET_MODE=transmitter (subscribers only exist there)")
        if self.api_key:
            if len(self.api_key) < 16:
                problems.append("API_KEY must be at least 16 characters")
            loopback = self.api_host.lower() in ("127.0.0.1", "localhost", "::1")
            if not loopback:
                if not self.api_allow_remote:
                    problems.append(
                        f"API_HOST {self.api_host!r} is not loopback; set API_ALLOW_REMOTE=true "
                        "to explicitly allow remote exposure"
                    )
                if len(self.api_key) < 24:
                    problems.append("API_KEY must be at least 24 characters for remote exposure")
            if bool(self.api_tls_cert) != bool(self.api_tls_key):
                problems.append("API_TLS_CERT and API_TLS_KEY must be set together")

        if self.dapnet_mode == "rest":
            if not self.dapnet_username:
                problems.append("DAPNET_USERNAME is required in rest mode")
            if not self.dapnet_password:
                problems.append("DAPNET_PASSWORD is required in rest mode")
            if not (self.watch_all or self.watch_callsigns or self.watch_rubrics):
                problems.append(
                    "nothing to watch: set WATCH_CALLSIGNS, WATCH_RUBRICS or WATCH_ALL=true"
                )
            if self.poll_interval <= 0:
                problems.append("DAPNET_POLL_INTERVAL must be > 0")
            validate_push(problems, self.push_target, self.push_params())
        else:
            if not self.transmitter_host:
                problems.append("TRANSMITTER_HOST is required in transmitter mode")
            if not 0 < self.transmitter_port <= 65535:
                problems.append("TRANSMITTER_PORT must be 1..65535")
            if not self.transmitter_callsign:
                problems.append("TRANSMITTER_CALLSIGN is required in transmitter mode")
            if not self.transmitter_authkey:
                problems.append("TRANSMITTER_AUTHKEY is required in transmitter mode")
            if self.transmitter_handshake_timeout <= 0:
                problems.append("TRANSMITTER_HANDSHAKE_TIMEOUT must be > 0")
            if self.reconnect_min_seconds <= 0:
                problems.append("RECONNECT_MIN_SECONDS must be > 0")
            if self.reconnect_max_seconds < self.reconnect_min_seconds:
                problems.append("RECONNECT_MAX_SECONDS must be >= RECONNECT_MIN_SECONDS")
            if self.subscribers:
                for subscriber in self.subscribers:
                    validate_push(
                        problems,
                        str(subscriber.push.get("target", "ntfy")),
                        subscriber.push,
                        prefix=f"subscriber {subscriber.name!r}: ",
                    )
            else:
                validate_push(problems, self.push_target, self.push_params())
        if problems:
            raise ValueError("invalid configuration: " + "; ".join(problems))
