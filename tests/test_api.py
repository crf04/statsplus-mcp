from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, StaticTokens, make_api
from statsplus_mcp.api import (
    ALLOWED_PATHS,
    APIError,
    ConfigurationError,
    EndpointNotAllowed,
    Settings,
    StatsPlusAPI,
    api_root,
)

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "path",
    [
        "/games/matchup/selection",
        "/user/targets",
        "/user/targets/7/backtest",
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


async def test_allowlist_is_exactly_the_five_read_endpoints():
    assert ALLOWED_PATHS == {
        "/games/slate",
        "/games/matchup",
        "/games/game_logs",
        "/players",
        "/user/targets/resolve",
    }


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


def test_settings_read_the_date_to_switch(monkeypatch):
    monkeypatch.setenv("STATSPLUS_API_BASE_URL", "https://x.test")
    monkeypatch.delenv("STATSPLUS_GAME_LOGS_DATE_TO", raising=False)
    assert Settings.from_env().send_date_to is False
    monkeypatch.setenv("STATSPLUS_GAME_LOGS_DATE_TO", "1")
    assert Settings.from_env().send_date_to is True
