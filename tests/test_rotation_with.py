"""get_rotation `with` (crf04/statsplus#499) against the backend's `split` (crf04/statsplus-backend#777)."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, strip_opening
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS

pytestmark = pytest.mark.anyio

TAIL = (
    "A game outside a named player's time with the team is not counted. Minutes are per game with a DNP counted "
    "as 0; started = box-score starter; closed = on court at the end of the fourth quarter. The whole season is "
    "split, not the last games."
)


def text_of(result) -> str:
    return result.content[0].text


def side(games, played, starts, minutes, closed, stats=None):
    return {
        "games": games, "played": played, "starts": starts, "minutes": minutes,
        "minutes_per_game_played": minutes, "closed": closed, "stats": stats,
    }  # fmt: skip


def stats(played, minutes, pts, reb, ast):
    return {"played": played, "minutes": minutes, "PTS": pts, "REB": reb, "AST": ast, "missing_logs": 0}


def team_split(with_=("Jalen Duren",), without=("Cade Cunningham",), asked=2, other=4, mixed=0):
    """The backend document's DET example (crf04/statsplus-backend#777), plus Isaiah Stewart's entry."""

    return {
        "season": "2025-26",
        "team": "DET",
        "split": {
            "with": list(with_),
            "without": list(without),
            "games_asked": asked,
            "games_other": other,
            "games_mixed": mixed,
            "insufficient": asked < 3,
            "starters": [
                {"name": "Ausar Thompson", "starts_asked": 2, "starts_other": 2},
                {"name": "Isaiah Stewart", "starts_asked": 1, "starts_other": 2},
            ],
            "players": [
                {
                    "name": "Ausar Thompson",
                    "asked": side(2, 2, 2, 22.0, 0, stats(2, 22.0, 11.0, 4.0, 3.0)),
                    "other": side(4, 3, 2, 21.0, 2, stats(3, 28.0, 9.0, 5.0, 2.0)),
                    "minutes_change": 1.0,
                    "insufficient": True,
                },
                {
                    "name": "Isaiah Stewart",
                    "asked": side(2, 2, 1, 18.5, 1, stats(2, 18.5, 6.0, 7.0, 1.0)),
                    "other": side(4, 4, 2, 20.0, 1, stats(4, 20.0, 8.0, 6.0, 1.5)),
                    "minutes_change": -1.5,
                    "insufficient": True,
                },
            ],
        },
    }


def player_split():
    return {
        "season": "2025-26",
        "player": {"name": "Ausar Thompson", "team": "DET"},
        "split": {
            "with": ["Jalen Duren"],
            "without": [],
            "games_asked": 60,
            "games_other": 8,
            "games_mixed": 0,
            "asked": {
                **side(58, 56, 50, 28.4, 30, stats(56, 29.9, 10.8, 7.1, 2.2)),
                "minutes_by_period": {"Q1": 7.0, "Q2": 6.9, "Q3": 7.3, "Q4": 7.2, "OT": 0.0},
                "stints": 3.1,
            },
            "other": {
                **side(8, 8, 8, 33.0, 6, stats(8, 33.0, 13.4, 8.6, 2.9)),
                "minutes_by_period": {"Q1": 8.0, "Q2": 8.1, "Q3": 8.4, "Q4": 8.5, "OT": 0.0},
                "stints": 3.4,
            },
            "minutes_change": -4.6,
            "insufficient": False,
            "games": [
                {"game_date": "2026-04-12", "matchup": "DET @ CHA", "started": True, "minutes": 31.2, "closed": True},
                {"game_date": "2026-04-10", "matchup": "DET vs. BOS", "started": False, "minutes": 0.0, "closed": False},
            ],
        },
    }  # fmt: skip


def rotation_queries(via: FixtureTransport) -> list[list[tuple[str, str]]]:
    return [list(r.url.params.multi_items()) for r in via.requests if r.url.path == "/api/games/rotation"]


def serving(body: dict, status: int = 200) -> FixtureTransport:
    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(status, json=body)})


def refusal(message: str, details: dict) -> FixtureTransport:
    return serving({"error": {"code": "invalid_input", "message": message, "details": details}}, 400)


async def test_a_team_with_and_without_names_both_lists_and_counts_each_side(call):
    via = serving(team_split())

    result = await call(
        "get_rotation",
        {"team": "Pistons", "with": "Jalen Duren", "without": ["Cade Cunningham"], "last_n": 9},
        via=via,
    )

    assert not result.is_error, text_of(result)
    assert "The user sees this answer's card" not in text_of(result)
    assert strip_opening(text_of(result)).splitlines() == [
        "DET rotation with Jalen Duren and without Cade Cunningham, 2025-26 regular season: 2 asked games (with "
        "Jalen Duren and without Cade Cunningham) against 4 other games (every other game); 0 mixed games left "
        "out (insufficient sample: 2 asked games, under the 3 needed; not a finding).",
        "Asked games = games where Jalen Duren played (more than 0 minutes on the team's box score) and Cade "
        "Cunningham missed (0 minutes, DNP or inactive); other games = every other game. " + TAIL,
        "Started in the 2 asked games (insufficient sample: 2 asked games, under the 3 needed; not a finding), "
        "most starts first:",
        "- Ausar Thompson: started 2 of 2 asked games vs 2 of 4 other games (insufficient sample: 2 asked "
        "games, under the 3 needed; not a finding)",
        "- Isaiah Stewart: started 1 of 2 asked games vs 2 of 4 other games (insufficient sample: 2 asked "
        "games, under the 3 needed; not a finding)",
        "Every player on DET's box score in an asked game: minutes per game, then stats per game played, asked "
        "vs other, largest minute change first (the order CourtAI gives) (insufficient sample: 2 asked games, "
        "under the 3 needed; not a finding):",
        "- Ausar Thompson: asked 22.0 min over 2 games (played 2, starts 2, closed 0); other 21.0 min over 4 "
        "games (played 3, starts 2, closed 2); change +1.0 min; stats per game played: asked PTS 11.0, REB "
        "4.0, AST 3.0, 22.0 min, per game (played 2); other PTS 9.0, REB 5.0, AST 2.0, 28.0 min, per game "
        "(played 3) (insufficient sample: 2 asked games, under the 3 needed; not a finding)",
        "- Isaiah Stewart: asked 18.5 min over 2 games (played 2, starts 1, closed 1); other 20.0 min over 4 "
        "games (played 4, starts 2, closed 1); change -1.5 min; stats per game played: asked PTS 6.0, REB "
        "7.0, AST 1.0, 18.5 min, per game (played 2); other PTS 8.0, REB 6.0, AST 1.5, 20.0 min, per game "
        "(played 4) (insufficient sample: 2 asked games, under the 3 needed; not a finding)",
    ]
    assert rotation_queries(via) == [
        [("team", "DET"), ("with", "Jalen Duren"), ("without", "Cade Cunningham")]
    ]
    data = result.structured_content["split"]
    assert (data["with"], data["without"], data["games_asked"], data["games_other"], data["games_mixed"]) == (
        ["Jalen Duren"],
        ["Cade Cunningham"],
        2,
        4,
        0,
    )
    assert data["starters"][0] == {
        "name": "Ausar Thompson",
        "starts_asked": 2,
        "games_asked": 2,
        "starts_other": 2,
        "games_other": 4,
        "insufficient": True,
    }
    assert "without" not in result.structured_content
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_with_alone_reads_the_other_side_as_without_and_states_mixed_games(call):
    via = serving(team_split(with_=("Jalen Duren", "Tobias Harris"), without=(), asked=40, other=6, mixed=3))

    result = await call(
        "get_rotation", {"team": "DET", "with": ["Jalen Duren", "Tobias Harris (DET)"]}, via=via
    )

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[:2] == [
        "DET rotation with Jalen Duren and Tobias Harris, 2025-26 regular season: 40 asked games (with Jalen "
        "Duren and Tobias Harris) against 6 other games (without Jalen Duren and Tobias Harris); 3 mixed games "
        "left out.",
        "Asked games = games where Jalen Duren and Tobias Harris played (more than 0 minutes on the team's box "
        "score); other games = games Jalen Duren and Tobias Harris missed (0 minutes, DNP or inactive). A mixed "
        "game, where some named players played and others missed, is on neither side. " + TAIL,
    ]
    assert "insufficient" not in lines[0]
    assert rotation_queries(via) == [[("team", "DET"), ("with", "Jalen Duren"), ("with", "Tobias Harris")]]
    assert result.structured_content["split"]["games_mixed"] == 3
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_player_with_a_teammate_reads_asked_vs_other_then_the_asked_games(call):
    result = await call(
        "get_rotation", {"player": "Ausar Thompson", "with": "Jalen Duren"}, via=serving(player_split())
    )

    assert not result.is_error, text_of(result)
    assert "The user sees this answer's card" not in text_of(result)
    assert strip_opening(text_of(result)).splitlines() == [
        "Ausar Thompson (DET), 2025-26 regular season rotation with Jalen Duren.",
        "Asked games = games where Jalen Duren played (more than 0 minutes on the team's box score); other games "
        "= games Jalen Duren missed (0 minutes, DNP or inactive). A mixed game, where some named players played "
        "and others missed, is on neither side. " + TAIL,
        "Team games: 60 asked games (with Jalen Duren) against 8 other games (without Jalen Duren); 0 mixed "
        "games left out.",
        "Asked games (with Jalen Duren): 58 games, played 56, starts 50, closed 30; per game 28.4 min.",
        "Other games (without Jalen Duren): 8 games, played 8, starts 8, closed 6; per game 33.0 min.",
        "Stats per game played, asked vs other games: asked PTS 10.8, REB 7.1, AST 2.2, 29.9 min, per game "
        "(played 56); other PTS 13.4, REB 8.6, AST 2.9, 33.0 min, per game (played 8).",
        "Minutes change, asked vs other: -4.6 min per game, over 58 asked games and 8 other games.",
        "Asked games, newest first:",
        "- 2026-04-12 DET @ CHA: started, 31.2 min, closed",
        "- 2026-04-10 DET vs. BOS: did not play (0.0 min)",
    ]
    assert result.structured_content["split"]["asked"] == {
        "games": 58,
        "played": 56,
        "starts": 50,
        "minutes": 28.4,
        "closed": 30,
        "stats": {"played": 56, "minutes": 29.9, "PTS": 10.8, "REB": 7.1, "AST": 2.2},
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_player_with_too_few_asked_games_is_insufficient_beside_his_numbers(call):
    body = player_split()
    body["split"]["asked"].update(games=2, played=2)
    body["split"]["insufficient"] = True

    lines = strip_opening(
        text_of(
            await call("get_rotation", {"player": "Ausar Thompson", "with": "Jalen Duren"}, via=serving(body))
        )
    ).splitlines()

    assert lines[3] == (
        "Asked games (with Jalen Duren): 2 games, played 2, starts 50, closed 30; per game 28.4 min "
        "(insufficient sample: 2 asked games, under the 3 needed; not a finding)."
    )
    assert lines[6] == (
        "Minutes change, asked vs other: -4.6 min per game, over 2 asked games and 8 other games "
        "(insufficient sample: 2 asked games, under the 3 needed; not a finding)."
    )


async def test_a_backend_that_refuses_with_as_unknown_says_the_split_is_not_available(call):
    # crf04/statsplus-backend before #777: an unknown parameter, with no `details.parameter`.
    via = refusal("The rotation parameters are invalid: with.", {"parameters": ["with"]})

    result = await call(
        "get_rotation", {"team": "DET", "with": "Jalen Duren", "without": "Cade Cunningham"}, via=via
    )

    assert not result.is_error
    assert result.structured_content == {"with_unavailable": ["Jalen Duren"]}
    assert strip_opening(text_of(result)).splitlines()[0] == (
        "The rotation split with Jalen Duren is not available: CourtAI's rotation service does not read `with` "
        "yet, so no split was read and nothing here is a with answer. Ask for the split without a player with "
        "`without`, or for one player's games with Jalen Duren with query_game_logs and `with`."
    )


async def test_a_backend_that_ignores_with_is_never_presented_as_a_with_answer(call, transport):
    # The fixture backend predates `with`: it answers DET's `without` document for this request.
    result = await call("get_rotation", {"team": "DET", "with": "Jalen Duren", "without": "Cade Cunningham"})

    assert result.structured_content == {"with_unavailable": ["Jalen Duren"]}
    assert "6 games without" not in text_of(result)


async def test_the_same_player_in_with_and_without_is_said_as_a_limit(call):
    via = refusal("The same player is named in with and without.", {"parameters": ["with", "without"]})

    result = await call(
        "get_rotation", {"team": "DET", "with": "Cade Cunningham", "without": "cade cunningham"}, via=via
    )

    assert not result.is_error
    assert strip_opening(text_of(result)).splitlines()[0] == (
        "The same player is named in both `with` and `without`, so there is no split to read: The same player "
        "is named in with and without. Name each player in one list."
    )


async def test_an_ambiguous_with_name_lists_the_namesakes(call):
    via = refusal(
        "The with name matches more than one player.",
        {
            "parameter": "with",
            "parameters": ["with"],
            "candidates": [{"name": "Sam Same", "team": "DET"}, {"name": "Sam Same", "team": "DET"}],
        },
    )

    result = await call("get_rotation", {"team": "DET", "with": "Sam Same"}, via=via)

    assert result.structured_content == {
        "needs_choice": [{"name": "Sam Same", "team": "DET"}, {"name": "Sam Same", "team": "DET"}],
        "reason": "with_ambiguous",
    }
    assert strip_opening(text_of(result)).splitlines()[:3] == [
        "A `with` name matches 2 players on this team's box scores. Ask the user which one they mean:",
        "- Sam Same (DET)",
        "- Sam Same (DET)",
    ]


async def test_an_unknown_with_name_is_the_backends_words(call):
    via = refusal(
        "The with player was not found on the team's box scores for the season.",
        {"parameter": "with", "parameters": ["with"]},
    )

    result = await call("get_rotation", {"player": "Ausar Thompson", "with": "Nobody Here"}, via=via)

    assert result.structured_content == {
        "with_rejected": "The with player was not found on the team's box scores for the season."
    }
    assert strip_opening(text_of(result)).splitlines()[0] == (
        "CourtAI could not read the rotation with that player: The with player was not found on the team's box "
        "scores for the season."
    )


async def test_a_bad_without_name_beside_with_is_still_the_without_refusal(call):
    via = refusal("The without player was not found.", {"parameter": "without", "parameters": ["without"]})

    result = await call("get_rotation", {"team": "DET", "with": "Jalen Duren", "without": "Nobody"}, via=via)

    assert result.structured_content == {"without_rejected": "The without player was not found."}


async def test_with_cannot_be_combined_with_a_game(call, transport):
    result = await call("get_rotation", {"game": "DET @ CHA", "date": "2026-04-12", "with": "Jalen Duren"})

    assert result.is_error
    assert "`with` cannot be combined with `game`" in text_of(result)
    assert transport.rotation_params() == []


@pytest.mark.parametrize("apps", [True, False])
async def test_game_logs_with_with_sends_each_sides_games_as_meta(call, apps):
    body = team_split()
    for p in body["split"]["players"]:
        p["asked"]["game_logs"] = [{"game_date": "2026-04-12", "started": True, "minutes": 30.0, "box": None}]
        p["other"]["game_logs"] = []
    via = serving(body)

    result = await call(
        "get_rotation", {"team": "DET", "with": "Jalen Duren", "game_logs": True}, via=via, apps=apps
    )

    assert result.meta["courtai/game_logs"]["players"]["Isaiah Stewart"] == {
        "asked": [{"game_date": "2026-04-12", "started": True, "minutes": 30.0, "box": None}],
        "other": [],
    }
    assert ("game_logs", "true") in rotation_queries(via)[0]


async def test_a_full_team_with_both_sides_stays_well_under_the_result_cap(call):
    # 20 players with every game-log average on both sides measured 36,090 chars: about a quarter of the cap,
    # so no player is ever cut.
    body = team_split()
    template = body["split"]["players"][0]
    full = {"played": 30, "minutes": 31.5, **{k: 12.3 for k in (
        "PTS", "REB", "AST", "3PM", "PRA", "FGA", "FGM", "FG3A", "FTM", "FTA", "OREB", "DREB", "STL", "BLK",
        "TOV", "PF", "PLUS_MINUS",
    )}, "missing_logs": 1}  # fmt: skip
    body["split"]["players"] = [
        {**template, "name": f"Teammate Number {i:02d}", "asked": {**template["asked"], "stats": full},
         "other": {**template["other"], "stats": full}}
        for i in range(20)
    ]  # fmt: skip
    body["split"]["starters"] = [
        {"name": f"Teammate Number {i:02d}", "starts_asked": 2, "starts_other": 2} for i in range(8)
    ]

    result = await call(
        "get_rotation",
        {"team": "DET", "with": "Jalen Duren", "without": "Cade Cunningham"},
        via=serving(body),
    )

    assert len(result.structured_content["split"]["players"]) == 20
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS / 3


async def test_a_blank_with_name_is_refused_not_dropped(call, transport):
    result = await call("get_rotation", {"team": "DET", "with": [" ", "Jalen Duren"]})

    assert result.is_error
    assert "A `with` name is blank" in text_of(result)
    assert transport.rotation_params() == []


async def test_a_starter_reads_his_own_asked_and_other_games(call):
    body = team_split(asked=40, other=6)
    stewart = body["split"]["players"][1]
    stewart["asked"]["games"], stewart["other"]["games"] = 12, 3

    result = await call("get_rotation", {"team": "DET", "with": "Jalen Duren"}, via=serving(body))

    assert result.structured_content["split"]["starters"][1] == {
        "name": "Isaiah Stewart",
        "starts_asked": 1,
        "games_asked": 12,
        "starts_other": 2,
        "games_other": 3,
        "insufficient": True,
    }
    assert (
        "- Isaiah Stewart: started 1 of 12 asked games vs 2 of 3 other games (insufficient sample: 12 asked games, under the 3 needed; not a finding)"
        in text_of(result).splitlines()
    )
