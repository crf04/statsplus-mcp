"""The shared Slate/Matchup cache is served only to an account the backend lets in: a waitlisted
caller must not read what another caller's call warmed (the backend refuses them with 403
`waitlisted` on a cold cache)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

import httpx
import pytest
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from fixture_api import NOW, TODAY, FixtureTransport, full_season, load
from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.ops.access import DEFAULT_ACCESS_TTL_SECONDS, AccessMemo, waitlisted
from statsplus_mcp.ops.cache import DEFAULT_TODAY_TTL_SECONDS, PAST_TTL_SECONDS, SharedCache
from statsplus_mcp.ops.limits import caller_uid
from statsplus_mcp.server import build_server

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
WAIT_TEXT = (
    "Your CourtAI account is on the beta waitlist: The beta is full right now. "
    "You're on the waitlist and we'll let you in soon."
)
DATA_PATHS = ("/api/games/slate", "/api/games/matchup", "/api/matchups/unscheduled")
PROBE_PATH = "/api/user/profile"
WAITLISTED = {"user-b"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeAccessToken(AccessToken):
    uid: str


class UidTokens:
    """Each caller's own bearer token, named after the uid the request context carries."""

    async def token(self) -> str:
        return f"token-{caller_uid()}"

    def invalidate(self, token: str) -> None:
        pass


def gate(request: httpx.Request) -> httpx.Response | None:
    """The backend's `require_auth`: every gated route refuses a waitlisted account's token."""

    if request.headers["Authorization"].removeprefix("Bearer token-") in WAITLISTED:
        return httpx.Response(
            403,
            json={
                "error": {
                    "code": "waitlisted",
                    "message": "The beta is full right now. You're on the waitlist and we'll let you in soon.",
                }
            },
        )
    return None  # fall through to the fixture


def gate_selected_season(request: httpx.Request) -> httpx.Response | None:
    """The public Slate's selected season: `signed_in_user` refuses a waitlisted token, as `require_auth` does."""

    return gate(request) if "season" in request.url.params else None


@contextmanager
def signed_in_as(uid: str):
    reset = auth_context_var.set(
        AuthenticatedUser(FakeAccessToken(token="t", client_id="c", scopes=[], uid=uid))
    )
    try:
        yield
    finally:
        auth_context_var.reset(reset)


class Backend:
    def __init__(self, clock=NOW.timestamp):
        self.transport = FixtureTransport(
            {
                # The real backend serves the default /games/slate publicly (no require_auth). A selected
                # season and /players take optional authentication, which still refuses a waitlisted token.
                "/games/slate": gate_selected_season,
                "/players": gate,
                "/games/matchup": gate,
                "/matchups/unscheduled": gate,
                "/user/profile": gate,
                "/teams/OKC/season-minutes": gate,
                "/players/season_stats": gate,
            }
        )
        self.cache = SharedCache(clock=clock)
        api = StatsPlusAPI(Settings(base_url="https://statsplus.test"), UidTokens(), transport=self.transport)
        self.server = build_server(lambda: api, today=lambda: TODAY, clock=clock, cache=self.cache)

    async def call(self, uid: str, tool: str = "get_slate", arguments: dict | None = None):
        with signed_in_as(uid):
            async with Client(self.server) as client:
                return await client.call_tool(tool, arguments or {"date": DATE})

    def paths(self) -> list[str]:
        return [request.url.path for request in self.transport.requests]

    def data_requests(self) -> int:
        return sum(path in DATA_PATHS for path in self.paths())


async def test_a_waitlisted_caller_is_not_served_what_another_caller_warmed():
    backend = Backend()
    warm = await backend.call("user-a")
    assert not warm.is_error and "Slate" in warm.content[0].text
    data_requests = backend.data_requests()

    refused = await backend.call("user-b")

    assert refused.is_error
    assert refused.content[0].text == WAIT_TEXT  # the cold path's own answer
    assert backend.data_requests() == data_requests  # nothing was served or fetched for B


