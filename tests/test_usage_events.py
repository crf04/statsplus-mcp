"""Usage events (crf04/statsplus#261, crf04/statsplus-mcp#120): the client header on every backend request and
one best-effort event per tool call, posted from the dispatch's single exit."""

from __future__ import annotations

import asyncio
import json
import logging

import anyio
import httpx
import pytest

from fixture_api import FixtureTransport, StaticTokens, load, make_api
from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
USAGE = "/api/usage/mcp-tool-calls"


class UsageBackend(FixtureTransport):
    """The fixture /api plus a usage endpoint that records its events and answers `mode`:
    `ok` (204), `fail` (500), `unauthorized` (401) or `hang` (never answers)."""

    def __init__(self, mode: str = "ok", slate_delay: float = 0.0, **kwargs) -> None:
        super().__init__(**kwargs)
        self.mode = mode
        self.slate_delay = slate_delay
        self.events: list[dict] = []
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/games/slate" and self.slate_delay:
            await asyncio.sleep(self.slate_delay)
        if request.url.path != USAGE:
            return await super().handle_async_request(request)
        self.events.append(json.loads(request.content))
        if self.mode == "ok":
            return await super().handle_async_request(request)
        self.usage_requests.append(request)
        if self.mode == "hang":
            await self.release.wait()
        if self.mode == "fail":
            return httpx.Response(500, json={"error": {"code": "boom", "message": "down"}})
        return httpx.Response(401, json={"error": {"code": "invalid_token", "message": "expired"}})


async def settle(backend: UsageBackend, expected: int) -> list[dict]:
    """Wait for the background posts, then for a moment more so a stray extra event would show."""

    for _ in range(200):
        if len(backend.events) >= expected:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    return backend.events


def only(events: list[dict]) -> dict:
    assert len(events) == 1
    event = dict(events[0])
    assert isinstance(event.pop("latency_ms"), int)
    return event


# --- the client header ----------------------------------------------------------


async def test_every_get_and_post_carries_the_client_header():
    transport = FixtureTransport()
    api = make_api(transport)
    await api.players()
    await api.target_preview({"stat": "PTS"})
    assert [(r.method, r.headers["X-CourtAI-Client"]) for r in transport.requests] == [
        ("GET", "mcp"),
        ("POST", "mcp"),
    ]


async def test_the_401_retry_carries_the_client_header_too():
    calls = {"n": 0}

    def unauthorized_once(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401, json={"error": {"code": "invalid_token", "message": "expired"}})
        return None

    transport = FixtureTransport({"/players": unauthorized_once})
    tokens = StaticTokens()
    api = StatsPlusAPI(Settings(base_url="https://statsplus.test"), tokens, transport=transport)
    await api.players()
    assert tokens.invalidated == 1
    assert [r.headers["X-CourtAI-Client"] for r in transport.requests] == ["mcp", "mcp"]


# --- the usage post ---------------------------------------------------------------


async def test_a_401_on_the_usage_post_is_dropped_not_retried():
    backend = UsageBackend("unauthorized")
    tokens = StaticTokens()
    api = StatsPlusAPI(Settings(base_url="https://statsplus.test"), tokens, transport=backend)
    assert await api.post_usage_event("get_slate", "ok", 12.4) is None
    assert [json.loads(r.content) for r in backend.usage_requests] == [
        {"tool": "get_slate", "outcome": "ok", "latency_ms": 12}
    ]
    assert backend.usage_requests[0].headers["X-CourtAI-Client"] == "mcp"
    assert tokens.invalidated == 0


# --- one event per call -----------------------------------------------------------


async def test_a_successful_call_posts_one_ok_event(call):
    backend = UsageBackend()
    result = await call("get_slate", {"date": DATE}, via=backend)
    assert not result.is_error
    assert only(await settle(backend, 1)) == {"tool": "get_slate", "outcome": "ok"}


@pytest.mark.parametrize(
    ("arguments", "event"),
    [
        ({"market": "PTS", "record": True}, {"tool": "get_board_hit_rates", "outcome": "ok"}),
        ({"market": "PTS", "record": True, "game": "GSW @ LAL"}, {"tool": "get_board", "outcome": "ok"}),
        ({"market": "PTS", "record": True, "team": "LAL"}, {"tool": "get_board", "outcome": "ok"}),
        ({"market": "PTS"}, {"tool": "get_board", "outcome": "ok"}),
        ({"record": True}, {"tool": "get_board_hit_rates", "outcome": "error"}),  # refused: needs a market
    ],
    ids=["slate", "game", "team", "lines", "refused"],
)
async def test_whole_slate_hit_rates_are_counted_apart_from_the_board(call, capsys, arguments, event):
    body = load("board-2026-10-29-pts.json")
    for player in (p for g in body["games"] for p in g["players"]):
        player["record"] = None
    backend = UsageBackend(overrides={"/games/board": lambda r: httpx.Response(200, json=body)})
    await call("get_board", {"date": "2026-10-29", **arguments}, via=backend)
    assert only(await settle(backend, 1)) == event
    # The log line keeps the tool's own name; its arguments already say which kind it was.
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["tool"] == "get_board"


