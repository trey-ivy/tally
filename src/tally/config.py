"""Configuration, read exclusively from environment variables.

Every secret can also be supplied as a file by appending ``_FILE`` to the
variable name (e.g. ``SLACK_BOT_TOKEN_FILE=/run/secrets/bot-token``), which
plays nicely with Kubernetes secret volume mounts.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta


class ConfigError(ValueError):
    pass


_DURATION_RE = re.compile(r"(\d+)\s*(w|d|h|m|s)", re.IGNORECASE)
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(text: str) -> timedelta:
    """Parse durations such as ``90m``, ``2h``, ``3d``, ``1w`` or ``1d12h``."""
    s = text.strip().lower().replace(" ", "")
    if not s:
        raise ValueError("empty duration")
    pos, total = 0, 0
    for m in _DURATION_RE.finditer(s):
        if m.start() != pos:
            raise ValueError(f"invalid duration: {text!r}")
        total += int(m.group(1)) * _UNITS[m.group(2).lower()]
        pos = m.end()
    if pos != len(s):
        raise ValueError(f"invalid duration: {text!r}")
    return timedelta(seconds=total)


def _get(env: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    path = env.get(f"{name}_FILE")
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError as exc:
            raise ConfigError(f"cannot read {name}_FILE={path}: {exc}") from exc
    value = env.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _optional_duration(env: Mapping[str, str], name: str, default: str) -> timedelta | None:
    raw = _get(env, name, default) or "0"
    if raw in ("0", "off", "never", "disabled"):
        return None
    try:
        d = parse_duration(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}: {exc}") from exc
    return d if d.total_seconds() > 0 else None


@dataclass(frozen=True)
class Config:
    bot_token: str
    app_token: str | None
    signing_secret: str | None
    database_url: str
    anon_key: bytes
    listen_host: str = "0.0.0.0"
    listen_port: int = 8080
    command: str = "/poll"
    retention: timedelta | None = timedelta(days=30)
    max_poll_age: timedelta | None = None
    admin_users: frozenset[str] = field(default_factory=frozenset)
    log_level: str = "INFO"
    tick_seconds: int = 30
    slack_api_url: str | None = None

    @property
    def mode(self) -> str:
        return "socket" if self.app_token else "http"


def load(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env

    bot_token = _get(env, "SLACK_BOT_TOKEN")
    if not bot_token or not bot_token.startswith("xoxb-"):
        raise ConfigError("SLACK_BOT_TOKEN is required and must be a bot token (xoxb-...)")

    app_token = _get(env, "SLACK_APP_TOKEN")
    signing_secret = _get(env, "SLACK_SIGNING_SECRET")
    if app_token:
        if not app_token.startswith("xapp-"):
            raise ConfigError("SLACK_APP_TOKEN must be an app-level token (xapp-...)")
    elif not signing_secret:
        raise ConfigError(
            "set SLACK_APP_TOKEN for Socket Mode (recommended, no ingress needed) "
            "or SLACK_SIGNING_SECRET for HTTP mode"
        )

    anon_key = _get(env, "TALLY_ANON_KEY")
    if not anon_key or len(anon_key) < 32:
        raise ConfigError(
            "TALLY_ANON_KEY is required (at least 32 random characters). "
            "Generate one with: openssl rand -hex 32"
        )

    listen = _get(env, "TALLY_LISTEN_ADDR", "0.0.0.0:8080") or "0.0.0.0:8080"
    host, _, port = listen.rpartition(":")
    try:
        listen_port = int(port)
    except ValueError as exc:
        raise ConfigError(f"TALLY_LISTEN_ADDR: invalid port in {listen!r}") from exc

    command = _get(env, "TALLY_COMMAND", "/poll") or "/poll"
    if not command.startswith("/"):
        command = "/" + command

    admins = frozenset(
        u.strip() for u in (_get(env, "TALLY_ADMIN_USERS", "") or "").split(",") if u.strip()
    )

    try:
        tick = int(_get(env, "TALLY_TICK_SECONDS", "30") or "30")
    except ValueError as exc:
        raise ConfigError("TALLY_TICK_SECONDS must be an integer") from exc

    return Config(
        bot_token=bot_token,
        app_token=app_token,
        signing_secret=signing_secret,
        database_url=_get(env, "TALLY_DATABASE_URL", "sqlite:///data/tally.db") or "",
        anon_key=anon_key.encode("utf-8"),
        listen_host=host or "0.0.0.0",
        listen_port=listen_port,
        command=command,
        retention=_optional_duration(env, "TALLY_RETENTION", "30d"),
        max_poll_age=_optional_duration(env, "TALLY_MAX_POLL_AGE", "0"),
        admin_users=admins,
        log_level=(_get(env, "TALLY_LOG_LEVEL", "INFO") or "INFO").upper(),
        tick_seconds=max(5, tick),
        slack_api_url=_get(env, "TALLY_SLACK_API_URL"),
    )
