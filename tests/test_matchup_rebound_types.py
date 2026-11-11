"""get_matchup states the Rebound types rows and rebound diet (crf04/statsplus-mcp#88, crf04/statsplus#234).

`matchup-rebound-types-0022501151.json` is DET @ CHA with the `rebound_types` base in `assist_locations`'
shape, in the CONTEXT-ONLY state of #234 (the REB score is still the traditional component alone): each
team's six slices sum to its traditional OPP_REB (CHA 12.0022, DET 15.4108), CHA allows the 4th-most
defensive rebounds off three-point misses (rank 27) and Cade Cunningham's rebound diet is led by those
misses (38%). `switched` derives the SWITCHED state (REB and PRA carry a `rebound_types` component in
place of the traditional one); dropping his diet from either state gives the FALLBACK state (traditional
only).
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from statsplus_mcp.vocabulary import allows_words

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
TEAM = {"game": "DET @ CHA", "date": "2026-04-10"}
LABELS = [
    "DREB off 2PT misses",
    "DREB off 3PT misses",
    "DREB off FT misses",
    "OREB off 2PT misses",
    "OREB off 3PT misses",
    "OREB off FT misses",
]
REB_DRIVER_LINE = (
    "  REB driven by Rebound types (DREB off 3PT misses): CHA allows the 4th-most defensive rebounds off "
    "three-point misses (rank 27 of 30, +5% vs league), 38% of his Rebound types Diet, contribution +2% "
    "(share x % vs league); nearest filter: "
    "Traditional: Rebounds allowed (Rebounds allowed filter ranks rebounds allowed per 48; the Matchup "
    "ranked defensive rebounds off three-point misses allowed per 48)."
)
DIET_ORDER_SLICES = {
    "DREB off 3PT misses": (27, "+5%"),
    "DREB off 2PT misses": (7, "-11%"),
    "OREB off 2PT misses": (6, "-20%"),
    "OREB off 3PT misses": (10, "-11%"),
    "DREB off FT misses": (13, "-4%"),
    "OREB off FT misses": (4, "-28%"),
}
SLICES_LINE = (
    "DREB off 3PT misses ranks 27, +5% vs league; DREB off 2PT misses ranks 7, -11% vs league; "
    "OREB off 2PT misses ranks 6, -20% vs league; OREB off 3PT misses ranks 10, -11% vs league; "
    "DREB off FT misses ranks 13, -4% vs league; OREB off FT misses ranks 4, -28% vs league"
)
SHEET_ORDER_LINE = (
    "DREB off 2PT misses ranks 7, -11% vs league; DREB off 3PT misses ranks 27, +5% vs league; "
    "DREB off FT misses ranks 13, -4% vs league; OREB off 2PT misses ranks 6, -20% vs league; "
    "OREB off 3PT misses ranks 10, -11% vs league; OREB off FT misses ranks 4, -28% vs league"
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


def switched(matchup):
    """The #447 switch: REB (and PRA through its combo part) score on `rebound_types` instead of traditional."""

    scores = cade(matchup)["scores"]
    scores["REB"]["season"]["components"] = {"rebound_types": {"value": 0.06, "thin": False}}
    scores["REB"]["season"]["blend"] = {"value": 0.06, "thin": False}
    scores["PRA"]["season"]["components"]["rebound_types"] = scores["PRA"]["season"]["components"].pop(
        "traditional"
    )


def no_diet(matchup):
    del cade(matchup)["diet_shares"]["rebound_types"]


async def read(call, mutate=None, arguments=GAME):
    result = await call("get_matchup", arguments, via=served(mutate))
    assert not result.is_error, result.content[0].text
    return result.structured_content, result.content[0].text


def market(data, name):
    return next(m for m in data["markets"] if m["market"] == name)


def test_the_fixtures_six_slices_sum_to_each_teams_traditional_rebounds():
    matchup = load("matchup-rebound-types-0022501151.json")
    for team in matchup["teams"]:
        sheet = team["defense_sheet"]
        total = next(r for r in sheet["traditional"] if r["key"] == "OPP_REB")["season"]["allowed_per_48"]
        assert round(sum(r["season"]["allowed_per_48"] for r in sheet["rebound_types"]), 4) == total
    league = matchup["league"]["defense_sheet"]
    average = next(r for r in league["traditional"] if r["key"] == "OPP_REB")["season"]
    assert (
        round(sum(r["season"]["average_allowed_per_48"] for r in league["rebound_types"]), 4)
        == (average["average_allowed_per_48"])
    )


async def test_the_six_slices_carry_their_labels_in_his_diet(call):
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
    assert sorted(s["slice"] for s in rebound["slices"]) == sorted(LABELS)
    assert (
        "  Rebound types: DREB off 3PT misses 38% (league 30%, +0.8 SD); DREB off 2PT misses 34% "
        "(league 46%, -0.9 SD); OREB off 2PT misses 10% (league 9%, +0.2 SD); OREB off 3PT misses 8% "
        "(league 5%, +0.6 SD); DREB off FT misses 6% (league 7%, -0.2 SD); OREB off FT misses 4% "
        "(league 3%, +0.2 SD)." in text.splitlines()
    )
    assert missing_from_text(data, text) == []