async def test_a_waitlisted_caller_gets_the_same_answer_cold_and_warm():
    cold = await Backend().call("user-b")
    backend = Backend()
    await backend.call("user-a")
    warm = await backend.call("user-b")
    assert (warm.is_error, warm.content[0].text) == (cold.is_error, cold.content[0].text) == (True, WAIT_TEXT)


async def test_the_matchup_cache_is_gated_too():
    backend = Backend()
    arguments = {"game": "DET @ CHA", "date": DATE}
    warm = await backend.call("user-a", "get_matchup", arguments)
    assert not warm.is_error

    refused = await backend.call("user-b", "get_matchup", arguments)

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)


async def test_an_allowed_caller_after_a_warm_up_is_a_hit_with_no_data_requests():
    backend = Backend()
    await backend.call("user-a")
    data_requests = backend.data_requests()

    hit = await backend.call("user-c")

    assert not hit.is_error and "Slate" in hit.content[0].text
    assert backend.data_requests() == data_requests
    assert backend.paths().count(PROBE_PATH) == 1  # the one cheap check, with C's own token
    assert backend.transport.requests[-1].headers["Authorization"] == "Bearer token-user-c"


async def test_a_caller_with_a_fresh_backend_answer_is_not_asked_again():
    backend = Backend()
    await backend.call("user-a")
    await backend.call("user-a")
    await backend.call("user-a")
    assert PROBE_PATH not in backend.paths()  # A's own successful slate call vouched for A


async def test_the_memo_expires_and_the_account_is_checked_again():
    now = [NOW.timestamp()]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a")
    await backend.call("user-c")  # probed once, then memoised
    await backend.call("user-c")
    assert backend.paths().count(PROBE_PATH) == 1

    now[0] += DEFAULT_ACCESS_TTL_SECONDS + 1  # past the memo, well inside the past-date cache hour
    await backend.call("user-c")
    assert backend.paths().count(PROBE_PATH) == 2


async def test_an_account_waitlisted_after_being_memoised_is_refused_at_the_next_check():
    now = [NOW.timestamp()]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a")
    await backend.call("user-c")
    WAITLISTED.add("user-c")
    try:
        now[0] += DEFAULT_ACCESS_TTL_SECONDS + 1
        refused = await backend.call("user-c")
    finally:
        WAITLISTED.discard("user-c")
    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)


async def test_an_unconfirmed_account_is_not_served_when_the_check_fails():
    backend = Backend()
    await backend.call("user-a")
    backend.transport.overrides["/user/profile"] = lambda request: httpx.Response(
        503, json={"error": {"code": "service_unavailable", "message": "down"}}
    )

    refused = await backend.call("user-c")

    assert refused.is_error and "Slate" not in refused.content[0].text


async def test_a_waitlisted_caller_cannot_vouch_for_themselves_with_the_public_slate():
    """get_matchup for a game that does not exist fetches only the public Slate, which a waitlisted
    account may read; that 200 must not memoise access to what another caller warmed."""

    backend = Backend()
    await backend.call("user-a")
    await backend.call("user-a", "get_matchup", {"game": "DET @ CHA", "date": DATE})

    await backend.call("user-b", "get_matchup", {"game": "XXX @ YYY", "date": DATE})
    refused = await backend.call("user-b")

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)


@pytest.mark.parametrize(
    "status, code",
    [(403, "forbidden"), (401, "unauthorized"), (503, "season_unavailable"), (500, "internal_error")],
)
async def test_any_other_refusal_of_the_check_leaves_the_account_unconfirmed(status, code):
    backend = Backend()
    await backend.call("user-a")
    backend.transport.overrides["/user/profile"] = lambda request: httpx.Response(
        status, json={"error": {"code": code, "message": "no"}}
    )

    refused = await backend.call("user-c")

    assert refused.is_error and "Slate" not in refused.content[0].text
    assert backend.paths().count(PROBE_PATH) >= 1


