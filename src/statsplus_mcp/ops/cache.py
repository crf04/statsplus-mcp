"""Shared, in-process cache for `get_slate` and `get_matchup` results (crf04/statsplus-mcp#4).

In-process only: correct for a single Railway replica, not for several. Trimmed
`get_slate`/`get_matchup` results aren't user-specific, so one viewer's call warms
the cache for everyone, which removes most of `get_slate`'s per-game fan-out
(crf04/statsplus#90). A past Slate date is held for an hour: a nightly Publication, a
correction or a revocation reaches it within that hour (crf04/statsplus#107; keying on the
Generation would cost a backend round trip per hit). Today's date can still change during the
day, so it is held only briefly (env TTL).
The backend gates those results on the caller's account (signed in, not waitlisted), which a hit
would otherwise skip: `access` is the per-uid memo `server.py` consults before serving one
(`ops/access.py`). The cache and its memo live and are injected together.
`get_targets` and `query_game_logs` are per-user and are never put in this cache;
`server.py` only ever calls `get`/`set` for the two shared tools.

Cached entries are the tool's `ToolOutput` (data + text), not a `CallToolResult`:
`results.to_result` derives both the text and the (client-conditional)
structuredContent from it, so a cache hit renders identically to a fresh call for
every client, as `server.py`'s dispatch (limits -> cache -> run -> log) requires. The
`ToolOutput` keeps the `provenance` it was built from, so a hit's as-of footer is rendered from
that stored block and never claims fresher data than the entry used.

Below the answers sits one shared backend read (crf04/statsplus-mcp#168): a game's `/games/matchup`
payload. The backend composes it from the game and season alone, never from the caller, so every
player, market and caller asking about one game within an answer's TTL reads the one payload. It is
gated like an answer: a caller is served it only once the access memo vouches for them.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.envutil import env_float, env_int
from statsplus_mcp.ops.access import AccessMemo
from statsplus_mcp.ops.limits import caller_uid
from statsplus_mcp.results import ToolOutput

# The Slate date convention (README.md, AGENTS.md): YYYY-MM-DD in US Eastern.
EASTERN = ZoneInfo("America/New_York")
DEFAULT_TODAY_TTL_SECONDS = 60.0
PAST_TTL_SECONDS = 3600.0  # a past date: bounded, so a new Generation reaches it within the hour
DEFAULT_MAX_ENTRIES = 500  # generous for a Slate's ~15 games x (team + per-player Matchup views)
MAX_MATCHUP_PAYLOADS = 32  # about 1.3 MB each once parsed: a full Slate plus the past games read that hour


@dataclass(frozen=True)
class CacheSettings:
    today_ttl_seconds: float = DEFAULT_TODAY_TTL_SECONDS
    max_entries: int = DEFAULT_MAX_ENTRIES

    @classmethod
    def from_env(cls) -> CacheSettings:
        return cls(
            today_ttl_seconds=env_float("STATSPLUS_CACHE_TODAY_TTL_SECONDS", DEFAULT_TODAY_TTL_SECONDS),
            max_entries=env_int("STATSPLUS_CACHE_MAX_ENTRIES", DEFAULT_MAX_ENTRIES),
        )


def eastern_today(clock: Callable[[], float] = time.time) -> str:
    return datetime.fromtimestamp(clock(), tz=EASTERN).date().isoformat()


def normalize_key_text(value: str | None) -> str | None:
    """Cheap, backend-call-free cache-key normalisation: case and whitespace only. "DET @ CHA"
    and "det  @  cha" collapse to the same key; "DET @ CHA" and "Pistons at Hornets" still don't,
    since resolving that equivalence would mean calling the backend before we know whether the
    result is even cacheable."""

    return " ".join(value.split()).casefold() if value is not None else None


def _is_past(date_value: str | None, clock: Callable[[], float]) -> bool:
    """`None` is a tool's own "today" default, so it is never past. `date_value` is already
    validated as YYYY-MM-DD (resolve.valid_date) before a cache lookup happens, so plain string
    comparison orders it correctly against `eastern_today()`."""

    return date_value is not None and date_value < eastern_today(clock)


@dataclass
class _Entry:
    output: Any
    expires_at: float


CacheKey = tuple[object, ...]


class SharedCache:
    def __init__(self, settings: CacheSettings | None = None, *, clock: Callable[[], float] = time.time):
        self.settings = settings or CacheSettings.from_env()
        self._clock = clock
        # Insertion order doubles as recency: `get` moves a hit to the end, `set` appends, and a
        # set over the cap evicts from the front (the least recently touched entry).
        self._entries: OrderedDict[CacheKey, _Entry] = OrderedDict()
        self._payloads: OrderedDict[CacheKey, _Entry] = OrderedDict()
        self._fetches: dict[CacheKey, asyncio.Future[None]] = {}
        self._lock = threading.Lock()
        self.access = AccessMemo(clock=clock)

    def resolve_date(self, date: str | None) -> str:
        """A cache key must name a concrete date: `None` ("today") is resolved eagerly, against
        this cache's own clock, so a call made just before midnight Eastern and one made just
        after share no key with each other, even though both passed `date=None`. Keying on the
        raw `None` would instead let a still-warm "today" entry from the day before go on being
        served as today's Slate for as long as its TTL has left."""

        return date if date is not None else eastern_today(self._clock)

    def get(self, key: CacheKey) -> ToolOutput | None:
        return self._get(self._entries, key)

    def set(self, key: CacheKey, output: ToolOutput, *, date: str | None) -> None:
        self._set(self._entries, key, output, date=date, cap=self.settings.max_entries)

    async def matchup(
        self, api: StatsPlusAPI, game_id: str, season: str | None, *, date: str | None
    ) -> dict[str, Any]:
        """The game's `/games/matchup` payload, held as long as an answer for `date` is."""

        key = ("/games/matchup", game_id, season)
        while (payload := self._get(self._payloads, key)) is None:
            fetch = self._fetches.get(key)
            if fetch is None:
                return await self._fetch_matchup(api, key, game_id, season, date)
            # Another call is reading this payload now. If its read fails, the next waiter reads it
            # with its own token.
            await asyncio.wait([fetch])
        uid = caller_uid()
        if not self.access.allowed(uid):
            await api.confirm_access()
            self.access.grant(uid)
        return payload

    async def _fetch_matchup(
        self, api: StatsPlusAPI, key: CacheKey, game_id: str, season: str | None, date: str | None
    ) -> dict[str, Any]:
        done = asyncio.get_running_loop().create_future()
        self._fetches[key] = done
        try:
            payload = await api.matchup(game_id, season)
            self._set(self._payloads, key, payload, date=date, cap=MAX_MATCHUP_PAYLOADS)
            return payload
        finally:
            del self._fetches[key]
            done.set_result(None)

    def _get(self, entries: OrderedDict[CacheKey, _Entry], key: CacheKey) -> Any:
        with self._lock:
            entry = entries.get(key)
            if entry is None:
                return None
            if self._clock() >= entry.expires_at:
                del entries[key]
                return None
            entries.move_to_end(key)
            return entry.output

    def _set(
        self, entries: OrderedDict[CacheKey, _Entry], key: CacheKey, value: Any, *, date: str | None, cap: int
    ) -> None:
        ttl = PAST_TTL_SECONDS if _is_past(date, self._clock) else self.settings.today_ttl_seconds
        expires_at = self._clock() + ttl
        with self._lock:
            entries[key] = _Entry(value, expires_at)
            entries.move_to_end(key)
            while len(entries) > cap:
                entries.popitem(last=False)  # evict the least recently used entry
