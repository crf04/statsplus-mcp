"""Ops wired into tool dispatch (server.py `call`): limits -> cache -> run -> log, end to end."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from statsplus_mcp.ops.cache import EASTERN, CacheSettings, SharedCache
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"  # a Slate well before the fixtures' TODAY (2026-09-24): a past date.


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def fixed_clock():
    """Matches fixture_api.TODAY (2026-09-24) as "now", in US Eastern, the Slate date convention."""

    return datetime(2026, 9, 24, 12, 0, tzinfo=EASTERN).timestamp()


# --- shared cache -------------------------------------------------------------


async def test_a_second_get_slate_for_a_past_date_makes_zero_backend_calls(call, transport):
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=fixed_clock)
    await call("get_slate", {"date": DATE}, cache=cache)
    made = len(transport.requests)
    assert made > 0

    await call("get_slate", {"date": DATE}, cache=cache)
    assert len(transport.requests) == made  # no new /api requests on the cache hit


async def test_the_cache_hit_reproduces_the_same_text_and_structured_content(call, transport):
    cache = SharedCache(clock=fixed_clock)
    first = await call("get_slate", {"date": DATE}, cache=cache, apps=True)
    second = await call("get_slate", {"date": DATE}, cache=cache, apps=True)
    assert second.content[0].text == first.content[0].text
    assert second.structured_content == first.structured_content


async def test_a_cache_hit_still_renders_for_a_client_that_does_not_negotiate_apps(call):
    cache = SharedCache(clock=fixed_clock)
    await call("get_slate", {"date": DATE}, cache=cache, apps=True)
    plain = await call("get_slate", {"date": DATE}, cache=cache, apps=False)
    assert plain.structured_content is None
    assert "Slate" in plain.content[0].text


async def test_get_matchup_is_also_served_from_the_shared_cache(call, transport):
    cache = SharedCache(clock=fixed_clock)
    args = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
    await call("get_matchup", args, cache=cache)
    made = len(transport.requests)
    await call("get_matchup", args, cache=cache)
    assert len(transport.requests) == made


async def test_get_targets_is_never_served_from_the_shared_cache(call, transport):
    cache = SharedCache(clock=fixed_clock)
    await call("get_targets", {"date": DATE}, cache=cache)
    made_once = len(transport.requests)
    await call("get_targets", {"date": DATE}, cache=cache)
    assert len(transport.requests) == made_once * 2  # every call still reaches the backend


async def test_query_game_logs_is_never_served_from_the_shared_cache(call, transport):
    cache = SharedCache(clock=fixed_clock)
    args = {"player": "Cade Cunningham", "date": DATE}
    await call("query_game_logs", args, cache=cache)
    await call("query_game_logs", args, cache=cache)
    assert len(transport.game_log_params()) == 2  # every call still reaches the backend


async def test_todays_slate_is_cached_only_briefly(call, transport):
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=fixed_clock)
    today = datetime(2026, 9, 24, tzinfo=EASTERN).date().isoformat()
    await call("get_slate", {"date": today}, cache=cache)
    made = len(transport.requests)
    await call("get_slate", {"date": today}, cache=cache)
    assert len(transport.requests) == made  # still within the TTL


# --- per-user limits -----------------------------------------------------------


async def test_a_limited_call_returns_limit_reached_as_data_not_a_transport_error(call):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=fixed_clock)
    ok = await call("get_slate", {"date": DATE}, limiter=limiter)
    assert not ok.is_error

    limited = await call("get_slate", {"date": DATE}, limiter=limiter)
    assert not limited.is_error  # a limit is data Claude can relay, never a tool error
    assert limited.structured_content["limit_reached"]["window"] == "minute"
    assert "limit reached" in limited.content[0].text


async def test_a_limited_call_never_reaches_the_backend(call, transport):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=fixed_clock)
    await call("get_slate", {"date": DATE}, limiter=limiter)
    made = len(transport.requests)
    await call("get_slate", {"date": DATE}, limiter=limiter)
    assert len(transport.requests) == made


async def test_the_limit_is_shared_across_tools_for_the_same_caller(call):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=fixed_clock)
    ok = await call("get_targets", {"date": DATE}, limiter=limiter)
    assert not ok.is_error
    limited = await call("get_slate", {"date": DATE}, limiter=limiter)
    assert limited.structured_content["limit_reached"]["window"] == "minute"


async def test_different_callers_have_independent_limits(call):
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    class FakeAccessToken(AccessToken):
        uid: str

    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=fixed_clock)

    reset = auth_context_var.set(
        AuthenticatedUser(FakeAccessToken(token="t1", client_id="c", scopes=[], uid="user-a"))
    )
    try:
        first = await call("get_slate", {"date": DATE}, limiter=limiter)
    finally:
        auth_context_var.reset(reset)
    assert not first.is_error

    reset = auth_context_var.set(
        AuthenticatedUser(FakeAccessToken(token="t2", client_id="c", scopes=[], uid="user-b"))
    )
    try:
        second = await call("get_slate", {"date": DATE}, limiter=limiter)  # user-a's cap is exhausted
    finally:
        auth_context_var.reset(reset)
    assert not second.is_error  # a different uid is not blocked by user-a's limit


# --- structured logs -----------------------------------------------------------


async def test_one_json_log_line_is_written_per_call_with_a_hashed_uid_and_no_raw_uid(call, capsys):
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    class FakeAccessToken(AccessToken):
        uid: str

    raw_uid = "firebase-uid-should-never-be-logged"
    reset = auth_context_var.set(
        AuthenticatedUser(FakeAccessToken(token="t", client_id="c", scopes=[], uid=raw_uid))
    )
    try:
        result = await call("get_slate", {"date": DATE})
    finally:
        auth_context_var.reset(reset)
    assert not result.is_error

    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    record = json.loads(out[0])  # well-formed JSON
    assert record["tool"] == "get_slate"
    assert record["outcome"] == "ok"
    assert record["cache_hit"] is False
    assert record["backend_calls"] > 0
    assert record["response_size"] > 0
    assert isinstance(record["latency_ms"], (int, float))
    assert record["uid"] != raw_uid
    assert raw_uid not in out[0]


async def test_a_cache_hit_is_logged_with_cache_hit_true_and_zero_backend_calls(call, capsys):
    cache = SharedCache(clock=fixed_clock)
    await call("get_slate", {"date": DATE}, cache=cache)
    capsys.readouterr()  # discard the first call's line

    await call("get_slate", {"date": DATE}, cache=cache)
    record = json.loads(capsys.readouterr().out.strip())
    assert record["cache_hit"] is True
    assert record["backend_calls"] == 0


async def test_a_limited_call_is_logged_with_outcome_limit(call, capsys):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=fixed_clock)
    await call("get_slate", {"date": DATE}, limiter=limiter)
    capsys.readouterr()

    await call("get_slate", {"date": DATE}, limiter=limiter)
    record = json.loads(capsys.readouterr().out.strip())
    assert record["outcome"] == "limit"
    assert record["backend_calls"] == 0


async def test_a_backend_error_is_logged_with_outcome_error(call, capsys):
    import httpx

    from fixture_api import FixtureTransport

    failing = FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(
                500, json={"error": {"code": "server_error", "message": "x"}}
            )
        }
    )
    result = await call("get_slate", {"date": DATE}, via=failing)
    assert result.is_error
    record = json.loads(capsys.readouterr().out.strip())
    assert record["outcome"] == "error"
