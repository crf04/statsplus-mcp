"""Play types for TOV, FTA and FTM (crf04/statsplus#416): CHA's Defense Sheet gains `<PlayType>:TOV` rows
(markets TOV) and `<PlayType>:FTT` rows (markets FTA, FTM), either window's cell possibly null, and those
markets may carry a `play_types` component averaged into their Blend. The backend weights that component by
his own turnovers (or trips) by play type and keeps the split server-side, so the answer says his Diet
shares count possessions. Payloads without the rows or the component read as before.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER = {"player": "Cade Cunningham"}

TOV_WEIGHTING = (
    "the score weights each play type by his own turnovers there, which the backend does not send; "
    "his Diet shares count possessions"
)
FTA_WEIGHTING = (
    "the score weights each play type by his own free-throw trips there, which the backend does not send; "
    "his Diet shares count possessions"
)
FTM_WEIGHTING = (
    "the score weights each play type by his own free-throw trips (Synergy has no play-type free-throw "
    "makes) there, which the backend does not send; his Diet shares count possessions"
)


def text_of(result) -> str:
    return result.content[0].text


def market_of(data: dict, market: str) -> dict:
    return next(m for m in data["markets"] if m["market"] == market)


def base_of(market: dict, base: str) -> dict:
    return next(b for b in market["bases"] if b["base"] == base)


def row(key: str, markets: list[str], cell: tuple[float, int] | None) -> dict:
    season = (
        None
        if cell is None
        else {
            "allowed_per_48": 1.0,
            "percent_vs_league_average": cell[0],
            "sigma_deviation": 0.5,
            "rank": cell[1],
        }
    )
    return {"key": key, "label": key, "markets": markets, "season": season, "last_15": None}


# CHA's new rows: (% vs league, rank) per play type; None is a null Season cell. Cade's largest
# play-type share is PnR ball handler (37%), then Misc and Isolation (14% each).
TOV_CELLS = {"PRBallHandler": (14.0, 28), "Isolation": (-6.0, 9), "Misc": (3.0, 17), "Transition": None}
FTT_CELLS = {"PRBallHandler": None, "Misc": None, "Isolation": (21.0, 30), "Transition": (-4.0, 12)}


def component(value: float, thin: bool = False) -> dict:
    return {"value": value, "thin": thin}


def window(traditional: float, play_types: float | None, blend: float) -> dict:
    components = {"traditional": component(traditional)}
    if play_types is not None:
        components["play_types"] = component(play_types)
    return {"components": components, "blend": component(blend), "missing_inputs": []}


def payload(*, rows: bool = True, components: bool = True) -> FixtureTransport:
    """The DET @ CHA Matchup after crf04/statsplus#407, with #416's rows and components when asked."""

    matchup = load("matchup-injuries-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    if rows:
        cha["defense_sheet"]["play_types"] += [
            row(f"{key}:TOV", ["TOV"], cell) for key, cell in TOV_CELLS.items()
        ] + [row(f"{key}:FTT", ["FTA", "FTM"], cell) for key, cell in FTT_CELLS.items()]
    cha["defense_sheet"]["traditional"] += [
        row("OPP_FTA", ["FTA"], (11.2, 29)),
        row("OPP_FTM", ["FTM"], (9.3, 27)),
    ]
    scores = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")["scores"]
    pt = components
    scores["TOV"] = {
        "season": window(0.04, 0.08 if pt else None, 0.06 if pt else 0.04),
        "last_15": window(0.02, None, 0.02),
    }
    scores["FTA"] = {
        "season": window(0.11, 0.05 if pt else None, 0.08 if pt else 0.11),
        "last_15": window(0.09, None, 0.09),
    }
    scores["FTM"] = {
        "season": window(0.09, 0.05 if pt else None, 0.07 if pt else 0.09),
        "last_15": window(0.08, None, 0.08),
    }
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


@pytest.mark.parametrize(
    ("sheet_filters", "chain", "chain_words"),
    [
        (
            True,
            {"row": "sheet:play_types:PRBallHandler:TOV", "filter_match": "exact"},
            "exact filter: row sheet:play_types:PRBallHandler:TOV (ranks the same Season metric)",
        ),
        (
            False,
            {
                "filter": "Traditional: Turnovers forced",
                "filter_match": "nearest",
                "nearest_reason": "Turnovers forced filter ranks turnovers forced per 48; the Matchup ranked "
                "PnR ball handler turnovers forced per 48",
            },
            "nearest filter: Traditional: Turnovers forced (Turnovers forced filter ranks turnovers forced per "
            "48; the Matchup ranked PnR ball handler turnovers forced per 48)",
        ),
    ],
)
async def test_tov_blends_play_types_and_names_his_turnover_weighting(
    call, sheet_filters, chain, chain_words
):
    result = await call(
        "get_matchup", {**GAME, **PLAYER, "market": "TOV"}, via=payload(), sheet_filters=sheet_filters
    )
    data, text = result.structured_content, text_of(result)
    tov = market_of(data, "TOV")
    assert tov["season"] == {"value": 0.06, "label": "+6% vs league (favourable)", "thin": False}
    assert tov["components"]["Play types"] == {"value": 0.08, "thin": False}
    assert tov["drivers"][0] == {
        "base": "Play types",
        "slice": "PnR ball handler",
        "metric": "PnR ball handler turnovers forced per 48",
        "opponent_rank": 28,
        "vs_league": "+14%",
        "diet_share": "37%",
        "weighting": TOV_WEIGHTING,
        **chain,
    }
    assert tov["drivers"][1]["base"] == "Traditional"
    lines = text.splitlines()
    assert (
        "TOV: Season +6% vs league (favourable); Last 15 agrees: +2% vs league (favourable). By Base: "
        "Shot types none, Shot zones none, Play types +8%, Assist locations none, Traditional +4%."
    ) in lines
    assert (
        "  TOV driven by Play types (PnR ball handler): CHA ranks 28 in PnR ball handler turnovers forced per 48 "
        f"(+14% vs league), 37% of his Play types Diet ({TOV_WEIGHTING}); {chain_words}."
    ) in lines
    play_types = base_of(tov, "Play types")
    assert play_types["weighting"] == TOV_WEIGHTING
    # Every slice of his Diet reads its turnover row; Transition's cell is null, the rest have no row.
    assert play_types["slices"][:4] == [
        {"slice": "PnR ball handler", "opponent_rank": 28, "vs_league": "+14%"},
        {"slice": "Isolation", "opponent_rank": 9, "vs_league": "-6%"},
        {"slice": "Misc", "opponent_rank": 17, "vs_league": "+3%"},
        {"slice": "Transition", "opponent_rank": None, "vs_league": None},
    ]
    assert (
        f"  TOV Play types, CHA by slice of his Diet ({TOV_WEIGHTING}): PnR ball handler ranks 28, +14% vs league; "
        "Isolation ranks 9, -6% vs league; Misc ranks 17, +3% vs league; Transition no opponent row; "
        "Spot up no opponent row; Handoff no opponent row; Post up no opponent row; Cut no opponent row; "
        "Off screen no opponent row; PnR roll man no opponent row; Putback no opponent row."
    ) in lines


@pytest.mark.parametrize(
    ("market", "season", "weighting"),
    [
        ("FTA", "+8% vs league (favourable)", FTA_WEIGHTING),
        ("FTM", "+7% vs league (favourable)", FTM_WEIGHTING),
    ],
)
async def test_free_throws_read_trip_rows_and_skip_null_cells(call, market, season, weighting):
    result = await call(
        "get_matchup", {**GAME, **PLAYER, "market": market}, via=payload(), sheet_filters=True
    )
    data, text = result.structured_content, text_of(result)
    m = market_of(data, market)
    assert m["season"]["label"] == season
    # PnR ball handler and Misc trip cells are null, so his next-largest slice with a row drives.
    assert m["drivers"][0] == {
        "base": "Traditional",
        "slice": "FT attempts" if market == "FTA" else "FT made",
        "metric": "free throw attempts allowed per 48"
        if market == "FTA"
        else "free throws made allowed per 48",
        "opponent_rank": 29 if market == "FTA" else 27,
        "vs_league": "+11%" if market == "FTA" else "+9%",
        "diet_share": None,
        "row": f"sheet:traditional:OPP_{market}",
        "filter_match": "exact",
    }
    assert m["drivers"][1] == {
        "base": "Play types",
        "slice": "Isolation",
        "metric": "Isolation FT trips allowed per 48",
        "opponent_rank": 30,
        "vs_league": "+21%",
        "diet_share": "14%",
        "weighting": weighting,
        "row": "sheet:play_types:Isolation:FTT",
        "filter_match": "exact",
    }
    assert base_of(m, "Play types")["slices"][:4] == [
        {"slice": "PnR ball handler", "opponent_rank": None, "vs_league": None},
        {"slice": "Isolation", "opponent_rank": 30, "vs_league": "+21%"},
        {"slice": "Misc", "opponent_rank": None, "vs_league": None},
        {"slice": "Transition", "opponent_rank": 12, "vs_league": "-4%"},
    ]
    assert (
        f"  {market} driven by Play types (Isolation): CHA ranks 30 in Isolation FT trips allowed per 48 "
        f"(+21% vs league), 14% of his Play types Diet ({weighting}); exact filter: row "
        "sheet:play_types:Isolation:FTT (ranks the same Season metric)."
    ) in text.splitlines()


@pytest.mark.parametrize("components", [True, False])
async def test_every_field_of_the_answer_is_in_its_text(call, components):
    result = await call(
        "get_matchup", {**GAME, **PLAYER}, via=payload(components=components), sheet_filters=True
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_free_throw_trips_without_sheet_filters_chain_to_free_throw_attempts(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "FTA"}, via=payload())
    driver = market_of(result.structured_content, "FTA")["drivers"][1]
    assert {k: driver[k] for k in ("filter", "filter_match", "nearest_reason")} == {
        "filter": "Traditional: Free throw attempts allowed",
        "filter_match": "nearest",
        "nearest_reason": "Free throw attempts allowed filter ranks free throw attempts allowed per 48; "
        "the Matchup ranked Isolation FT trips allowed per 48",
    }


@pytest.mark.parametrize("rows", [True, False])
async def test_a_market_without_a_play_types_component_reads_as_before(call, rows):
    result = await call(
        "get_matchup", {**GAME, **PLAYER, "market": "TOV"}, via=payload(rows=rows, components=False)
    )
    data, text = result.structured_content, text_of(result)
    tov = market_of(data, "TOV")
    assert tov["components"]["Play types"] is None
    assert [d["base"] for d in tov["drivers"]] == ["Traditional"]
    assert [b["base"] for b in tov["bases"]] == ["Traditional"]
    assert (
        "TOV: Season +4% vs league (favourable); Last 15 agrees: +2% vs league (favourable). By Base: "
        "Shot types none, Shot zones none, Play types none, Assist locations none, Traditional +4%."
    ) in text.splitlines()
    assert "his own turnovers" not in text


async def test_turnover_rows_are_not_a_defences_softest_slice(call):
    transport = payload()
    cha = next(t for t in transport.matchups["0022501151"]["teams"] if t["tricode"] == "CHA")
    # Far above league: would top the softest list if turnovers forced counted as allowed.
    cha["defense_sheet"]["play_types"].append(row("Postup:TOV", ["TOV"], (95.0, 30)))
    result = await call("get_matchup", GAME, via=transport)
    softest = [
        s for t in result.structured_content["teams"] for s in t["opponent_softest"] + t["opponent_toughest"]
    ]
    assert not any("turnovers forced" in s["metric"] for s in softest)


async def test_query_game_logs_ranks_a_play_type_turnover_row(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"row": "sheet:play_types:PRBallHandler:TOV", "ranks": [21, 30]}],
    }
    result = await call("query_game_logs", arguments, sheet_filters=True)
    assert not result.is_error, text_of(result)
    params = transport.game_log_params()[0]
    assert [v for k, v in params if k == "teams_against[]"] == ["sheet:play_types:PRBallHandler:TOV"]
    applied = result.structured_content["applied"]["filters"][0]
    assert applied["metric"] == "PnR ball handler turnovers forced per 48"


async def test_get_slate_states_the_turnover_weighting_once(call):
    result = await call("get_slate", {"date": "2026-04-10", "market": "TOV"}, via=payload())
    data, text = result.structured_content, text_of(result)
    cade = next(e for e in data["top"] if e["player"] == "Cade Cunningham")
    assert cade["score"] == {"value": 0.06, "label": "+6% vs league (favourable)"}
    assert [b["base"] for b in cade["bases"]] == ["Play types", "Traditional"]
    assert f"Play types: {TOV_WEIGHTING}." in data["limits"]
    assert text.count("his own turnovers") == 1
    assert missing_from_text(data, text) == []
