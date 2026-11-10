"""get_matchup states each team's stored context before the game (crf04/statsplus#466): pace and ratings for
Season and Last 10 with their game counts, the last 5 results with margins, and rest, in the team view and on
the player view's header, relabelled and never computed."""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import GAME_CONTEXT, FixtureTransport, load, with_game_context
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = "0022501151"
TEAM_VIEW = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER_VIEW = {**TEAM_VIEW, "player": "Cade Cunningham"}

DET_LINE = (
    "DET (away) context before this game, 2025-26 season, results through 2026-04-09: 0 days of rest since "
    "2026-04-09, a back-to-back. Season (78 games, 78 with possessions): pace 99.4, offensive rating 117.2, "
    "defensive rating 111.9, net rating +5.3; Last 10 (10 games, 10 with possessions): pace 101.0, offensive "
    "rating 119.5, defensive rating 112.4, net rating +7.1."
)
DET_RESULTS = (
    "  DET last 5 results, newest first: 2026-04-09 vs MIL W 121-113, margin +8; 2026-04-07 @ NYK L 104-110, "
    "margin -6; 2026-04-05 vs TOR W 130-98, margin +32; 2026-04-03 @ IND W 115-112, margin +3; 2026-04-01 vs "
    "BOS L 101-118, margin -17."
)
CHA_LINE = (
    "CHA (home) context before this game, 2025-26 season, results through 2026-04-08: 1 day of rest since "
    "2026-04-08, not a back-to-back. Season (78 games, 77 with possessions): pace 98.1, offensive rating 110.0, "
    "defensive rating 116.6, net rating -6.5; Last 10 (10 games, 10 with possessions): pace 97.7, offensive "
    "rating 108.3, defensive rating 117.0, net rating -8.7."
)
CHA_RESULTS = "  CHA last 1 result, newest first: 2026-04-08 @ ORL L 99-107, margin -8."
POSSESSIONS_LIMIT = (
    "  Ratings and pace count only the games with stored possessions; a window naming fewer games with "
    "possessions than games leaves the others out."
)
CONTEXT_LINES = [DET_LINE, DET_RESULTS, CHA_LINE, CHA_RESULTS, POSSESSIONS_LIMIT]


def served(block=None) -> FixtureTransport:
    transport = FixtureTransport()
    transport.matchups[GAME] = with_game_context(load(f"matchup-{GAME}.json"), block)
    return transport


async def test_the_team_view_states_both_teams_context_after_its_heading(call):
    result = await call("get_matchup", TEAM_VIEW, via=served())
    lines = result.content[0].text.splitlines()

    heading = next(
        n for n, line in enumerate(lines) if line.startswith("DET @ CHA Matchup, 2026-04-10 Slate.")
    )
    assert lines[heading + 1 : heading + 6] == CONTEXT_LINES
    assert result.structured_content["game_context"][0] == {
        "team": "DET",
        "home": False,
        "season": "2025-26",
        "results_through": "2026-04-09",
        "rest": {"previous_game": "2026-04-09", "rest_days": 0, "back_to_back": True},
        "season_ratings": {
            "games": 78,
            "possession_games": 78,
            "pace": 99.4,
            "off_rating": 117.2,
            "def_rating": 111.9,
            "net_rating": 5.3,
        },
        "last_10_ratings": {
            "games": 10,
            "possession_games": 10,
            "pace": 101.0,
            "off_rating": 119.5,
            "def_rating": 112.4,
            "net_rating": 7.1,
        },
        "last_5": [
            {
                "date": "2026-04-09",
                "opponent": "MIL",
                "home": True,
                "result": "W",
                "score": "121-113",
                "margin": 8,
            },
            {
                "date": "2026-04-07",
                "opponent": "NYK",
                "home": False,
                "result": "L",
                "score": "104-110",
                "margin": -6,
            },
            {
                "date": "2026-04-05",
                "opponent": "TOR",
                "home": True,
                "result": "W",
                "score": "130-98",
                "margin": 32,
            },
            {
                "date": "2026-04-03",
                "opponent": "IND",
                "home": False,
                "result": "W",
                "score": "115-112",
                "margin": 3,
            },
            {
                "date": "2026-04-01",
                "opponent": "BOS",
                "home": True,
                "result": "L",
                "score": "101-118",
                "margin": -17,
            },
        ],
    }
    assert [t["team"] for t in result.structured_content["game_context"]] == ["DET", "CHA"]
    # The backend's net, from unrounded ratings, passes through: never 110.0 - 116.6 = -6.6.
    assert result.structured_content["game_context"][1]["season_ratings"]["net_rating"] == -6.5
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_the_player_view_states_both_teams_context_under_its_heading(call):
    result = await call("get_matchup", PLAYER_VIEW, via=served())
    lines = result.content[0].text.splitlines()

    heading = next(n for n, line in enumerate(lines) if line.startswith("Cade Cunningham (DET) vs CHA:"))
    assert lines[heading + 1 : heading + 6] == CONTEXT_LINES
    assert [t["team"] for t in result.structured_content["game_context"]] == ["DET", "CHA"]
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_a_game_with_no_stored_context_says_so(call):
    block = {"status": "unavailable", "computed_at": None, "teams": []}
    for arguments in (TEAM_VIEW, PLAYER_VIEW):
        result = await call("get_matchup", arguments, via=served(block))

        assert result.structured_content["game_context"] == []
        assert (
            "Team context (pace, ratings, last 5, rest): CourtAI has not stored it for this game yet."
            in result.content[0].text.splitlines()
        )


