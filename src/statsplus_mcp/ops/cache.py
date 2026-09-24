"""Shared, in-process cache for `get_slate` and `get_matchup` results (crf04/statsplus-mcp#4).

In-process only: correct for a single Railway replica, not for several. Trimmed
`get_slate`/`get_matchup` results aren't user-specific, so one viewer's call warms
the cache for everyone, which removes most of `get_slate`'s per-game fan-out
(crf04/statsplus#90). Past Slate dates never change, so they are held indefinitely;
today's date can still change during the day, so it is held only briefly (env TTL).
`get_targets` and `query_game_logs` are per-user and are never put in this cache;
`server.py` only ever calls `get`/`set` for the two shared tools.

Cached entries are the tool's `ToolOutput` (data + text), not a `CallToolResult`:
`results.to_result` derives both the text and the (client-conditional)
structuredContent from it, so a cache hit renders identically to a fresh call for
every client, per Seam 4 of mcp-parallel-contract.md.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from statsplus_mcp.results import ToolOutput

# The Slate date convention (README.md, AGENTS.md): YYYY-MM-DD in US Eastern.
EASTERN = ZoneInfo("America/New_York")
DEFAULT_TODAY_TTL_SECONDS = 60.0


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    return float(value) if value else default


@dataclass(frozen=True)
class CacheSettings:
    today_ttl_seconds: float = DEFAULT_TODAY_TTL_SECONDS

    @classmethod
    def from_env(cls) -> CacheSettings:
        return cls(
            today_ttl_seconds=_env_float("STATSPLUS_CACHE_TODAY_TTL_SECONDS", DEFAULT_TODAY_TTL_SECONDS)
        )


def eastern_today(clock: Callable[[], float] = time.time) -> str:
    return datetime.fromtimestamp(clock(), tz=EASTERN).date().isoformat()


def _is_past(date_value: str | None, clock: Callable[[], float]) -> bool:
    """`None` is a tool's own "today" default, so it is never past. `date_value` is already
    validated as YYYY-MM-DD (resolve.valid_date) before a cache lookup happens, so plain string
    comparison orders it correctly against `eastern_today()`."""

    return date_value is not None and date_value < eastern_today(clock)


@dataclass
class _Entry:
    output: ToolOutput
    expires_at: float | None  # None = held indefinitely (a past Slate date)


CacheKey = tuple[object, ...]


class SharedCache:
    def __init__(self, settings: CacheSettings | None = None, *, clock: Callable[[], float] = time.time):
        self.settings = settings or CacheSettings.from_env()
        self._clock = clock
        self._entries: dict[CacheKey, _Entry] = {}
        self._lock = threading.Lock()

    def get(self, key: CacheKey) -> ToolOutput | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at is not None and self._clock() >= entry.expires_at:
                del self._entries[key]
                return None
            return entry.output

    def set(self, key: CacheKey, output: ToolOutput, *, date: str | None) -> None:
        expires_at = None if _is_past(date, self._clock) else self._clock() + self.settings.today_ttl_seconds
        with self._lock:
            self._entries[key] = _Entry(output, expires_at)
