"""Ops wired into tool dispatch (server.py `call`): limits -> cache -> run -> log, end to end."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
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

    def targets_reads() -> list:
        return [r for r in transport.requests if r.url.path.startswith("/api/user/targets")]

    await call("get_targets", {"date": DATE}, cache=cache)
    made_once = len(targets_reads())
    await call("get_targets", {"date": DATE}, cache=cache)
    # Every call still reaches the backend; only the seasons list CourtAI offers is shared.
    assert len(targets_reads()) == made_once * 2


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


# --- O1: a result degraded by a backend error is never cached ----------------


async def test_a_slate_degraded_by_a_transient_per_game_matchup_error_is_not_cached(call):
    """slate.run turns a per-game Matchup APIError into a `limits` line, not a tool error (it still
    answers with the other game). That answer must not be cached: the failure was one game's, not
    the whole Slate's, and it may well not recur on the next call."""

    failing = FixtureTransport(
        {
            "/games/matchup?game_id=0022501151": lambda r: httpx.Response(
                500, json={"error": {"code": "server_error", "message": "boom"}}
            )
        }
    )
    cache = SharedCache(clock=fixed_clock)
    first = await call("get_slate", {"date": DATE}, cache=cache, via=failing)
    assert not first.is_error
    made = len(failing.requests)
    assert made > 0

    second = await call("get_slate", {"date": DATE}, cache=cache, via=failing)
    assert not second.is_error
    assert len(failing.requests) > made  # re-fetched; a cached (degraded) answer would add zero


# --- O2: date=None is resolved to a concrete Eastern date before it is a cache key ------------


async def test_a_none_date_slate_gets_a_fresh_cache_key_after_midnight_eastern_rolls_over(call, transport):
    moving = {"t": datetime(2026, 4, 10, 23, 59, 50, tzinfo=EASTERN).timestamp()}

    def moving_clock() -> float:
        return moving["t"]

    # A long TTL: if the fix worked only because "today"'s entry had already expired, this test
    # would pass for the wrong reason. 120s comfortably outlives the 20s gap below.
    cache = SharedCache(CacheSettings(today_ttl_seconds=120.0), clock=moving_clock)
    await call("get_slate", {"date": None}, cache=cache)
    made = len(transport.requests)

    moving["t"] = datetime(2026, 4, 11, 0, 0, 10, tzinfo=EASTERN).timestamp()
    await call("get_slate", {"date": None}, cache=cache)
    assert len(transport.requests) > made  # a new Eastern day is a different key, not a stale hit


# --- O3: get_matchup's cache key normalizes case/whitespace only, not game/player text --------


def _cache_hits(capsys) -> list[bool]:
    """Each call's `cache_hit` from its log line: since the Matchup and Slate reads are shared
    (crf04/statsplus-mcp#168), an answer-cache miss can make no backend request at all."""

    return [json.loads(line)["cache_hit"] for line in capsys.readouterr().out.strip().splitlines()]


async def test_matchup_cache_key_folds_case_and_whitespace_but_not_wording(call, capsys):
    cache = SharedCache(clock=fixed_clock)
    capsys.readouterr()
    await call("get_matchup", {"game": "DET @ CHA", "date": DATE, "player": None}, cache=cache)
    await call("get_matchup", {"game": "  det   @  cha  ", "date": DATE, "player": None}, cache=cache)
    await call("get_matchup", {"game": "Pistons at Hornets", "date": DATE, "player": None}, cache=cache)
    # Only case/whitespace differ: same key. Different wording for the same game: a cheap key misses it.
    assert _cache_hits(capsys) == [False, True, False]


async def test_matchup_cache_key_includes_the_player(call, capsys):
    """A dropped `player` from the cache key (crf04/statsplus-mcp round-2 review RC6 mutation
    survivor) would serve the second player's driver-specific answer from the first player's
    cached entry: same game/date, different player must still be a cache miss."""

    cache = SharedCache(clock=fixed_clock)
    args = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
    capsys.readouterr()
    await call("get_matchup", args, cache=cache)
    second = await call("get_matchup", {**args, "player": "Jalen Duren"}, cache=cache)
    assert _cache_hits(capsys) == [False, False]
    assert "Jalen Duren" in second.content[0].text and "Cade Cunningham" not in second.content[0].text


# --- O5: exactly one log line per call, including invalid dates and unexpected exceptions -----


async def test_an_invalid_date_still_logs_exactly_one_line_with_outcome_error(call, capsys):
    result = await call("get_slate", {"date": "not-a-date"})
    assert result.is_error
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["outcome"] == "error"
    assert record["backend_calls"] == 0


async def test_an_unexpected_exception_is_logged_and_still_propagates_unchanged(call, capsys):
    """`call`'s `except Exception` (O5) must log, then re-raise rather than swallow the error: the
    re-raised exception reaches the MCP SDK's own tool dispatch exactly as it would have before
    logging was added, which converts it to `is_error=True` with a generic message (never our
    ops-layer's own error text) — the observable proof that our new `except Exception` clause
    does not intercept the exception's handling, only adds the missing log line around it."""

    class Boom(RuntimeError):
        pass

    def blow_up(request: httpx.Request) -> httpx.Response:
        raise Boom("kaboom")

    failing = FixtureTransport({"/games/slate": blow_up})
    result = await call("get_slate", {"date": DATE}, via=failing)
    assert result.is_error
    assert "get_slate" in result.content[0].text  # the SDK's own generic wording, not ours

    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["outcome"] == "error"
    assert record["backend_calls"] == 2  # the /games/seasons read, then the Slate that raised


