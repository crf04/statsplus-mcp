"""get_rotation (crf04/statsplus#223) over an in-process MCP client, against the contract-built fixtures."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, _rotation, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DET_PLAYERS = {
    "recent": {"games": 5, "played": 5, "starts": 5, "minutes": 31.2, "closed": 4},
    "season_summary": {"games": 82, "played": 76, "starts": 60, "minutes": 27.9, "closed": 41},
}


def text_of(result) -> str:
    return result.content[0].text


async def test_a_player_reads_starts_and_minutes_recent_vs_season_then_when_he_plays(call):
    result = await call("get_rotation", {"player": "Ausar Thompson"})
    assert not result.is_error
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[:5] == [
        "Ausar Thompson (DET), 2025-26 regular season rotation.",
        "Recent is up to his current team's last 5 games that list him on the box score (games before a "
        "trade do not count; a listed game he missed counts as 0 minutes). Season is all his stored games. "
        "Started = box-score starter; closed = on court at the end of the fourth quarter.",
        "Recent (up to last 5 games): 5 games, played 5, starts 5, closed 4; per game 31.2 min, 3.4 "
        "stints; minutes by period Q1 8.1, Q2 6.0, Q3 8.4, Q4 8.7, OT 0.0.",
        "Season (2025-26): 82 games, played 76, starts 60, closed 41; per game 27.9 min, 3.6 stints; "
        "minutes by period Q1 7.0, Q2 5.9, Q3 7.2, Q4 7.8, OT 0.0.",
        "Recent games, newest first:",
    ]
    assert lines[5:7] == [
        "- 2026-04-12 DET @ CHA: started, 33.1 min, closed; by period Q1 9.4, Q2 5.0, Q3 9.6, Q4 9.1, OT 0.0",
        "  Stints: Q1 12:00 to Q1 2:36 (9.4 min); Q2 7:12 to Q2 2:12 (5.0 min); Q3 12:00 to Q3 2:24 "
        "(9.6 min); Q4 8:50 to Q4 0:00 (9.1 min)",
    ]


async def test_an_overtime_stint_is_labelled_ot_and_a_bench_game_that_did_not_close_says_so(call):
    text = text_of(await call("get_rotation", {"player": "Ausar Thompson"}))
    assert "; OT 5:00 to OT 2:36 (2.4 min)" in text
    assert "- 2026-04-08 DET @ MIA: started, 29.5 min; by period" in text  # started, did not close


async def test_a_dnp_in_the_recent_games_is_a_game_at_zero_minutes(call):
    result = await call("get_rotation", {"player": "Ron Holland II"})
    lines = text_of(result).splitlines()
    assert "- 2026-04-12 DET @ CHA: did not play (0.0 min)" in lines
    assert (
        "- 2026-04-10 DET vs. BOS: bench, 18.3 min, closed; by period Q1 4.0, Q2 5.3, Q3 4.0, Q4 5.0, OT 0.0"
        in lines
    )
    assert (
        "Recent (up to last 5 games): 5 games, played 4, starts 0, closed 1; per game 14.6 min, 2.2 stints; "
        "minutes by period Q1 3.1, Q2 4.2, Q3 3.5, Q4 3.8, OT 0.0." in lines
    )
    game = result.structured_content["games"][0]
    assert (game["game_date"], game["minutes"], game["started"], game["stints"]) == (
        "2026-04-12",
        0.0,
        False,
        [],
    )


async def test_a_team_lists_each_games_starters_then_the_backends_biggest_minute_changes(call):
    result = await call("get_rotation", {"team": "Pistons"})
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[:4] == [
        "DET rotation, 2025-26 regular season, last 5 team games with rotation data.",
        "Starters are the team's own games: its last 5 games with rotation data, newest first:",
        "- 2026-04-12 DET @ CHA: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Duncan Robinson",
        "- 2026-04-10 DET vs. BOS: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Caris LeVert",
    ]
    changes = [line for line in lines if line.startswith("- ") and "change" in line]
    assert changes[:2] == [
        "- Ausar Thompson: recent 31.2 min over 5 games (played 5, starts 5, closed 4); season 27.9 min over "
        "82 games (played 76, starts 60, closed 41); change +3.3 min",
        "- Ron Holland II: recent 14.6 min over 5 games (played 4, starts 0, closed 1); season 17.4 min over "
        "82 games (played 70, starts 3, closed 9); change -2.8 min",
    ]
    assert [p["name"] for p in result.structured_content["players"]] == [
        "Ausar Thompson",
        "Ron Holland II",
        "Caris LeVert",
        "Duncan Robinson",
        "Jalen Duren",
        "Cade Cunningham",
        "Tobias Harris",
    ]


async def test_the_team_view_lists_every_player_in_the_backends_order(call):
    body = load("rotation-team-det.json")
    body["players"] = [
        {**body["players"][0], "name": f"Player {n:02d}", "minutes_change": 12.0 - n} for n in range(13)
    ]
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    result = await call("get_rotation", {"team": "DET"}, via=via)
    names = [p["name"] for p in result.structured_content["players"]]
    assert names == [f"Player {n:02d}" for n in range(13)]
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[-1] == (
        "- Player 12: recent 31.2 min over 5 games (played 5, starts 5, closed 4); season 27.9 min over "
        "82 games (played 76, starts 60, closed 41); change +0.0 min"
    )
    assert not any(line.startswith("Showing the") for line in lines)


@pytest.mark.parametrize(
    "arguments",
    [{"player": "Ausar Thompson"}, {"player": "Ron Holland II"}, {"team": "DET"}],
    ids=["player", "player-with-dnp", "team"],
)
@pytest.mark.parametrize("apps", [True, False])
async def test_every_structured_value_appears_in_the_text(call, arguments, apps):
    result = await call("get_rotation", arguments, apps=apps)
    assert not result.is_error
    assert (result.structured_content is not None) is apps
    if apps:
        assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_parity_catches_a_dropped_period_from_a_games_line(call):
    result = await call("get_rotation", {"player": "Ausar Thompson"})
    text = text_of(result)
    dropped = text.replace(
        "- 2026-04-10 DET vs. BOS: started, 36.4 min, closed; by period Q1 8.0, Q2 7.9, Q3 9.0, Q4 9.1, OT 2.4",
        "- 2026-04-10 DET vs. BOS: started, 36.4 min, closed",
    )
    assert dropped != text
    assert missing_from_text(result.structured_content, dropped) != []


async def test_no_id_reaches_the_result_and_games_are_named_by_teams_and_date(call):
    result = await call("get_rotation", {"player": "Ausar Thompson"})
    blob = json.dumps(result.structured_content) + text_of(result)
    assert "id" not in {key.lower() for g in result.structured_content["games"] for key in g}
    assert "00225" not in blob
    assert "2026-04-12 DET @ CHA" in text_of(result)


async def test_only_the_asked_params_reach_the_backend(call, transport):
    await call("get_rotation", {"player": "Ausar Thompson (DET)", "last_n": 10, "season": "2025-26"})
    await call("get_rotation", {"team": "Detroit Pistons"})
    assert transport.rotation_params() == [
        {"player_name": "Ausar Thompson", "player_team": "DET", "last_n": "10", "season": "2025-26"},
        {"team": "DET", "last_n": "5"},
    ]


@pytest.mark.parametrize("code", ["invalid_input", "validation_error"])
async def test_an_ambiguous_name_asks_the_user_which_player(call, code):
    def ambiguous(request):
        body = {
            "error": {
                "code": code,
                "message": "The player_name matches more than one player; narrow it with player_team.",
                "details": {
                    "parameter": "player_name",
                    "candidates": [
                        {"name": "Jalen Williams", "team": "OKC"},
                        {"name": "Jalen Williams", "team": "DEN"},
                    ],
                },
            }
        }
        return httpx.Response(400, json=body)

    result = await call(
        "get_rotation", {"player": "Jalen Williams"}, via=FixtureTransport({"/games/rotation": ambiguous})
    )
    assert not result.is_error
    assert result.structured_content["needs_choice"] == [
        {"name": "Jalen Williams", "team": "DEN"},
        {"name": "Jalen Williams", "team": "OKC"},
    ]
    assert text_of(result).splitlines() == [
        '"Jalen Williams" matches 2 active players with the identical display name. They are flagged, not '
        "resolved: ask the user which one they mean:",
        "- Jalen Williams (DEN)",
        "- Jalen Williams (OKC)",
        "Pass the player as 'Name (TEAM)' where a team tells them apart.",
    ]


async def test_the_fixture_namesake_400_is_a_needs_choice_and_a_team_suffix_narrows_it(call, transport):
    first = await call("get_rotation", {"player": "Jalen Williams"})
    assert [c["team"] for c in first.structured_content["needs_choice"]] == ["DEN", "OKC"]
    second = await call("get_rotation", {"player": "Jalen Williams (OKC)"})
    assert text_of(second) == (
        "CourtAI has no player Jalen Williams (OKC) with rotation data; check the name or use 'Name (TEAM)'."
    )
    assert transport.rotation_params()[-1]["player_team"] == "OKC"


async def test_a_404_says_there_is_no_rotation_data_for_that_season(call):
    result = await call("get_rotation", {"player": "Ausar Thompson", "season": "2024-25"})
    assert not result.is_error
    assert text_of(result) == (
        "CourtAI has no rotation data for Ausar Thompson in the 2024-25 season. Rotation data covers "
        "regular-season games only."
    )
    assert result.structured_content == {"no_rotation_data": "Ausar Thompson", "season": "2024-25"}


async def test_a_team_name_that_is_not_one_team_is_not_sent_to_the_backend(call, transport):
    result = await call("get_rotation", {"team": "Springfield"})
    assert text_of(result).startswith('"Springfield" does not name one NBA team. Teams: Atlanta Hawks (ATL)')
    assert transport.rotation_params() == []


async def test_a_call_with_neither_player_nor_team_is_a_tool_error(call, transport):
    result = await call("get_rotation", {})
    assert result.is_error
    assert text_of(result) == "Name a player or a team to read a rotation for."
    assert transport.rotation_params() == []


@pytest.mark.parametrize("last_n", [0, 83])
async def test_last_n_outside_1_to_82_is_refused_before_the_backend(call, transport, last_n):
    result = await call("get_rotation", {"team": "DET", "last_n": last_n})
    assert result.is_error
    assert f"last_n must be 1-82 (a team's whole season is 82), got {last_n}." in text_of(result)
    assert transport.rotation_params() == []


async def test_the_last_n_schema_states_the_1_to_82_range(server_for, transport):
    tools = {tool.name: tool for tool in await server_for(transport).list_tools()}
    schema = tools["get_rotation"].input_schema["properties"]["last_n"]
    assert (schema["minimum"], schema["maximum"], schema["default"]) == (1, 82, 5)


async def test_a_whole_season_last_n_of_82_is_sent(call, transport):
    result = await call("get_rotation", {"team": "DET", "last_n": 82, "game_logs": True})

    assert not result.is_error, text_of(result)
    assert transport.rotation_params() == [{"team": "DET", "last_n": "82", "game_logs": "true"}]


async def test_another_backend_error_surfaces_as_the_tool_error(call):
    def bad_season(request):
        return httpx.Response(
            400, json={"error": {"code": "invalid_input", "message": "season must be YYYY-YY."}}
        )

    result = await call(
        "get_rotation",
        {"team": "DET", "season": "25"},
        via=FixtureTransport({"/games/rotation": bad_season}),
    )
    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (400 invalid_input): season must be YYYY-YY."


async def test_the_result_opens_with_its_reading_line(call):
    result = await call("get_rotation", {"team": "DET"})
    assert text_of(result).startswith(
        "Reading: for a player, give his starts and minutes recent vs season side by side"
    )


REAL = {
    "player-dnps": ({"player": "Jeff Green"}, "rotation-real-player-dnps.json"),
    "player-traded": ({"player": "Khris Middleton"}, "rotation-real-player-traded.json"),
    "team-hou": ({"team": "HOU"}, "rotation-real-team-hou.json"),
}


@pytest.mark.parametrize("name", list(REAL))
async def test_a_real_backend_response_reads_with_every_value_in_the_text(call, name):
    arguments, file = REAL[name]
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=load(file))})
    result = await call("get_rotation", arguments, via=via)
    assert not result.is_error
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_traded_player_with_fewer_games_than_last_n_says_how_many_games(call):
    arguments, file = REAL["player-traded"]
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=load(file))})
    text = text_of(await call("get_rotation", arguments, via=via))
    assert "Recent (up to last 5 games): 4 games, played 4, starts 4, closed 2; per game 23.7 min" in text
    assert "- 2026-04-12 DAL vs. CHI: started, 5.7 min; by period Q1 5.7" in text


async def test_a_team_player_with_one_recent_game_reads_one_game(call):
    body = load(REAL["team-hou"][1])
    adams = next(p for p in body["players"] if p["name"] == "Steven Adams")
    adams["recent"]["games"] = 1
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    text = text_of(await call("get_rotation", {"team": "HOU"}, via=via))
    assert (
        "- Steven Adams: recent 0.0 min over 1 game (played 0, starts 0, closed 0); season 4.9 min over "
        "9 games (played 2, starts 1, closed 0); change -4.9 min"
    ) in text


async def test_the_backends_unknown_player_404_is_not_called_missing_season_data(call):
    result = await call("get_rotation", {"player": "Nobody"})
    assert text_of(result) == (
        "CourtAI has no player Nobody with rotation data; check the name or use 'Name (TEAM)'."
    )
    assert result.structured_content == {"not_found": "Nobody"}


async def test_a_two_second_appearance_is_a_game_played_not_a_dnp(call):
    body = load("rotation-player-ron-holland-ii.json")
    body["games"][0] = {
        **body["games"][0],
        "closed": True,
        "stints": [
            {"in": {"period": 4, "clock": "0:02"}, "out": {"period": 4, "clock": "0:00"}, "minutes": 0.0}
        ],
    }
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    result = await call("get_rotation", {"player": "Ron Holland II"}, via=via)
    lines = text_of(result).splitlines()
    index = lines.index(
        "- 2026-04-12 DET @ CHA: bench, 0.0 min, closed; by period Q1 0.0, Q2 0.0, Q3 0.0, Q4 0.0, OT 0.0"
    )
    assert lines[index + 1] == "  Stints: Q4 0:02 to Q4 0:00 (0.0 min)"
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_team_text_defines_the_starters_and_the_per_player_windows(call):
    text = text_of(await call("get_rotation", {"team": "DET"}))
    assert "Starters are the team's own games: its last 5 games with rotation data, newest first:" in text
    assert (
        "Minute changes are per player, each over his own windows (they are not the games above). Players "
        "listed were on the team's box score in at least one of those games. Recent = up to his last 5 "
        "games for DET that list him, where a DNP or inactive counts as 0 minutes; season = all his games, "
        "every team included." in text
    )


async def test_an_unserved_season_says_so_without_calling_it_a_backtest(call):
    details = {"season": "2026-27", "published_season": "2025-26", "stream": "player_game_logs"}
    refusal = {"error": {"code": "season_unavailable", "message": "unavailable", "details": details}}
    via = FixtureTransport({"/games/rotation": lambda r: httpx.Response(503, json=refusal)})

    result = await call("get_rotation", {"player": "Ausar Thompson", "season": "2026-27"}, via=via)

    assert result.is_error
    assert strip_opening(text_of(result)) == (
        "That season's data is unavailable: CourtAI cannot read the 2026-27 player_game_logs data."
    )


# --- finished games with no stored rotation (crf04/statsplus#615) --------------------------------------


def missing_games(*games) -> FixtureTransport:
    """The fixture's rotation with the backend's `games_missing`."""

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(_rotation(request).content)
        named = [{"game_date": date, "matchup": matchup} for date, matchup in games]
        return httpx.Response(200, json={**body, "games_missing": named})

    return FixtureTransport({"/games/rotation": respond})


@pytest.mark.parametrize(
    "arguments",
    [{"player": "Ausar Thompson"}, {"team": "DET"}, {"team": "DET", "without": "Cade Cunningham"}],
)
async def test_finished_games_with_no_stored_rotation_are_named(call, arguments):
    via = missing_games(("2025-10-28", "OKC @ DET"), ("2025-11-02", "DET @ BOS"))
    result = await call("get_rotation", arguments, via=via)

    assert (
        "Limit: every count and average here leaves out 2 finished games with no stored rotation: "
        "OKC @ DET 2025-10-28, DET @ BOS 2025-11-02."
    ) in text_of(result).splitlines()
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_rotation_with_every_game_stored_names_none(call):
    result = await call("get_rotation", {"team": "DET"})

    assert "no stored rotation:" not in text_of(result)
    assert "games_missing" not in result.structured_content