async def test_context_only_the_reb_score_stays_traditional_and_no_rebound_driver_is_claimed(call):
    data, text = await read(call)
    reb = market(data, "REB")
    assert list(reb["components"]) == [
        "Shot types",
        "Shot zones",
        "Play types",
        "Assist locations",
        "Traditional",
    ]
    assert reb["components"]["Traditional"] == {"value": -0.05, "thin": False}
    assert [d["base"] for d in reb["drivers"]] == ["Traditional"]
    assert "REB driven by Rebound types" not in text
    # ...but the rows are still stated for the market.
    assert market(data, "REB")["bases"][-1]["base"] == "Rebound types"
    assert f"  REB Rebound types, CHA by slice of his Diet: {SLICES_LINE}." in text.splitlines()
    assert missing_from_text(data, text) == []


async def test_switched_a_reb_driver_names_the_slice_its_rank_in_words_and_the_diet_share(call):
    data, text = await read(call, switched)
    reb = market(data, "REB")
    assert reb["components"]["Rebound types"] == {"value": 0.06, "thin": False}
    assert reb["components"]["Traditional"] is None
    assert reb["drivers"] == [
        {
            "base": "Rebound types",
            "slice": "DREB off 3PT misses",
            "metric": "defensive rebounds off three-point misses allowed per 48",
            "opponent_rank": 27,
            "vs_league": "+5%",
            "diet_share": "38%",
            "contribution": "+2%",
            "filter": "Traditional: Rebounds allowed",
            "filter_match": "nearest",
            "nearest_reason": "Rebounds allowed filter ranks rebounds allowed per 48; the Matchup ranked "
            "defensive rebounds off three-point misses allowed per 48",
        },
        # The largest contribution, 34% x -11%, pulls against the +6% score: listed second and said so.
        {
            "base": "Rebound types",
            "slice": "DREB off 2PT misses",
            "metric": "defensive rebounds off two-point misses allowed per 48",
            "opponent_rank": 7,
            "vs_league": "-11%",
            "diet_share": "34%",
            "contribution": "-4%",
            "against_score": "+6%",
            "filter": "Traditional: Rebounds allowed",
            "filter_match": "nearest",
            "nearest_reason": "Rebounds allowed filter ranks rebounds allowed per 48; the Matchup ranked "
            "defensive rebounds off two-point misses allowed per 48",
        },
    ]
    assert REB_DRIVER_LINE in text.splitlines()
    assert (
        "REB: Season +6% vs league (favourable). By Base: Shot types none, Shot zones none, Play types "
        "none, Assist locations none, Traditional none, Rebound types +6%." in text.splitlines()
    )
    assert missing_from_text(data, text) == []


async def test_switched_the_driver_stays_nearest_when_sheet_filters_are_on(call):
    result = await call("get_matchup", GAME, via=served(switched), sheet_filters=True)
    driver = market(result.structured_content, "REB")["drivers"][0]
    assert driver["filter"] == "Traditional: Rebounds allowed"
    assert driver["filter_match"] == "nearest"
    assert "row" not in driver


async def test_fallback_without_a_diet_the_score_is_traditional_and_the_rows_stand_alone(call):
    data, text = await read(call, no_diet)
    lines = text.splitlines()
    assert [b["base"] for b in data["diet"]] == ["Shot types", "Shot zones", "Play types", "Assist locations"]
    assert market(data, "REB")["components"]["Traditional"] == {"value": -0.05, "thin": False}
    assert [d["base"] for d in market(data, "REB")["drivers"]] == ["Traditional"]
    assert market(data, "REB")["bases"][-1] == {
        "base": "Rebound types",
        "slices": [
            {"slice": label, "opponent_rank": rank, "vs_league": pct}
            for label, (rank, pct) in sorted(
                DIET_ORDER_SLICES.items(), key=lambda item: LABELS.index(item[0])
            )
        ],
        "diet_unavailable": "his Rebound types Diet is unavailable",
    }
    assert (
        f"  REB Rebound types, CHA by slice, Defense Sheet order (his Rebound types Diet is unavailable): "
        f"{SHEET_ORDER_LINE}." in lines
    )
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize("name", ["REB", "PR", "RA", "PRA"])
async def test_the_rows_are_stated_for_every_rebound_market(call, name):
    def with_market(matchup):
        scores = cade(matchup)["scores"]
        if name not in scores:  # Cade carries no PR or RA score; give him the REB block's shape
            scores[name] = deepcopy(scores["REB"])

    data, text = await read(call, with_market)
    assert market(data, name)["bases"][-1] == {
        "base": "Rebound types",
        "slices": [
            {"slice": label, "opponent_rank": rank, "vs_league": pct}
            for label, (rank, pct) in DIET_ORDER_SLICES.items()
        ],
    }
    assert f"  {name} Rebound types, CHA by slice of his Diet: {SLICES_LINE}." in text.splitlines()
    assert missing_from_text(data, text) == []