async def test_the_event_is_not_counted_among_the_calls_backend_requests(call, capsys):
    backend = UsageBackend()
    await call("get_slate", {"date": DATE}, via=backend)
    await settle(backend, 1)
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    made = [r for r in backend.requests if r.url.path != USAGE]
    assert (line["tool"], line["outcome"], line["backend_calls"]) == ("get_slate", "ok", len(made))
    assert len(made) > 0 and len(backend.usage_requests) == 1


async def test_a_player_choice_posts_needs_choice(call):
    backend = UsageBackend()
    result = await call("get_matchup", {"game": "BOS @ WAS", "date": DATE, "player": "Jay"}, via=backend)
    assert [c["name"] for c in result.structured_content["needs_choice"]] == ["Jaylen Brown", "Jayson Tatum"]
    assert only(await settle(backend, 1)) == {"tool": "get_matchup", "outcome": "needs_choice"}


async def test_a_limit_refusal_posts_limit(call):
    backend = UsageBackend()
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100))
    await call("get_slate", {"date": DATE}, via=backend, limiter=limiter)
    limited = await call("get_slate", {"date": DATE}, via=backend, limiter=limiter)
    assert "limit_reached" in limited.structured_content
    events = await settle(backend, 2)
    assert [(e["tool"], e["outcome"]) for e in events] == [("get_slate", "ok"), ("get_slate", "limit")]


async def test_a_backend_error_posts_error(call):
    backend = UsageBackend(
        overrides={
            "/games/slate": lambda r: httpx.Response(500, json={"error": {"code": "boom", "message": "down"}})
        }
    )
    result = await call("get_slate", {"date": DATE}, via=backend)
    assert result.is_error
    assert only(await settle(backend, 1)) == {"tool": "get_slate", "outcome": "error"}


async def test_a_backend_rate_limit_is_logged_and_posted_as_limit(call, capsys):
    backend = UsageBackend(
        overrides={
            "/games/slate": lambda r: httpx.Response(
                429,
                headers={"Retry-After": "7"},
                json={"error": {"code": "rate_limited", "message": "Slow down."}},
            )
        }
    )
    result = await call("get_slate", {"date": DATE}, via=backend)
    assert result.content[0].text == (
        "CourtAI rate limit reached: Slow down. Retry in 7 seconds; this connector does not retry automatically."
    )
    assert only(await settle(backend, 1)) == {"tool": "get_slate", "outcome": "limit"}
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["outcome"] == "limit"


@pytest.mark.parametrize(
    ("route", "status", "code", "outcome"),
    [
        ("/user/reports", 429, "rate_limited", "limit"),  # the publish itself
        ("/injuries", 429, "rate_limited", "limit"),  # a card's rerun
        ("/user/reports", 429, "listed_limit", "ok"),  # a listing cap, not a rate limit
        ("/user/reports", 409, "operation_conflict", "ok"),
    ],
)
async def test_a_report_a_backend_rate_limit_refused_posts_limit(call, route, status, code, outcome):
    from test_reports import publish_args

    refusal = {"error": {"code": code, "message": "No."}}
    backend = UsageBackend(overrides={route: lambda r: httpx.Response(status, json=refusal)})
    result = await call("publish_report", publish_args("get_injuries"), via=backend)
    assert result.structured_content["published"] is False
    assert only(await settle(backend, 1)) == {"tool": "publish_report", "outcome": outcome}


async def test_a_waitlisted_account_still_posts_error(call):
    backend = UsageBackend(
        overrides={
            "/games/slate": lambda r: httpx.Response(
                403, json={"error": {"code": "waitlisted", "message": "Wait."}}
            )
        }
    )
    await call("get_slate", {"date": DATE}, via=backend)
    assert only(await settle(backend, 1)) == {"tool": "get_slate", "outcome": "error"}


async def test_an_invalid_date_posts_error(call):
    backend = UsageBackend()
    result = await call("get_slate", {"date": "10/04/2026"}, via=backend)
    assert result.is_error
    assert only(await settle(backend, 1)) == {"tool": "get_slate", "outcome": "error"}


