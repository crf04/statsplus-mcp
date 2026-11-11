"""A Matchup driver is the slice that moved the score (crf04/statsplus#497): within a driving Base, the
slice whose contribution (his share times the opponent's % vs league on its row) is largest in size, so a
big slice that sits at league average no longer leads. For a score of 3% or more either way the first
driver has the score's sign, and a larger slice pulling the other way is named as pulling against it."""

from __future__ import annotations

import pytest

from fixture_api import FixtureTransport, load, with_shot_type_points
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
WHOLE = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
GAME = {**WHOLE, "market": "PTS"}

PLAY_TYPES = (
    "Transition",
    "Isolation",
    "PRBallHandler",
    "PRRollMan",
    "OffRebound",
    "Spotup",
    "Cut",
    "Handoff",
    "OffScreen",
    "Misc",
    "Postup",
)
# Cade's PTS is +8% (Blend), Play types +12% the driving Base. His Play types Diet: PnR ball handler 37%,
# Isolation 14%, Misc 14%, Transition 13%, ... CHA's points rows: PnR ball handler +13.65% (rank 26),
# Isolation +12.35% (25), Transition -12.35% (6), Handoff +18.85% (30), Misc -1.95% (14).


def _transport(
    *, vs_league: dict[str, float] | None = None, blend: float | None = None, thin: bool = False
) -> FixtureTransport:
    matchup = with_shot_type_points(load("matchup-0022501151.json"))
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    for row in cha["defense_sheet"]["play_types"]:
        if row["key"] in (vs_league or {}):
            row["season"]["percent_vs_league_average"] = vs_league[row["key"]]
    if blend is not None:
        cade["scores"]["PTS"]["season"]["blend"]["value"] = blend
    if thin:
        cade["scores"]["PTS"]["season"]["blend"]["thin"] = True
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    return transport


def _play_type_drivers(result) -> list[tuple[str, str, str, str | None]]:
    entry = next(m for m in result.structured_content["markets"] if m["market"] == "PTS")
    return [
        (d["slice"], d["diet_share"], d["contribution"], d.get("against_score"))
        for d in entry["drivers"]
        if d["base"] == "Play types"
    ]


async def test_his_largest_slice_leads_when_it_also_moved_the_score_most(call):
    result = await call("get_matchup", GAME, via=_transport())

    # 37% x +13.65% = +5.1 leads; Isolation 14% x +12.35% = +1.7 outweighs Transition 13% x -12.35% = -1.6.
    assert _play_type_drivers(result) == [
        ("PnR ball handler", "37%", "+5%", None),
        ("Isolation", "14%", "+2%", None),
    ]
    whole = await call("get_matchup", WHOLE, via=_transport(vs_league={"PRBallHandler:PTS": 0.2}))
    assert missing_from_text(whole.structured_content, whole.content[0].text) == []


async def test_a_large_slice_at_league_average_no_longer_drives(call):
    # Brunson's REB shape: his largest slice sits at league average, so it moved the score least.
    result = await call("get_matchup", GAME, via=_transport(vs_league={"PRBallHandler:PTS": 0.2}))

    assert _play_type_drivers(result) == [
        ("Isolation", "14%", "+2%", None),
        ("Transition", "13%", "-2%", "+8%"),
    ]
    text = result.content[0].text
    assert (
        "  PTS driven by Play types (Isolation): CHA ranks 25 in Isolation points allowed per 48 "
        "(+12% vs league), 14% of his Play types Diet, contribution +2% (share x % vs league);"
    ) in text
    assert (
        "  PTS driven by Play types (Transition): CHA ranks 6 in Transition points allowed per 48 "
        "(-12% vs league), 13% of his Play types Diet, contribution -2% (share x % vs league), "
        "pulling against the +8% score;"
    ) in text
    assert "driven by Play types (PnR ball handler)" not in text
    whole = await call("get_matchup", WHOLE, via=_transport(vs_league={"PRBallHandler:PTS": 0.2}))
    assert missing_from_text(whole.structured_content, whole.content[0].text) == []


async def test_the_first_driver_has_the_scores_sign_when_a_larger_slice_pulls_the_other_way(call):
    # PnR ball handler 37% x -10% = -3.7 is the largest contribution, yet the +8% score is positive.
    result = await call("get_matchup", GAME, via=_transport(vs_league={"PRBallHandler:PTS": -10.0}))

    assert _play_type_drivers(result) == [
        ("Isolation", "14%", "+2%", None),
        ("PnR ball handler", "37%", "-4%", "+8%"),
    ]


async def test_a_low_confidence_score_keeps_the_sign_rule(call):
    result = await call(
        "get_matchup", GAME, via=_transport(vs_league={"PRBallHandler:PTS": -10.0}, thin=True)
    )

    assert "PTS: Season +8% vs league (favourable) [low confidence]" in result.content[0].text
    assert _play_type_drivers(result) == [
        ("Isolation", "14%", "+2%", None),
        ("PnR ball handler", "37%", "-4%", "+8%"),
    ]