# --- O6: test gaps named by the review -----------------------------------------
# (env configurability of CacheSettings/LimiterSettings defaults is covered by
# test_ops_cache.py and test_ops_limits.py; not duplicated here)


async def test_an_auth_error_from_api_factory_is_mapped_to_stdios_sign_in_branch_and_logged(capsys):
    """stdio's default `auth_errors=(AuthError,)`: a token-provider failure must not blow up as an
    unhandled exception, and must still produce the one expected log line."""

    from mcp import Client

    from statsplus_mcp.auth_local import AuthError
    from statsplus_mcp.server import build_server

    def boom_factory():
        raise AuthError("no refresh token on disk")

    server = build_server(boom_factory)
    async with Client(server) as client:
        result = await client.call_tool("get_slate", {"date": DATE})
    assert result.is_error
    assert "CourtAI is not configured" in result.content[0].text
    record = json.loads(capsys.readouterr().out.strip())
    assert record["outcome"] == "error"


async def test_a_caller_supplied_auth_errors_tuple_is_what_remote_uses_to_fold_in_its_own_exception():
    """`remote.app.build_remote_server` passes `auth_errors=(RemoteAuthError,)` and its own
    `auth_error_text`; this proves that generic seam (not RemoteAuthError itself, which is
    exercised together with the OAuth flow in tests/remote/) actually reaches the sign-in branch
    with the caller's own wording, not AuthError's."""

    from mcp import Client

    from statsplus_mcp.server import build_server

    class GrantRevoked(Exception):
        pass

    def boom_factory():
        raise GrantRevoked("sign in again")

    server = build_server(
        boom_factory,
        auth_errors=(GrantRevoked,),
        auth_error_text=lambda error: f"CourtAI sign-in is required or was revoked: {error}",
    )
    async with Client(server) as client:
        result = await client.call_tool("get_slate", {"date": DATE})
    assert result.is_error
    assert "sign-in is required or was revoked: sign in again" in result.content[0].text


async def test_a_limited_call_is_not_served_from_a_warm_cache(call):
    """Limits run before the cache lookup: a capped call must come back limit_reached even when
    the shared cache already holds a fresh answer for that key."""

    cache = SharedCache(clock=fixed_clock)
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=fixed_clock)
    warm = await call("get_slate", {"date": DATE}, cache=cache, limiter=limiter)
    assert "limit_reached" not in (warm.structured_content or {})

    limited = await call("get_slate", {"date": DATE}, cache=cache, limiter=limiter)
    assert "limit_reached" in (limited.structured_content or {})  # not the warm cached Slate data


async def test_concurrent_tool_calls_do_not_leak_backend_call_counts_into_each_other(call, capsys):
    capsys.readouterr()
    await asyncio.gather(
        call("get_matchup", {"game": "DET @ CHA", "date": DATE, "player": None}),
        call("get_matchup", {"game": "BOS @ WAS", "date": DATE, "player": None}),
    )
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2
    for line in lines:
        record = json.loads(line)
        # get_matchup makes exactly three backend calls (seasons, slate, then matchup) per call; not
        # more, which is what a leaked context would add from the concurrent sibling call.
        assert record["backend_calls"] == 3


def _request_aware_slate(request):
    """Like the backend: an explicit date is that day's Slate; none, with the fallback, is the next game day's."""

    body = json.loads(json.dumps(load("slate-2026-04-10.json")))
    params = request.url.params
    if "date" in params:
        assert "fallback" not in params
        return httpx.Response(200, json={**body, "slate_date": params["date"], "fallback": None})
    assert params["fallback"] == "next_game_day"
    return httpx.Response(200, json={**body, "slate_date": "2026-10-20", "fallback": "next_game_day"})


TODAY_ET = "2026-09-24"
TOOLS = {
    "get_slate": {},
    "get_matchup": {"game": "DET @ CHA"},
}


@pytest.mark.parametrize("tool", sorted(TOOLS))
@pytest.mark.parametrize("no_date_first", [True, False])
async def test_a_no_date_read_and_an_explicit_today_read_never_share_a_cache_entry(
    call, transport, tool, no_date_first
):
    transport.overrides["/games/slate"] = _request_aware_slate
    cache = SharedCache(CacheSettings(today_ttl_seconds=120.0), clock=fixed_clock)
    reads = [TOOLS[tool], {**TOOLS[tool], "date": TODAY_ET}]
    results = [await call(tool, args, cache=cache) for args in (reads if no_date_first else reads[::-1])]
    by_kind = dict(zip(("first", "second"), results, strict=True))
    no_date, explicit = (
        (by_kind["first"], by_kind["second"]) if no_date_first else (by_kind["second"], by_kind["first"])
    )

    assert (
        no_date.structured_content.get("date", no_date.structured_content.get("game", {}).get("date"))
        == "2026-10-20"
    )
    assert (
        explicit.structured_content.get("date", explicit.structured_content.get("game", {}).get("date"))
        == TODAY_ET
    )
    assert "this is the next game day, 2026-10-20" in text_of(no_date)
    assert "next game day" not in text_of(explicit)
    for result in (no_date, explicit):
        assert missing_from_text(result.structured_content, text_of(result)) == []
    sent = [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/slate"]
    assert sorted(sent, key=str) == sorted([{"fallback": "next_game_day"}, {"date": TODAY_ET}], key=str)


def text_of(result) -> str:
    return result.content[0].text
