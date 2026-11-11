"""Single-stat shooting markets read his own share of that kind of shot per shot type (crf04/statsplus#437):
the backend weighs each shot type by his own threes (or twos) there (crf04/statsplus#436), so a shot type
where he takes none (threes inside 10 ft) never leads, and each share says what it is a share of."""

from __future__ import annotations

import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load, with_shot_type_points

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}

# His attempts by shot type: 47% of all his shots are pull-ups and 35% inside 10 ft, but his threes are
# 180 catch & shoot (60%) and 120 pull-ups (40%), none inside 10 ft.
ATTEMPTS = {"Catch and Shoot": (36.0, 180.0), "Pullups": (444.0, 120.0), "Less Than 10 ft": (420.0, 0.0)}


def _transport(
    *, shot_values: bool = True, shot_types_lead: bool = False, unranked: tuple[str, ...] = ()
) -> FixtureTransport:
    matchup = with_shot_type_points(load("matchup-0022501151.json"))
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    for row in cha["defense_sheet"]["shot_types"]:
        if row["key"] in unranked:
            row["season"]["rank"] = None
    if shot_types_lead:
        # Make Shot types the 3PM driver: its component is the largest.
        cade["scores"]["3PM"]["season"]["components"]["shot_types"]["value"] = 0.2
    for fact in cade["diet_shares"]["shot_types"]:
        twos, threes = ATTEMPTS[fact["key"]]
        fact["season"]["shot_values"] = (
            {
                "2": {"share": twos / 1200, "volume": twos, "sigma_deviation": 0.1},
                "3": {"share": threes / 1200, "volume": threes, "sigma_deviation": 1.2 if threes else -0.4},
            }
            if shot_values
            else None
        )
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    return transport


def _shot_types(result, market):
    entry = next(m for m in result.structured_content["markets"] if m["market"] == market)
    return next(b for b in entry["bases"] if b["base"] == "Shot types")


def _cade(result):
    return next(e for e in result.structured_content["top"] if e["player"] == "Cade Cunningham")


async def test_the_slate_reads_his_share_of_threes_and_never_leads_with_threes_inside_10_ft(call):
    data = await call("get_slate", {"date": "2026-04-10", "market": "3PM"}, via=_transport())
    shot_types = next(b for b in _cade(data)["bases"] if b["base"] == "Shot types")

    assert [(s["slice"], s["share"], s["share_of"], s["sd"]) for s in shot_types["slices"]] == [
        ("Catch & shoot", "60%", "3PA", "+1.2 SD"),
        ("Pull-ups", "40%", "3PA", "+1.2 SD"),
        ("Less Than 10 ft", "0%", "3PA", "-0.4 SD"),
    ]
    # His share of his threes weighs each slice: Pull-ups 40% x -6% outweighs Catch & shoot 60% x -0.1%.
    assert shot_types["driver"] == {
        "slice": "Pull-ups",
        "metric": "Pull-ups 3PT makes allowed per 48",
        "opponent_rank": 11,
        "vs_league": "-6%",
        "diet_share": "40%",
        "share_of": "3PA",
        "contribution": "-2%",
        "filter": "Shot type: Pull-up 3s",
        "filter_match": "exact",
    }
    assert (
        "Shot types -2% vs league (unfavourable): Catch & shoot 60% of his 3PA (+1.2 SD; CHA ranks 15, "
        "-0.1% vs league); Pull-ups 40% of his 3PA (+1.2 SD; CHA ranks 11, -6% vs league); Less Than 10 ft "
        "0% of his 3PA (-0.4 SD; CHA ranks 22, +8% vs league). Driving slice Pull-ups (40% of his 3PA, "
        "-6% vs league, contribution -2%), opponent ranks 11 in Pull-ups 3PT makes allowed per 48;"
    ) in data.content[0].text