async def test_a_re_raised_exception_still_posts_one_error_event(call):
    def explode(request):
        raise RuntimeError("bug")

    backend = UsageBackend(overrides={"/games/slate": explode})
    result = await call("get_slate", {"date": DATE}, via=backend)
    assert result.is_error  # the exception surfaces to the client, as it did before usage events
    assert only(await settle(backend, 1)) == {"tool": "get_slate", "outcome": "error"}


# --- never in the way ---------------------------------------------------------------


@pytest.mark.parametrize("mode", ["fail", "unauthorized"])
async def test_a_refusing_usage_endpoint_leaves_the_result_identical(call, mode):
    baseline = await call("get_slate", {"date": DATE}, via=UsageBackend("ok"))
    backend = UsageBackend(mode)
    result = await call("get_slate", {"date": DATE}, via=backend)
    await settle(backend, 1)
    assert result.model_dump() == baseline.model_dump()
    assert len(backend.usage_requests) == 1  # no retry


async def test_a_hanging_usage_endpoint_neither_delays_nor_changes_the_result(call):
    baseline = await call("get_slate", {"date": DATE}, via=UsageBackend("ok"))
    backend = UsageBackend("hang")
    try:
        with anyio.fail_after(1.0):  # the post's own bound is 3 s
            result = await call("get_slate", {"date": DATE}, via=backend)
        assert result.model_dump() == baseline.model_dump()
        assert len(backend.events) == 1  # the post was started, and is still waiting
    finally:
        backend.release.set()


# --- latency, bound and diagnostics ---------------------------------------------------


async def test_the_posted_latency_is_the_calls_measured_latency(call, capsys):
    backend = UsageBackend(slate_delay=0.2)
    await call("get_slate", {"date": DATE}, via=backend)
    events = await settle(backend, 1)
    logged = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["latency_ms"]
    assert logged >= 200  # the known delay in the work
    assert abs(events[0]["latency_ms"] - logged) <= 1


def pending_usage_posts() -> list[asyncio.Task]:
    return [t for t in asyncio.all_tasks() if t.get_coro().__name__ == "post_usage" and not t.done()]


async def test_a_hanging_post_is_cancelled_within_a_few_seconds_and_leaves_no_task(call, caplog):
    backend = UsageBackend("hang")
    with caplog.at_level(logging.WARNING):
        await call("get_slate", {"date": DATE}, via=backend)
        with anyio.fail_after(5.0):
            while pending_usage_posts():
                await asyncio.sleep(0.05)
    assert pending_usage_posts() == []
    assert [r.getMessage() for r in caplog.records if "usage event" in r.getMessage()] == [
        "usage event not recorded: tool=get_slate outcome=ok error=TimeoutError"
    ]


async def test_a_refused_post_warns_with_tool_outcome_and_status(call, caplog):
    backend = UsageBackend("fail")
    with caplog.at_level(logging.WARNING):
        await call("get_slate", {"date": DATE}, via=backend)
        await settle(backend, 1)
    assert [r.getMessage() for r in caplog.records if "usage event" in r.getMessage()] == [
        "usage event not recorded: tool=get_slate outcome=ok status=500"
    ]


async def test_a_post_that_raises_warns_with_the_exception_type_and_never_raises(caplog):
    class Broken(UsageBackend):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("secret-host")

    api = StatsPlusAPI(Settings(base_url="https://statsplus.test"), StaticTokens(), transport=Broken())
    with caplog.at_level(logging.WARNING):
        assert await api.post_usage_event("get_slate", "error", 5) is None
    assert [r.getMessage() for r in caplog.records] == [
        "usage event not recorded: tool=get_slate outcome=error error=APIError"
    ]


async def test_an_api_factory_failure_warns_and_leaves_the_result_alone(caplog):
    from fixture_api import NOW, TODAY
    from statsplus_mcp.server import build_server

    def factory():
        calls.append(1)
        if len(calls) == 1:
            return make_api(UsageBackend())
        raise RuntimeError("no credentials for uid-123")

    calls: list[int] = []
    server = build_server(factory, today=lambda: TODAY, clock=NOW.timestamp)
    from mcp import Client

    with caplog.at_level(logging.WARNING):
        async with Client(server) as client:
            result = await client.call_tool("get_slate", {"date": DATE})
        for _ in range(100):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
    assert not result.is_error
    assert [r.getMessage() for r in caplog.records if "usage event" in r.getMessage()] == [
        "usage event not recorded: tool=get_slate outcome=ok error=RuntimeError"
    ]
