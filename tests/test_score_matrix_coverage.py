"""Score Matrix coverage (crf04/statsplus#407): the backend adds eight Traditional rows (points, assists, makes,
attempts and free throws allowed per 48), a Traditional component on the markets they bear on, scores for FGM,
FG2M, FTA and FTM, and a `blend` on the defensive markets. Today's payload (no new rows, no defensive `blend`)
still reads as before: test_tools' defensive-market test and test_shooting_markets cover it.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER = {"player": "Cade Cunningham"}


def text_of(result) -> str:
    return result.content[0].text


def market_of(data: dict, market: str) -> dict:
    return next(m for m in data["markets"] if m["market"] == market)


def row(key: str, markets: list[str], per_48: float, vs_league: float, rank: int) -> dict:
    return {
        "key": key,
        "label": key,
        "markets": markets,
        "season": {
            "allowed_per_48": per_48,
            "percent_vs_league_average": vs_league,
            "sigma_deviation": 0.5,
            "rank": rank,
        },
        "last_15": None,
    }


# The contract table's eight rows, as CHA's Defense Sheet would carry them.
NEW_ROWS = [
    row("OPP_PTS", ["PTS", "PA", "PR", "PRA"], 117.2, 3.1, 19),
    row("OPP_AST", ["AST", "PA", "RA", "PRA"], 27.4, -4.2, 11),
    row("OPP_FGM", ["FGM"], 43.1, 2.0, 18),
    row("OPP_FGA", ["FGA"], 90.5, 1.2, 17),
    row("OPP_FG3M", ["3PM"], 13.9, 6.4, 25),
    row("OPP_FG3A", ["FG3A"], 38.0, 5.1, 24),
    row("OPP_FTM", ["FTM"], 17.8, 9.3, 27),
    row("OPP_FTA", ["FTA"], 23.6, 11.2, 29),
]


def component(value: float) -> dict:
    return {"value": value, "thin": False}


def window(components: dict[str, float], blend: float) -> dict:
    return {
        "components": {base: component(v) for base, v in components.items()},
        "blend": component(blend),
        "missing_inputs": [],
    }


def new_payload() -> FixtureTransport:
    """The scheduled DET @ CHA Matchup as the backend serves it after crf04/statsplus#407."""

    matchup = load("matchup-injuries-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    cha["defense_sheet"]["traditional"] += deepcopy(NEW_ROWS)
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    scores = cade["scores"]
    scores["PTS"]["season"]["components"]["traditional"] = component(0.03)
    scores["TOV"]["season"]["blend"] = component(0.04)
    scores["FTA"] = {
        "season": window({"traditional": 0.11}, 0.11),
        "last_15": window({"traditional": 0.09}, 0.09),
    }
    scores["FGM"] = {
        "season": window({"shot_zones": 0.05, "shot_types": 0.01, "traditional": 0.02}, 0.0267),
        "last_15": window({"traditional": 0.01}, 0.01),
    }
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    return transport


async def test_a_defensive_market_with_a_blend_reads_it_like_any_other(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=new_payload())
    data, text = result.structured_content, text_of(result)
    tov = next(m for m in data["markets"] if m["market"] == "TOV")
    assert tov["season"] == {"value": 0.04, "label": "+4% vs league (favourable)", "thin": False}
    assert "TOV: Season +4% vs league (favourable)." in text
    assert "no Blend" not in text
    assert not any("no Blend for defensive markets" in limit for limit in data["limits"])
    assert missing_from_text(data, text) == []


async def test_points_name_their_traditional_row_in_words(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=new_payload())
    data, text = result.structured_content, text_of(result)
    pts = market_of(data, "PTS")
    traditional = next(b for b in pts["bases"] if b["base"] == "Traditional")
    assert traditional["slices"] == [
        {"slice": "Points", "metric": "points allowed per 48", "opponent_rank": 19, "vs_league": "+3%"}
    ]
    assert (
        "PTS: Season +8% vs league (favourable). By Base: Shot types +5%, Shot zones +7%, Play types +12%, "
        "Assist locations none, Traditional +3%."
    ) in text.splitlines()


@pytest.mark.parametrize(
    ("sheet_filters", "chain"),
    [
        (True, {"row": "sheet:traditional:OPP_FTA", "filter_match": "exact"}),
        (False, {"filter": "Traditional: Free throw attempts allowed", "filter_match": "exact"}),
    ],
)
async def test_a_free_throw_score_is_driven_by_its_traditional_row(call, sheet_filters, chain):
    result = await call(
        "get_matchup", {**GAME, **PLAYER, "market": "FTA"}, via=new_payload(), sheet_filters=sheet_filters
    )
    data, text = result.structured_content, text_of(result)
    fta = market_of(data, "FTA")
    assert fta["season"] == {"value": 0.11, "label": "+11% vs league (favourable)", "thin": False}
    assert fta["drivers"] == [
        {
            "base": "Traditional",
            "slice": "FT attempts",
            "metric": "free throw attempts allowed per 48",
            "opponent_rank": 29,
            "vs_league": "+11%",
            "diet_share": None,
            **chain,
        }
    ]
    assert (
        "FTA: Season +11% vs league (favourable); Last 15 agrees: +9% vs league (favourable). By Base: "
        "Shot types none, Shot zones none, Play types none, Assist locations none, Traditional +11%."
    ) in text.splitlines()
    assert "has no FTA score" not in text
    assert "CHA ranks 29 in free throw attempts allowed per 48 (+11% vs league)" in text
    assert missing_from_text({**data, "markets": [fta]}, text) == []


async def test_a_traditional_row_with_no_named_filter_chains_by_its_sheet_row(call):
    result = await call(
        "get_matchup", {**GAME, **PLAYER, "market": "FGM"}, via=new_payload(), sheet_filters=True
    )
    fgm = market_of(result.structured_content, "FGM")
    assert fgm["season"]["label"] == "+3% vs league (favourable)"
    driver = next(d for d in fgm["drivers"] if d["base"] == "Traditional")
    assert (driver["slice"], driver["metric"], driver["row"]) == (
        "FG made",
        "field goals made allowed per 48",
        "sheet:traditional:OPP_FGM",
    )
    assert (
        "  FGM driven by Traditional (FG made): CHA ranks 18 in field goals made allowed per 48 (+2% vs league), "
        "no Diet share for this Base; exact filter: row sheet:traditional:OPP_FGM (ranks the same Season metric)."
    ) in text_of(result).splitlines()
    offline = await call("get_matchup", {**GAME, **PLAYER, "market": "FGM"}, via=new_payload())
    driver = next(
        d for d in market_of(offline.structured_content, "FGM")["drivers"] if d["base"] == "Traditional"
    )
    assert (driver["filter"], driver["filter_match"]) == ("Traditional: Points allowed", "nearest")
    assert (
        "no Diet share for this Base; nearest filter: Traditional: Points allowed (Points allowed filter ranks "
        "points allowed per 48; the Matchup ranked field goals made allowed per 48)."
    ) in text_of(offline)


@pytest.mark.parametrize(
    ("key", "label", "metric"),
    [
        ("OPP_PTS", "Points", "points allowed per 48"),
        ("OPP_AST", "Assists", "assists allowed per 48"),
        ("OPP_FGM", "FG made", "field goals made allowed per 48"),
        ("OPP_FGA", "FG attempts", "field goal attempts allowed per 48"),
        ("OPP_FG3M", "3s made", "3PT makes allowed per 48"),
        ("OPP_FG3A", "3PT attempts", "3PT attempts allowed per 48"),
        ("OPP_FTM", "FT made", "free throws made allowed per 48"),
        ("OPP_FTA", "FT attempts", "free throw attempts allowed per 48"),
        ("OPP_REB", "Rebounds", "rebounds allowed per 48"),
        ("OPP_TOV", "Turnovers", "turnovers forced per 48"),
    ],
)
def test_each_traditional_row_has_a_label_and_a_metric_in_words(key, label, metric):
    from statsplus_mcp.vocabulary import row_metric, slice_label

    assert (slice_label("traditional", key), row_metric("traditional", key)) == (label, metric)


async def test_query_game_logs_ranks_a_new_traditional_row(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"row": "sheet:traditional:OPP_FTM", "ranks": [21, 30]}],
    }
    result = await call("query_game_logs", arguments, sheet_filters=True)
    assert not result.is_error, text_of(result)
    params = transport.game_log_params()[0]
    assert [v for k, v in params if k == "teams_against[]"] == ["sheet:traditional:OPP_FTM"]
    assert [v for k, v in params if k == "rank_filter[]"] == ["1,10"]
    applied = result.structured_content["applied"]["filters"][0]
    assert (applied["row"], applied["metric"]) == (
        "sheet:traditional:OPP_FTM",
        "free throws made allowed per 48",
    )


