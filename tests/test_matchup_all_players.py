"""get_matchup with `all_players`: every player's Season Matchup Score in every market (crf04/statsplus#471).

The fixture is DET @ CHA in current mode with an injury report: Cade Cunningham is Questionable and badged,
Jalen Duren is Out and has no row, Ron Holland II's cells are all low confidence, and Cade's TOV has no Blend.
Cade's PTS and PRA gain a Last 15 Blend here, one agreeing and one disagreeing, and he gains the combo
markets PA, PR (low confidence) and RA, which the fixture lacks.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from mcp import Client

from conftest import APPS
from fixture_api import NOW, FixtureTransport, load, size_of, text_of
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.results import MAX_RESULT_CHARS
from statsplus_mcp.tools.matchup import _most

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
CADE = (
    "  - Cade Cunningham, Questionable (Left ankle soreness): "
    "PTS +8% vs league (favourable); Last 15 agrees | "
    "REB -5% vs league (unfavourable) | "
    "AST +10% vs league (favourable) | "
    "3PM +0.5% vs league (favourable) | "
    "PRA +3% vs league (favourable); Last 15 disagrees: -2% vs league (unfavourable) | "
    "PA +2% vs league (favourable) | "
    "PR +1% vs league (favourable) [low confidence] | "
    "RA -3% vs league (unfavourable) | "
    "TOV no Blend; Traditional +4% vs league (favourable)."
)
CADE_MARKETS = ["PTS", "REB", "AST", "3PM", "PRA", "PA", "PR", "RA", "TOV"]
HOLLAND = (
    "  - Ron Holland II: PTS +14% vs league (favourable) [low confidence] | "
    "REB +11% vs league (favourable) [low confidence]."
)


def matchup_with_last_15() -> dict:
    matchup = load("matchup-injuries-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    for market, value, thin in (("PA", 0.02, False), ("PR", 0.01, True), ("RA", -0.03, False)):
        windows = deepcopy(cade["scores"]["PRA"])
        windows["season"]["blend"] = {"value": value, "thin": thin}
        cade["scores"][market] = windows
    cade["scores"]["PTS"]["last_15"]["blend"] = {"value": 0.05, "thin": False}
    cade["scores"]["PRA"]["last_15"]["blend"] = {"value": -0.02, "thin": False}
    return matchup


def served(matchup: dict) -> FixtureTransport:
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


async def read(call, matchup: dict, **arguments):
    result = await call("get_matchup", {**GAME, **arguments}, via=served(matchup))
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert missing_from_text(result.structured_content, text) == []
    blob = text + json.dumps(result.structured_content)
    for identity in ("0022501151", "1630595", "canonical_id", "nba_official:"):
        assert identity not in blob
    return result


async def test_every_player_and_market_is_listed_with_combos_and_low_confidence(call):
    result = await read(call, matchup_with_last_15(), all_players=True)
    text = text_of(result)
    lines = text.splitlines()
    assert CADE in lines
    assert HOLLAND in lines
    assert "  - LaMelo Ball: PTS +1% vs league (favourable) | AST +3% vs league (favourable) | 3PM +3% vs league (favourable)." in lines  # fmt: skip
    det = lines.index(
        "DET players vs CHA, Season Matchup Score per market (Last 15 score given only when it disagrees; "
        "low-confidence cells listed and flagged):"
    )
    cha = lines.index(
        "CHA players vs DET, Season Matchup Score per market (Last 15 score given only when it disagrees; "
        "low-confidence cells listed and flagged):"
    )
    assert det < lines.index(CADE) < lines.index(HOLLAND) < cha

    grid = result.structured_content["all_players"]
    det_players = grid["teams"][0]["players"]
    assert [p["player"] for p in det_players] == ["Cade Cunningham", "Ron Holland II"]
    cade = det_players[0]
    assert cade["injury"] == {"status": "Questionable", "reason": "Left ankle soreness"}
    by_market = {s["market"]: s for s in cade["scores"]}
    assert list(by_market) == CADE_MARKETS
    assert by_market["PTS"] == {"market": "PTS", "season": 0.08, "last15_agrees": True}
    assert by_market["PRA"] == {"market": "PRA", "season": 0.03, "last15": -0.02, "last15_agrees": False}
    assert by_market["PA"] == {"market": "PA", "season": 0.02}
    assert by_market["PR"] == {"market": "PR", "season": 0.01, "thin": True}
    assert by_market["RA"] == {"market": "RA", "season": -0.03}
    assert by_market["TOV"] == {"market": "TOV", "season": 0.04, "no_blend_component": "Traditional"}
    holland = det_players[1]["scores"]
    assert holland[0] == {"market": "PTS", "season": 0.14, "thin": True}
    assert grid["teams"][1]["team"] == "CHA"
    assert [p["player"] for p in grid["teams"][1]["players"]] == ["LaMelo Ball", "Miles Bridges"]
    assert "left_out" not in grid


async def test_the_headline_still_excludes_low_confidence_cells(call):
    result = await read(call, matchup_with_last_15(), all_players=True)
    det = result.structured_content["teams"][0]
    assert det["excluded_thin"] == 2
    assert [(s["player"], s["market"]) for s in det["top_scores"]] == [
        ("Cade Cunningham", "AST"),
        ("Cade Cunningham", "PTS"),
        ("Cade Cunningham", "TOV"),
        ("Cade Cunningham", "3PM"),
        ("Cade Cunningham", "REB"),
    ]


async def test_the_out_player_has_no_row_and_the_answer_says_so(call):
    result = await read(call, matchup_with_last_15(), all_players=True)
    lines = text_of(result).splitlines()
    out = (
        "  Listed Out on the official NBA injury report, so the Matchup has no row for them: "
        "Jalen Duren (Right knee sprain)."
    )
    cha_out = (
        "  Listed Out on the official NBA injury report, so the Matchup has no row for them: "
        "Brandon Miller (Left wrist surgery recovery)."
    )
    assert out in lines and cha_out in lines
    grid = result.structured_content["all_players"]
    assert grid["teams"][0]["out"] == [{"player": "Jalen Duren", "reason": "Right knee sprain"}]
    assert "Jalen Duren" not in [p["player"] for t in grid["teams"] for p in t["players"]]


async def test_market_narrows_the_grid_to_one_market(call):
    result = await read(call, matchup_with_last_15(), all_players=True, market="PRA")
    lines = text_of(result).splitlines()
    assert (
        "  - Cade Cunningham, Questionable (Left ankle soreness): "
        "PRA +3% vs league (favourable); Last 15 disagrees: -2% vs league (unfavourable)."
    ) in lines
    assert "  - Ron Holland II: no PRA score." in lines
    grid = result.structured_content["all_players"]
    assert grid["market"] == "PRA"
    assert grid["teams"][0]["players"][0]["scores"] == [
        {"market": "PRA", "season": 0.03, "last15": -0.02, "last15_agrees": False}
    ]
    assert grid["teams"][0]["players"][1] == {"player": "Ron Holland II", "scores": []}


async def test_a_scored_market_without_a_season_score_reads_no_score_never_zero(call):
    matchup = matchup_with_last_15()
    miles = next(p for p in matchup["players"] if p["name"] == "Miles Bridges")
    miles["scores"]["REB"]["season"] = {
        "components": {},
        "blend": None,
        "missing_inputs": ["team_defense:traditional"],
    }
    result = await read(call, matchup, all_players=True)
    assert "  - Miles Bridges: PTS -0.3% vs league (unfavourable) | REB no score." in (
        text_of(result).splitlines()
    )
    miles_scores = result.structured_content["all_players"]["teams"][1]["players"][1]["scores"]
    assert miles_scores[1] == {"market": "REB", "season": None}


async def test_without_all_players_the_team_view_is_unchanged(call):
    plain = await read(call, matchup_with_last_15())
    with_market = await read(call, matchup_with_last_15(), market="PRA")
    assert "all_players" not in plain.structured_content
    assert text_of(with_market) == text_of(plain)
    assert "Season Matchup Score per market" not in text_of(plain)


def cloned(count: int) -> dict:
    """The fixture with `count` copies of Cade (no badge) after him, before Ron Holland II and the CHA players."""

    matchup = matchup_with_last_15()
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    # The clones share Cade's nested blocks: `served` copies the whole payload, and a deep copy of 2,400
    # separate players took most of this file's time.
    clones = [
        {**cade, "name": f"Clone {n:04d}", "canonical_id": 9_000_000 + n, "injury_badge_ref": None}
        for n in range(1, count + 1)
    ]
    matchup["players"][1:1] = clones
    return matchup


def check_accounting(result, matchup: dict) -> dict:
    """Every player is shown whole with every scored market, named as left out, or counted, in team order."""

    text = text_of(result)
    assert len(text) + len(json.dumps(result.structured_content)) < MAX_RESULT_CHARS
    lines = text.splitlines()
    grid = result.structured_content["all_players"]
    payload = {p["name"]: p for p in matchup["players"]}
    shown = []
    for team in grid["teams"]:
        for player in team["players"]:
            shown.append((player["player"], team["team"]))
            # The input's scored markets, every one of them, in the grid's market order.
            assert {s["market"] for s in player["scores"]} == set(payload[player["player"]]["scores"])
            if player["player"].startswith("Clone "):
                assert f"  - {player['player']}: {CADE.partition(': ')[2]}" in lines
    named = [(e["player"], e["team"]) for e in grid["left_out"]]
    counted = {u["team"]: u["players_unnamed"] for u in grid.get("left_out_unnamed", [])}
    every = [
        (p["name"], p["tricode"])
        for team in ("DET", "CHA")
        for p in matchup["players"]
        if p["tricode"] == team
    ]
    accounted = shown + named
    assert accounted == every[: len(accounted)]
    rest = every[len(accounted) :]
    assert counted == {team: sum(t == team for _, t in rest) for team in {t for _, t in rest}}
    return grid


async def test_an_answer_over_budget_names_every_player_left_out_and_drops_no_part_of_one(call):
    matchup = cloned(700)
    result = await read(call, matchup, all_players=True)
    lines = text_of(result).splitlines()
    assert CADE in lines  # the first player in team order is whole
    grid = check_accounting(result, matchup)
    assert grid["teams"][0]["players"][1]["player"] == "Clone 0001"
    # One player fewer would leave room unused.
    assert sum(len(team["players"]) for team in grid["teams"]) == 71
    # Every player left out fits by name here, so none is merely counted.
    assert "left_out_unnamed" not in grid
    assert grid["left_out"][-3:] == [
        {"player": "Ron Holland II", "team": "DET"},
        {"player": "LaMelo Ball", "team": "CHA"},
        {"player": "Miles Bridges", "team": "CHA"},
    ]
    named = next(
        line for line in lines if line.startswith("Left out to keep this answer under its size limit")
    )
    assert named.endswith(
        "Ron Holland II (DET), LaMelo Ball (CHA), Miles Bridges (CHA); call get_matchup with `player` for "
        "each, or with `all_players` and `market` for one market across every player."
    )


async def test_a_far_larger_payload_still_fits_and_counts_whom_it_cannot_name(call):
    matchup = cloned(2400)
    result = await read(call, matchup, all_players=True)
    grid = check_accounting(result, matchup)
    # Naming all 2,404 players would not fit beside even no shown player, so the names fill the room and
    # the rest are counted.
    assert grid["teams"][0]["players"] == []
    assert grid["left_out"][0] == {"player": "Cade Cunningham", "team": "DET"}
    assert len(grid["left_out"]) == 1700  # one name fewer would leave room unused
    assert grid["left_out_unnamed"][-1] == {"team": "CHA", "players_unnamed": 2}
    assert "more DET players, and 2 more CHA players; call get_matchup with `player`" in text_of(result)


async def test_a_large_provenance_block_shrinks_the_grid_to_counts_and_still_fits(call):
    # The backend's provenance block rides along in structuredContent: grown until the default team view
    # is 145,000 chars, it leaves the grid room for no name, so the grid only counts its players.
    matchup = cloned(2400)
    matchup["provenance"] = {"generation": [], "sources": {}, "padding": ""}
    base = size_of(await read(call, matchup))
    matchup["provenance"]["padding"] = "x" * (145_000 - base)
    assert size_of(await read(call, matchup)) == 145_000
    result = await read(call, matchup, all_players=True)
    assert size_of(result) < MAX_RESULT_CHARS
    grid = check_accounting(result, matchup)
    assert grid["left_out"] == []
    assert grid["left_out_unnamed"] == [
        {"team": "DET", "players_unnamed": 2402},
        {"team": "CHA", "players_unnamed": 2},
    ]
    assert (
        "Left out to keep this answer under its size limit: 2402 DET players, and 2 CHA players; "
        "call get_matchup with `player` for each, or with `all_players` and `market` for one market across "
        "every player."
    ) in text_of(result).splitlines()


async def test_a_past_game_does_not_say_unbadged_players_are_off_the_report(call):
    matchup = matchup_with_last_15()
    matchup["experience"]["mode"] = "historical"
    matchup["experience"]["player_source"] = "game_logs"
    matchup["experience"]["sections"]["injuries"]["context"] = "pregame"
    result = await read(call, matchup, all_players=True)
    lines = text_of(result).splitlines()
    assert (
        "Every player's Season Matchup Score (all_players) in every market he is scored in, combos included. "
        "A past game marks no player's injury status here; each team's pregame injury report is listed above."
    ) in lines
    assert "not listed on the injury report" not in text_of(result)
    assert "DET pregame injury report: Cade Cunningham (Questionable, Left ankle soreness); Jalen Duren (Out, Right knee sprain)." in lines  # fmt: skip
    assert f"  - Cade Cunningham: {CADE.partition(': ')[2]}" in lines


async def test_the_team_view_and_each_grid_are_cached_apart(server_for):
    transport = served(matchup_with_last_15())
    cache = SharedCache(clock=NOW.timestamp)
    async with Client(server_for(transport, cache=cache), extensions=[APPS]) as client:
        plain = await client.call_tool("get_matchup", GAME)
        grid = await client.call_tool("get_matchup", {**GAME, "all_players": True})
        narrowed = await client.call_tool("get_matchup", {**GAME, "all_players": True, "market": "REB"})
        plain_again = await client.call_tool("get_matchup", {**GAME, "market": "REB"})
    assert "all_players" not in plain.structured_content
    assert "market" not in grid.structured_content["all_players"]
    assert narrowed.structured_content["all_players"]["market"] == "REB"
    assert plain_again.structured_content == plain.structured_content


async def test_an_unscheduled_team_matchup_carries_the_grid_for_its_team(call):
    result = await call(
        "get_matchup", {"team": "DET", "opponent": "CHA", "all_players": True, "market": "REB"}
    )
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert missing_from_text(result.structured_content, text) == []
    assert "  - Jalen Duren: REB +9% vs league (favourable)." in text.splitlines()
    grid = result.structured_content["all_players"]
    assert [t["team"] for t in grid["teams"]] == ["DET"]
    assert "not listed on the injury report" not in text


def test_the_grid_keeps_the_most_players_that_fit():
    assert _most(lambda n: n <= 7, 0, 20) == 7
    assert _most(lambda n: True, 3, 9) == 9
    # The low end is returned untested: the caller has already found that it fits.
    assert _most(lambda n: False, 3, 9) == 3
