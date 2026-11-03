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


@pytest.mark.parametrize(
    ("market", "line", "over", "tracked_games"),
    [("REB_CHANCES", 5, "2/3", "10, 7, 0"), ("POTENTIAL_AST", 5, "2/3", "14, 9, 3")],
)
async def test_games_without_tracking_are_not_counted_under_the_line(call, market, line, over, tracked_games):
    result = await call("query_game_logs", {**PLAYER, "market": market, "line": line}, via=tracked())
    # Three tracked games: two over 5. Not 2/5, which would count the untracked as 0.
    assert result.structured_content["display"]["over_line"] == over
    text = text_of(result)
    assert "is excluded: it is neither over nor under the line and is not in the count" in text
    assert "counts as under the line" not in text


async def test_other_markets_keep_the_missing_stat_as_under_wording(call):
    text = text_of(await call("query_game_logs", {**PLAYER, "line": 20}))
    assert "counts as under the line and still counts as a game" in text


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
    assert "REB_CONV_PCT = REB / REB_CHANCES" in tool.description
    assert "0-1 scale like FG_PCT" in tool.description


def with_conversion() -> FixtureTransport:
    body = load("game-logs-cade-cunningham.json")
    # Newest first, 11 games. Index 4 is 8 REB / 10 AST (15 chances 0.533, 13 potential 0.769); index 2 is a
    # real zero game (0 REB, 2 chances, 0.0; 0 AST, 3 potential, 0.0); index 0 has no tracking yet (null).
    extra = {
        4: {"REB_CHANCES": 15, "REB_CONV_PCT": 0.533, "POTENTIAL_AST": 13, "AST_CONV_PCT": 0.769},
        2: {
            "REB": 0,
            "AST": 0,
            "REB_CHANCES": 2,
            "REB_CONV_PCT": 0.0,
            "POTENTIAL_AST": 3,
            "AST_CONV_PCT": 0.0,
        },
        0: {"REB_CHANCES": None, "REB_CONV_PCT": None, "POTENTIAL_AST": None, "AST_CONV_PCT": None},
    }
    rows = [{**row, **extra.get(i, {})} for i, row in enumerate(body["game_logs"])]
    averages = {"REB_CHANCES": 15.8, "REB_CONV_PCT": 0.0, "POTENTIAL_AST": 0.0, "AST_CONV_PCT": None}
    season = {"REB_CHANCES": None, "REB_CONV_PCT": 0.43, "POTENTIAL_AST": 12.1, "AST_CONV_PCT": 0.58}
    body = {
        **body,
        "game_logs": rows,
        "averages": [{**body["averages"][0], **averages}],
        "season_averages": [{**body["season_averages"][0], **season}],
    }
    return FixtureTransport({"/games/game_logs": lambda request: httpx.Response(200, json=body)})


def companions(data: dict, *stats: str) -> list[tuple]:
    """Each game, oldest first, as the tuple of its `stats`."""

    return [tuple(g[stat] for stat in stats) for g in data["games"]]


async def test_rebound_market_rows_carry_chances_and_conversion(call):
    result = await call("query_game_logs", {**PLAYER, "market": "REB"}, via=with_conversion())
    data = result.structured_content
    assert "AST_CONV_PCT" not in data["games"][0]
    # Oldest first: untracked games are null, the real zero game keeps 0 / 2 / 0.0, the tracked one 8 / 15 / 0.533.
    assert companions(data, "REB", "REB_CHANCES", "REB_CONV_PCT") == [
        (6, None, None), (5, None, None), (6, None, None), (7, None, None), (5, None, None),
        (6, None, None), (8, 15, 0.533), (6, None, None), (0, 2, 0.0), (7, None, None), (5, None, None),
    ]  # fmt: skip
    # The filtered average keeps a real 0.0; the season average keeps a null (never 0).
    assert {k: data["averages"][k] for k in ("REB_CHANCES", "REB_CONV_PCT")} == {
        "REB_CHANCES": 15.8,
        "REB_CONV_PCT": 0.0,
    }
    assert {k: data["season_averages"][k] for k in ("REB_CHANCES", "REB_CONV_PCT")} == {
        "REB_CHANCES": None,
        "REB_CONV_PCT": 0.43,
    }
    assert "REB_CONV_PCT 0.533" in text_of(result)
    assert missing_from_text(data, text_of(result)) == []


async def test_assist_market_rows_carry_potential_assists_and_conversion(call):
    result = await call("query_game_logs", {**PLAYER, "market": "AST"}, via=with_conversion())
    data = result.structured_content
    assert "REB_CHANCES" not in data["games"][0]
    assert companions(data, "AST", "POTENTIAL_AST", "AST_CONV_PCT") == [
        (10, None, None), (8, None, None), (11, None, None), (9, None, None), (10, None, None),
        (7, None, None), (10, 13, 0.769), (8, None, None), (0, 3, 0.0), (9, None, None), (11, None, None),
    ]  # fmt: skip
    assert {k: data["averages"][k] for k in ("POTENTIAL_AST", "AST_CONV_PCT")} == {
        "POTENTIAL_AST": 0.0,
        "AST_CONV_PCT": None,
    }
    assert {k: data["season_averages"][k] for k in ("POTENTIAL_AST", "AST_CONV_PCT")} == {
        "POTENTIAL_AST": 12.1,
        "AST_CONV_PCT": 0.58,
    }


async def test_other_markets_carry_no_companions(call):
    data = (
        await call("query_game_logs", {**PLAYER, "market": "PTS"}, via=with_conversion())
    ).structured_content
    assert all("REB_CHANCES" not in g and "AST_CONV_PCT" not in g for g in data["games"])


@pytest.mark.parametrize(
    ("stat", "bounds", "expected"),
    [("REB_CONV_PCT", {"min": 0.4, "max": 0.7}, "0.4,0.7"), ("AST_CONV_PCT", {"min": 0.5}, "0.5,999")],
)
async def test_conversion_ranges_reach_the_backend_on_a_0_1_scale(call, stat, bounds, expected):
    transport = tracked()
    await call("query_game_logs", {**PLAYER, "stats": [{"stat": stat, **bounds}]}, via=transport)
    assert transport.game_log_params()[0][1:] == [(f"self_filters[{stat}]", expected)]