async def test_a_waitlisted_caller_is_not_served_the_season_rows_another_caller_warmed():
    backend = Backend()
    season = {"player": "Nikola Jokic", "season": "2023-24"}
    warm = await backend.call("user-a", "get_season_stats", season)
    assert not warm.is_error
    refused = await backend.call("user-b", "get_season_stats", season)
    assert refused.is_error
    assert refused.content[0].text == WAIT_TEXT
    assert backend.paths().count("/api/players/season_stats") == 1
    assert backend.paths().count(PROBE_PATH) == 1


async def test_an_admitted_caller_is_served_the_held_season_rows_after_one_account_check():
    backend = Backend()
    season = {"player": "Nikola Jokic", "season": "2023-24"}
    await backend.call("user-a", "get_season_stats", season)
    held = await backend.call("user-c", "get_season_stats", season)
    assert not held.is_error
    assert backend.paths().count("/api/players/season_stats") == 1
    assert backend.paths().count(PROBE_PATH) == 1


# --- One game's Matchup payload, shared across players, markets and callers (crf04/statsplus-mcp#168) ---

MATCHUP_PATH = "/api/games/matchup"
CADE = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
DUREN = {"game": "DET @ CHA", "date": DATE, "player": "Jalen Duren", "market": "REB"}


def _answer(result) -> tuple:
    return (result.is_error, [block.text for block in result.content], result.structured_content)


async def test_another_player_in_the_same_game_reuses_the_payload_and_answers_as_a_cold_call():
    cold = await Backend().call("user-c", "get_matchup", DUREN)
    backend = Backend()
    await backend.call("user-a", "get_matchup", CADE)

    shared = await backend.call("user-c", "get_matchup", DUREN)

    assert _answer(shared) == _answer(cold)
    assert "Jalen Duren" in shared.content[0].text
    assert backend.paths().count(MATCHUP_PATH) == 1
    assert backend.paths().count(PROBE_PATH) == 1  # C was checked before being served A's fetch
    assert backend.transport.requests[-1].headers["Authorization"] == "Bearer token-user-c"


async def test_a_player_in_another_game_reads_that_games_own_payload():
    brown = {"game": "BOS @ WAS", "date": DATE, "player": "Jaylen Brown"}
    cold = await Backend().call("user-a", "get_matchup", brown)
    backend = Backend()
    await backend.call("user-a", "get_matchup", CADE)

    other = await backend.call("user-a", "get_matchup", brown)

    assert _answer(other) == _answer(cold)
    assert backend.paths().count(MATCHUP_PATH) == 2


async def test_a_waitlisted_caller_is_not_served_a_matchup_payload_another_caller_fetched():
    backend = Backend()
    await backend.call("user-a", "get_matchup", CADE)

    refused = await backend.call("user-b", "get_matchup", DUREN)

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths().count(MATCHUP_PATH) == 1


