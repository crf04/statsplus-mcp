from __future__ import annotations

import pytest

from fixture_api import load
from statsplus_mcp.resolve import Candidate, resolve_game, resolve_player, resolve_team

GAMES = load("slate-2026-04-10.json")["games"]


@pytest.mark.parametrize(
    "query", ["DET @ CHA", "det@cha", "CHA vs DET", "Pistons at Hornets", "Detroit", "CHA"]
)
def test_games_are_named_by_teams(query):
    match = resolve_game(query, GAMES)
    assert match.game is not None and match.game["game_id"] == "0022501151"


# Live /games/slate sends team names as the string "None" (seen 2026-09-24 on the 2026-04-10 Slate).
LIVE_SHAPE_GAMES = [
    {**g, "away_team": {**g["away_team"], "name": "None"}, "home_team": {**g["home_team"], "name": "None"}}
    for g in GAMES
]


@pytest.mark.parametrize(
    "query", ["DET @ CHA", "Pistons at Hornets", "Detroit", "Charlotte", "Hornets", "Charlotte Hornets"]
)
def test_teams_are_named_even_when_the_slate_sends_no_names(query):
    match = resolve_game(query, LIVE_SHAPE_GAMES)
    assert match.game is not None and match.game["game_id"] == "0022501151"


def test_a_team_name_never_matches_the_string_none():
    assert resolve_game("None @ CHA", LIVE_SHAPE_GAMES).game is None


def test_unknown_game_lists_the_slate():
    match = resolve_game("LAL @ SAS", GAMES)
    assert match.game is None
    assert match.candidates == ["DET @ CHA", "BOS @ WAS"]


def test_player_prefix_and_accents_resolve():
    candidates = [Candidate("Nikola Jokić", "DEN", 1), Candidate("Cade Cunningham", "DET", 2)]
    assert resolve_player("jokic", candidates).player.key == 1
    assert resolve_player("Cade", candidates).player.key == 2


def test_an_ambiguous_name_returns_needs_choice():
    candidates = [Candidate("LaMelo Ball", "CHA", 1), Candidate("Lonzo Ball", "CLE", 2)]
    match = resolve_player("Ball", candidates)
    assert match.player is None
    assert match.reason == "ambiguous"
    assert match.needs_choice == [
        {"name": "LaMelo Ball", "team": "CHA"},
        {"name": "Lonzo Ball", "team": "CLE"},
    ]


def test_identical_active_display_names_are_flagged_not_resolved():
    candidates = [Candidate("Jalen Williams", "OKC", 1), Candidate("Jalen Williams", "MEM", 2)]
    match = resolve_player("Jalen Williams", candidates)
    assert match.player is None
    assert match.reason == "identical_names"
    assert len(match.needs_choice) == 2
    # A team suffix tells them apart.
    assert resolve_player("Jalen Williams (MEM)", candidates).player.key == 2


def test_an_exact_name_beats_a_prefix_match():
    candidates = [Candidate("Jalen Green", "HOU", 1), Candidate("Jalen Green Jr", "XXX", 2)]
    assert resolve_player("Jalen Green", candidates).player.key == 1


def test_no_match_is_not_found():
    assert resolve_player("Wilt", [Candidate("Cade Cunningham")]).reason == "not_found"


@pytest.mark.parametrize(
    ("query", "tricode"),
    [
        ("ORL", "ORL"),
        ("orl", "ORL"),
        ("NOP", "NOP"),
        ("Orlando", "ORL"),
        ("New Orleans", "NOP"),
        ("Pelicans", "NOP"),
    ],
)
def test_an_exact_tricode_wins_before_any_name_match(query, tricode):
    # "orl" is also the start of "Orleans": the tricode must not make Orlando ambiguous with New Orleans.
    assert resolve_team(query) == tricode


def test_a_name_shared_by_two_teams_names_no_team():
    assert resolve_team("New") is None


def test_an_exact_tricode_picks_its_game_over_a_name_that_starts_with_it():
    games = [
        {
            "game_id": "1",
            "away_team": {"tricode": "NOP", "name": "None"},
            "home_team": {"tricode": "LAL", "name": "None"},
        },
        {
            "game_id": "2",
            "away_team": {"tricode": "ORL", "name": "None"},
            "home_team": {"tricode": "BOS", "name": "None"},
        },
    ]
    assert resolve_game("ORL", games).game["game_id"] == "2"
