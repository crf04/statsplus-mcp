"""Shot types slices read the opponent's overall row for the market, with its 1-30 rank
(crf04/statsplus#454): `<slice>:PTS` for PTS, PA, PR and PRA, `<slice>:FGA` and `<slice>:FGM` for those
markets, and before the backend sends those two, the ranked FG2*/FG3* row furthest from league average.
The backend's per-slice `slices` for his mix of 2s and 3s still ride the score cell; no read uses them."""

from __future__ import annotations

from copy import deepcopy

import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load, with_shot_type_mix, with_shot_type_points
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
POINTS_SLICES = [
    {"slice": "Pull-ups", "opponent_rank": 28, "vs_league": "+11%"},
    {"slice": "Less Than 10 ft", "opponent_rank": 12, "vs_league": "-3%"},
    {"slice": "Catch & shoot", "opponent_rank": 16, "vs_league": "+0.6%"},
]
POINTS_LINE = (
    "  {market} Shot types, CHA by slice of his Diet: Pull-ups ranks 28, +11% vs league; "
    "Less Than 10 ft ranks 12, -3% vs league; Catch & shoot ranks 16, +0.6% vs league."
)
# CHA's overall attempts rows, as the backend's crf04/statsplus#454 release sends them.
FGA_ROWS = {"Pullups": (21, 2.6), "Less Than 10 ft": (30, 13.7), "Catch and Shoot": (9, -4.4)}


def _matchup(*, shot_types_lead: bool = False, overall: str | None = None, fgm: bool = False) -> dict:
    matchup = with_shot_type_mix(with_shot_type_points(load("matchup-0022501151.json")))
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    if fgm or overall == "FGM":
        # The backend tags each half's makes row with FGM too, so the halves compete with the overall row.
        cade["scores"]["FGM"] = deepcopy(cade["scores"]["FGA"])
        for row in cha["defense_sheet"]["shot_types"]:
            if row["key"].endswith((":FG2M", ":FG3M")):
                row["markets"].append("FGM")
    if shot_types_lead:
        cade["scores"]["PTS"]["season"]["components"]["shot_types"]["value"] = 0.2
    if overall:
        for slice_key, (rank, percent) in FGA_ROWS.items():
            cha["defense_sheet"]["shot_types"].append(
                {
                    "key": f"{slice_key}:{overall}",
                    "label": f"{slice_key} {overall}",
                    "markets": [overall],
                    "season": {"allowed_per_48": 10.0, "percent_vs_league_average": percent, "rank": rank},
                    "last_15": None,
                }
            )
    return matchup


def _transport(**kwargs) -> FixtureTransport:
    transport = FixtureTransport()
    transport.matchups["0022501151"] = _matchup(**kwargs)
    return transport


def _market(result, market):
    return next(m for m in result.structured_content["markets"] if m["market"] == market)


def _shot_types(result, market):
    return next(b for b in _market(result, market)["bases"] if b["base"] == "Shot types")


async def test_a_points_market_names_each_slice_points_row_rank(call):
    for market in ("PTS", "PA", "PRA"):
        result = await call("get_matchup", {**GAME, "market": market}, via=_transport())
        assert _shot_types(result, market) == {"base": "Shot types", "slices": POINTS_SLICES}, market
        assert POINTS_LINE.format(market=market) in result.content[0].text.splitlines(), market


async def test_no_answer_mentions_his_mix(call):
    transport = _transport(shot_types_lead=True)
    matchup = await call("get_matchup", GAME, via=transport)
    slate = await call("get_slate", {"date": "2026-04-10"}, via=transport)
    for result in (matchup, slate):
        text = result.content[0].text
        assert "his mix" not in text
        assert "his_mix" not in str(result.structured_content)
        assert missing_from_text(result.structured_content, text) == []


async def test_the_points_driver_is_the_slice_points_row(call):
    result = await call(
        "get_matchup", {**GAME, "market": "PTS"}, via=_transport(shot_types_lead=True), sheet_filters=True
    )
    assert _market(result, "PTS")["drivers"][0] == {
        "base": "Shot types",
        "slice": "Pull-ups",
        "metric": "Pull-ups points allowed per 48",
        "opponent_rank": 28,
        "vs_league": "+11%",
        "diet_share": "47%",
        "contribution": "+5%",
        "row": "sheet:shot_types:Pullups:PTS",
        "filter_match": "exact",
    }


