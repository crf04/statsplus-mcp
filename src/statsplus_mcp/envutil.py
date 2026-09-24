"""One place to read a config value out of the environment.

Every module that reads its own settings from `os.environ` (`api.Settings`,
`remote.settings.RemoteSettings`, `ops.limits.LimiterSettings`,
`ops.cache.CacheSettings`) shares these four parsers instead of each
reimplementing "blank means unset" and "cast or fall back to the default".
"""

from __future__ import annotations

import os


def flag(name: str) -> bool:
    """A boolean env var: `1`, `true` or `yes` (case-insensitive) is on; anything else, including
    unset or blank, is off."""

    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def required(name: str, error: type[Exception] = RuntimeError) -> str:
    """A non-blank string env var, or `error(f"Set {name}.")` when it is unset or blank."""

    value = os.environ.get(name, "").strip()
    if not value:
        raise error(f"Set {name}.")
    return value


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


def env_float(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    return float(value) if value else default
