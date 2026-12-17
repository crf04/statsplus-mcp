"""Per-uid tool-call limits (crf04/statsplus-mcp#4).

In-process only: correct for a single Railway replica, not for several. A
per-minute and a daily cap, keyed by the caller's Firebase uid over remote
transport, or `"owner"` on stdio (`caller_uid`, below). A capped call returns
`limit_reached` as ordinary tool-result data (crf04/statsplus#78's honest-limits
rule): Claude can relay it, and it is never a transport-level tool error.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from statsplus_mcp.envutil import env_int
from statsplus_mcp.ops.caller import web_caller
from statsplus_mcp.results import ToolOutput

# crf04/statsplus#90/#91: "the exact numbers are set from the rehearsal's measured
# call counts", which hadn't happened yet as of this change. These are placeholder
# defaults sized off #90's own estimate ("an autonomous chain can make about 20
# backend calls"); STATSPLUS_LIMIT_* overrides them without a code change once the
# rehearsal numbers land.
DEFAULT_PER_MINUTE = 20
DEFAULT_PER_DAY = 300
_MINUTE_SECONDS = 60.0
_DAY_SECONDS = 86400.0


@dataclass(frozen=True)
class LimiterSettings:
    per_minute: int = DEFAULT_PER_MINUTE
    per_day: int = DEFAULT_PER_DAY

    @classmethod
    def from_env(cls) -> LimiterSettings:
        return cls(
            per_minute=env_int("STATSPLUS_LIMIT_PER_MINUTE", DEFAULT_PER_MINUTE),
            per_day=env_int("STATSPLUS_LIMIT_PER_DAY", DEFAULT_PER_DAY),
        )


@dataclass
class _Window:
    limit: int
    length: float
    start: float
    count: int = 0

    def _refresh(self, now: float) -> None:
        if now - self.start >= self.length:
            self.start = now
            self.count = 0

    def at_limit(self, now: float) -> bool:
        self._refresh(now)
        return self.count >= self.limit

    def record(self, now: float) -> None:
        self._refresh(now)
        self.count += 1

    def resets_in(self, now: float) -> float:
        self._refresh(now)
        return max(0.0, self.start + self.length - now)


@dataclass
class _Caller:
    minute: _Window
    day: _Window


@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    window: str | None = None  # "minute" or "day"; set only when not allowed
    limit: int | None = None
    retry_after_seconds: int | None = None


class RateLimiter:
    """One process-wide limiter, shared by every tool call. Thread-safe (Starlette can run sync
    request handling off the event loop thread); the async server only ever calls it from one task
    at a time per call, but the lock keeps concurrent callers from racing the same uid's counters."""

    def __init__(self, settings: LimiterSettings | None = None, *, clock: Callable[[], float] = time.time):
        self.settings = settings or LimiterSettings.from_env()
        self._clock = clock
        self._callers: dict[str, _Caller] = {}
        self._lock = threading.Lock()

    def _caller(self, uid: str, now: float) -> _Caller:
        caller = self._callers.get(uid)
        if caller is None:
            caller = _Caller(
                minute=_Window(self.settings.per_minute, _MINUTE_SECONDS, start=now),
                day=_Window(self.settings.per_day, _DAY_SECONDS, start=now),
            )
            self._callers[uid] = caller
        return caller

    def allow(self, uid: str) -> LimitDecision:
        """Check both caps and, only if neither is reached, record this call against both."""

        now = self._clock()
        with self._lock:
            caller = self._caller(uid, now)
            if caller.day.at_limit(now):
                return LimitDecision(
                    False, "day", self.settings.per_day, math.ceil(caller.day.resets_in(now))
                )
            if caller.minute.at_limit(now):
                return LimitDecision(
                    False, "minute", self.settings.per_minute, math.ceil(caller.minute.resets_in(now))
                )
            caller.minute.record(now)
            caller.day.record(now)
            return LimitDecision(True)

    def charge_day(self, uid: str, count: int) -> LimitDecision:
        """Record `count` calls against the daily cap alone, all or none: a report's card reruns
        (crf04/statsplus#342), which run inside the one publish call the per-minute cap already counted.
        Refused, nothing is recorded, and `retry_after_seconds` is when the day window resets."""

        now = self._clock()
        with self._lock:
            caller = self._caller(uid, now)
            day = caller.day
            day._refresh(now)
            if day.count + count > day.limit:
                return LimitDecision(False, "day", self.settings.per_day, math.ceil(day.resets_in(now)))
            day.count += count
            return LimitDecision(True)


class InFlight:
    """At most `limit` of one caller's calls run at once; the rest wait their turn rather than reach the
    backend together. Assistants fan out one Draft Backtest per opponent in the same second, and the
    backend's per-minute cap on `/user/targets/preview` refused most of such a burst."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._gates: dict[str, tuple[asyncio.Semaphore, list[int]]] = {}

    @asynccontextmanager
    async def hold(self, uid: str) -> AsyncIterator[None]:
        gate, users = self._gates.setdefault(uid, (asyncio.Semaphore(self.limit), [0]))
        users[0] += 1
        try:
            async with gate:
                yield
        finally:
            users[0] -= 1
            if users[0] == 0:  # nobody holds or waits: forget the caller
                del self._gates[uid]


def caller_uid() -> str:
    """The calling Firebase uid over remote transport (carried as `uid` on the request's
    `AccessToken` by `remote.provider.StatsPlusAuthProvider`), or "owner" on stdio, where
    `get_access_token()` returns None because no auth middleware ran. A web route's verified
    caller (`ops.caller`) comes first. Never imports `statsplus_mcp.remote`, so this module (and the
    stdio server that uses it) has no dependency on the remote/OAuth stack."""

    from mcp.server.auth.middleware.auth_context import get_access_token

    if (caller := web_caller()) is not None:
        return caller.uid
    return getattr(get_access_token(), "uid", None) or "owner"


def limit_reached_output(decision: LimitDecision) -> ToolOutput:
    assert not decision.allowed
    data = {
        "limit_reached": {
            "window": decision.window,
            "limit": decision.limit,
            "retry_after_seconds": decision.retry_after_seconds,
        }
    }
    text = (
        f"CourtAI MCP {decision.window} limit reached ({decision.limit} calls per {decision.window}); "
        f"try again in {decision.retry_after_seconds}s."
    )
    return ToolOutput(data, [text], error=False)