def with_scores(**markets: dict) -> FixtureTransport:
    transport = new_payload()
    cade = next(p for p in transport.matchups["0022501151"]["players"] if p["name"] == "Cade Cunningham")
    cade["scores"].update(markets)
    return transport


@pytest.mark.parametrize(
    ("market", "scores", "driver"),
    [
        (
            "FGA",
            {"season": window({"traditional": 0.012}, 0.012), "last_15": None},
            {
                "base": "Traditional",
                "slice": "FG attempts",
                "metric": "field goal attempts allowed per 48",
                "opponent_rank": 17,
                "vs_league": "+1%",
                "diet_share": None,
                "filter": "Traditional: Points allowed",
                "filter_match": "nearest",
                "nearest_reason": "Points allowed filter ranks points allowed per 48; the Matchup ranked field goal "
                "attempts allowed per 48",
            },
        ),
        (
            "FTM",
            {"season": window({"traditional": 0.093}, 0.093), "last_15": None},
            {
                "base": "Traditional",
                "slice": "FT made",
                "metric": "free throws made allowed per 48",
                "opponent_rank": 27,
                "vs_league": "+9%",
                "diet_share": None,
                "filter": "Traditional: Free throw attempts allowed",
                "filter_match": "nearest",
                "nearest_reason": "Free throw attempts allowed filter ranks free throw attempts allowed per 48; the "
                "Matchup ranked free throws made allowed per 48",
            },
        ),
    ],
)
async def test_a_traditional_row_with_no_named_filter_falls_back_to_the_nearest(call, market, scores, driver):
    result = await call(
        "get_matchup", {**GAME, **PLAYER, "market": market}, via=with_scores(**{market: scores})
    )
    assert market_of(result.structured_content, market)["drivers"] == [driver]