async def test_a_waitlist_a_tool_answers_around_still_ends_the_accounts_admission():
    """get_on_off answers around its comparison read (crf04/statsplus#229 AC3); the waitlist that read met
    must still stop the cache serving the account."""

    def comparison(request: httpx.Request) -> httpx.Response | None:
        if full_season(request):
            WAITLISTED.add("user-d")
        return gate(request)

    backend = Backend()
    backend.transport.overrides["/on_off"] = comparison
    await backend.call("user-d", "get_matchup", CADE)
    try:
        on_off = await backend.call("user-d", "get_on_off", {"team": "Nuggets", "off": ["Nikola Jokic"]})
        start = len(backend.paths())
        cached = await backend.call("user-d", "get_matchup", CADE)
    finally:
        WAITLISTED.discard("user-d")

    assert not on_off.is_error
    assert (cached.is_error, cached.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths()[start:] == [PROBE_PATH]


async def test_a_publish_whose_sibling_rerun_meets_the_waitlist_does_not_admit_the_account():
    """The Matchup rerun's account check answers 200 just before the injuries rerun meets the waitlist, and
    reaches the memo after it (review round 3 of crf04/statsplus-mcp#195)."""

    from test_reports import publish_args

    backend = Backend()
    backend.transport.overrides["/injuries"] = gate
    await backend.call("user-a", "get_matchup", CADE)
    handle = backend.transport.handle_async_request
    checked = asyncio.Event()

    async def the_check_answers_before_the_waitlist_lands(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/injuries":
            await checked.wait()
            WAITLISTED.add("user-d")
        response = await handle(request)
        if request.url.path == PROBE_PATH:
            checked.set()
            await _until(lambda: waitlisted() is not None)
        return response

    backend.transport.handle_async_request = the_check_answers_before_the_waitlist_lands
    try:
        report = await backend.call("user-d", "publish_report", publish_args("get_injuries", "get_matchup"))
        backend.transport.handle_async_request = handle
        start = len(backend.paths())
        cached = await backend.call("user-d", "get_matchup", CADE)
    finally:
        WAITLISTED.discard("user-d")

    assert (report.is_error, report.content[0].text) == (
        False,
        "The report was not published; nothing was stored.\n"
        "Call c1 (get_injuries) failed when rerun: CourtAI returned an error (403 waitlisted): "
        "The beta is full right now. You're on the waitlist and we'll let you in soon.",
    )
    assert (cached.is_error, cached.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths()[start:] == [PROBE_PATH]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("get_matchup", CADE), ("get_season_stats", {"player": "Nikola Jokic", "season": "2023-24"})],
    ids=["held-answer", "held-season-rows"],
)
async def test_a_held_answer_whose_check_passed_before_the_waitlist_does_not_admit_the_account(
    tool, arguments
):
    """The account check before a held answer answers 200, and the account meets the waitlist before that call
    remembers it (review round 4 of crf04/statsplus-mcp#195)."""

    backend = Backend()
    backend.transport.overrides["/injuries"] = gate
    await backend.call("user-a", tool, arguments)
    handle = backend.transport.handle_async_request
    checked, waitlist_met = asyncio.Event(), asyncio.Event()

    async def the_check_answers_before_the_waitlist_lands(request: httpx.Request) -> httpx.Response:
        response = await handle(request)
        if request.url.path == PROBE_PATH and not checked.is_set():
            checked.set()
            await waitlist_met.wait()
        return response

    backend.transport.handle_async_request = the_check_answers_before_the_waitlist_lands
    late = asyncio.create_task(backend.call("user-d", tool, arguments))
    try:
        await asyncio.wait_for(checked.wait(), 5)
        WAITLISTED.add("user-d")
        refused = await backend.call("user-d", "get_injuries", {"date": DATE})
        waitlist_met.set()
        served = await late
        start = len(backend.paths())
        cached = await backend.call("user-d", tool, arguments)
    finally:
        WAITLISTED.discard("user-d")

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)
    assert served.is_error is False
    assert (cached.is_error, cached.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths()[start:] == [PROBE_PATH]


@pytest.mark.parametrize("code", ["forbidden", "not_author"])
async def test_a_403_other_than_the_waitlist_keeps_the_accounts_admission(code):
    backend = Backend()
    await backend.call("user-a", "get_matchup", CADE)
    backend.transport.overrides["/injuries"] = lambda request: httpx.Response(
        403, json={"error": {"code": code, "message": "No."}}
    )
    refused = await backend.call("user-a", "get_injuries", {"date": DATE})
    start = len(backend.paths())

    cached = await backend.call("user-a", "get_matchup", CADE)

    assert (refused.is_error, refused.content[0].text) == (
        True,
        f"CourtAI returned an error (403 {code}): No.",
    )
    assert not cached.is_error and "Cade Cunningham" in cached.content[0].text
    assert backend.paths()[start:] == []


async def test_an_account_let_in_after_the_waitlist_is_admitted_again():
    backend = Backend()
    await backend.call("user-a", "get_matchup", CADE)
    WAITLISTED.add("user-d")
    try:
        refused = await backend.call("user-d", "get_matchup", CADE)
    finally:
        WAITLISTED.discard("user-d")
    admitted = await backend.call("user-d", "get_matchup", CADE)
    start = len(backend.paths())

    again = await backend.call("user-d", "get_matchup", CADE)

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)
    assert (admitted.is_error, again.is_error) == (False, False)
    assert backend.paths()[start:] == []


