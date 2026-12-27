from __future__ import annotations

import asyncio
import contextlib

import httpx
import pytest

from fixture_api import FixtureTransport, StaticTokens, make_api
from statsplus_mcp.api import (
    ALLOWED_ENDPOINTS,
    GATED_ENDPOINTS,
    APIError,
    ConfigurationError,
    EndpointNotAllowed,
    Settings,
    StatsPlusAPI,
    api_root,
)
from statsplus_mcp.auth_local import FirebaseTokenProvider

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "path",
    [
        "/games/matchup/selection",
        "/user/targets/7",
        "/user/targets/07/backtest",
        "/user/targets/-7/backtest",
        "/user/targets/7/backtest/../../preview",
        "/user/targets/abc/backtest",
        "/user/targets/backtests/7",
        "/data/refresh",
        "/players/fetch",
        "/teams/stats",
        "/dfs/board",
        "/nl-query",
        "/games/slate/../../data/refresh",
        "games/slate",
        "/games/slate?date=2026-04-10",
    ],
)
async def test_allowlist_refuses_other_paths_before_any_request(path):
    transport = FixtureTransport()
    api = make_api(transport)
    with pytest.raises(EndpointNotAllowed):
        await api.get(path)
    assert transport.requests == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/games/slate"),
        ("GET", "/games/matchup"),
        ("GET", "/games/game_logs"),
        ("GET", "/games/rotation"),
        ("GET", "/matchups/unscheduled"),
        ("GET", "/players"),
        ("GET", "/user/targets/resolve"),
        ("GET", "/user/targets/backtests"),
        ("GET", "/user/targets/7/backtest"),
        ("GET", "/user/targets"),
        ("PATCH", "/user/targets/7"),
        ("DELETE", "/user/targets/7"),
        ("GET", "/teams/OKC/season-minutes"),
        ("GET", "/user/profile"),
        ("POST", "/user/targets/preview"),
        ("POST", "/user/targets"),
        ("POST", "/user/saved-filter-sets"),
        ("POST", "/user/reports"),
        ("POST", "/usage/mcp-tool-calls"),
    ],
)
async def test_each_allowlisted_endpoint_reaches_the_backend_with_its_method(method, path):
    transport = FixtureTransport()
    api = make_api(transport)
    # The fixture may refuse a parameterless request (400/404); reaching it is what is under test.
    with contextlib.suppress(APIError):
        params = [("game_id", "0022501151")] if path == "/games/matchup" else []
        await api._request(method, path, params=params, body={} if method in ("POST", "PATCH") else None)
    sent = [*transport.requests, *transport.usage_requests]  # usage events are recorded apart
    assert [(r.method, r.url.path) for r in sent] == [(method, f"/api{path}")]


@pytest.mark.parametrize(
    "path",
    [
        "/user/targets/",
        "/user/targets/7",
        "/user/targets/7/backtest",
        "/user/saved-filter-sets/",
        "/user/saved-filter-sets/7",
        "/user/reports/",
        "/user/reports/k3x9q2mtzr",
        "/reports/k3x9q2mtzr",
        "/admin/reports/k3x9q2mtzr/takedown",
        "/user/targets/preview/",
        "/user/targets/resolve",
        "/games/slate",
        "/players",
        "/teams/OKC/season-minutes",
        "/data/refresh",
        "/user/targets/../targets",
    ],
)
async def test_allowlist_refuses_any_other_post_before_any_request(path):
    transport = FixtureTransport()
    api = make_api(transport)
    with pytest.raises(EndpointNotAllowed):
        await api.post(path, {"opponent": "OKC"})
    assert transport.requests == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/user/targets/preview"),
        ("PUT", "/user/targets/preview"),
        ("DELETE", "/user/targets/preview"),
        ("GET", "/teams/okc/season-minutes"),
        ("GET", "/teams/OKC/season-minutes/../../data/refresh"),
        ("GET", "/teams/OKCX/season-minutes"),
        ("GET", "/teams/<tricode>/season-minutes"),
        ("GET", "/user/targets/<id>/backtest"),
        ("POST", "/user/targets/7/backtest"),
        ("POST", "/user/targets/backtests"),
        ("DELETE", "/user/targets/7/backtest"),
        ("DELETE", "/games/slate"),
        ("POST", "/games/rotation"),
        ("GET", "/games/rotation/summary"),
    ],
)
async def test_allowlist_checks_the_method_with_the_path(method, path):
    transport = FixtureTransport()
    api = make_api(transport)
    with pytest.raises(EndpointNotAllowed):
        await api._request(method, path)
    assert transport.requests == []


