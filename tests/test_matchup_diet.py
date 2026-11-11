"""get_matchup (player): his whole Diet once, last-10 minutes, and per market the opponent's rank and
% vs league in every slice of that Diet (crf04/statsplus-mcp#28, crf04/statsplus#116)."""

from __future__ import annotations

import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
GAME = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
UNSCHEDULED = {"player": "Cade Cunningham", "opponent": "Charlotte"}

CADE_DIET = [
    {
        "base": "Shot types",
        "slices": [
            {"slice": "Pull-ups", "share": "47%", "league_share": "40%", "sd": "+0.7 SD"},
            {"slice": "Less Than 10 ft", "share": "35%", "league_share": "30%", "sd": "+0.5 SD"},
            {"slice": "Catch & shoot", "share": "18%", "league_share": "16%", "sd": "+0.2 SD"},
        ],
    },
    {
        "base": "Shot zones",
        "slices": [
            {"slice": "Restricted area", "share": "31%", "league_share": "27%", "sd": "+0.4 SD"},
            {"slice": "Above-break 3", "share": "26%", "league_share": "23%", "sd": "+0.3 SD"},
            {"slice": "Mid-range", "share": "21%", "league_share": "19%", "sd": "+0.2 SD"},
            {"slice": "Paint (non-RA)", "share": "18%", "league_share": "16%", "sd": "+0.2 SD"},
            {"slice": "Corner 3", "share": "4%", "league_share": "5%", "sd": "-0.1 SD"},
        ],
    },
    {
        "base": "Play types",
        "slices": [
            {"slice": "PnR ball handler", "share": "37%", "league_share": "32%", "sd": "+0.5 SD"},
            {"slice": "Isolation", "share": "14%", "league_share": "13%", "sd": "+0.1 SD"},
            {"slice": "Misc", "share": "14%", "league_share": "13%", "sd": "+0.1 SD"},
            {"slice": "Transition", "share": "13%", "league_share": "12%", "sd": "+0.1 SD"},
            {"slice": "Spot up", "share": "8%", "league_share": "8%", "sd": "+0.0 SD"},
            {"slice": "Handoff", "share": "5%", "league_share": "6%", "sd": "-0.1 SD"},
            {"slice": "Post up", "share": "3%", "league_share": "4%", "sd": "-0.1 SD"},
            {"slice": "Cut", "share": "2%", "league_share": "4%", "sd": "-0.2 SD"},
            {"slice": "Off screen", "share": "2%", "league_share": "4%", "sd": "-0.2 SD"},
            {"slice": "PnR roll man", "share": "1%", "league_share": "3%", "sd": "-0.2 SD"},
            {"slice": "Putback", "share": "1%", "league_share": "3%", "sd": "-0.2 SD"},
        ],
    },
    {
        "base": "Assist locations",
        "slices": [
            {"slice": "Rim", "share": "41%", "league_share": "35%", "sd": "+0.6 SD"},
            {"slice": "Arc 3", "share": "24%", "league_share": "21%", "sd": "+0.3 SD"},
            {"slice": "Short mid-range", "share": "13%", "league_share": "12%", "sd": "+0.1 SD"},
            {"slice": "Corner 3", "share": "12%", "league_share": "12%", "sd": "+0.0 SD"},
            {"slice": "Long mid-range", "share": "10%", "league_share": "10%", "sd": "+0.0 SD"},
        ],
    },
]
TRAD_REB = {
    "base": "Traditional",
    "slices": [
        {"slice": "Rebounds", "metric": "rebounds allowed per 48", "opponent_rank": 9, "vs_league": "-8%"}
    ],
}
MINUTES = [35.0, 36.0, 34.0, 37.0, 35.0, 33.0, 36.0, 38.0, 35.0, 34.0]


def _market(data, name):
    return next(m for m in data["markets"] if m["market"] == name)


def _base(market, label):
    return next(b for b in market["bases"] if b["base"] == label)


def _slice(market, base, label):
    return next(s for s in _base(market, base)["slices"] if s["slice"] == label)


async def _data(call, arguments=GAME, **kwargs):
    result = await call("get_matchup", arguments, **kwargs)
    assert not result.is_error, result.content[0].text
    return result.structured_content, result.content[0].text


