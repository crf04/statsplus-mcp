"""get_matchup states the Rebound types rows and rebound diet (crf04/statsplus-mcp#88, crf04/statsplus#234).

`matchup-rebound-types-0022501151.json` is DET @ CHA with the `rebound_types` base in `assist_locations`'
shape: CHA allows the 4th-most defensive rebounds off three-point misses (rank 27), Cade Cunningham's
rebound diet is led by those misses (38%), and his REB score carries a `rebound_types` component.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from statsplus_mcp.vocabulary import allows_words

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
OUR_LABELS = {
    "DefTwoPtRebounds": "DREB off 2PT misses",
    "DefThreePtRebounds": "DREB off 3PT misses",
    "FTDefRebounds": "DREB off FT misses",
    "OffTwoPtRebounds": "OREB off 2PT misses",
    "OffThreePtRebounds": "OREB off 3PT misses",
    "FTOffRebounds": "OREB off FT misses",
}
REB_DRIVER_LINE = (
    "  REB driven by Rebound types (DREB off 3PT misses): CHA allows the 4th-most defensive rebounds off "
    "three-point misses (rank 27 of 30, +9% vs league), 38% of his Rebound types Diet; nearest filter: "
    "Traditional: Rebounds allowed (Rebounds allowed filter ranks rebounds allowed per 48; the Matchup "
    "ranked defensive rebounds off three-point misses allowed per 48)."
)
SLICES_LINE = (
    "DREB off 3PT misses ranks 27, +9% vs league; DREB off 2PT misses ranks 12, -2% vs league; "
    "OREB off 2PT misses ranks 8, -4% vs league; OREB off 3PT misses ranks 20, +2% vs league; "
    "DREB off FT misses ranks 17, +2% vs league; OREB off FT misses ranks 14, -1% vs league"
)


def served(mutate=None) -> FixtureTransport:
    matchup = load("matchup-rebound-types-0022501151.json")
    if mutate:
        mutate(matchup)
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


def cade(matchup):
    return next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")


def cha(matchup):
    return next(t for t in matchup["teams"] if t["tricode"] == "CHA")


async def read(call, mutate=None, arguments=GAME):
    result = await call("get_matchup", arguments, via=served(mutate))
    assert not result.is_error, result.content[0].text
    return result.structured_content, result.content[0].text


def market(data, name):
    return next(m for m in data["markets"] if m["market"] == name)


async def test_the_six_slices_carry_their_labels_in_his_diet_and_the_rank_reads(call):
    data, text = await read(call)
    rebound = next(b for b in data["diet"] if b["base"] == "Rebound types")
    assert rebound == {
        "base": "Rebound types",
        "slices": [
            {"slice": "DREB off 3PT misses", "share": "38%", "league_share": "30%", "sd": "+0.8 SD"},
            {"slice": "DREB off 2PT misses", "share": "34%", "league_share": "46%", "sd": "-0.9 SD"},
            {"slice": "OREB off 2PT misses", "share": "10%", "league_share": "9%", "sd": "+0.2 SD"},
            {"slice": "OREB off 3PT misses", "share": "8%", "league_share": "5%", "sd": "+0.6 SD"},
            {"slice": "DREB off FT misses", "share": "6%", "league_share": "7%", "sd": "-0.2 SD"},
            {"slice": "OREB off FT misses", "share": "4%", "league_share": "3%", "sd": "+0.2 SD"},
        ],
    }
    assert data["bases"][-1] == "Rebound types"
    assert sorted(s["slice"] for s in rebound["slices"]) == sorted(OUR_LABELS.values())
    assert (
        "  Rebound types: DREB off 3PT misses 38% (league 30%, +0.8 SD); DREB off 2PT misses 34% "
        "(league 46%, -0.9 SD); OREB off 2PT misses 10% (league 9%, +0.2 SD); OREB off 3PT misses 8% "
        "(league 5%, +0.6 SD); DREB off FT misses 6% (league 7%, -0.2 SD); OREB off FT misses 4% "
        "(league 3%, +0.2 SD)." in text.splitlines()
    )
    assert missing_from_text(data, text) == []


async def test_a_reb_driver_names_the_slice_its_rank_in_words_and_the_diet_share(call):
    data, text = await read(call)
    reb = market(data, "REB")
    assert reb["components"]["Rebound types"] == {"value": 0.06, "thin": False}
    assert reb["drivers"] == [
        {
            "base": "Rebound types",
            "slice": "DREB off 3PT misses",
            "metric": "defensive rebounds off three-point misses allowed per 48",
            "opponent_rank": 27,
            "vs_league": "+9%",
            "diet_share": "38%",
            "filter": "Traditional: Rebounds allowed",
            "filter_match": "nearest",
            "nearest_reason": "Rebounds allowed filter ranks rebounds allowed per 48; the Matchup ranked "
            "defensive rebounds off three-point misses allowed per 48",
        }
    ]
    assert REB_DRIVER_LINE in text.splitlines()
    assert (
        "REB: Season +0.5% vs league (favourable). By Base: Shot types none, Shot zones none, Play types "
        "none, Assist locations none, Traditional -5%, Rebound types +6%." in text.splitlines()
    )
    assert missing_from_text(data, text) == []


async def test_the_driver_keeps_its_exact_row_when_sheet_filters_are_on_except_for_rebound_types(call):
    result = await call("get_matchup", GAME, via=served(), sheet_filters=True)
    reb = market(result.structured_content, "REB")
    assert reb["drivers"][0]["filter"] == "Traditional: Rebounds allowed"
    assert reb["drivers"][0]["filter_match"] == "nearest"
    assert "row" not in reb["drivers"][0]


@pytest.mark.parametrize("name", ["REB", "PRA"])
async def test_the_rows_are_stated_for_a_rebound_market_in_the_order_of_his_diet(call, name):
    data, text = await read(call)
    assert market(data, name)["bases"][-1] == {
        "base": "Rebound types",
        "slices": [
            {"slice": "DREB off 3PT misses", "opponent_rank": 27, "vs_league": "+9%"},
            {"slice": "DREB off 2PT misses", "opponent_rank": 12, "vs_league": "-2%"},
            {"slice": "OREB off 2PT misses", "opponent_rank": 8, "vs_league": "-4%"},
            {"slice": "OREB off 3PT misses", "opponent_rank": 20, "vs_league": "+2%"},
            {"slice": "DREB off FT misses", "opponent_rank": 17, "vs_league": "+2%"},
            {"slice": "OREB off FT misses", "opponent_rank": 14, "vs_league": "-1%"},
        ],
    }
    assert f"  {name} Rebound types, CHA by slice of his Diet: {SLICES_LINE}." in text.splitlines()


async def test_other_markets_do_not_state_rebound_rows(call):
    data, text = await read(call)
    for name in ("PTS", "AST", "3PM", "TOV"):
        assert "Rebound types" not in [b["base"] for b in market(data, name)["bases"]]
    assert not [line for line in text.splitlines() if line.startswith(("  PTS Rebound", "  AST Rebound"))]


async def test_a_thin_rebound_diet_is_flagged_beside_every_number_it_qualifies(call):
    def thin(matchup):
        cade(matchup)["diet_thin"]["rebound_types"] = True

    data, text = await read(call, thin)
    lines = text.splitlines()
    assert next(b for b in data["diet"] if b["base"] == "Rebound types")["thin"] is True
    assert any(
        line.startswith("  Rebound types (thin: few rebounds per game): DREB off 3PT misses 38%")
        for line in lines
    )
    assert (
        REB_DRIVER_LINE.replace(
            "38% of his Rebound types Diet;",
            "38% of his Rebound types Diet (thin: his Diet rests on few rebounds per game);",
        )
        in lines
    )
    assert market(data, "REB")["drivers"][0]["diet_thin"] is True
    assert market(data, "REB")["bases"][-1]["diet_thin"] is True
    assert (
        f"  REB Rebound types, CHA by slice of his thin Diet (few rebounds per game): {SLICES_LINE}." in lines
    )
    assert missing_from_text(data, text) == []


async def test_a_thin_component_keeps_the_existing_low_confidence_flag(call):
    def thin(matchup):
        cade(matchup)["scores"]["REB"]["season"]["components"]["rebound_types"]["thin"] = True

    _, text = await read(call, thin)
    assert "Traditional -5%, Rebound types +6% [low confidence]." in text


async def test_unavailable_opponent_rows_are_stated_in_the_sentence_that_names_the_base(call):
    def no_rows(matchup):
        cha(matchup)["defense_sheet"]["rebound_types"] = []
        cade(matchup)["scores"]["REB"]["season"]["components"].pop("rebound_types")
        cade(matchup)["scores"]["REB"]["season"]["missing_inputs"] = ["team_defense:rebound_types"]

    data, text = await read(call, no_rows)
    lines = text.splitlines()
    assert market(data, "REB")["bases"][-1] == {
        "base": "Rebound types",
        "slices": [],
        "unavailable": "the opponent's Rebound types rows are unavailable",
    }
    assert (
        "  REB Rebound types, CHA: unavailable (the opponent's Rebound types rows are unavailable)." in lines
    )
    assert market(data, "REB")["drivers"][0]["base"] == "Traditional"
    assert market(data, "REB")["missing_inputs"] == ["opponent defense for Rebound types"]
    assert missing_from_text(data, text) == []


async def test_a_missing_rebound_diet_is_stated_in_the_sentence_that_names_the_base(call):
    def no_diet(matchup):
        del cade(matchup)["diet_shares"]["rebound_types"]
        cade(matchup)["scores"]["REB"]["season"]["components"].pop("rebound_types")

    data, text = await read(call, no_diet)
    assert [b["base"] for b in data["diet"]] == ["Shot types", "Shot zones", "Play types", "Assist locations"]
    assert market(data, "REB")["bases"][-1] == {
        "base": "Rebound types",
        "slices": [],
        "unavailable": "his Rebound types Diet is unavailable",
    }
    assert (
        "  REB Rebound types, CHA: unavailable (his Rebound types Diet is unavailable)." in text.splitlines()
    )
    assert missing_from_text(data, text) == []


async def test_a_response_without_the_base_reads_exactly_as_before(call):
    result = await call("get_matchup", GAME)
    data, text = result.structured_content, result.content[0].text
    assert data["bases"] == ["Shot types", "Shot zones", "Play types", "Assist locations", "Traditional"]
    assert list(market(data, "REB")["components"]) == [
        "Shot types",
        "Shot zones",
        "Play types",
        "Assist locations",
        "Traditional",
    ]
    assert [b["base"] for b in data["diet"]] == ["Shot types", "Shot zones", "Play types", "Assist locations"]
    assert market(data, "REB")["bases"] == [
        {
            "base": "Traditional",
            "slices": [
                {
                    "slice": "Rebounds",
                    "metric": "rebounds allowed per 48",
                    "opponent_rank": 9,
                    "vs_league": "-8%",
                }
            ],
        }
    ]
    assert "Rebound" not in text.replace("Rebounds", "")
    assert "Bases in order: Shot types, Shot zones, Play types, Assist locations, Traditional." in text
    assert (
        "  REB Traditional, CHA: Rebounds ranks 9, -8% vs league (rebounds allowed per 48)."
        in text.splitlines()
    )


async def test_the_fixture_with_the_base_stripped_matches_the_plain_fixture_text(call):
    """Removing every `rebound_types` key (and the REB component) gives byte-identical text."""

    plain = (await call("get_matchup", GAME)).content[0].text

    def strip(matchup):
        matchup["league"]["surface_availability"].pop("rebound_types")
        matchup["league"]["defense_sheet"].pop("rebound_types")
        for team in matchup["teams"]:
            team["defense_sheet"].pop("rebound_types")
        player = cade(matchup)
        player["diet_shares"].pop("rebound_types")
        player["diet_thin"].pop("rebound_types")
        reb = player["scores"]["REB"]
        reb["season"]["components"].pop("rebound_types")
        reb["season"]["blend"] = {"value": -0.05, "thin": False}
        for key in ("REB", "PRA"):
            player["scores"][key]["last_15"]["missing_inputs"].remove("team_defense:rebound_types")

    _, stripped = await read(call, strip)
    assert stripped == plain


@pytest.mark.parametrize(
    ("rank", "words"),
    [
        (30, "allows the most"),
        (27, "allows the 4th-most"),
        (22, "allows the 9th-most"),
        (16, "allows the 15th-most"),
        (15, "allows the 15th-fewest"),
        (3, "allows the 3rd-fewest"),
        (2, "allows the 2nd-fewest"),
        (1, "allows the fewest"),
    ],
)
def test_a_rank_reads_as_words_on_the_one_rank_scale(rank, words):
    assert allows_words(rank) == words


async def test_a_rebound_types_row_in_game_logs_ranks_the_nearest_metric_and_says_so(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"row": "sheet:rebound_types:DefThreePtRebounds", "ranks": [23, 30]}],
    }
    result = await call("query_game_logs", arguments, sheet_filters=True)
    assert not result.is_error, result.content[0].text
    params = transport.game_log_params()[0]
    assert [v for k, v in params if k == "teams_against[]"] == ["OPP_REB"]
    assert [v for k, v in params if k == "rank_filter[]"] == ["1,8"]
    applied = result.structured_content["applied"]["filters"][0]
    assert applied == {
        "row": "sheet:rebound_types:DefThreePtRebounds",
        "metric": "rebounds allowed per 48",
        "words": "ranked 23–30 of 30 in allowing Rebounds allowed (the 8 that allow the most); nearest "
        "metric, not the row's own: Rebounds allowed filter ranks rebounds allowed per 48; the Matchup "
        "ranked defensive rebounds off three-point misses allowed per 48",
        "ranks": [23, 30],
    }
    assert (
        "Filter row sheet:rebound_types:DefThreePtRebounds (ranks rebounds allowed per 48): ranked 23–30 of "
        "30 in allowing Rebounds allowed (the 8 that allow the most); nearest metric, not the row's own: "
        "Rebounds allowed filter ranks rebounds allowed per 48; the Matchup ranked defensive rebounds off "
        "three-point misses allowed per 48." in result.content[0].text.splitlines()
    )
