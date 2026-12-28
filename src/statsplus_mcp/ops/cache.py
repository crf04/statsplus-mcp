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

Below the answers sit get_matchup's backend reads (crf04/statsplus-mcp#168): the Slate, a game's
`/games/matchup` payload (get_slate reads it here too, so each market's Slate shares it,
crf04/statsplus#412), and the `/players` list. The backend builds each from the date, game and
season alone, never from the caller, so every player, market and caller asking within an answer's TTL
reads the one payload, and concurrent calls share one read. A payload the backend refuses a waitlisted
caller is gated like an answer: a caller who did not read it is served it only once the access memo
vouches for them. That is the Matchup, the `/players` list (optional authentication still refuses a
waitlisted token) and a selected season's Slate; the default Slate is public. An answer built from
shared payloads is held no longer than the first of them, so no answer outlives its TTL's data age.
get_board's `/games/board` payloads (crf04/statsplus#373) are shared the same way, keyed on the whole query.
The `/games/seasons` list (crf04/statsplus#348) is shared too, held as briefly as a today answer. A failed
read of it is answered with the last list read, for up to an hour and kept apart from the held list so the
next call reads afresh; with none that recent, a 5xx is tried once more (crf04/statsplus#644). It only picks the season a
request names and never reaches an answer, so it is served without the access memo and does not shorten
an answer's TTL. An answer is keyed on the default season it read instead, so a new
default reaches every answer, a past date's included, within a minute.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from statsplus_mcp.api import NEXT_GAME_DAY, APIError, StatsPlusAPI
from statsplus_mcp.envutil import env_float, env_int
from statsplus_mcp.ops.access import AccessMemo, request_stamp
from statsplus_mcp.ops.limits import caller_uid
from statsplus_mcp.provenance import EASTERN
from statsplus_mcp.results import ToolOutput
from statsplus_mcp.vocabulary import tip_at

DEFAULT_TODAY_TTL_SECONDS = 60.0
PAST_TTL_SECONDS = 3600.0  # a past date: bounded, so a new Generation reaches it within the hour
DEFAULT_MAX_ENTRIES = 500  # generous for a Slate's ~15 games x (team + per-player Matchup views)
# A Matchup payload is about 1.3 MB once parsed (a Slate's, 6 KB): a full Slate's games plus the past
# games and Slates read that hour.
MAX_SHARED_READS = 40
MAX_GAME_IDS = 2000


@dataclass
class _Sources:
    """The shared payloads one tool call read: when the first expires, and whether any was a held one (read
    by an earlier call, or by another call this one waited on)."""

    expires_at: float = float("inf")
    held: bool = False


# Mutable for the same reason as `access._STANDING`: the early Matchup read runs in a child task.
_SOURCES: ContextVar[_Sources | None] = ContextVar("statsplus_mcp_sources", default=None)


def reset_sources() -> None:
    """Start a tool call with no shared payload read. Called once per dispatch and per web route request."""

    _SOURCES.set(_Sources())


def read_held_payload() -> bool:
    """This call's answer used a payload the cache held: a web route's cache hit."""

    sources = _SOURCES.get()
    return sources is not None and sources.held


def hold_until_tip(games: list[dict[str, Any]], now: datetime) -> None:
    """Hold this call's answer no later than the next tip among `games`, when a scheduled game's state turns
    started (vocabulary.game_state)."""

    tips = [
        tip.timestamp()
        for game in games
        if (game.get("status") or {}).get("state") == "scheduled"
        and (tip := tip_at(game)) is not None
        and tip > now
    ]
    if tips:
        _note_source(min(tips), held=False)


def _note_source(expires_at: float, *, held: bool) -> None:
    if (sources := _SOURCES.get()) is not None:
        sources.expires_at = min(sources.expires_at, expires_at)
        sources.held = sources.held or held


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
        self._game_ids: OrderedDict[CacheKey, str] = OrderedDict()
        self._known_seasons: _Entry | None = None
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
        entry = self._get(self._entries, key)
        return entry.output if entry is not None else None

    def set(self, key: CacheKey, output: ToolOutput, *, date: str | None) -> None:
        sources = _SOURCES.get() or _Sources()
        self._set(
            self._entries, key, output, date=date, cap=self.settings.max_entries, not_after=sources.expires_at
        )

    async def slate(self, api: StatsPlusAPI, date: str | None, season: str | None) -> dict[str, Any]:
        """get_matchup's `/games/slate` read, held as long as an answer for `date` is. The default
        Slate is public; a selected season's refuses a waitlisted caller, as `/players` does. A no-date read
        follows the next game day, keyed apart on today's ET date as get_slate's answers are."""

        key = ("/games/slate", self.resolve_date(date), NEXT_GAME_DAY if date is None else None, season)
        payload, fetched = await self._shared(
            api, key, lambda: api.slate(date, follow_next_game_day=True, season=season), date=date
        )
        if not fetched and season is not None:
            await self._vouch(api)
        return payload

    async def players(self, api: StatsPlusAPI) -> list[str]:
        """The `/players` list an Unscheduled Matchup resolves a name against, held as long as a
        today answer is. The backend lists the same players for every caller and no caller."""

        payload, fetched = await self._shared(api, ("/players",), api.players, date=None)
        if not fetched:
            await self._vouch(api)
        return payload

    async def seasons(self, api: StatsPlusAPI) -> dict[str, Any]:
        """The `/games/seasons` list, held as long as a today answer is. The backend lists the same
        seasons for every caller."""

        read = lambda: self._shared(api, ("/games/seasons",), api.seasons, date=None, source=False)  # noqa: E731
        try:
            payload, fetched = await read()
        except APIError as error:
            if self._known_seasons is not None and self._clock() < self._known_seasons.expires_at:
                return self._known_seasons.output
            if error.status < 500:
                raise
            payload, fetched = await read()
        if fetched:
            self._known_seasons = _Entry(payload, self._clock() + PAST_TTL_SECONDS)
        return payload

    def game_id(self, date: str | None, season: str | None, game: str) -> str | None:
        """The game id this Slate last resolved `game` to: a guess that lets the Matchup read start
        beside the Slate read. The answer always resolves against the Slate it reads."""

        with self._lock:
            return self._game_ids.get(self._game_key(date, season, game))

    def remember_game_id(self, date: str | None, season: str | None, game: str, game_id: str) -> None:
        with self._lock:
            key = self._game_key(date, season, game)
            self._game_ids[key] = game_id
            self._game_ids.move_to_end(key)
            while len(self._game_ids) > MAX_GAME_IDS:
                self._game_ids.popitem(last=False)

    def _game_key(self, date: str | None, season: str | None, game: str) -> CacheKey:
        return (self.resolve_date(date), date is None, season, normalize_key_text(game))

    async def matchup(
        self, api: StatsPlusAPI, game_id: str, season: str | None, *, date: str | None
    ) -> dict[str, Any]:
        """The game's `/games/matchup` payload, held as long as an answer for `date` is."""

        key = ("/games/matchup", game_id, season)
        payload, fetched = await self._shared(api, key, lambda: api.matchup(game_id, season), date=date)
        if not fetched:
            await self._vouch(api)
        return payload

    async def board(
        self, api: StatsPlusAPI, params: tuple[tuple[str, str], ...], *, date: str
    ) -> dict[str, Any]:
        """A `/games/board` payload (crf04/statsplus#373), held as long as an answer for `date` is, so get_board's
        pages and every caller asking the same board within that time read it once. The backend builds it from
        the query alone, never the caller. A tip ends the hold: the game's status and its lines turn over."""

        def next_tip(body: dict[str, Any]) -> float:
            tips = (tip_at({"scheduled_at": game.get("tip")}) for game in body.get("games") or [])
            return min((t.timestamp() for t in tips if t and t.timestamp() > self._clock()), default=math.inf)

        payload, fetched = await self._shared(
            api, ("/games/board", params), lambda: api.board(params), date=date, not_after=next_tip
        )
        if not fetched:
            await self._vouch(api)
        return payload

    async def _vouch(self, api: StatsPlusAPI) -> None:
        """Serve another call's read only to a caller the backend would have served it to."""

        uid = caller_uid()
        if not self.access.allowed(uid):
            await api.confirm_access()
            self.access.grant(request_stamp())

    async def _shared(
        self,
        api: StatsPlusAPI,
        key: CacheKey,
        read: Callable[[], Awaitable[Any]],
        *,
        date: str | None,
        source: bool = True,
        not_after: Callable[[Any], float] = lambda payload: math.inf,
    ) -> tuple[Any, bool]:
        """The held payload, or one read of it shared by every call that wants it meanwhile; True
        when this call made the read. If that read fails, the next waiter reads with its own token. A
        waiter gives up after its own client's timeout, as its own read would, since the read it waits on
        may be a web route's, which has longer (crf04/statsplus-mcp#198). A `source` payload is one the
        call's answer is built from, so the answer is held no longer. `not_after` caps the payload's hold."""

        fetched = False
        while (entry := self._get(self._payloads, key)) is None:
            fetch = self._fetches.get(key)
            if fetch is None:
                done = asyncio.get_running_loop().create_future()
                self._fetches[key] = done
                try:
                    payload = await read()
                    entry = self._set(
                        self._payloads,
                        key,
                        payload,
                        date=date,
                        cap=MAX_SHARED_READS,
                        not_after=not_after(payload),
                    )
                    fetched = True
                    break
                finally:
                    del self._fetches[key]
                    done.set_result(None)
            done, _ = await asyncio.wait([fetch], timeout=api.settings.timeout_seconds)
            if not done:
                raise APIError(0, "network_error", "CourtAI could not be reached (ReadTimeout).")
        if source:
            _note_source(entry.expires_at, held=not fetched)
        return entry.output, fetched

    def _get(self, entries: OrderedDict[CacheKey, _Entry], key: CacheKey) -> _Entry | None:
        with self._lock:
            entry = entries.get(key)
            if entry is None:
                return None
            if self._clock() >= entry.expires_at:
                del entries[key]
                return None
            entries.move_to_end(key)
            return entry

    def _set(
        self,
        entries: OrderedDict[CacheKey, _Entry],
        key: CacheKey,
        value: Any,
        *,
        date: str | None,
        cap: int,
        not_after: float = float("inf"),
    ) -> _Entry:
        ttl = PAST_TTL_SECONDS if _is_past(date, self._clock) else self.settings.today_ttl_seconds
        entry = _Entry(value, min(self._clock() + ttl, not_after))
        with self._lock:
            entries[key] = entry
            entries.move_to_end(key)
            while len(entries) > cap:
                entries.popitem(last=False)  # evict the least recently used entry
        return entry
