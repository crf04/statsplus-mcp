"""Shot-type slices read from the player's own mix of 2s and 3s (crf04/statsplus#332): when the PTS (or FGA)
`shot_types` cell carries `slices`, the per-slice reads, the driver and the card state his mix's % vs league
with no opponent rank; without `slices` the reads are crf04/statsplus#315's, unchanged."""

from __future__ import annotations

import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load, with_shot_type_mix, with_shot_type_points
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
MIX = " vs league for his mix of 2s and 3s"
NEAREST = "the filter ranks team points allowed per 48, not his mix of 2s and 3s"


def _transport(
    *, mix: bool = True, shot_types_lead: bool = False, without: tuple[str, ...] = ()
) -> FixtureTransport:
    matchup = with_shot_type_points(load("matchup-0022501151.json"))
    if mix:
        matchup = with_shot_type_mix(matchup)
    if shot_types_lead:
        # Make Shot types the PTS driver: its component is the largest, as Robinson's is for his Pull-ups.
        cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
        cade["scores"]["PTS"]["season"]["components"]["shot_types"]["value"] = 0.2
    for p in matchup["players"]:
        for scores in p["scores"].values():
            cell = ((scores or {}).get("season") or {}).get("components", {}).get("shot_types")
            if cell and "slices" in cell:
                cell["slices"] = [x for x in cell["slices"] if x["key"] not in without]
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    return transport


def _market(result, market):
    return next(m for m in result.structured_content["markets"] if m["market"] == market)


def _shot_types(result, market):
    return next(b for b in _market(result, market)["bases"] if b["base"] == "Shot types")


async def test_pts_slices_state_his_mix_with_no_rank(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport())
    mixed = {"opponent_rank": None, "his_mix": True}
    assert _shot_types(result, "PTS") == {
        "base": "Shot types",
        "his_mix": True,
        "slices": [
            {"slice": "Pull-ups", "vs_league": "+21%", **mixed},
            {"slice": "Less Than 10 ft", "vs_league": "+3%", **mixed},
            {"slice": "Catch & shoot", "vs_league": "+0.1%", **mixed},
        ],
    }
    text = result.content[0].text
    assert (
        "  PTS Shot types, CHA by slice of his Diet: Pull-ups +21% vs league for his mix of 2s and 3s; "
        "Less Than 10 ft +3% vs league for his mix of 2s and 3s; "
        "Catch & shoot +0.1% vs league for his mix of 2s and 3s."
    ) in text
    # Other Bases keep their opponent ranks.
    assert "  PTS Play types, CHA by slice of his Diet: PnR ball handler ranks 26, +14% vs league;" in text
    assert "Pull-ups ranks" not in text


async def test_every_market_states_its_mix_values_in_the_text(call):
    result = await call("get_matchup", GAME, via=_transport(shot_types_lead=True))
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_the_slice_limit_states_the_new_rule_only_with_slices(call):
    with_mix = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport())
    assert (
        "Exception: where the backend scores a Shot types slice on his own mix of 2s and 3s (points and "
        "field-goal-attempt and field-goal-made markets), that slice shows its % vs league for that mix, with no opponent rank; "
        "a Shot types slice it scored without his split keeps its opponent rank and % vs league."
    ) in with_mix.structured_content["limits"][-1]
    without = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport(mix=False))
    assert not any("Exception" in limit for limit in without.structured_content["limits"])


async def test_the_shot_type_driver_states_his_mix_and_a_nearest_points_filter(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport(shot_types_lead=True))
    driver = _market(result, "PTS")["drivers"][0]
    assert driver == {
        "base": "Shot types",
        "slice": "Pull-ups",
        "metric": "his mix of 2s and 3s",
        "opponent_rank": None,
        "vs_league": "+21%",
        "diet_share": "47%",
        "filter": "Shot type: Pull-up points",
        "filter_match": "nearest",
        "nearest_reason": NEAREST,
    }
    text = result.content[0].text
    assert (
        "  PTS driven by Shot types (Pull-ups): CHA allows +21% vs league for his mix of 2s and 3s, "
        f"47% of his Shot types Diet; nearest filter: Shot type: Pull-up points ({NEAREST})."
    ) in text