async def test_with_every_slice_at_league_average_the_first_driver_says_it_does_not_move_the_score(call):
    result = await call("get_matchup", GAME, via=_transport(vs_league={f"{k}:PTS": 0.0 for k in PLAY_TYPES}))

    assert _play_type_drivers(result)[0] == ("PnR ball handler", "37%", "0%", "+8%")
    assert (
        "  PTS driven by Play types (PnR ball handler): CHA ranks 26 in PnR ball handler points allowed per 48 "
        "(0% vs league), 37% of his Play types Diet, contribution 0% (share x % vs league), not pulling toward "
        "the +8% score;"
    ) in result.content[0].text


async def test_below_3_percent_the_drivers_run_by_size_whatever_their_sign(call):
    result = await call(
        "get_matchup", GAME, via=_transport(vs_league={"PRBallHandler:PTS": -10.0}, blend=0.02)
    )

    assert _play_type_drivers(result) == [
        ("PnR ball handler", "37%", "-4%", None),
        ("Isolation", "14%", "+2%", None),
    ]


async def test_with_no_slice_on_the_scores_side_the_first_driver_says_it_pulls_against(call):
    every_row_negative = {f"{key}:PTS": -5.0 for key in PLAY_TYPES}
    result = await call("get_matchup", GAME, via=_transport(vs_league=every_row_negative))

    assert _play_type_drivers(result) == [
        ("PnR ball handler", "37%", "-2%", "+8%"),
        ("Isolation", "14%", "-0.7%", "+8%"),
    ]


async def test_equal_contributions_rank_the_larger_share_first_then_the_slice(call):
    # Handoff 5% x +20% and Cut 2% x +50% both contribute +1; every other slice sits at league average.
    flat = {f"{key}:PTS": 0.0 for key in PLAY_TYPES}
    result = await call(
        "get_matchup", GAME, via=_transport(vs_league={**flat, "Handoff:PTS": 20.0, "Cut:PTS": 50.0})
    )
    assert [d[:3] for d in _play_type_drivers(result)] == [("Handoff", "5%", "+1%"), ("Cut", "2%", "+1%")]

    # Isolation and Misc both hold 14%: at the same % vs league they tie on share too, and the key decides.
    result = await call(
        "get_matchup", GAME, via=_transport(vs_league={**flat, "Isolation:PTS": 10.0, "Misc:PTS": 10.0})
    )
    assert [d[0] for d in _play_type_drivers(result)] == ["Isolation", "Misc"]


async def test_a_slice_with_no_opponent_row_never_drives(call):
    transport = _transport()
    cha = next(t for t in transport.matchups["0022501151"]["teams"] if t["tricode"] == "CHA")
    for row in cha["defense_sheet"]["play_types"]:
        if row["key"] == "PRBallHandler:PTS":
            row["season"]["rank"] = None
    result = await call("get_matchup", GAME, via=transport)

    assert [d[0] for d in _play_type_drivers(result)] == ["Isolation", "Transition"]


async def test_the_driver_still_chains_into_game_logs(call):
    result = await call(
        "get_matchup", GAME, via=_transport(vs_league={"PRBallHandler:PTS": 0.2}), sheet_filters=True
    )
    entry = next(m for m in result.structured_content["markets"] if m["market"] == "PTS")

    assert entry["drivers"][0]["row"] == "sheet:play_types:Isolation:PTS"


async def test_his_diet_list_still_runs_largest_share_first(call):
    result = await call("get_matchup", GAME, via=_transport(vs_league={"PRBallHandler:PTS": 0.2}))
    play_types = next(b for b in result.structured_content["diet"] if b["base"] == "Play types")

    assert [s["slice"] for s in play_types["slices"][:2]] == ["PnR ball handler", "Isolation"]


async def test_the_slate_names_the_slice_that_moved_the_score(call):
    data = await call("get_slate", {"date": DATE}, via=_transport(vs_league={"PRBallHandler:PTS": 0.2}))
    cade = next(e for e in data.structured_content["top"] if e["player"] == "Cade Cunningham")
    play_types = next(b for b in cade["bases"] if b["base"] == "Play types")

    assert (play_types["driver"]["slice"], play_types["driver"]["contribution"]) == ("Isolation", "+2%")
    # His Diet list keeps its largest-share-first order.
    assert play_types["slices"][0]["slice"] == "PnR ball handler"
    assert (
        "Driving slice Isolation (14% of his Diet, +12% vs league, contribution +2%), opponent ranks 25 in "
        "Isolation points allowed per 48;"
    ) in data.content[0].text


async def test_the_slate_driver_says_when_it_pulls_against_the_score(call):
    # Every slice CHA reads is below league average, yet his PTS score is +8%.
    every_row_negative = {
        f"{k}:PTS": -5.0 for k in ("PRBallHandler", "Isolation", "Handoff", "Cut", "Transition")
    }
    data = await call("get_slate", {"date": DATE}, via=_transport(vs_league=every_row_negative))
    cade = next(e for e in data.structured_content["top"] if e["player"] == "Cade Cunningham")
    driver = next(b for b in cade["bases"] if b["base"] == "Play types")["driver"]

    assert (driver["slice"], driver["contribution"], driver["against_score"]) == (
        "PnR ball handler",
        "-2%",
        "+8%",
    )
    assert (
        "Driving slice PnR ball handler (37% of his Diet, -5% vs league, contribution -2%, pulling against "
        "the +8% score), opponent ranks 26 in PnR ball handler points allowed per 48;"
    ) in data.content[0].text
