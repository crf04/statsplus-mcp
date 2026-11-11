"""get_rotation counts team games and games played, and lists missed games (crf04/statsplus-mcp#248).

crf04/statsplus-backend#767 marks the player and team views `team_games_counted: true`: it counts every
team game inside his team window, marks a game with no box-score line for him `on_box_score: false`, and
averages minutes over the games he played (null with none). A response without `team_games_counted` keeps
today's wording, in both views.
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
    body["team_games_counted"] = True
    for index, game in enumerate(body["games"]):
        game["on_box_score"] = index >= 2
    for game in body["games"][:2]:
        game.update(minutes=0.0, started=False, closed=False, stints=[])
        game["minutes_by_period"] = {period: 0.0 for period in game["minutes_by_period"]}
    body["recent"].update(games=5, played=3, minutes=16.2, stints=2.4)
    return body


def team_window_team() -> dict:
    """DET as #767 sends it: Ron Holland II played 3 of the last 5, Bobi Klintman none of his 9."""

    body = load("rotation-team-det.json")
    body["team_games_counted"] = True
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
    result = await call("get_rotation", {"team": "DET"}, via=serving(team_window_team()))

    assert not result.is_error, text_of(result)
    lines = text_of(result).splitlines()
    assert (
        "- Ron Holland II: recent 16.2 min per game played over 5 team games (played 3, starts 0, closed 1); "
        "season 17.4 min per game played over 82 team games (played 70, starts 3, closed 9); change -2.8 min"
        in lines
    )
    assert (
        "Minute changes are per player, each over his own windows (they are not the games above). Players "
        "listed were on the team's box score in at least one of those games, or are on its roster and missed "
        "them all. Recent = DET's last 5 games inside his time with it (from his first game for it); season = "
        "every game of each team he played for inside his time with it. A game he missed or sat out counts as "
        "a team game he did not play. Minutes are per game played; started = box-score starter; closed = on "
        "court at the end of the fourth quarter. Largest change first, players with no minutes change last "
        "(the order CourtAI gives):" in lines
    )
    assert lines[-1] == (
        "- Bobi Klintman: recent over 5 team games (played 0, starts 0, closed 0), not played; season over "
        "9 team games (played 0, starts 0, closed 0), not played; no minutes change (no game played on a side)"
    )
    assert "None" not in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_no_team_games_answer_says_games_that_list_him_on_the_box_score(call):
    answers = [
        await call("get_rotation", {"player": "Ron Holland II"}, via=serving(team_window_player())),
        await call("get_rotation", {"team": "DET"}, via=serving(team_window_team())),
    ]

    for answer in answers:
        text = text_of(answer)
        assert not answer.is_error, text
        assert "team games" in text
        assert "list him on the box score" not in text
        assert "that list him" not in text


async def test_the_descriptions_and_vocabulary_tell_team_games_from_listed_games_by_the_answers_words(
    server_for, transport
):
    from mcp import Client

    server = server_for(transport)
    rotation = {tool.name: tool for tool in await server.list_tools()}["get_rotation"]
    async with Client(server) as client:
        vocabulary = (await client.read_resource("statsplus://vocabulary")).contents[0].text

    assert (
        "`last_n` (default 5, 1-20) counts his current team's last games, games before a trade excluded: an "
        "answer that counts 'N team games' includes games he missed and averages over the games he played; one "
        "that counts 'N games' includes only games whose box score lists him, a missed one at 0 minutes."
        in rotation.description
    )
    assert rotation.input_schema["properties"]["last_n"]["description"] == (
        "His current team's last N games: 'N team games' in the answer include games he missed; 'N games' only "
        "those whose box score lists him."
    )
    assert (
        "**Recent** is his current team's last N games (games before a trade do not count); **season** is his "
        "whole season. An answer that counts **team games** includes the games he missed inside his time with "
        "each team and averages over the games he played; one that counts plain games includes only games "
        "whose box score lists him, a missed one as 0 minutes." in vocabulary
    )