async def test_with_sheet_filters_the_driver_chains_the_points_row_as_nearest(call):
    result = await call(
        "get_matchup", {**GAME, "market": "PTS"}, via=_transport(shot_types_lead=True), sheet_filters=True
    )
    driver = _market(result, "PTS")["drivers"][0]
    assert (driver["row"], driver["filter_match"], driver["nearest_reason"]) == (
        "sheet:shot_types:Pullups:PTS",
        "nearest",
        NEAREST,
    )
    assert f"nearest filter: row sheet:shot_types:Pullups:PTS ({NEAREST})." in result.content[0].text


async def test_pa_and_pra_use_the_pts_slices(call):
    for market in ("PA", "PRA"):
        result = await call("get_matchup", {**GAME, "market": market}, via=_transport())
        assert [s["vs_league"] for s in _shot_types(result, market)["slices"]] == ["+21%", "+3%", "+0.1%"], (
            market
        )
        assert _shot_types(result, market)["his_mix"] is True


async def test_fga_uses_its_own_slices_and_reads_an_unused_slice_from_its_row(call):
    result = await call("get_matchup", {**GAME, "market": "FGA"}, via=_transport())
    assert _shot_types(result, "FGA")["slices"] == [
        {"slice": "Pull-ups", "opponent_rank": None, "vs_league": "+9%", "his_mix": True},
        {"slice": "Less Than 10 ft", "opponent_rank": 27, "vs_league": "+15%"},
        {"slice": "Catch & shoot", "opponent_rank": None, "vs_league": "-2%", "his_mix": True},
    ]
    assert (
        "  FGA Shot types, CHA by slice of his Diet: Pull-ups +9% vs league for his mix of 2s and 3s; "
        "Less Than 10 ft ranks 27, +15% vs league; Catch & shoot -2% vs league for his mix of 2s and 3s."
    ) in result.content[0].text


async def test_3pm_is_unaffected_by_slices(call):
    with_mix = await call("get_matchup", {**GAME, "market": "3PM"}, via=_transport())
    before = await call("get_matchup", {**GAME, "market": "3PM"}, via=_transport(mix=False))
    assert _shot_types(with_mix, "3PM") == _shot_types(before, "3PM")
    assert _shot_types(with_mix, "3PM")["slices"] == [
        {"slice": "Pull-ups", "opponent_rank": 11, "vs_league": "-6%"},
        {"slice": "Less Than 10 ft", "opponent_rank": 22, "vs_league": "+8%"},
        {"slice": "Catch & shoot", "opponent_rank": 15, "vs_league": "-0.1%"},
    ]
    assert "his_mix" not in _shot_types(with_mix, "3PM")


async def test_without_slices_the_reads_are_the_points_rows_of_315(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport(mix=False))
    assert _shot_types(result, "PTS") == {
        "base": "Shot types",
        "slices": [
            {"slice": "Pull-ups", "opponent_rank": 28, "vs_league": "+11%"},
            {"slice": "Less Than 10 ft", "opponent_rank": 12, "vs_league": "-3%"},
            {"slice": "Catch & shoot", "opponent_rank": 16, "vs_league": "+0.6%"},
        ],
    }
    assert (
        "  PTS Shot types, CHA by slice of his Diet: Pull-ups ranks 28, +11% vs league; "
        "Less Than 10 ft ranks 12, -3% vs league; Catch & shoot ranks 16, +0.6% vs league."
    ) in result.content[0].text


async def test_the_slate_reads_his_mix_with_no_rank(call):
    data = await call("get_slate", {"date": "2026-04-10"}, via=_transport(shot_types_lead=True))
    cade = next(e for e in data.structured_content["top"] if e["player"] == "Cade Cunningham")
    shot_types = next(b for b in cade["bases"] if b["base"] == "Shot types")
    assert [(s["slice"], s["opponent_rank"], s["vs_league"]) for s in shot_types["slices"]] == [
        ("Pull-ups", None, "+21%"),
        ("Less Than 10 ft", None, "+3%"),
        ("Catch & shoot", None, "+0.1%"),
    ]
    assert shot_types["driver"] == {
        "slice": "Pull-ups",
        "metric": "his mix of 2s and 3s",
        "opponent_rank": None,
        "vs_league": "+21%",
        "diet_share": "47%",
        "filter": "Shot type: Pull-up points",
        "filter_match": "nearest",
        "nearest_reason": NEAREST,
    }
    text = data.content[0].text
    assert (
        "Pull-ups 47% (+0.7 SD; +21% vs league for his mix of 2s and 3s); "
        "Less Than 10 ft 35% (+0.5 SD; +3% vs league for his mix of 2s and 3s)"
    ) in text
    assert (
        "Top slice Pull-ups (47% of his Diet, +21% vs league for his mix of 2s and 3s); "
        f"nearest filter: Shot type: Pull-up points ({NEAREST})."
    ) in text
    assert any(
        "Exception: where the backend scores a Shot types slice" in limit
        for limit in data.structured_content["limits"]
    )
    assert missing_from_text(data.structured_content, text) == []