async def test_a_backend_without_game_context_adds_nothing(call):
    result = await call("get_matchup", TEAM_VIEW)

    assert "game_context" not in result.structured_content
    assert "context before this game" not in result.content[0].text
    assert "Team context" not in result.content[0].text


async def test_a_first_game_has_no_rest_count_and_no_ratings(call):
    block = deepcopy(GAME_CONTEXT)
    det = block["teams"][0]
    det.update(through_game_date=None, last_5=[])
    det["rest"] = {"previous_game_date": None, "rest_days": None, "back_to_back": False}
    empty = {
        "games": 0,
        "possession_games": 0,
        "pace": None,
        "offensive_rating": None,
        "defensive_rating": None,
        "net_rating": None,
    }
    det["ratings"] = {"season": empty, "last_10": empty}

    result = await call("get_matchup", TEAM_VIEW, via=served(block))
    lines = result.content[0].text.splitlines()

    assert (
        "DET (away) context before this game, 2025-26 season, no results yet: first game of the season, no rest "
        "count. Season (0 games, 0 with possessions): no ratings; Last 10 (0 games, 0 with possessions): no "
        "ratings."
    ) in lines
    assert not any(line.startswith("  DET last") for line in lines)
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_results_that_stop_a_day_before_the_previous_game_say_one_game_is_missing(call):
    block = deepcopy(GAME_CONTEXT)
    block["teams"][1]["through_game_date"] = "2026-04-07"

    result = await call("get_matchup", TEAM_VIEW, via=served(block))

    assert (
        "CHA (home) context before this game, 2025-26 season, results through 2026-04-07 (context is missing 1 "
        "game: the previous game on 2026-04-08): 1 day of rest since 2026-04-08, not a back-to-back."
    ) in result.content[0].text
    assert DET_LINE in result.content[0].text.splitlines()


async def test_results_that_stop_days_before_the_previous_game_name_that_game(call):
    # Production 2026-11-10: PHX results through 2026-11-07 beside rest counted from 2026-11-09.
    block = deepcopy(GAME_CONTEXT)
    block["teams"][1]["through_game_date"] = "2026-04-06"

    result = await call("get_matchup", TEAM_VIEW, via=served(block))

    assert (
        "CHA (home) context before this game, 2025-26 season, results through 2026-04-06 (context is missing at "
        "least 1 game: results stop before the previous game on 2026-04-08): 1 day of rest since 2026-04-08, "
        "not a back-to-back."
    ) in result.content[0].text


async def test_no_results_beside_a_previous_game_say_it_is_missing(call):
    block = deepcopy(GAME_CONTEXT)
    block["teams"][1].update(through_game_date=None, last_5=[])

    result = await call("get_matchup", TEAM_VIEW, via=served(block))

    assert (
        "CHA (home) context before this game, 2025-26 season, no results yet (context is missing at least 1 "
        "game: results stop before the previous game on 2026-04-08): 1 day of rest since 2026-04-08"
    ) in result.content[0].text


async def test_every_window_with_possessions_for_all_its_games_states_no_possessions_limit(call):
    block = deepcopy(GAME_CONTEXT)
    block["teams"][1]["ratings"]["season"]["possession_games"] = 78

    result = await call("get_matchup", TEAM_VIEW, via=served(block))

    assert POSSESSIONS_LIMIT not in result.content[0].text.splitlines()


async def test_an_unscheduled_matchup_carries_no_game_context(call):
    result = await call("get_matchup", {"team": "Pistons", "opponent": "Hornets"})

    assert "game_context" not in result.structured_content
    assert "context before this game" not in result.content[0].text
