"""A slice's market-own `PTS` row reads the slice (crf04/statsplus#315): MIA-style Catch & shoot reads
Points, not the more extreme 2P made or 3P made row, and a backend without the row reads as before."""

from __future__ import annotations

import pytest

from fixture_api import FixtureTransport, load, with_shot_type_points
from parity import missing_from_text
from statsplus_mcp.tools.matchup_reading import diet_slices, opponent_slices

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
GAME = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}


def _transport(*, points_rows: bool = True) -> FixtureTransport:
    transport = FixtureTransport()
    matchup = with_shot_type_points(load("matchup-0022501151.json"))
    if not points_rows:
        # A backend before #315: the C&S makes rows still read +15% and -0.1%, with no Points row.
        for team in matchup["teams"]:
            team["defense_sheet"]["shot_types"] = [
                r for r in team["defense_sheet"]["shot_types"] if not r["key"].endswith(":PTS")
            ]
    transport.matchups["0022501151"] = matchup
    return transport


def _slices(result, market):
    data = result.structured_content
    entry = next(m for m in data["markets"] if m["market"] == market)
    return {s["slice"]: s for s in next(b for b in entry["bases"] if b["base"] == "Shot types")["slices"]}


async def test_a_points_market_reads_each_shot_type_slice_from_its_points_row(call):
    result = await call("get_matchup", GAME, via=_transport())
    for market in ("PTS", "PRA"):
        got = _slices(result, market)
        assert got["Catch & shoot"] == {
            "slice": "Catch & shoot",
            "opponent_rank": 16,
            "vs_league": "+0.6%",
        }, market
        assert got["Pull-ups"] == {"slice": "Pull-ups", "opponent_rank": 28, "vs_league": "+11%"}, market
        assert got["Less Than 10 ft"] == {
            "slice": "Less Than 10 ft",
            "opponent_rank": 12,
            "vs_league": "-3%",
        }, market
    assert (
        "  PTS Shot types, CHA by slice of his Diet: Pull-ups ranks 28, +11% vs league; "
        "Less Than 10 ft ranks 12, -3% vs league; Catch & shoot ranks 16, +0.6% vs league."
    ) in result.content[0].text
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_the_3pm_market_keeps_its_own_makes_row(call):
    result = await call("get_matchup", GAME, via=_transport())
    # The 3PM market has no Points row to prefer: Catch & shoot reads its 3P made row, -0.1%, rank 15.
    assert _slices(result, "3PM")["Catch & shoot"] == {
        "slice": "Catch & shoot",
        "opponent_rank": 15,
        "vs_league": "-0.1%",
    }


async def test_without_a_points_row_the_furthest_row_still_reads_the_slice(call):
    result = await call("get_matchup", GAME, via=_transport(points_rows=False))
    # 2P made +15% (rank 25) is further from league average than 3P made -0.1% (rank 15).
    assert _slices(result, "PTS")["Catch & shoot"] == {
        "slice": "Catch & shoot",
        "opponent_rank": 25,
        "vs_league": "+15%",
    }
    assert _slices(result, "PTS")["Pull-ups"]["opponent_rank"] == 4


async def test_the_slate_driver_and_slices_use_the_points_row(call):
    data = (await call("get_slate", {"date": DATE}, via=_transport())).structured_content
    cade = next(e for e in data["top"] if e["player"] == "Cade Cunningham")
    shot_types = next(b for b in cade["bases"] if b["base"] == "Shot types")
    assert shot_types["driver"] == {
        "slice": "Pull-ups",
        "metric": "Pull-ups points allowed per 48",
        "opponent_rank": 28,
        "vs_league": "+11%",
        "diet_share": "47%",
        "contribution": "+5%",
        "filter": "Shot type: Pull-up points",
        "filter_match": "exact",
    }
    assert {s["slice"]: (s["opponent_rank"], s["vs_league"]) for s in shot_types["slices"]} == {
        "Pull-ups": (28, "+11%"),
        "Less Than 10 ft": (12, "-3%"),
        "Catch & shoot": (16, "+0.6%"),
    }


async def test_the_slate_driver_without_a_points_row_is_the_furthest_row(call):
    data = (await call("get_slate", {"date": DATE}, via=_transport(points_rows=False))).structured_content
    cade = next(e for e in data["top"] if e["player"] == "Cade Cunningham")
    shot_types = next(b for b in cade["bases"] if b["base"] == "Shot types")
    # Each slice reads its furthest row: Pull-ups 2P made -15% (x 47% = -7) pulls against his +8% score,
    # so Less Than 10 ft 3P made +8% (x 35% = +3) drives and Pull-ups is named as the larger pull.
    driver, larger = shot_types["driver"], shot_types["larger_against"]
    assert (driver["metric"], driver["opponent_rank"], driver["vs_league"], driver["contribution"]) == (
        "Less Than 10 ft 3PT makes allowed per 48",
        22,
        "+8%",
        "+3%",
    )
    assert larger == (
        "Pull-ups (47% of his Diet, CHA ranks 4, -15% vs league, contribution -7%) pulls against the +8% score"
    )


def test_opponent_slices_and_diet_slices_pick_the_points_row_directly():
    cha = next(
        t for t in with_shot_type_points(load("matchup-0022501151.json"))["teams"] if t["tricode"] == "CHA"
    )
    assert opponent_slices(cha, "shot_types", "PTS") == [
        {"slice": "Catch & shoot", "opponent_rank": 16, "vs_league": "+0.6%"},
        {"slice": "Pull-ups", "opponent_rank": 28, "vs_league": "+11%"},
        {"slice": "Less Than 10 ft", "opponent_rank": 12, "vs_league": "-3%"},
    ]
    assert opponent_slices(cha, "shot_types", "FGA")[0] == {
        "slice": "Catch & shoot",
        "opponent_rank": 24,
        "vs_league": "+11%",
    }
    player = {"diet_shares": {"shot_types": [{"key": "Catch and Shoot", "season": {"share": 0.5}}]}}
    assert diet_slices(player, cha, "shot_types", "PR") == [
        {"slice": "Catch & shoot", "share": "50%", "sd": None, "opponent_rank": 16, "vs_league": "+0.6%"}
    ]
    # A competing PR-tagged row further from league average must not displace the Points row.
    far = {
        "key": "Catch and Shoot:FG2M",
        "markets": ["PR"],
        "season": {"rank": 29, "percent_vs_league_average": 30.0},
    }
    cha["defense_sheet"]["shot_types"].append(far)
    assert diet_slices(player, cha, "shot_types", "PR") == [
        {"slice": "Catch & shoot", "share": "50%", "sd": None, "opponent_rank": 16, "vs_league": "+0.6%"}
    ]