def test_a_revocation_dropped_to_bound_the_memo_still_refuses_older_requests():
    memo = AccessMemo(clock=NOW.timestamp)
    began = memo.stamp("user-d")
    with patch("statsplus_mcp.ops.access.MAX_UIDS", 1):
        memo.revoke("user-d")
        memo.revoke("user-e")  # drops user-d's revocation
        memo.grant(began)
        refused = memo.allowed("user-d")
        memo.grant(memo.stamp("user-d"))

    assert (refused, memo.allowed("user-d")) == (False, True)


def _noon_eastern(date: str) -> float:
    return datetime.fromisoformat(f"{date}T12:00:00-04:00").timestamp()


@pytest.mark.parametrize(
    "now_date, held_seconds",
    [(DATE, DEFAULT_TODAY_TTL_SECONDS), ("2026-04-11", PAST_TTL_SECONDS)],
    ids=["today", "past date"],
)
async def test_the_shared_payload_is_held_exactly_as_long_as_an_answer(now_date, held_seconds):
    now = [_noon_eastern(now_date)]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a", "get_matchup", CADE)

    now[0] += held_seconds - 1
    await backend.call("user-a", "get_matchup", DUREN)
    assert backend.paths().count(MATCHUP_PATH) == backend.paths().count("/api/games/slate") == 1

    now[0] += 1
    await backend.call("user-a", "get_matchup", {**DUREN, "market": "PTS"})
    assert backend.paths().count(MATCHUP_PATH) == backend.paths().count("/api/games/slate") == 2


async def test_a_no_date_call_reads_the_next_game_day_slate_apart_from_a_dated_one():
    now = [_noon_eastern(DATE)]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a", "get_matchup", CADE)
    await backend.call("user-a", "get_matchup", {**DUREN, "date": None})
    slates = [
        r.url.params.multi_items() for r in backend.transport.requests if r.url.path == "/api/games/slate"
    ]
    assert slates == [[("date", DATE)], [("fallback", "next_game_day")]]


async def _until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


HELD_READS = {"slate": "/api/games/slate", "matchup": MATCHUP_PATH, "players": "/api/players"}


def _hold_reads_until_both_calls_wait_on_them(backend: Backend, reads=("slate", "matchup")) -> None:
    """Two concurrent calls: each of `reads` answers only once both calls want it."""

    entered = dict.fromkeys(reads, 0)
    for name in entered:
        original = getattr(backend.cache, name)

        async def counted(*args, _name=name, _original=original, **kwargs):
            entered[_name] += 1
            return await _original(*args, **kwargs)

        setattr(backend.cache, name, counted)
    handle = backend.transport.handle_async_request

    async def held(request: httpx.Request) -> httpx.Response:
        for name in reads:
            if request.url.path == HELD_READS[name]:
                await _until(lambda name=name: entered[name] == 2)
        return await handle(request)

    backend.transport.handle_async_request = held


async def test_concurrent_calls_for_one_game_share_one_slate_and_one_matchup_read():
    cold = await Backend().call("user-c", "get_matchup", DUREN)
    backend = Backend()
    _hold_reads_until_both_calls_wait_on_them(backend)

    _, shared = await asyncio.gather(
        backend.call("user-a", "get_matchup", CADE), backend.call("user-c", "get_matchup", DUREN)
    )

    assert _answer(shared) == _answer(cold)
    assert backend.paths().count("/api/games/slate") == 1
    assert backend.paths().count(MATCHUP_PATH) == 1