async def test_an_older_backend_without_team_games_counted_keeps_todays_player_answer(call):
    body = load("rotation-player-ron-holland-ii.json")
    body["games"][0]["on_box_score"] = False

    result = await call("get_rotation", {"player": "Ron Holland II"}, via=serving(body))

    assert not result.is_error, text_of(result)
    assert strip_opening(text_of(result)).splitlines() == [
        "Ron Holland II (DET), 2025-26 regular season rotation.",
        "Recent is up to his current team's last 5 games that list him on the box score (games before a trade "
        "do not count; a listed game he missed counts as 0 minutes). Season is all his stored games. Started "
        "= box-score starter; closed = on court at the end of the fourth quarter.",
        "Recent (up to last 5 games): 5 games, played 4, starts 0, closed 1; per game 14.6 min, 2.2 stints; "
        "minutes by period Q1 3.1, Q2 4.2, Q3 3.5, Q4 3.8, OT 0.0.",
        "Season (2025-26): 82 games, played 70, starts 3, closed 9; per game 17.4 min, 2.8 stints; minutes "
        "by period Q1 3.9, Q2 5.0, Q3 4.2, Q4 4.3, OT 0.0.",
        "Recent games, newest first:",
        "- 2026-04-12 DET @ CHA: did not play (0.0 min)",
        "- 2026-04-10 DET vs. BOS: bench, 18.3 min, closed; by period Q1 4.0, Q2 5.3, Q3 4.0, Q4 5.0, OT 0.0",
        "  Stints: Q1 6:00 to Q1 2:00 (4.0 min); Q2 12:00 to Q2 6:42 (5.3 min); Q3 6:00 to Q3 2:00 (4.0 min); "
        "Q4 7:00 to Q4 2:00 (5.0 min)",
        "- 2026-04-08 DET @ MIA: bench, 15.1 min; by period Q1 3.1, Q2 4.0, Q3 4.0, Q4 4.0, OT 0.0",
        "  Stints: Q1 7:06 to Q1 4:00 (3.1 min); Q2 12:00 to Q2 8:00 (4.0 min); Q3 6:00 to Q3 2:00 (4.0 min); "
        "Q4 12:00 to Q4 8:00 (4.0 min)",
        "- 2026-04-06 DET vs. NYK: bench, 22.4 min; by period Q1 4.4, Q2 6.0, Q3 6.0, Q4 6.0, OT 0.0",
        "  Stints: Q1 6:24 to Q1 2:00 (4.4 min); Q2 12:00 to Q2 6:00 (6.0 min); Q3 6:00 to Q3 0:00 (6.0 min); "
        "Q4 12:00 to Q4 6:00 (6.0 min)",
        "- 2026-04-04 DET @ ORL: bench, 17.2 min; by period Q1 4.0, Q2 5.5, Q3 3.7, Q4 4.0, OT 0.0",
        "  Stints: Q1 6:00 to Q1 2:00 (4.0 min); Q2 12:00 to Q2 6:30 (5.5 min); Q3 4:42 to Q3 1:00 (3.7 min); "
        "Q4 10:00 to Q4 6:00 (4.0 min)",
    ]


async def test_an_older_backend_without_team_games_counted_keeps_todays_team_answer(call):
    result = await call("get_rotation", {"team": "DET"})

    assert not result.is_error, text_of(result)
    assert strip_opening(text_of(result)).splitlines() == [
        "DET rotation, 2025-26 regular season, last 5 team games with rotation data.",
        "Starters are the team's own games: its last 5 games with rotation data, newest first:",
        "- 2026-04-12 DET @ CHA: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Duncan Robinson",
        "- 2026-04-10 DET vs. BOS: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Caris LeVert",
        "- 2026-04-08 DET @ MIA: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Duncan Robinson",
        "- 2026-04-06 DET vs. NYK: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Duncan Robinson",
        "- 2026-04-04 DET @ ORL: Cade Cunningham, Ausar Thompson, Jalen Duren, Tobias Harris, Caris LeVert",
        "Minute changes are per player, each over his own windows (they are not the games above). Players "
        "listed were on the team's box score in at least one of those games. Recent = up to his last 5 games "
        "for DET that list him, where a DNP or inactive counts as 0 minutes; season = all his games, every "
        "team included. Minutes are per game; started = box-score starter; closed = on court at the end of "
        "the fourth quarter. Largest change first (the order CourtAI gives):",
        "- Ausar Thompson: recent 31.2 min over 5 games (played 5, starts 5, closed 4); season 27.9 min over "
        "82 games (played 76, starts 60, closed 41); change +3.3 min",
        "- Ron Holland II: recent 14.6 min over 5 games (played 4, starts 0, closed 1); season 17.4 min over "
        "82 games (played 70, starts 3, closed 9); change -2.8 min",
        "- Caris LeVert: recent 24.0 min over 5 games (played 5, starts 2, closed 3); season 26.4 min over "
        "82 games (played 74, starts 20, closed 30); change -2.4 min",
        "- Duncan Robinson: recent 22.8 min over 5 games (played 5, starts 3, closed 2); season 20.9 min over "
        "82 games (played 78, starts 40, closed 25); change +1.9 min",
        "- Jalen Duren: recent 30.5 min over 5 games (played 5, starts 5, closed 4); season 29.1 min over "
        "82 games (played 75, starts 75, closed 50); change +1.4 min",
        "- Cade Cunningham: recent 35.9 min over 5 games (played 5, starts 5, closed 5); season 35.0 min over "
        "82 games (played 80, starts 80, closed 60); change +0.9 min",
        "- Tobias Harris: recent 28.6 min over 5 games (played 5, starts 5, closed 4); season 28.0 min over "
        "82 games (played 79, starts 79, closed 48); change +0.6 min",
    ]


