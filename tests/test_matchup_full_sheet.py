"""The team view lists each defense's full Defense Sheet (crf04/statsplus#462): every slice of every Base
the payload carries, grouped by Base, most allowed first, each read by the row #461 reads it by, with
the softest and toughest headline unchanged."""

from __future__ import annotations

import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

TEAM_VIEW = {"game": "DET @ CHA", "date": "2026-04-10"}
UNSCHEDULED_TEAM = {"team": "Pistons", "opponent": "Hornets"}
SHEET_HEADING = (
    "CHA Defense Sheet, every slice by Base, most allowed vs league first; each line reads metric: rank, "
    "% vs league; game-log filter, exact (ranks the same Season metric) or nearest (reason given):"
)
CORE_BASES = ["Shot types", "Shot zones", "Play types", "Assist locations", "Traditional"]


def sheet_row(key: str, markets: list[str], percent: float, rank: int) -> dict:
    season = {
        "allowed_per_48": 1.0,
        "percent_vs_league_average": percent,
        "sigma_deviation": 0.5,
        "rank": rank,
    }
    return {"key": key, "label": key, "markets": markets, "season": season, "last_15": None}


def with_cha_rows(*rows: dict) -> FixtureTransport:
    transport = FixtureTransport()
    matchup = load("matchup-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    cha["defense_sheet"]["play_types"] += list(rows)
    transport.matchups["0022501151"] = matchup
    return transport


def sheet_of(result, opponent: str) -> dict[str, list[dict]]:
    team = next(t for t in result.structured_content["teams"] if t["opponent"] == opponent)
    return {b["base"]: b["slices"] for b in team["opponent_sheet"]}


async def test_every_base_is_listed_for_both_defenses(call):
    result = await call("get_matchup", TEAM_VIEW)
    for opponent in ("CHA", "DET"):
        sheet = sheet_of(result, opponent)
        assert list(sheet) == CORE_BASES, opponent
        assert {base: len(slices) for base, slices in sheet.items()} == {
            "Shot types": 3,
            "Shot zones": 5,
            "Play types": 11,
            "Assist locations": 6,
            "Traditional": 1,
        }, opponent


async def test_rebound_types_is_listed_when_the_payload_sends_it(call):
    transport = FixtureTransport()
    transport.matchups["0022501151"] = load("matchup-rebound-types-0022501151.json")
    result = await call("get_matchup", TEAM_VIEW, via=transport)
    for opponent in ("CHA", "DET"):
        assert list(sheet_of(result, opponent)) == [*CORE_BASES, "Rebound types"], opponent
    assert [s["slice"] for s in sheet_of(result, "CHA")["Rebound types"]] == [
        "DREB off 3PT misses",
        "DREB off FT misses",
        "DREB off 2PT misses",
        "OREB off 3PT misses",
        "OREB off 2PT misses",
        "OREB off FT misses",
    ]


async def test_a_slice_with_no_comparison_is_listed_last_in_its_base(call):
    # The backend sends a null % vs league when the league average is zero; the slice keeps its rank.
    transport = FixtureTransport()
    matchup = load("matchup-rebound-types-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    ft_off = next(r for r in cha["defense_sheet"]["rebound_types"] if r["key"] == "FTOffRebounds")
    ft_off["season"].update(percent_vs_league_average=None, rank=1)
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", TEAM_VIEW, via=transport)
    rebounds = sheet_of(result, "CHA")["Rebound types"]
    assert [(s["slice"], s["opponent_rank"], s["vs_league"]) for s in rebounds] == [
        ("DREB off 3PT misses", 27, "+5%"),
        ("DREB off FT misses", 13, "-4%"),
        ("DREB off 2PT misses", 7, "-11%"),
        ("OREB off 3PT misses", 10, "-11%"),
        ("OREB off 2PT misses", 6, "-20%"),
        ("OREB off FT misses", 1, None),
    ]
    text = result.content[0].text
    assert any(
        line.startswith("    - OREB off FT misses") and ": rank 1, comparison unavailable; " in line
        for line in text.splitlines()
    )
    # The headline still ranks only slices with a comparison.
    cha_team = next(t for t in result.structured_content["teams"] if t["opponent"] == "CHA")
    headline = cha_team["opponent_softest"] + cha_team["opponent_toughest"]
    assert "OREB off FT misses" not in [s["slice"] for s in headline]
    assert missing_from_text(result.structured_content, text) == []


async def test_a_play_type_with_an_extreme_ft_trips_row_is_listed_by_its_points_row(call):
    # CHA's Post up points row reads -6% (rank 11); its FT-trips row, far further from league average,
    # must not stand in for the slice.
    transport = with_cha_rows(sheet_row("Postup:FTT", ["FTA", "FTM"], 150.0, 30))
    result = await call("get_matchup", TEAM_VIEW, via=transport)
    post_up = [s for s in sheet_of(result, "CHA")["Play types"] if s["slice"] == "Post up"]
    assert post_up == [
        {
            "slice": "Post up",
            "metric": "Post up points allowed per 48",
            "opponent_rank": 11,
            "vs_league": "-6%",
            "filter": "Play type: Post up",
            "filter_match": "exact",
        }
    ]
    assert (
        "    - Post up points allowed per 48: rank 11, -6%; exact Play type: Post up."
        in result.content[0].text.splitlines()
    )
    assert "FT trips" not in result.content[0].text


async def test_slices_run_from_most_to_least_allowed_within_each_base(call):
    result = await call("get_matchup", TEAM_VIEW)
    sheet = sheet_of(result, "CHA")
    assert [(s["slice"], s["opponent_rank"], s["vs_league"]) for s in sheet["Play types"]] == [
        ("Handoff", 30, "+19%"),
        ("PnR ball handler", 26, "+14%"),
        ("Isolation", 25, "+12%"),
        ("Cut", 22, "+8%"),
        ("Misc", 14, "-2%"),
        ("Putback", 14, "-2%"),
        ("Spot up", 12, "-5%"),
        ("Post up", 11, "-6%"),
        ("PnR roll man", 9, "-8%"),
        ("Off screen", 8, "-10%"),
        ("Transition", 6, "-12%"),
    ]
    assert [s["slice"] for s in sheet["Shot zones"]] == [
        "Above-break 3",
        "Restricted area",
        "Mid-range",
        "Paint (non-RA)",
        "Corner 3",
    ]


async def test_turnover_steal_block_and_possession_rows_are_left_out(call):
    # Far above league: each would sit first in its Base if forced-stat or possessions rows counted.
    # Cut keeps only its possessions row and Transition only a turnovers row, so neither slice has a
    # row to be read by.
    transport = with_cha_rows(
        sheet_row("Postup:TOV", ["TOV"], 95.0, 30), sheet_row("Transition:TOV", ["TOV"], 90.0, 30)
    )
    cha = next(t for t in transport.matchups["0022501151"]["teams"] if t["tricode"] == "CHA")
    play_types = cha["defense_sheet"]["play_types"]
    play_types[:] = [
        r for r in play_types if r["key"] not in ("Cut:PTS", "Transition:PTS", "Transition:POSS")
    ]
    next(r for r in play_types if r["key"] == "Cut:POSS")["season"].update(
        percent_vs_league_average=80.0, rank=30
    )
    result = await call("get_matchup", TEAM_VIEW, via=transport)
    sheet = sheet_of(result, "CHA")
    assert [s["slice"] for s in sheet["Play types"]] == [
        "Handoff",
        "PnR ball handler",
        "Isolation",
        "Misc",
        "Putback",
        "Spot up",
        "Post up",
        "PnR roll man",
        "Off screen",
    ]
    assert [(s["slice"], s["metric"]) for s in sheet["Traditional"]] == [
        ("Rebounds", "rebounds allowed per 48")
    ]
    metrics = [s["metric"] for slices in sheet.values() for s in slices]
    assert not [
        m for m in metrics if "turnovers" in m or "steals" in m or "blocks" in m or "possessions" in m
    ]


async def test_the_headline_softest_and_toughest_stay_three_each(call):
    result = await call("get_matchup", TEAM_VIEW)
    cha = next(t for t in result.structured_content["teams"] if t["opponent"] == "CHA")
    assert [(s["base"], s["slice"]) for s in cha["opponent_softest"]] == [
        ("Play types", "Handoff"),
        ("Shot zones", "Above-break 3"),
        ("Assist locations", "Arc 3"),
    ]
    assert [(s["base"], s["slice"]) for s in cha["opponent_toughest"]] == [
        ("Shot zones", "Corner 3"),
        ("Shot types", "Pull-ups"),
        ("Assist locations", "All assists"),
    ]


async def test_the_unscheduled_team_matchup_lists_the_opponents_full_sheet(call):
    result = await call("get_matchup", UNSCHEDULED_TEAM, sheet_filters=True)
    assert [(t["team"], t["opponent"]) for t in result.structured_content["teams"]] == [("DET", "CHA")]
    sheet = sheet_of(result, "CHA")
    assert list(sheet) == CORE_BASES
    assert sheet["Shot types"] == [
        {
            "slice": "Less Than 10 ft",
            "metric": "Less Than 10 ft 2PT attempts allowed per 48",
            "opponent_rank": 27,
            "vs_league": "+15%",
            "row": "sheet:shot_types:Less Than 10 ft:FG2A",
            "filter": "Shot type: Inside 10 ft 2PA",
            "filter_match": "exact",
        },
        {
            "slice": "Catch & shoot",
            "metric": "Catch & shoot 2PT attempts allowed per 48",
            "opponent_rank": 24,
            "vs_league": "+11%",
            "row": "sheet:shot_types:Catch and Shoot:FG2A",
            "filter": "Shot type: Catch & Shoot 2PA",
            "filter_match": "exact",
        },
        {
            "slice": "Pull-ups",
            "metric": "Pull-ups 3PT attempts allowed per 48",
            "opponent_rank": 3,
            "vs_league": "-16%",
            "row": "sheet:shot_types:Pullups:FG3A",
            "filter": "Shot type: Pull-Up 3PA",
            "filter_match": "exact",
        },
    ]
    lines = result.content[0].text.splitlines()
    start = lines.index(SHEET_HEADING)
    assert lines[start + 1 : start + 5] == [
        "  Shot types:",
        "    - Less Than 10 ft 2PT attempts allowed per 48: rank 27, +15%; "
        "exact Shot type: Inside 10 ft 2PA or row sheet:shot_types:Less Than 10 ft:FG2A.",
        "    - Catch & shoot 2PT attempts allowed per 48: rank 24, +11%; "
        "exact Shot type: Catch & Shoot 2PA or row sheet:shot_types:Catch and Shoot:FG2A.",
        "    - Pull-ups 3PT attempts allowed per 48: rank 3, -16%; "
        "exact Shot type: Pull-Up 3PA or row sheet:shot_types:Pullups:FG3A.",
    ]


async def test_a_metric_that_does_not_name_its_slice_keeps_the_slice_and_nearest_reasons_stay(call):
    lines = (await call("get_matchup", TEAM_VIEW)).content[0].text.splitlines()
    assert "    - Arc 3 (arc 3 assists allowed per 48): rank 27, +15%; exact Assist location: Arc 3." in lines
    assert (
        "    - Corner 3 field goals made allowed per 48: rank 2, -18%; nearest Shot type: Catch & shoot 3s "
        "(Catch & shoot 3s filter ranks 3PT makes allowed per 48; the Matchup ranked Corner 3 field goals "
        "made allowed per 48)."
    ) in lines


@pytest.mark.parametrize("sheet_filters", [False, True])
@pytest.mark.parametrize("arguments", [TEAM_VIEW, UNSCHEDULED_TEAM], ids=["game", "unscheduled"])
async def test_the_text_states_every_sheet_entry(call, arguments, sheet_filters):
    result = await call("get_matchup", arguments, sheet_filters=sheet_filters)
    assert missing_from_text(result.structured_content, result.content[0].text) == []