async def test_diet_lists_every_slice_largest_share_first_with_the_league_share(call):
    data, _ = await _data(call)
    assert data["diet"] == CADE_DIET


async def test_last_10_minutes_pass_through_oldest_first(call):
    data, text = await _data(call)
    assert data["player"]["last_10_minutes"] == MINUTES
    assert (
        "Minutes, last 10 games, oldest first: 35, 36, 34, 37, 35, 33, 36, 38, 35, 34; average 35.3." in text
    )


async def test_a_markets_bases_are_the_ones_with_a_component_and_carry_no_diet_share(call):
    data, _ = await _data(call)
    assert [b["base"] for b in _market(data, "PTS")["bases"]] == ["Shot types", "Shot zones", "Play types"]
    assert [b["base"] for b in _market(data, "AST")["bases"]] == ["Assist locations"]
    # Traditional has no Diet: it carries its one row for the market, driver or not.
    assert _market(data, "REB")["bases"] == [TRAD_REB]
    assert set(_slice(_market(data, "PTS"), "Shot types", "Pull-ups")) == {
        "slice",
        "opponent_rank",
        "vs_league",
    }
    # Aligned to `diet`: the same slices in the same order, per Base.
    for market in data["markets"]:
        for base in (b for b in market["bases"] if b["base"] != "Traditional"):
            diet = next(b for b in data["diet"] if b["base"] == base["base"])
            assert [s["slice"] for s in base["slices"]] == [s["slice"] for s in diet["slices"]]


async def test_the_row_rule_picks_each_slice_row_by_market(call):
    data, _ = await _data(call)
    # Pull-ups: FG2M (rank 4, -15%) bears on PTS; FG3M (rank 11, -6%) is the 3PM row.
    assert _slice(_market(data, "PTS"), "Shot types", "Pull-ups") == {
        "slice": "Pull-ups",
        "opponent_rank": 4,
        "vs_league": "-15%",
    }
    assert _slice(_market(data, "3PM"), "Shot types", "Pull-ups") == {
        "slice": "Pull-ups",
        "opponent_rank": 11,
        "vs_league": "-6%",
    }
    # A play type's scored row wins over possessions (Handoff: PTS row rank 30, +19%).
    assert _slice(_market(data, "PTS"), "Play types", "Handoff") == {
        "slice": "Handoff",
        "opponent_rank": 30,
        "vs_league": "+19%",
    }
    assert _slice(_market(data, "AST"), "Assist locations", "Arc 3") == {
        "slice": "Arc 3",
        "opponent_rank": 27,
        "vs_league": "+15%",
    }


async def test_a_slice_with_no_row_for_the_market_has_no_rank(call):
    data, text = await _data(call)
    # No shot-zone row bears on 3PM except the two 3-point zones.
    assert _slice(_market(data, "3PM"), "Shot zones", "Restricted area") == {
        "slice": "Restricted area",
        "opponent_rank": None,
        "vs_league": None,
    }
    assert _slice(_market(data, "3PM"), "Shot zones", "Corner 3")["opponent_rank"] == 2
    assert (
        "3PM Shot zones, CHA by slice of his Diet: Restricted area no opponent row; Above-break 3 ranks 29, "
        in text
    )


async def test_the_diet_is_stated_once_and_each_markets_ranks_per_market(call):
    _, text = await _data(call)
    assert text.count("Pull-ups 47% (league 40%, +0.7 SD)") == 1
    assert text.count("Restricted area 31% (league 27%, +0.4 SD)") == 1
    assert (
        "  PTS Shot types, CHA by slice of his Diet: Pull-ups ranks 4, -15% vs league; "
        "Less Than 10 ft ranks 22, +8% vs league; Catch & shoot ranks 16, +0.7% vs league."
    ) in text
    assert "  3PM Shot types, CHA by slice of his Diet: Pull-ups ranks 11, -6% vs league;" in text


