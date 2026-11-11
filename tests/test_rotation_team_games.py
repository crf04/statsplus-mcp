"""get_rotation counts team games and games played, and lists missed games (crf04/statsplus-mcp#248).

crf04/statsplus-backend#767 counts every team game inside his team window, marks a game with no box-score
line for him `on_box_score: false`, and averages minutes over the games he played (null with none). A
backend without `on_box_score` keeps today's wording.
"""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio


def text_of(result) -> str:
    return result.content[0].text


def team_window_player() -> dict:
    """Ron Holland II as #767 sends him: DET's last 5 games, the two newest missed (no box-score line)."""

    body = load("rotation-player-ron-holland-ii.json")
    for index, game in enumerate(body["games"]):
        game["on_box_score"] = index >= 2
    for game in body["games"][:2]:
        game.update(minutes=0.0, started=False, closed=False, stints=[])
        game["minutes_by_period"] = {period: 0.0 for period in game["minutes_by_period"]}
    body["recent"].update(games=5, played=3, minutes=16.2, stints=2.4)
    return body


def serving(body: dict) -> FixtureTransport:
    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})


async def test_a_player_reads_team_games_and_played_and_each_missed_game_at_zero_minutes(call):
    result = await call("get_rotation", {"player": "Ron Holland II"}, via=serving(team_window_player()))

    assert not result.is_error, text_of(result)
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1:4] == [
        "Recent is his current team's last 5 games inside his time with it (games before a trade do not "
        "count), whether or not the box score lists him: a game he missed or sat out counts as a team game "
        "he did not play. Season is every game of each team he played for inside his time with it. Minutes, "
        "stints and minutes by period are per game played. Started = box-score starter; closed = on court "
        "at the end of the fourth quarter.",
        "Recent (up to last 5 games): 5 team games, played 3, starts 0, closed 1; per game played 16.2 min, "
        "2.4 stints; minutes by period Q1 3.1, Q2 4.2, Q3 3.5, Q4 3.8, OT 0.0.",
        "Season (2025-26): 82 team games, played 70, starts 3, closed 9; per game played 17.4 min, 2.8 "
        "stints; minutes by period Q1 3.9, Q2 5.0, Q3 4.2, Q4 4.3, OT 0.0.",
    ]
    assert lines[5:7] == [
        "- 2026-04-12 DET @ CHA: missed, not on the box score (0.0 min)",
        "- 2026-04-10 DET vs. BOS: missed, not on the box score (0.0 min)",
    ]
    assert [g["on_box_score"] for g in result.structured_content["games"]] == [False, False, True, True, True]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_dnp_on_the_box_score_still_reads_did_not_play(call):
    body = team_window_player()
    body["games"][0]["on_box_score"] = True

    text = text_of(await call("get_rotation", {"player": "Ron Holland II"}, via=serving(body)))

    assert "- 2026-04-12 DET @ CHA: did not play (0.0 min)" in text.splitlines()


async def test_a_player_who_has_not_played_in_the_window_says_so_instead_of_a_null_average(call):
    body = team_window_player()
    for game in body["games"]:
        game.update(on_box_score=False, minutes=0.0, started=False, closed=False, stints=[])
        game["minutes_by_period"] = {period: 0.0 for period in game["minutes_by_period"]}
    body["recent"] = {
        "games": 5, "played": 0, "starts": 0, "minutes": None, "stints": None, "closed": 0,
        "minutes_by_period": None,
    }  # fmt: skip

    result = await call("get_rotation", {"player": "Ron Holland II"}, via=serving(body))

    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert (
        "Recent (up to last 5 games): 5 team games, played 0, starts 0, closed 0; he has not played in "
        "these games." in text.splitlines()
    )
    assert "None" not in text
    assert missing_from_text(result.structured_content, text) == []


async def test_a_team_reads_each_players_minutes_over_team_games_and_games_played(call):
    body = load("rotation-team-det.json")
    holland = next(p for p in body["players"] if p["name"] == "Ron Holland II")
    holland["recent"] = {"games": 5, "played": 3, "starts": 0, "minutes": 16.2, "closed": 1}
    body["players"].append(
        {
            "name": "Bobi Klintman",
            "recent": {"games": 5, "played": 0, "starts": 0, "minutes": None, "closed": 0},
            "season_summary": {"games": 9, "played": 0, "starts": 0, "minutes": None, "closed": 0},
            "minutes_change": None,
        }
    )

    result = await call("get_rotation", {"team": "DET"}, via=serving(body))

    assert not result.is_error, text_of(result)
    lines = text_of(result).splitlines()
    assert (
        "- Ron Holland II: recent 16.2 min per game played over 5 team games (played 3, starts 0, closed 1); "
        "season 17.4 min per game played over 82 team games (played 70, starts 3, closed 9); change -2.8 min"
        in lines
    )
    assert lines[-1] == (
        "- Bobi Klintman: recent over 5 team games (played 0, starts 0, closed 0), not played; season over "
        "9 team games (played 0, starts 0, closed 0), not played; no minutes change (no game played on a side)"
    )
    assert "None" not in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_no_answer_or_description_says_games_that_list_him_on_the_box_score(
    call, server_for, transport
):
    player = text_of(
        await call("get_rotation", {"player": "Ron Holland II"}, via=serving(team_window_player()))
    )
    team = text_of(await call("get_rotation", {"team": "DET"}))
    tools = {tool.name: tool for tool in await server_for(transport).list_tools()}
    rotation = tools["get_rotation"]
    served = rotation.description + str(rotation.input_schema)

    for text in (player, team, served):
        assert "list him on the box score" not in text
        assert "that list him" not in text


async def test_an_older_backend_without_on_box_score_keeps_todays_player_wording(call):
    text = text_of(await call("get_rotation", {"player": "Ron Holland II"}))

    assert (
        "Recent (up to last 5 games): 5 games, played 4, starts 0, closed 1; per game 14.6 min, 2.2 stints; "
        "minutes by period Q1 3.1, Q2 4.2, Q3 3.5, Q4 3.8, OT 0.0." in text.splitlines()
    )
    assert "- 2026-04-12 DET @ CHA: did not play (0.0 min)" in text.splitlines()
