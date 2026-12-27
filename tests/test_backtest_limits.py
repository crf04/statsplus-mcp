"""Draft Backtest bursts against the backend's per-minute cap on `POST /user/targets/preview`: a
backend `rate_limited` answer is recorded as a limit, one caller's Backtests reach the backend a few at
a time, and a short Retry-After is waited out once."""

from __future__ import annotations

import asyncio
import json
import math

import httpx
import pytest
from mcp import Client

from conftest import APPS
from fixture_api import NOW, TODAY, FixtureTransport, load, make_api
from statsplus_mcp.ops.limits import InFlight, LimiterSettings, RateLimiter
from statsplus_mcp.server import build_server

pytestmark = pytest.mark.anyio

PREVIEW = "/api/user/targets/preview"
DRAFT = {
    "opponent": "OKC",
    "qualifiers": [
        {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
    ],
}
RATE_MESSAGE = "Too many requests. Try again in a few seconds."


# The fixture Backtest's player rows (tests/test_backtest.py works them out by hand).
PLAYER_LINES = [
    "  LeBron James (LAL): 2 games, 68.0 minutes (34.0 a game; season 34.0 a game) vs OKC in 2025-26; "
    "Corner 3 42% (league 20%); change vs his own 2025-26 season: PTS raw +1.0, PTS/36 per-36 +1.1, 3PA raw "
    "+0.5, 3PA/36 per-36 +0.5.",
    "  Desmond Bane (MEM): 1 game, 30.0 minutes (30.0 a game; season 32.0 a game) vs OKC in 2025-26; "
    "Corner 3 40% (league 20%); change vs his own 2025-26 season: PTS raw -2.0, PTS/36 per-36 -1.1, 3PA raw "
    "+2.4, 3PA/36 per-36 +3.4.",
]


def player_lines(result) -> list[str]:
    return [line for line in result.content[0].text.splitlines() if line.startswith("  ")][:2]


def backtest_limit_text(seconds: int) -> str:
    return (
        f"CourtAI rate limit reached: {RATE_MESSAGE} Retry in {seconds} seconds. "
        "Draft Backtests are limited per minute: run them one at a time, not in parallel."
    )


class PreviewCap(FixtureTransport):
    """The fixture /api with the backend's per-minute cap on Draft Backtests: `cap` previews per minute
    window of a fake clock, then `429 rate_limited` with the window's remaining seconds as Retry-After.
    `sleep` advances that clock; `most_in_flight` is the most previews the backend held at once."""

    def __init__(self, *, cap: int, now: float) -> None:
        super().__init__()
        self.cap = cap
        self.now = now
        self.window = math.floor(now / 60)
        self.served = 0
        self.in_flight = 0
        self.most_in_flight = 0
        self.statuses: list[int] = []
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != PREVIEW:
            return await super()._handle(request)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            for _ in range(3):  # the backend takes a moment, so a burst overlaps here
                await asyncio.sleep(0)
            window = math.floor(self.now / 60)
            if window != self.window:
                self.window, self.served = window, 0
            if self.served >= self.cap:
                self.statuses.append(429)
                return httpx.Response(
                    429,
                    headers={"Retry-After": str(math.ceil((window + 1) * 60 - self.now))},
                    json={"error": {"code": "rate_limited", "message": RATE_MESSAGE}},
                )
            self.served += 1
            self.statuses.append(200)
            return httpx.Response(200, json=load("targets-preview-okc.json"))
        finally:
            self.in_flight -= 1


async def burst(backend: PreviewCap, count: int):
    """`count` Backtests from one caller at once; returns each result and every usage event's outcome."""

    server = build_server(
        lambda: make_api(backend),
        today=lambda: TODAY,
        clock=NOW.timestamp,
        sheet_filters=False,
        hide_data_age=False,
        limiter=RateLimiter(LimiterSettings(per_minute=1000, per_day=1000)),
        sleep=backend.sleep,
    )
    async with Client(server, extensions=[APPS]) as client:
        results = await asyncio.gather(
            *(client.call_tool("backtest_draft_target", DRAFT) for _ in range(count))
        )
    for _ in range(200):
        if len(backend.usage_requests) >= count:
            break
        await asyncio.sleep(0.01)
    outcomes = sorted(json.loads(r.content)["outcome"] for r in backend.usage_requests)
    return results, outcomes


async def test_a_burst_inside_a_short_limit_waits_it_out_and_every_backtest_answers():
    # 55 s into the backend's minute: the 31st-35th previews are refused with Retry-After 5.
    backend = PreviewCap(cap=30, now=55.0)
    results, outcomes = await burst(backend, 35)
    assert [r.is_error for r in results] == [False] * 35
    assert [player_lines(r) for r in results] == [PLAYER_LINES] * 35
    assert outcomes == ["ok"] * 35
    # How many of the five meet the cap depends on interleaving; each one refused waited 5 s, once.
    refused = backend.statuses.count(429)
    assert backend.statuses.count(200) == 35
    assert refused >= 1
    assert backend.slept == [5] * refused


async def test_a_burst_past_a_long_limit_ends_ok_or_limit_never_error():
    # The start of the backend's minute: Retry-After 60 is too long to wait, so those five say so.
    backend = PreviewCap(cap=30, now=0.0)
    results, outcomes = await burst(backend, 35)
    assert outcomes == ["limit"] * 5 + ["ok"] * 30
    limited = [r.content[0].text for r in results if r.is_error]
    assert limited == [backtest_limit_text(60)] * 5
    assert backend.slept == []


async def test_one_callers_backtests_reach_the_backend_at_most_four_at_a_time():
    backend = PreviewCap(cap=100, now=0.0)
    await burst(backend, 12)
    assert backend.most_in_flight == 4
    assert backend.statuses == [200] * 12


@pytest.mark.parametrize(("retry_after", "slept", "statuses"), [(10, [10], [429, 200]), (11, [], [429])])
async def test_only_a_retry_after_of_ten_seconds_or_less_is_waited_out(retry_after, slept, statuses):
    backend = PreviewCap(cap=0, now=60.0 - retry_after)

    async def sleep(seconds: float) -> None:
        backend.slept.append(seconds)
        backend.cap = 1  # the backend's minute has turned

    backend.sleep = sleep
    results, outcomes = await burst(backend, 1)
    assert backend.slept == slept
    assert backend.statuses == statuses
    if retry_after == 10:
        assert (outcomes, player_lines(results[0])) == (["ok"], PLAYER_LINES)
    else:
        assert (outcomes, results[0].content[0].text) == (["limit"], backtest_limit_text(11))


async def test_a_backtest_retries_once_then_answers_the_limit():
    backend = PreviewCap(cap=0, now=55.0)  # every preview is refused, each time with Retry-After 5

    async def sleep(seconds: float) -> None:
        backend.slept.append(seconds)

    backend.sleep = sleep
    results, outcomes = await burst(backend, 1)
    assert backend.statuses == [429, 429]
    assert backend.slept == [5]
    assert outcomes == ["limit"]
    assert results[0].content[0].text == backtest_limit_text(5)


async def test_one_callers_burst_never_holds_up_another_caller():
    flights = InFlight(4)
    entered: list[str] = []
    release = asyncio.Event()

    async def hold(uid: str) -> None:
        async with flights.hold(uid):
            entered.append(uid)
            await release.wait()

    tasks = [asyncio.create_task(hold("a")) for _ in range(6)] + [asyncio.create_task(hold("b"))]
    for _ in range(10):
        await asyncio.sleep(0)
    assert sorted(entered) == ["a", "a", "a", "a", "b"]
    release.set()
    await asyncio.gather(*tasks)
    assert sorted(entered) == ["a"] * 6 + ["b"]


async def test_a_callers_full_slots_never_hold_up_another_caller_on_the_same_server():
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    class FakeAccessToken(AccessToken):
        uid: str

    release = asyncio.Event()

    class Held(PreviewCap):
        async def _handle(self, request):
            if request.url.path == PREVIEW:
                self.in_flight += 1
                self.most_in_flight = max(self.most_in_flight, self.in_flight)
                await release.wait()
                self.in_flight -= 1
                self.statuses.append(200)
                return httpx.Response(200, json=load("targets-preview-okc.json"))
            return await super()._handle(request)

    backend = Held(cap=100, now=0.0)
    server = build_server(
        lambda: make_api(backend),
        today=lambda: TODAY,
        clock=NOW.timestamp,
        sheet_filters=False,
        hide_data_age=False,
        limiter=RateLimiter(LimiterSettings(per_minute=1000, per_day=1000)),
        sleep=backend.sleep,
    )

    async def backtest_as(uid: str):
        reset = auth_context_var.set(
            AuthenticatedUser(FakeAccessToken(token=uid, client_id="c", scopes=[], uid=uid))
        )
        try:
            async with Client(server, extensions=[APPS]) as client:
                return await client.call_tool("backtest_draft_target", DRAFT)
        finally:
            auth_context_var.reset(reset)

    async def until_in_flight(count: int) -> None:
        for _ in range(300):
            if backend.in_flight == count:
                return
            await asyncio.sleep(0.01)

    try:
        calls = [asyncio.create_task(backtest_as("user-a")) for _ in range(6)]
        await until_in_flight(4)
        calls.append(asyncio.create_task(backtest_as("user-b")))
        await until_in_flight(5)
        # A holds its four slots, two more of A's wait, and B's Backtest still reached the backend.
        assert backend.in_flight == 5
        release.set()
        results = await asyncio.gather(*calls)
        assert [r.is_error for r in results] == [False] * 7
        assert backend.statuses == [200] * 7
    finally:
        release.set()