async def test_parity_catches_a_slice_rank_dropped_for_one_market(call):
    result = await call("get_matchup", GAME)
    text = result.content[0].text
    assert missing_from_text(result.structured_content, text) == []
    pts = "PTS Shot types, CHA by slice of his Diet: Pull-ups ranks 4, -15% vs league;"
    assert pts in text
    dropped = text.replace(pts, "PTS Shot types, CHA by slice of his Diet: Pull-ups;")
    # The values still appear elsewhere in the text, but not on that slice's line.
    assert (
        "$.markets[0].bases[0].slices[0]: no line states all of ['opponent_rank', 'slice', 'vs_league']"
        in missing_from_text(result.structured_content, dropped)
    )


async def test_parity_catches_a_league_share_dropped_from_the_diet_line(call):
    result = await call("get_matchup", GAME)
    text = result.content[0].text
    dropped = text.replace("Mid-range 21% (league 19%, +0.2 SD)", "Mid-range 21%")
    assert (
        "$.diet[1].slices[2]: no line states all of ['league_share', 'sd', 'share', 'slice']"
        in missing_from_text(result.structured_content, dropped)
    )


async def test_the_unscheduled_matchup_carries_the_same_diet_and_minutes(call):
    game, _ = await _data(call)
    unscheduled, text = await _data(call, UNSCHEDULED)
    assert unscheduled["player"]["last_10_minutes"] == MINUTES
    assert unscheduled["diet"] == CADE_DIET
    assert _market(unscheduled, "PTS")["bases"] == _market(game, "PTS")["bases"]
    assert "average 35.3." in text


async def test_a_player_with_no_minutes_or_assist_diet_says_so(call):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    del cade["last_10_minutes"]
    del cade["diet_shares"]["assist_locations"]
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    data, text = await _data(call, via=transport)
    assert data["player"]["last_10_minutes"] == []
    assert [b["base"] for b in data["diet"]] == ["Shot types", "Shot zones", "Play types"]
    assert _market(data, "AST")["bases"] == []
    assert "Minutes, last 10 games: none reported." in text
    assert missing_from_text(data, text) == []


async def test_the_game_state_is_stated_in_the_heading(call):
    data, text = await _data(call)
    assert data["game"]["state"] == "final"
    assert "DET @ CHA, 2026-04-10 Slate (final)." in strip_opening(text).splitlines()[0]


async def test_traditional_is_carried_and_stated_whether_or_not_it_drives_the_market(call):
    data, text = await _data(call)
    pra = _market(data, "PRA")
    assert {d["base"] for d in pra["drivers"]} == {"Play types"}  # Traditional does not drive PRA
    assert pra["bases"][-1] == TRAD_REB
    assert "  PRA Traditional, CHA: Rebounds ranks 9, -8% vs league (rebounds allowed per 48)." in text
    assert "  REB Traditional, CHA: Rebounds ranks 9, -8% vs league (rebounds allowed per 48)." in text
    assert missing_from_text(data, text) == []


def _cade_with(**changes):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    fact = next(f for f in cade["diet_shares"]["play_types"] if f["key"] == "PRBallHandler")
    fact["season"].update(changes)
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    return transport


async def test_the_backends_usage_z_score_is_stated_with_one_decimal_and_an_explicit_sign(call):
    transport = _cade_with(league_average_share=0.18, sigma_deviation=1.61)
    data, text = await _data(call, via=transport)
    play = next(b for b in data["diet"] if b["base"] == "Play types")
    assert play["slices"][0] == {
        "slice": "PnR ball handler",
        "share": "37%",
        "league_share": "18%",
        "sd": "+1.6 SD",
    }
    assert "PnR ball handler 37% (league 18%, +1.6 SD)" in text
    assert missing_from_text(data, text) == []


async def test_a_negative_z_score_keeps_its_sign_and_a_null_one_is_left_out(call):
    transport = _cade_with(sigma_deviation=-1.26)
    data, text = await _data(call, via=transport)
    assert "PnR ball handler 37% (league 32%, -1.3 SD)" in text
    transport = _cade_with(sigma_deviation=None)
    data, text = await _data(call, via=transport)
    play = next(b for b in data["diet"] if b["base"] == "Play types")
    assert play["slices"][0]["sd"] is None
    assert "PnR ball handler 37% (league 32%)" in text
    assert missing_from_text(data, text) == []