async def test_a_free_throw_makes_score_renders(call):
    ftm = {"season": window({"traditional": 0.093}, 0.093), "last_15": window({"traditional": 0.05}, 0.05)}
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "FTM"}, via=with_scores(FTM=ftm))
    data, text = result.structured_content, text_of(result)
    assert market_of(data, "FTM")["season"] == {
        "value": 0.093,
        "label": "+9% vs league (favourable)",
        "thin": False,
    }
    assert (
        "FTM: Season +9% vs league (favourable); Last 15 agrees: +5% vs league (favourable). By Base: "
        "Shot types none, Shot zones none, Play types none, Assist locations none, Traditional +9%."
    ) in text.splitlines()
    assert "has no FTM score" not in text


async def test_a_two_point_makes_score_renders(call):
    fg2m = {"season": window({"shot_zones": 0.04, "shot_types": -0.02}, 0.01), "last_15": None}
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "FG2M"}, via=with_scores(FG2M=fg2m))
    data, text = result.structured_content, text_of(result)
    assert market_of(data, "FG2M")["season"] == {
        "value": 0.01,
        "label": "+1% vs league (favourable)",
        "thin": False,
    }
    assert (
        "FG2M: Season +1% vs league (favourable). By Base: Shot types -2%, Shot zones +4%, Play types none, "
        "Assist locations none, Traditional none."
    ) in text.splitlines()
    assert "has no FG2M score" not in text


async def test_field_goal_makes_read_his_mix_of_2s_and_3s(call):
    """The contract's FGM shot types are his mix of 2s and 3s: CHA allows 20% fewer 2PT makes (rank 4) and
    20% more 3PT makes (rank 26), so a 25/75 split of his makes reads +10%, not the 2PT row's -20%."""

    transport = new_payload()
    matchup = transport.matchups["0022501151"]
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    fgm = cade["scores"]["FGM"]["season"]
    fgm["components"]["shot_types"] = {
        "value": 0.10,
        "thin": False,
        "slices": [
            {"key": key, "percent_vs_league_average": 10.0}
            for key in ("Pullups", "Catch and Shoot", "Less Than 10 ft")
        ],
    }
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    for sheet_row in cha["defense_sheet"]["shot_types"]:
        stat = sheet_row["key"].rsplit(":", 1)[-1]
        if stat in {"FG2M", "FG3M"}:
            sheet_row["markets"].append("FGM")
            sheet_row["season"]["percent_vs_league_average"] = -20.0 if stat == "FG2M" else 20.0
            sheet_row["season"]["rank"] = 4 if stat == "FG2M" else 26
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "FGM"}, via=transport, sheet_filters=True)
    market, text = market_of(result.structured_content, "FGM"), text_of(result)
    assert next(d for d in market["drivers"] if d["base"] == "Shot types") == {
        "base": "Shot types",
        "slice": "Pull-ups",
        "metric": "his mix of 2s and 3s",
        "opponent_rank": None,
        "vs_league": "+10%",
        "diet_share": "47%",
        "row": "sheet:shot_types:Pullups:PTS",
        "filter_match": "nearest",
        "nearest_reason": "the filter ranks team points allowed per 48, not his mix of 2s and 3s",
    }
    assert next(b for b in market["bases"] if b["base"] == "Shot types") == {
        "base": "Shot types",
        "slices": [
            {"slice": "Pull-ups", "opponent_rank": None, "vs_league": "+10%", "his_mix": True},
            {"slice": "Less Than 10 ft", "opponent_rank": None, "vs_league": "+10%", "his_mix": True},
            {"slice": "Catch & shoot", "opponent_rank": None, "vs_league": "+10%", "his_mix": True},
        ],
        "his_mix": True,
    }
    assert (
        "  FGM driven by Shot types (Pull-ups): CHA allows +10% vs league for his mix of 2s and 3s, 47% of his "
        "Shot types Diet; nearest filter: row sheet:shot_types:Pullups:PTS (the filter ranks team points allowed "
        "per 48, not his mix of 2s and 3s)."
    ) in text.splitlines()