@needs_node
async def test_the_card_shows_the_shot_type_percent_with_no_rank(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport())
    html = render_card("matchup", result.structured_content)
    assert '<span class="t r"><span>+21%</span><span></span></span>' in html
    assert (
        '<span class="lab" title="Pull-ups: 47% of his Diet (league 40%) · +21% vs league for his mix of 2s and 3s">'
        "Pull-ups</span>"
    ) in html
    assert '<span class="hd r">CHA allows, for his mix</span>' in html
    assert "21%</span><span>30th" not in html and "28th" not in html
    # Play types, the other butterfly, keeps its ranks.
    assert '<span class="t r"><span>+14%</span><span>26th</span></span>' in html


@needs_node
async def test_the_card_without_slices_keeps_the_rank(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport(mix=False))
    html = render_card("matchup", result.structured_content)
    assert '<span class="t r"><span>+11%</span><span>28th</span></span>' in html
    assert '<span class="hd r">CHA allows</span>' in html


async def test_a_slice_absent_from_slices_reads_its_points_row(call):
    # The backend omits a slice it scored without his own split: Pull-ups keeps #315's Points row.
    transport = _transport(without=("Pullups",))
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=transport)
    assert _shot_types(result, "PTS") == {
        "base": "Shot types",
        "his_mix": True,
        "slices": [
            {"slice": "Pull-ups", "opponent_rank": 28, "vs_league": "+11%"},
            {"slice": "Less Than 10 ft", "opponent_rank": None, "vs_league": "+3%", "his_mix": True},
            {"slice": "Catch & shoot", "opponent_rank": None, "vs_league": "+0.1%", "his_mix": True},
        ],
    }
    text = result.content[0].text
    assert (
        "  PTS Shot types, CHA by slice of his Diet: Pull-ups ranks 28, +11% vs league; "
        "Less Than 10 ft +3% vs league for his mix of 2s and 3s; "
        "Catch & shoot +0.1% vs league for his mix of 2s and 3s."
    ) in text
    assert "not scored" not in text
    limit = result.structured_content["limits"][-1]
    assert "a Shot types slice it scored without his split keeps its opponent rank and % vs league." in limit
    full = await call("get_matchup", GAME, via=_transport(without=("Pullups",), shot_types_lead=True))
    assert missing_from_text(full.structured_content, full.content[0].text) == []


async def test_the_driver_follows_the_same_rule_for_an_absent_top_slice(call):
    result = await call(
        "get_matchup",
        {**GAME, "market": "PTS"},
        via=_transport(shot_types_lead=True, without=("Pullups",)),
    )
    assert _market(result, "PTS")["drivers"][0] == {
        "base": "Shot types",
        "slice": "Pull-ups",
        "metric": "Pull-ups points allowed per 48",
        "opponent_rank": 28,
        "vs_league": "+11%",
        "diet_share": "47%",
        "filter": "Shot type: Pull-up points",
        "filter_match": "exact",
    }


@needs_node
async def test_the_card_shows_a_rank_only_for_the_slice_without_his_split(call):
    result = await call("get_matchup", {**GAME, "market": "PTS"}, via=_transport(without=("Pullups",)))
    html = render_card("matchup", result.structured_content)
    assert '<span class="t r"><span>+11%</span><span>28th</span></span>' in html
    assert '<span class="t r"><span>+3%</span><span></span></span>' in html
    assert '<span class="hd r">CHA allows</span>' in html