async def test_the_matchup_driver_names_his_share_of_threes(call):
    result = await call("get_matchup", {**GAME, "market": "3PM"}, via=_transport(shot_types_lead=True))
    text = result.content[0].text

    assert (
        "  3PM driven by Shot types (Pull-ups): CHA ranks 11 in Pull-ups 3PT makes allowed per 48 "
        "(-6% vs league), 40% of his 3PA, contribution -2% (share x % vs league);"
    ) in text
    assert (
        "  3PM Shot types, CHA by slice of his 3PA: Catch & shoot 60% ranks 15, -0.1% vs league; "
        "Pull-ups 40% ranks 11, -6% vs league; Less Than 10 ft 0% ranks 22, +8% vs league."
    ) in text
    entry = next(m for m in result.structured_content["markets"] if m["market"] == "3PM")
    assert next(b for b in entry["bases"] if b["base"] == "Shot types") == {
        "base": "Shot types",
        "share_of": "3PA",
        "slices": [
            {
                "slice": "Catch & shoot",
                "share": "60%",
                "share_of": "3PA",
                "opponent_rank": 15,
                "vs_league": "-0.1%",
            },
            {"slice": "Pull-ups", "share": "40%", "share_of": "3PA", "opponent_rank": 11, "vs_league": "-6%"},
            {
                "slice": "Less Than 10 ft",
                "share": "0%",
                "share_of": "3PA",
                "opponent_rank": 22,
                "vs_league": "+8%",
            },
        ],
    }


async def test_a_shot_type_where_he_takes_no_threes_never_drives(call):
    # Only the inside-10-ft row is ranked: no slice he shoots threes from has a row, so no Shot types driver.
    unranked = ("Catch and Shoot:FG3M", "Pullups:FG3M")
    data = await call("get_slate", {"date": "2026-04-10", "market": "3PM"}, via=_transport(unranked=unranked))
    shot_types = next(b for b in _cade(data)["bases"] if b["base"] == "Shot types")

    assert shot_types.get("driver") is None
    assert "Driving slice Less Than 10 ft" not in data.content[0].text


@needs_node
async def test_the_slate_card_says_the_shot_types_bar_is_his_threes(call):
    data = await call("get_slate", {"date": "2026-04-10", "market": "3PM"}, via=_transport())
    html = render_card("slate", data.structured_content)

    assert 'data-tip="Catch &amp; shoot: 60% of his 3PA · CHA 15th (-0.1% vs league)"' in html
    assert "each bar is his Diet in that Base (Shot types: his 3PA)" in html
    assert "Catch &amp; shoot: 18% of his Diet" not in html


async def test_without_shot_values_the_shares_are_of_all_his_shots(call):
    data = await call("get_slate", {"date": "2026-04-10", "market": "3PM"}, via=_transport(shot_values=False))
    shot_types = next(b for b in _cade(data)["bases"] if b["base"] == "Shot types")

    assert [(s["slice"], s["share"]) for s in shot_types["slices"]] == [
        ("Pull-ups", "47%"),
        ("Less Than 10 ft", "35%"),
        ("Catch & shoot", "18%"),
    ]
    assert all("share_of" not in s for s in shot_types["slices"])
    # Read of all his shots, Less Than 10 ft 35% x +8% outweighs Pull-ups 47% x -6%.
    assert (shot_types["driver"]["slice"], shot_types["driver"]["diet_share"]) == ("Less Than 10 ft", "35%")
    assert "share_of" not in shot_types["driver"]
    assert (
        "Driving slice Less Than 10 ft (35% of his Diet, +8% vs league, contribution +3%)"
        in data.content[0].text
    )


async def test_points_still_read_all_his_shots(call):
    data = await call("get_slate", {"date": "2026-04-10"}, via=_transport())
    shot_types = next(b for b in _cade(data)["bases"] if b["base"] == "Shot types")

    assert [(s["slice"], s["share"]) for s in shot_types["slices"]] == [
        ("Pull-ups", "47%"),
        ("Less Than 10 ft", "35%"),
        ("Catch & shoot", "18%"),
    ]
    assert all("share_of" not in s for s in shot_types["slices"])


@needs_node
async def test_the_matchup_card_says_the_shot_types_share_is_his_threes(call):
    result = await call("get_matchup", {**GAME, "market": "3PM"}, via=_transport())
    card = {
        **result.structured_content,
        "markets": [m for m in result.structured_content["markets"] if m["market"] == "3PM"],
    }
    html = render_card("matchup", card)

    # No league tick: the league share is of all shots, not of threes.
    assert '<span class="lab" title="Catch &amp; shoot: 60% of his 3PA · CHA 15th (-0.1% vs league)">' in html
    assert '<span class="hd l">His 3PA</span>' in html
    assert "Catch &amp; shoot: 60% of his Diet" not in html