async def test_an_fga_market_names_each_slice_fga_row(call):
    result = await call(
        "get_matchup", {**GAME, "market": "FGA"}, via=_transport(overall="FGA"), sheet_filters=True
    )
    assert _shot_types(result, "FGA")["slices"] == [
        {"slice": "Pull-ups", "opponent_rank": 21, "vs_league": "+3%"},
        {"slice": "Less Than 10 ft", "opponent_rank": 30, "vs_league": "+14%"},
        {"slice": "Catch & shoot", "opponent_rank": 9, "vs_league": "-4%"},
    ]
    text = result.content[0].text
    assert (
        "  FGA Shot types, CHA by slice of his Diet: Pull-ups ranks 21, +3% vs league; "
        "Less Than 10 ft ranks 30, +14% vs league; Catch & shoot ranks 9, -4% vs league."
    ) in text.splitlines()
    # Less Than 10 ft 35% x +13.7% outweighs Pull-ups 47% x +2.6%.
    assert (
        "  FGA driven by Shot types (Less Than 10 ft): CHA ranks 30 in Less Than 10 ft field goal attempts "
        "allowed per 48 (+14% vs league), 35% of his Shot types Diet, contribution +5% (share x % vs league); "
        "exact filter: row sheet:shot_types:Less Than 10 ft:FGA (ranks the same Season metric)."
    ) in text.splitlines()


async def test_an_fgm_market_names_each_slice_fgm_row(call):
    result = await call("get_matchup", {**GAME, "market": "FGM"}, via=_transport(overall="FGM"))
    assert _shot_types(result, "FGM")["slices"] == [
        {"slice": "Pull-ups", "opponent_rank": 21, "vs_league": "+3%"},
        {"slice": "Less Than 10 ft", "opponent_rank": 30, "vs_league": "+14%"},
        {"slice": "Catch & shoot", "opponent_rank": 9, "vs_league": "-4%"},
    ]


async def test_without_an_fgm_row_each_slice_reads_its_ranked_makes_row(call):
    result = await call("get_matchup", {**GAME, "market": "FGM"}, via=_transport(fgm=True))
    assert _shot_types(result, "FGM")["slices"] == [
        {"slice": "Pull-ups", "opponent_rank": 4, "vs_league": "-15%"},
        {"slice": "Less Than 10 ft", "opponent_rank": 22, "vs_league": "+8%"},
        {"slice": "Catch & shoot", "opponent_rank": 25, "vs_league": "+15%"},
    ]


async def test_without_an_fga_row_each_slice_reads_its_ranked_attempts_row(call):
    # Before the backend sends `<slice>:FGA`: the FG2A or FG3A row furthest from league average.
    result = await call("get_matchup", {**GAME, "market": "FGA"}, via=_transport())
    assert _shot_types(result, "FGA")["slices"] == [
        {"slice": "Pull-ups", "opponent_rank": 3, "vs_league": "-16%"},
        {"slice": "Less Than 10 ft", "opponent_rank": 27, "vs_league": "+15%"},
        {"slice": "Catch & shoot", "opponent_rank": 24, "vs_league": "+11%"},
    ]
    assert (
        "  FGA Shot types, CHA by slice of his Diet: Pull-ups ranks 3, -16% vs league; "
        "Less Than 10 ft ranks 27, +15% vs league; Catch & shoot ranks 24, +11% vs league."
    ) in result.content[0].text.splitlines()


async def test_the_slate_names_the_points_rows(call):
    data = await call("get_slate", {"date": "2026-04-10"}, via=_transport(shot_types_lead=True))
    cade = next(e for e in data.structured_content["top"] if e["player"] == "Cade Cunningham")
    shot_types = next(b for b in cade["bases"] if b["base"] == "Shot types")
    assert [(s["slice"], s["opponent_rank"], s["vs_league"]) for s in shot_types["slices"]] == [
        ("Pull-ups", 28, "+11%"),
        ("Less Than 10 ft", 12, "-3%"),
        ("Catch & shoot", 16, "+0.6%"),
    ]
    assert (
        "Pull-ups 47% (+0.7 SD; CHA ranks 28, +11% vs league); "
        "Less Than 10 ft 35% (+0.5 SD; CHA ranks 12, -3% vs league)"
    ) in data.content[0].text


@needs_node
async def test_the_card_shows_each_slice_rank(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport())
    html = render_card("matchup", result.structured_content)
    assert '<span class="t r"><span>+11%</span><span>28th</span></span>' in html
    assert '<span class="t r"><span>−3%</span><span>12th</span></span>' in html
    assert '<span class="hd r">CHA allows</span>' in html
    assert "his mix" not in html