async def test_a_caller_waiting_on_a_refused_read_reads_the_payload_with_its_own_token():
    backend = Backend()
    arrived: list[str] = []
    original = backend.cache.matchup

    async def b_reads_first(api, *args, **kwargs):
        if caller_uid() == "user-c":
            await _until(lambda: MATCHUP_PATH in arrived)
        return await original(api, *args, **kwargs)

    backend.cache.matchup = b_reads_first
    handle = backend.transport.handle_async_request
    c_waiting = [False]

    async def held(request: httpx.Request) -> httpx.Response:
        arrived.append(request.url.path)
        if request.url.path == MATCHUP_PATH and request.headers["Authorization"] == "Bearer token-user-b":
            await _until(lambda: backend.cache._fetches and c_waiting[0])
        return await handle(request)

    backend.transport.handle_async_request = held
    wait = asyncio.wait

    async def noting_waits(*args, **kwargs):
        if caller_uid() == "user-c":
            c_waiting[0] = True
        return await wait(*args, **kwargs)

    refused, served = None, None
    with patch("statsplus_mcp.ops.cache.asyncio.wait", noting_waits):
        refused, served = await asyncio.gather(
            backend.call("user-b", "get_matchup", CADE), backend.call("user-c", "get_matchup", DUREN)
        )

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)
    assert not served.is_error and "Jalen Duren" in served.content[0].text
    assert [r.headers["Authorization"] for r in backend.transport.requests if r.url.path == MATCHUP_PATH] == [
        "Bearer token-user-b",
        "Bearer token-user-c",
    ]


async def test_a_game_resolved_before_reads_its_matchup_beside_the_slate():
    cold = await Backend().call("user-a", "get_matchup", DUREN)
    now = [_noon_eastern(DATE)]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a", "get_matchup", CADE)
    now[0] += DEFAULT_TODAY_TTL_SECONDS  # both reads expired; the game id is still known
    arrived: list[str] = []
    handle = backend.transport.handle_async_request

    async def slate_waits_for_the_matchup_read(request: httpx.Request) -> httpx.Response:
        arrived.append(request.url.path)
        if request.url.path == "/api/games/slate":
            await _until(lambda: MATCHUP_PATH in arrived)
        return await handle(request)

    backend.transport.handle_async_request = slate_waits_for_the_matchup_read

    both = await backend.call("user-a", "get_matchup", DUREN)

    assert _answer(both) == _answer(cold)
    assert sorted(p for p in arrived if p != "/api/usage/mcp-tool-calls") == [
        MATCHUP_PATH,
        "/api/games/seasons",
        "/api/games/slate",
    ]


async def test_a_wrong_guess_is_dropped_for_the_game_the_slate_names():
    cold = await Backend().call("user-a", "get_matchup", CADE)
    backend = Backend()
    backend.cache.remember_game_id(DATE, None, "DET @ CHA", "0022501152")  # BOS @ WAS

    answer = await backend.call("user-a", "get_matchup", CADE)

    assert _answer(answer) == _answer(cold)
    assert [r.url.params["game_id"] for r in backend.transport.requests if r.url.path == MATCHUP_PATH][
        -1
    ] == ("0022501151")


async def test_unscheduled_matchups_from_two_callers_read_the_player_list_once():
    cade = {"player": "Cade Cunningham", "opponent": "CHA"}
    cold = await Backend().call("user-c", "get_matchup", {**cade, "market": "PTS"})
    backend = Backend()
    await backend.call("user-a", "get_matchup", cade)

    shared = await backend.call("user-c", "get_matchup", {**cade, "market": "PTS"})

    assert _answer(shared) == _answer(cold)
    assert backend.paths().count("/api/players") == 1


