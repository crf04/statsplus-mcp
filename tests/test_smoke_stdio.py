"""Start the server as a subprocess and talk to it over real stdio."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from conftest import APPS

pytestmark = pytest.mark.anyio

HERE = Path(__file__).parent

APP_MIME_TYPE = "text/html;profile=mcp-app"
CARD_TOOLS = {
    "get_slate": ("ui://statsplus/slate.html", {"date": "2026-04-10"}),
    "get_rotation": ("ui://statsplus/rotation.html", {"game": "DET @ CHA", "date": "2026-04-10"}),
    "get_matchup": (
        "ui://statsplus/matchup.html",
        {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"},
    ),
    "query_game_logs": (
        "ui://statsplus/game-logs.html",
        {
            "player": "Cade Cunningham",
            "date": "2026-04-10",
            "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}],
        },
    ),
    "get_minutes": ("ui://statsplus/minutes.html", {}),
    "get_targets": ("ui://statsplus/targets.html", {"date": "2026-04-10"}),
    "backtest_draft_target": (
        "ui://statsplus/backtest.html",
        {
            "opponent": "OKC",
            "qualifiers": [
                {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
            ],
        },
    ),
}
# The cards whose per-game record is card-only `_meta` (crf04/statsplus#154), and the cards that declare
# the Google Fonts origins their Barlow faces load from: the record cards' tricodes, and the Game-log
# card's text (crf04/statsplus#384).
RECORD_CARDS = {"get_targets", "backtest_draft_target"}
FONT_CARDS = {*RECORD_CARDS, "query_game_logs"}
FONT_ORIGINS = {"resourceDomains": ["https://fonts.googleapis.com", "https://fonts.gstatic.com"]}


def params() -> StdioServerParameters:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(HERE.parent / "src"), str(HERE)])}
    for name in ("STATSPLUS_FIREBASE_REFRESH_TOKEN", "STATSPLUS_FIREBASE_API_KEY", "STATSPLUS_API_BASE_URL"):
        env.pop(name, None)
    return StdioServerParameters(command=sys.executable, args=[str(HERE / "smoke_server.py")], env=env)


@pytest.mark.parametrize("apps", [True, False])
async def test_stdio_lists_tools_and_resource_and_calls_a_tool(apps):
    async with Client(params(), extensions=[APPS] if apps else None) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {
            "get_slate",
            "get_matchup",
            "query_game_logs",
            "get_targets",
            "backtest_draft_target",
            "get_injuries",
            "get_on_off",
            "get_injury_scenarios",
            "get_rotation",
            "get_season_stats",
            "get_board",
            "get_bet_links",
            "get_defense_ranks",
            "get_position_defense",
            "get_spot",
            "get_minutes",
            "get_watchlist",
            "watch_players",
            "unwatch_players",
            "get_changes",
            "save_target",
            "save_filter_set",
            "publish_report",
            "update_target",
            "delete_target",
        }

        resources = {str(r.uri) for r in (await client.list_resources()).resources}
        assert "statsplus://vocabulary" in resources
        vocabulary = (await client.read_resource("statsplus://vocabulary")).contents[0]
        assert "30 = allows the most" in vocabulary.text

        result = await client.call_tool(
            "get_matchup", {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
        )
        assert not result.is_error
        assert "Play type: PnR ball handler" in result.content[0].text
        assert (result.structured_content is not None) == apps


@pytest.fixture(scope="module")
def apps_listing():
    """One fresh server, listed and read once for the card-shape tests below.

    Those tests only list tools and read card resources: they call no tool, so the server's
    per-uid limiter and Slate/Matchup cache are never touched and nothing can leak between them.
    Every test that calls a tool starts its own server.
    """

    async def collect():
        async with Client(params(), extensions=[APPS]) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            listed = {str(r.uri): r for r in (await client.list_resources()).resources}
            contents = {}
            for uri, _ in CARD_TOOLS.values():
                contents[uri] = (await client.read_resource(uri)).contents[0]
            return tools, listed, contents

    return anyio.run(collect, backend="asyncio")


@pytest.mark.parametrize("name", list(CARD_TOOLS))
def test_card_tool_carries_a_ui_resource_uri(name, apps_listing):
    uri, _ = CARD_TOOLS[name]
    tools, _, _ = apps_listing
    assert tools[name].meta["ui"]["resourceUri"] == uri


@pytest.mark.parametrize("name", list(CARD_TOOLS))
def test_card_resource_is_mcp_app_html_with_identical_meta_on_list_and_read(name, apps_listing):
    uri, _ = CARD_TOOLS[name]
    _, listed, contents = apps_listing
    assert uri in listed
    content = contents[uri]
    assert content.mime_type == APP_MIME_TYPE
    assert listed[uri].meta == content.meta
    assert content.meta["ui"]["prefersBorder"] is True
    assert "<title>" in content.text and "/*SHARED_CSS*/" not in content.text
    # The bridge (ui/initialize handshake, size-changed reporting) must be inlined too,
    # not just the shared CSS: a card missing it never completes the host handshake.
    assert "/*BRIDGE_JS*/" not in content.text
    assert "ui/initialize" in content.text
    assert "/*RECORD_JS*/" not in content.text and "/*RECORD_CSS*/" not in content.text
    # Only the record cards and the Game-log card load a web font, and they declare where it comes from.
    assert content.meta["ui"].get("csp") == (FONT_ORIGINS if name in FONT_CARDS else None)
    assert ("fonts.googleapis.com" in content.text) == (name in FONT_CARDS)


@pytest.mark.parametrize("apps", [True, False])
@pytest.mark.parametrize("name", list(CARD_TOOLS))
async def test_card_tool_sends_structured_content_only_to_an_apps_client(name, apps):
    _, arguments = CARD_TOOLS[name]
    async with Client(params(), extensions=[APPS] if apps else None) as client:
        result = await client.call_tool(name, arguments)
        assert not result.is_error
        assert (result.structured_content is not None) == apps
        # The per-game record reaches only a client that can draw the card.
        has_record = bool(result.meta and "courtai/record" in result.meta)
        assert has_record == (apps and name in RECORD_CARDS)


async def test_the_real_entry_point_starts_without_credentials_and_says_what_is_missing():
    base = params()
    real = StdioServerParameters(command=sys.executable, args=["-m", "statsplus_mcp"], env=base.env)
    async with Client(real) as client:
        assert len((await client.list_tools()).tools) == 25
        result = await client.call_tool("get_slate", {"date": "2026-04-10"})
        assert result.is_error
        assert "STATSPLUS_FIREBASE_REFRESH_TOKEN" in result.content[0].text