async def test_other_markets_do_not_state_rebound_rows(call):
    data, text = await read(call)
    for name in ("PTS", "AST", "3PM", "TOV"):
        assert "Rebound types" not in [b["base"] for b in market(data, name)["bases"]]
    assert not [line for line in text.splitlines() if line.startswith(("  PTS Rebound", "  AST Rebound"))]


async def test_a_thin_rebound_diet_is_flagged_beside_every_number_it_qualifies(call):
    def thin(matchup):
        switched(matchup)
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
            "38% of his Rebound types Diet,",
            "38% of his Rebound types Diet (thin: his Diet rests on few rebounds per game),",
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
        switched(matchup)
        cade(matchup)["scores"]["REB"]["season"]["components"]["rebound_types"]["thin"] = True

    _, text = await read(call, thin)
    assert "Traditional none, Rebound types +6% [low confidence]." in text


async def test_unavailable_opponent_rows_are_stated_in_the_sentence_that_names_the_base(call):
    def no_rows(matchup):
        cha(matchup)["defense_sheet"]["rebound_types"] = []
        cade(matchup)["scores"]["REB"]["season"]["missing_inputs"] = ["team_defense:rebound_types"]

    data, text = await read(call, no_rows)
    assert market(data, "REB")["bases"][-1] == {
        "base": "Rebound types",
        "slices": [],
        "unavailable": "the opponent's Rebound types rows are unavailable",
    }
    assert (
        "  REB Rebound types, CHA: unavailable (the opponent's Rebound types rows are unavailable)."
        in text.splitlines()
    )
    assert market(data, "REB")["missing_inputs"] == ["opponent defense for Rebound types"]
    assert missing_from_text(data, text) == []


async def test_no_opponent_rows_and_no_diet_say_both(call):
    def neither(matchup):
        no_diet(matchup)
        cha(matchup)["defense_sheet"]["rebound_types"] = []

    data, text = await read(call, neither)
    assert (
        "  REB Rebound types, CHA: unavailable (the opponent's Rebound types rows are unavailable and his "
        "Rebound types Diet is unavailable)." in text.splitlines()
    )
    assert missing_from_text(data, text) == []


async def test_a_response_without_the_base_reads_exactly_as_origin_main_did(call):
    """The expected text and structured output were captured by running origin/main (bb56ecc) on the
    plain DET @ CHA fixture; they are frozen in `matchup-0022501151-origin-main-bb56ecc.json`, with the
    slice-limit sentence since updated by hand for crf04/statsplus#454, the team view's full Defense
    Sheet (crf04/statsplus#462), the player view's drivers by contribution and its Reading line naming
    them (crf04/statsplus#497) recorded into it."""

    frozen = load("matchup-0022501151-origin-main-bb56ecc.json")
    for name, arguments in (("player", GAME), ("team", TEAM)):
        result = await call("get_matchup", arguments)
        assert result.content[0].text == frozen[name]["text"], name
        assert (
            json.loads(json.dumps(result.structured_content, sort_keys=True)) == frozen[name]["structured"]
        ), name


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


def test_the_vocabulary_resource_states_the_rebound_types_chaining_exception_in_both_modes():
    from statsplus_mcp import vocabulary

    exact = vocabulary.vocabulary_markdown(sheet_filters=True)
    assert (
        "Rebound types rows are the one exception: they have no game-log equivalent, so they always rank "
        "the closest metric, rebounds allowed per 48 (Traditional: Rebounds allowed, OPP_REB), and the "
        "answer says so." in exact
    )
    assert (
        "The Bases are Shot types, Shot zones, Play types, Assist locations and Traditional, plus Rebound types"
        in exact
    )
    nearest = vocabulary.vocabulary_markdown(sheet_filters=False)
    assert (
        "| Rebound types | defensive rebounds off two-point misses allowed per 48 | Traditional: Rebounds allowed | nearest:"
        in nearest
    )


def test_the_server_instructions_state_the_rebound_types_exception_when_sheet_filters_are_on():
    from statsplus_mcp.server import instructions

    text = instructions(sheet_filters=True)
    assert (
        "the game logs then rank the same metric as the Matchup." in text
        and "Rebound types rows are the one exception" in text
    )
    assert (
        "they have no game-log equivalent, so they always rank the closest metric, rebounds allowed per 48 "
        "(Traditional: Rebounds allowed, OPP_REB), and the answer says so. A rebound driver carries that "
        "`filter`, not a `row`." in text
    )