# --- A shared read a waitlisted caller would be refused, and an answer's age (review of crf04/statsplus-mcp#172) ---

REFUSED_ELSEWHERE = pytest.mark.parametrize(
    "read, warm, refused",
    [
        (
            "players",
            {"player": "Cade Cunningham", "opponent": "CHA"},
            {"player": "Nonesuch Xyz", "opponent": "CHA"},
        ),
        ("slate", {**CADE, "season": "2025-26"}, {"game": "Nonesuch Xyz", "date": DATE, "season": "2025-26"}),
    ],
    ids=["player list", "selected-season slate"],
)


@REFUSED_ELSEWHERE
async def test_a_waitlisted_caller_is_refused_an_early_answer_from_a_read_another_caller_made(
    read, warm, refused
):
    cold = await Backend().call("user-b", "get_matchup", refused)
    backend = Backend()
    await backend.call("user-a", "get_matchup", warm)

    warmed = await backend.call("user-b", "get_matchup", refused)

    assert _answer(warmed) == _answer(cold)
    assert (warmed.is_error, warmed.content[0].text) == (True, WAIT_TEXT)


@REFUSED_ELSEWHERE
async def test_a_waitlisted_caller_waiting_on_another_callers_read_is_refused(read, warm, refused):
    backend = Backend()
    _hold_reads_until_both_calls_wait_on_them(backend, (read,))
    leads = asyncio.create_task(backend.call("user-a", "get_matchup", warm))
    await _until(lambda: backend.cache._fetches)

    follows = await backend.call("user-b", "get_matchup", refused)

    assert not (await leads).is_error
    assert (follows.is_error, follows.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths().count(HELD_READS[read]) == 1


@pytest.mark.parametrize(
    "path, season_key",
    [("/games/slate", "slate"), ("/games/matchup", "matchup")],
)
async def test_a_chosen_season_is_never_answered_from_the_default_seasons_read(path, season_key):
    """The backend refuses 2026-27 here; another caller's default-season read must not answer for it."""

    def unoffered(request: httpx.Request) -> httpx.Response | None:
        if request.url.params.get("season") != "2026-27":
            return gate(request)
        details = {"selected_season": "2026-27", "published_season": "2025-26"}
        return httpx.Response(
            503, json={"error": {"code": "season_unavailable", "message": "Refused.", "details": details}}
        )

    chosen = {**DUREN, "season": "2026-27"}
    cold_backend = Backend()
    cold_backend.transport.overrides[path] = unoffered
    cold = await cold_backend.call("user-a", "get_matchup", chosen)
    backend = Backend()
    backend.transport.overrides[path] = unoffered
    await backend.call("user-a", "get_matchup", CADE)

    answer = await backend.call("user-a", "get_matchup", chosen)

    assert _answer(answer) == _answer(cold)
    assert answer.is_error and answer.content[0].text.startswith("Season 2026-27 is not available")


@pytest.mark.parametrize(
    "now_date, held_seconds",
    [(DATE, DEFAULT_TODAY_TTL_SECONDS), ("2026-04-11", PAST_TTL_SECONDS)],
    ids=["today", "past date"],
)
async def test_an_answer_built_from_a_payload_near_its_expiry_is_not_served_after_it(now_date, held_seconds):
    now = [_noon_eastern(now_date)]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a", "get_matchup", CADE)
    now[0] += held_seconds - 1
    built = await backend.call("user-a", "get_matchup", DUREN)

    now[0] += 1
    backend.transport.provenance = "fresh"
    after = await backend.call("user-a", "get_matchup", DUREN)

    cold_backend = Backend(clock=lambda: now[0])
    cold_backend.transport.provenance = "fresh"
    cold = await cold_backend.call("user-a", "get_matchup", DUREN)
    assert _answer(after) == _answer(cold) != _answer(built)


async def test_an_answer_read_beside_the_slate_expires_with_the_earlier_matchup_payload():
    now = [_noon_eastern(DATE)]
    backend = Backend(clock=lambda: now[0])
    await backend.call("user-a", "get_matchup", CADE)
    now[0] += DEFAULT_TODAY_TTL_SECONDS  # both reads expired; the game id is still known
    handle = backend.transport.handle_async_request

    async def slate_answers_half_a_ttl_after_the_matchup(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/games/slate":
            await _until(
                lambda: any(
                    key[0] == "/games/matchup" and entry.expires_at > now[0]
                    for key, entry in backend.cache._payloads.items()
                )
            )
            now[0] += DEFAULT_TODAY_TTL_SECONDS / 2
        return await handle(request)

    backend.transport.handle_async_request = slate_answers_half_a_ttl_after_the_matchup
    await backend.call("user-a", "get_matchup", DUREN)
    backend.transport.handle_async_request = handle

    now[0] += DEFAULT_TODAY_TTL_SECONDS / 2
    await backend.call("user-a", "get_matchup", DUREN)

    assert backend.paths().count(MATCHUP_PATH) == 3


async def test_a_board_read_vouches_for_its_caller_so_their_next_page_is_not_probed():
    backend = Backend()
    backend.transport.overrides["/games/board"] = lambda request: (
        gate(request) or httpx.Response(200, json=load("board-2026-10-29.json"))
    )
    first = await backend.call("user-a", "get_board", {"date": "2026-10-29"})
    again = await backend.call("user-a", "get_board", {"date": "2026-10-29"})

    assert not first.is_error and not again.is_error
    assert backend.paths().count("/api/games/board") == 1  # the second call was a cache hit
    assert PROBE_PATH not in backend.paths()  # A's own /games/board read vouched for A


async def test_a_waitlisted_caller_is_not_served_a_board_another_caller_warmed_by_index_or_cursor():
    from test_board import CURSOR, closing, full_slate

    backend = Backend()
    bodies = {None: load("board-2026-10-29.json"), "PTS": full_slate()}
    backend.transport.overrides["/games/board"] = lambda request: (
        gate(request) or httpx.Response(200, json=bodies[request.url.params.get("market")])
    )
    index = await backend.call("user-a", "get_board", {"date": "2026-10-29"})
    first = await backend.call("user-a", "get_board", {"date": "2026-10-29", "market": "PTS"})
    assert not index.is_error and not first.is_error
    cursor = CURSOR.search(closing(first)).group(1)
    reads = backend.paths().count("/api/games/board")

    for arguments in ({"date": "2026-10-29"}, {"cursor": cursor}):
        refused = await backend.call("user-b", "get_board", arguments)
        assert refused.is_error
        assert refused.content[0].text == WAIT_TEXT
    assert backend.paths().count("/api/games/board") == reads  # nothing was fetched for B


# --- query_game_logs checks names against the shared /players read (crf04/statsplus#584) ---

THREE = {"players": ["Cade Cunningham", "Jalen Duren", "Jalen Brunsen"], "date": DATE}
ONE = {"player": "Jalen Duren", "date": DATE}


async def test_game_log_calls_read_the_player_list_once_within_the_hold():
    cold_three, cold_one = (
        await Backend().call("user-a", "query_game_logs", THREE),
        await Backend().call("user-a", "query_game_logs", ONE),
    )
    backend = Backend()

    three = await backend.call("user-a", "query_game_logs", THREE)
    one = await backend.call("user-c", "query_game_logs", ONE)

    assert (_answer(three), _answer(one)) == (_answer(cold_three), _answer(cold_one))
    assert backend.paths().count("/api/players") == 1


async def test_a_waitlisted_caller_is_refused_game_logs_named_from_another_callers_player_list():
    backend = Backend()
    await backend.call("user-a", "query_game_logs", ONE)

    refused = await backend.call("user-b", "query_game_logs", ONE)

    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths().count("/api/players") == 1