def team_window_hou() -> dict:
    """The real 17-player HOU answer as #767 sends it, plus Nate Williams, on the roster and out for all 5: a
    player who played none of the recent games has no recent average and no change, so he sorts last."""

    body = load("rotation-real-team-hou.json")
    body["team_games_counted"] = True
    body["players"].append(
        {
            "name": "Nate Williams",
            "recent": {"games": 5, "played": 0, "starts": 0, "minutes": None, "closed": 0},
            "season_summary": {"games": 9, "played": 4, "starts": 0, "minutes": 6.1, "closed": 0},
            "minutes_change": None,
        }
    )
    for player in body["players"]:
        if player["recent"]["played"] == 0:
            player["recent"]["minutes"] = None
            player["minutes_change"] = None
    body["players"].sort(key=lambda p: p["minutes_change"] is None)
    return body


async def test_a_team_lists_every_player_who_missed_all_the_recent_games_after_the_largest_changes(call):
    result = await call("get_rotation", {"team": "HOU"}, via=serving(team_window_hou()))

    assert not result.is_error, text_of(result)
    assert [p["name"] for p in result.structured_content["players"]] == [
        "Tari Eason", "Josh Okogie", "Kevin Durant", "Amen Thompson", "Alperen Sengun", "Aaron Holiday",
        "Jae'Sean Tate", "Reed Sheppard", "Clint Capela", "Dorian Finney-Smith",
        "Steven Adams", "Fred VanVleet", "Tristen Newton", "Nate Williams",
    ]  # fmt: skip
    assert result.structured_content["players_left_out"] == 4
    lines = text_of(result).splitlines()
    assert (
        "- Nate Williams: recent over 5 team games (played 0, starts 0, closed 0), not played; season 6.1 min "
        "per game played over 9 team games (played 4, starts 0, closed 0); no minutes change (no game played "
        "on a side)" in lines
    )
    assert (
        "Showing the 10 largest minute changes, then the 4 players who played none of their recent games; "
        "4 players left out of the 18 who appeared for HOU or are on its roster." in lines
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize(
    ("played", "missed", "left_out"),
    [
        pytest.param(4, 12, None, id="some of them among the first ten"),
        pytest.param(13, 12, 3, id="more than ten"),
    ],
)
async def test_a_team_lists_each_player_who_missed_them_all_once_however_many_there_are(
    call, played, missed, left_out
):
    body = team_window_hou()
    playing, out = body["players"][0], body["players"][-1]
    body["players"] = [{**playing, "name": f"Playing {i}"} for i in range(played)] + [
        {**out, "name": f"Missed {i}"} for i in range(missed)
    ]

    result = await call("get_rotation", {"team": "HOU"}, via=serving(body))

    assert not result.is_error, text_of(result)
    names = [p["name"] for p in result.structured_content["players"]]
    assert names == [f"Playing {i}" for i in range(min(played, 10))] + [f"Missed {i}" for i in range(missed)]
    assert result.structured_content.get("players_left_out") == left_out


async def test_an_older_backend_still_cuts_a_team_at_the_ten_largest_changes(call):
    body = load("rotation-real-team-hou.json")

    result = await call("get_rotation", {"team": "HOU"}, via=serving(body))

    assert not result.is_error, text_of(result)
    assert len(result.structured_content["players"]) == 10
    assert "players_left_out" not in result.structured_content
    lines = text_of(result).splitlines()
    assert "Showing the 10 largest minute changes of 17 players who appeared for HOU." in lines
    assert not any(line.startswith(("- Fred VanVleet:", "- Tristen Newton:")) for line in lines)