def test_the_allowlisted_posts_are_the_preview_the_three_creates_the_watchlist_and_the_usage_event():
    posts = {path for method, path in ALLOWED_ENDPOINTS if method == "POST"}
    gated_posts = {path for method, path in GATED_ENDPOINTS if method == "POST"}

    assert posts == {
        "/user/targets/preview",
        "/user/targets",
        "/user/saved-filter-sets",
        "/user/reports",
        "/user/watchlist",
        "/user/watchlist/remove",
        "/user/changes",
        "/usage/mcp-tool-calls",
    }
    assert gated_posts == posts - {"/usage/mcp-tool-calls"}


def test_the_only_edit_and_delete_are_one_saved_target_and_nothing_is_put():
    # crf04/statsplus#600: update_target and delete_target, behind the same gate as every other user route.
    edits = {(method, path) for method, path in ALLOWED_ENDPOINTS if method not in ("GET", "POST")}

    assert edits == {("PATCH", "/user/targets/<id>"), ("DELETE", "/user/targets/<id>")}
    assert edits <= GATED_ENDPOINTS
    assert ("GET", "/user/targets") in GATED_ENDPOINTS


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "path",
    [
        "/user/targets",
        "/user/targets/",
        "/user/targets/resolve",
        "/user/targets/backtests",
        "/user/targets/preview",
        "/user/targets/7/backtest",
        "/user/targets/07",
        "/user/targets/0",
        "/user/targets/-7",
        "/user/targets/7/",
        "/user/targets/7/../resolve",
        "/user/targets/<id>",
        "/user/saved-filter-sets",
        "/user/saved-filter-sets/7",
        "/user/reports",
        "/user/reports/k3x9q2mtzr",
        "/user/watchlist",
        "/user/profile",
    ],
)
async def test_no_other_user_route_can_be_edited_or_deleted(method, path):
    transport = FixtureTransport()
    api = make_api(transport)
    with pytest.raises(EndpointNotAllowed):
        await api._request(method, path, body={"name": "x"})
    assert transport.requests == []


async def test_a_saved_target_can_be_put_by_no_method_but_patch_and_delete():
    transport = FixtureTransport()
    api = make_api(transport)
    for method in ("PUT", "POST", "GET"):
        with pytest.raises(EndpointNotAllowed):
            await api._request(method, "/user/targets/7", body={"note": "x"})
    assert transport.requests == []


async def test_the_edit_and_delete_take_an_integer_target_id_only():
    transport = FixtureTransport()
    api = make_api(transport)
    await api.update_target(7, {"note": "Rim"})
    await api.delete_target(8)
    for bad in ("7", "resolve", "../resolve", True, 7.0, 0, -7):
        with pytest.raises(EndpointNotAllowed):
            await api.update_target(bad, {"note": "Rim"})  # type: ignore[arg-type]
        with pytest.raises(EndpointNotAllowed):
            await api.delete_target(bad)  # type: ignore[arg-type]
    assert [(r.method, str(r.url), r.content) for r in transport.requests] == [
        ("PATCH", "https://statsplus.test/api/user/targets/7", b'{"note":"Rim"}'),
        ("DELETE", "https://statsplus.test/api/user/targets/8", b""),
    ]


async def test_the_creates_send_their_json_bodies_with_the_bearer_token():
    transport = FixtureTransport()
    api = make_api(transport)
    with contextlib.suppress(APIError):  # the fixture backend has no create routes; reaching it is under test
        await api.create_target({"opponent": "OKC", "qualifiers": []})
    with contextlib.suppress(APIError):
        await api.create_saved_filter_set("Brunson vs rim D", "player_name=Jalen+Brunson")
    with contextlib.suppress(APIError):
        await api.create_report(
            {"report": {"title": "Slate"}, "calls": [], "cards": {}, "show_author": False}
        )
    assert [(r.method, str(r.url), r.headers["Authorization"], r.content) for r in transport.requests] == [
        (
            "POST",
            "https://statsplus.test/api/user/targets",
            "Bearer test-id-token",
            b'{"opponent":"OKC","qualifiers":[]}',
        ),
        (
            "POST",
            "https://statsplus.test/api/user/saved-filter-sets",
            "Bearer test-id-token",
            b'{"name":"Brunson vs rim D","query_string":"player_name=Jalen+Brunson"}',
        ),
        (
            "POST",
            "https://statsplus.test/api/user/reports",
            "Bearer test-id-token",
            b'{"report":{"title":"Slate"},"calls":[],"cards":{},"show_author":false}',
        ),
    ]


