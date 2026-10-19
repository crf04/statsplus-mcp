"""Usage events (crf04/statsplus#261, crf04/statsplus-mcp#120): the client header on every backend request and
one best-effort event per tool call, posted from the dispatch's single exit."""

from __future__ import annotations

import asyncio
import json

import anyio
import httpx
import pytest

from fixture_api import FixtureTransport, StaticTokens, make_api
from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
USAGE = "/api/usage/mcp-tool-calls"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class UsageBackend(FixtureTransport):
    """The fixture /api plus a usage endpoint that records its events and answers `mode`:
    `ok` (204), `fail` (500), `unauthorized` (401) or `hang` (never answers)."""

    def __init__(self, mode: str = "ok", **kwargs) -> None:
        super().__init__(**kwargs)
        self.mode = mode
        self.events: list[dict] = []
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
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
