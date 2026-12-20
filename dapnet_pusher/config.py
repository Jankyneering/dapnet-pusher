from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

PUSH_TARGETS = ("ntfy", "gotify", "pushover", "telegram", "webhook")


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


@dataclass
class Config:
    dapnet_url: str = "http://www.hampager.de:8080"
    dapnet_username: str = ""
    dapnet_password: str = ""
    poll_interval: float = 60.0
    request_timeout: float = 15.0
    overlap_seconds: float = 300.0
    watch_callsigns: list[str] = field(default_factory=list)
    watch_rubrics: list[str] = field(default_factory=list)
    watch_all: bool = False
    initial_backlog: bool = False
    state_file: str = "/data/state.json"
    push_target: str = "ntfy"
    default_priority: int = 3
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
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
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        cfg = cls(
            dapnet_url=env.get("DAPNET_URL", cls.dapnet_url).rstrip("/"),
            dapnet_username=env.get("DAPNET_USERNAME", "").strip(),
            dapnet_password=env.get("DAPNET_PASSWORD", ""),
            poll_interval=_float(env.get("DAPNET_POLL_INTERVAL"), cls.poll_interval),
            request_timeout=_float(env.get("DAPNET_TIMEOUT"), cls.request_timeout),
            overlap_seconds=_float(env.get("OVERLAP_SECONDS"), cls.overlap_seconds),
            watch_callsigns=_list(env.get("WATCH_CALLSIGNS")),
            watch_rubrics=_list(env.get("WATCH_RUBRICS")),
            watch_all=_bool(env.get("WATCH_ALL")),
            initial_backlog=_bool(env.get("INITIAL_BACKLOG")),
            state_file=env.get("STATE_FILE", cls.state_file),
            push_target=env.get("PUSH_TARGET", cls.push_target).strip().lower(),
            default_priority=_int(env.get("PUSH_PRIORITY"), cls.default_priority),
            ntfy_url=env.get("NTFY_URL", cls.ntfy_url).rstrip("/"),
            ntfy_topic=env.get("NTFY_TOPIC", "").strip(),
            ntfy_token=env.get("NTFY_TOKEN", "").strip(),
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
            log_level=env.get("LOG_LEVEL", cls.log_level).strip().upper(),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        problems: list[str] = []
        if not self.dapnet_username:
            problems.append("DAPNET_USERNAME is required")
        if not self.dapnet_password:
            problems.append("DAPNET_PASSWORD is required")
        if not (self.watch_all or self.watch_callsigns or self.watch_rubrics):
            problems.append(
                "nothing to watch: set WATCH_CALLSIGNS, WATCH_RUBRICS or WATCH_ALL=true"
            )
        if self.poll_interval <= 0:
            problems.append("DAPNET_POLL_INTERVAL must be > 0")
        if self.request_timeout <= 0:
            problems.append("DAPNET_TIMEOUT must be > 0")
        if not 1 <= self.default_priority <= 5:
            problems.append("PUSH_PRIORITY must be between 1 and 5")
        if self.push_target not in PUSH_TARGETS:
            problems.append(
                f"PUSH_TARGET must be one of {', '.join(PUSH_TARGETS)} (got {self.push_target!r})"
            )
        elif self.push_target == "ntfy" and not self.ntfy_topic:
            problems.append("NTFY_TOPIC is required for PUSH_TARGET=ntfy")
        elif self.push_target == "gotify" and not (self.gotify_url and self.gotify_token):
            problems.append("GOTIFY_URL and GOTIFY_TOKEN are required for PUSH_TARGET=gotify")
        elif self.push_target == "pushover" and not (self.pushover_token and self.pushover_user):
            problems.append(
                "PUSHOVER_TOKEN and PUSHOVER_USER are required for PUSH_TARGET=pushover"
            )
        elif self.push_target == "telegram" and not (self.telegram_token and self.telegram_chat_id):
            problems.append(
                "TELEGRAM_TOKEN and TELEGRAM_CHAT_ID are required for PUSH_TARGET=telegram"
            )
        elif self.push_target == "webhook" and not self.webhook_url:
            problems.append("WEBHOOK_URL is required for PUSH_TARGET=webhook")
        if problems:
            raise ValueError("invalid configuration: " + "; ".join(problems))