async def test_the_preview_post_sends_its_json_body_with_the_bearer_token():
    transport = FixtureTransport()
    api = make_api(transport)
    await api.target_preview({"opponent": "OKC", "qualifiers": []})
    request = transport.requests[0]
    assert (request.method, str(request.url)) == ("POST", "https://statsplus.test/api/user/targets/preview")
    assert request.headers["Authorization"] == "Bearer test-id-token"
    assert transport.preview_bodies() == [{"opponent": "OKC", "qualifiers": []}]


async def test_the_backtest_reads_take_an_integer_target_id_only():
    transport = FixtureTransport()
    api = make_api(transport)
    await api.target_backtests()
    await api.target_backtest(8)
    for bad in ("8", "../resolve", True, 8.0):
        with pytest.raises(EndpointNotAllowed):
            await api.target_backtest(bad)  # type: ignore[arg-type]
    assert [str(r.url) for r in transport.requests] == [
        "https://statsplus.test/api/user/targets/backtests",
        "https://statsplus.test/api/user/targets/8/backtest",
    ]


async def test_allowlisted_calls_send_the_bearer_token_under_api():
    transport = FixtureTransport()
    api = make_api(transport)
    await api.slate("2026-04-10")
    await api.players()
    request = transport.requests[0]
    assert str(request.url) == "https://statsplus.test/api/games/slate?date=2026-04-10"
    assert request.headers["Authorization"] == "Bearer test-id-token"
    assert transport.paths() == ["/api/games/slate", "/api/players"]


async def test_a_401_refreshes_the_token_once():
    calls = {"n": 0}

    def unauthorized_once(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401, json={"error": {"code": "invalid_token", "message": "expired"}})
        return None

    tokens = StaticTokens()
    api = StatsPlusAPI(
        Settings(base_url="https://statsplus.test"),
        tokens,
        transport=FixtureTransport({"/players": unauthorized_once}),
    )
    assert await api.players()
    assert tokens.invalidated == 1


async def test_parallel_401s_share_one_token_exchange():
    exchanges: list[str] = []

    def google(request: httpx.Request) -> httpx.Response:
        exchanges.append("x")
        return httpx.Response(200, json={"id_token": f"id-{len(exchanges)}", "expires_in": "3600"})

    def refuse_the_first_token(request: httpx.Request) -> httpx.Response | None:
        if request.headers["Authorization"] == "Bearer id-1":
            return httpx.Response(401, json={"error": {"code": "invalid_token", "message": "expired"}})
        return httpx.Response(200, json=[])

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0)  # let the parallel requests interleave
            return refuse_the_first_token(request)

    tokens = FirebaseTokenProvider(
        "web-key", "refresh-1", client=httpx.AsyncClient(transport=httpx.MockTransport(google))
    )
    api = StatsPlusAPI(Settings(base_url="https://statsplus.test"), tokens, transport=Transport())
    assert await asyncio.gather(*(api.players() for _ in range(5))) == [[]] * 5
    assert len(exchanges) == 2  # the first token, then exactly one refresh


async def test_a_non_json_success_is_an_api_error():
    transport = FixtureTransport({"/games/slate": lambda r: httpx.Response(200, text="<html>proxy</html>")})
    with pytest.raises(APIError) as caught:
        await make_api(transport).slate("2026-04-10")
    assert (caught.value.status, caught.value.code) == (200, "invalid_response")


async def test_backend_errors_keep_the_documented_code():
    transport = FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(
                400, json={"error": {"code": "invalid_input", "message": "Bad"}}
            )
        }
    )
    with pytest.raises(APIError) as caught:
        await make_api(transport).slate("2026-13-40")
    assert (caught.value.status, caught.value.code, caught.value.message) == (400, "invalid_input", "Bad")


def test_api_root_normalizes_the_base_url():
    assert api_root("https://x.test") == "https://x.test/api"
    assert api_root("https://x.test/api/") == "https://x.test/api"
    with pytest.raises(ConfigurationError):
        api_root("  ")


def test_settings_read_the_date_to_and_sheet_filter_switches(monkeypatch):
    monkeypatch.setenv("STATSPLUS_API_BASE_URL", "https://x.test")
    monkeypatch.delenv("STATSPLUS_GAME_LOGS_DATE_TO", raising=False)
    monkeypatch.delenv("STATSPLUS_SHEET_FILTERS", raising=False)
    assert Settings.from_env().send_date_to is False
    assert Settings.from_env().sheet_filters is False  # off by default until statsplus-backend#308 deploys
    monkeypatch.setenv("STATSPLUS_GAME_LOGS_DATE_TO", "1")
    monkeypatch.setenv("STATSPLUS_SHEET_FILTERS", "1")
    assert Settings.from_env().send_date_to is True
    assert Settings.from_env().sheet_filters is True
