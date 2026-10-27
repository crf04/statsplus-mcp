"""query_game_logs' NBA.com tracking stats: rebound chances and potential assists (crf04/statsplus#349)."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
# Newest first, as the backend sends them: 10, 7 and 0 are real values, the last two games are not tracked yet.
REB_CHANCES = [10, 7, 0, None, None]
POTENTIAL_AST = [14, None, 9, 3, None]


def tracked() -> FixtureTransport:
    body = load("game-logs-cade-cunningham.json")
    rows = [
        {**row, "REB_CHANCES": rc, "OREB_CHANCES": None, "DREB_CHANCES": None, "POTENTIAL_AST": pa}
        for row, rc, pa in zip(body["game_logs"], REB_CHANCES, POTENTIAL_AST, strict=False)
    ]
    body = {**body, "game_logs": rows, "averages": [], "season_averages": []}
    return FixtureTransport({"/games/game_logs": lambda request: httpx.Response(200, json=body)})


def text_of(result) -> str:
    return result.content[0].text


async def test_tracking_stats_are_returned_per_game_and_null_is_not_zero(call):
    result = await call("query_game_logs", {**PLAYER, "market": "POTENTIAL_AST"}, via=tracked())
    data = result.structured_content
    assert data["markets"][0] == "POTENTIAL_AST"
    assert [g["POTENTIAL_AST"] for g in data["games"]] == [None, 3, 9, None, 14]  # oldest first
    assert missing_from_text(data, text_of(result)) == []

    result = await call("query_game_logs", {**PLAYER, "market": "REB_CHANCES"}, via=tracked())
    # A real zero stays 0; the two games without tracking stay null (never 0).
    assert [g["REB_CHANCES"] for g in result.structured_content["games"]] == [None, None, 0, 7, 10]


async def test_games_without_tracking_are_not_counted_under_the_line(call):
    result = await call("query_game_logs", {**PLAYER, "market": "REB_CHANCES", "line": 5}, via=tracked())
    # Three tracked games (10, 7, 0): two over 5. Not 2/5, which would count the untracked as 0.
    assert result.structured_content["display"]["over_line"] == "2/3"


@pytest.mark.parametrize(
    ("stat", "bounds", "expected"),
    [
        ("REB_CHANCES", {"min": 5, "max": 12}, "5,12"),
        ("POTENTIAL_AST", {"min": 8, "max": 20}, "8,20"),
        ("POTENTIAL_AST", {"min": 8}, "8,999"),
    ],
)
async def test_tracking_ranges_reach_the_backend_as_self_filters(call, stat, bounds, expected):
    transport = tracked()
    result = await call("query_game_logs", {**PLAYER, "stats": [{"stat": stat, **bounds}]}, via=transport)
    assert not result.is_error
    assert transport.game_log_params()[0][1:] == [(f"self_filters[{stat}]", expected)]


async def test_tool_text_describes_tracking_stats_and_null(server_for, transport):
    server = server_for(transport)
    tool = next(t for t in await server.list_tools() if t.name == "query_game_logs")
    assert "NBA.com player-tracking" in tool.description
    assert "null, meaning not tracked yet, never 0" in tool.description
