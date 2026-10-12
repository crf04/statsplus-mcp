"""get_matchup(market=...): with a player, the text states only that market while the card keeps every
market and opens on the asked one; otherwise unchanged (crf04/statsplus#143, decision 14)."""

from __future__ import annotations

import pytest
from mcp import Client

from conftest import APPS
from fixture_api import NOW
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}


def _stated(data):
    """The structured data the text promises to state: the asked market only (the card has the rest)."""

    asked = data.get("asked_market")
    return {**data, "markets": [m for m in data["markets"] if not asked or m["market"] == asked]}


async def _result(call, arguments):
    result = await call("get_matchup", arguments)
    assert not result.is_error, result.content[0].text
    return result.structured_content, result.content[0].text


async def test_a_market_states_only_that_markets_block_and_keeps_the_header(call):
    data, text = await _result(call, {**GAME, "market": "REB"})
    assert data["asked_market"] == "REB"
    assert [m["market"] for m in data["markets"]][:3] == ["PTS", "REB", "AST"]  # the card keeps every market
    assert "Asked market: REB. The card carries every market; only REB is stated here." in text
    assert "\nREB: Season " in text
    assert "\nPTS: Season " not in text
    assert "  PTS " not in text
    assert "Minutes, last 10 games, oldest first:" in text
    assert "His Diet by Base" in text
    assert [b["base"] for b in data["diet"]] == ["Shot types", "Shot zones", "Play types", "Assist locations"]
    assert missing_from_text(_stated(data), text) == []


async def test_a_market_the_player_has_no_score_for_says_so(call):
    data, text = await _result(call, {**GAME, "market": "FG2A"})
    assert "Limit: Cade Cunningham has no FG2A score in this Matchup." in text
    assert "\nPTS: Season " not in text
    assert missing_from_text(_stated(data), text) == []


async def test_without_a_market_every_market_is_returned_as_before(call):
    data, _ = await _result(call, GAME)
    assert [m["market"] for m in data["markets"]][:3] == ["PTS", "REB", "AST"]
    assert len(data["markets"]) > 3


async def test_the_unscheduled_matchup_takes_a_market_too(call):
    data, text = await _result(call, {"player": "Cade Cunningham", "opponent": "Charlotte", "market": "AST"})
    assert data["asked_market"] == "AST"
    assert "\nAST: Season " in text and "\nPTS: Season " not in text


async def test_the_team_view_ignores_the_market(call):
    args = {"game": "DET @ CHA", "date": "2026-04-10"}
    plain, plain_text = await _result(call, args)
    asked, asked_text = await _result(call, {**args, "market": "REB"})
    assert asked == plain and asked_text == plain_text


async def test_a_cached_all_markets_answer_is_not_served_for_a_market_call(server_for, transport):
    cache = SharedCache(clock=NOW.timestamp)
    async with Client(server_for(transport, cache=cache), extensions=[APPS]) as client:
        full = await client.call_tool("get_matchup", GAME)
        one = await client.call_tool("get_matchup", {**GAME, "market": "REB"})
        again = await client.call_tool("get_matchup", {**GAME, "market": "REB"})
    assert "asked_market" not in full.structured_content
    assert one.structured_content["asked_market"] == "REB"
    assert "\nPTS: Season " not in one.content[0].text
    assert again.structured_content == one.structured_content


async def test_an_unknown_market_is_refused(call):
    result = await call("get_matchup", {**GAME, "market": "BLOCKS"})
    assert result.is_error
