"""get_rotation `without` (crf04/statsplus#239, crf04/statsplus-mcp#102) against fixtures in the backend's shape."""

from __future__ import annotations

import httpx
import pytest
from mcp import Client

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DEFINITION = (
    "Without = games every named player had 0 minutes (DNP or inactive) on the team's box score; with = games "
    "every named player played. A game where some named players missed and others played, or where one had no "
    "box-score line for the team, is left out. Minutes are per game with a DNP counted as 0; started = "
    "box-score starter; closed = on court at the end of the fourth quarter. The whole season is split, not "
    "the last games."
)


def text_of(result) -> str:
    return result.content[0].text


async def test_a_player_reads_without_vs_with_side_by_side_then_the_games_without(call, transport):
    result = await call(
        "get_rotation", {"player": "Ausar Thompson", "without": ["Cade Cunningham"], "last_n": 12}
    )
    assert not result.is_error
    assert strip_opening(text_of(result)).splitlines() == [
        "Ausar Thompson (DET), 2025-26 regular season rotation without Cade Cunningham.",
        DEFINITION,
        "Without Cade Cunningham: 6 games, played 6, starts 6, closed 5; per game 34.2 min.",
        "With Cade Cunningham: 70 games, played 64, starts 54, closed 40; per game 27.1 min.",
        "Minutes change, without vs with: +7.1 min per game, over 6 games without and 70 games with.",
        "Games without Cade Cunningham, newest first:",
        "- 2026-02-27 DET @ BOS: started, 36.4 min, closed",
        "- 2026-02-25 DET vs. NYK: started, 33.0 min, closed",
        "- 2026-02-23 DET @ CLE: started, 31.7 min",
        "- 2026-02-20 DET vs. ORL: started, 38.2 min, closed",
        "- 2026-02-18 DET @ MIL: started, 29.9 min, closed",
        "- 2026-02-16 DET vs. IND: started, 35.8 min, closed",
    ]
    assert transport.rotation_params() == [{"player_name": "Ausar Thompson", "without": "Cade Cunningham"}]
    data = result.structured_content
    assert data["without"]["without"] == {"games": 6, "played": 6, "starts": 6, "minutes": 34.2, "closed": 5}
    assert "stints" not in data["without"]["with"] and "minutes_by_period" not in data["without"]["with"]
    assert missing_from_text(data, text_of(result)) == []


async def test_a_team_lists_who_started_without_him_then_the_ten_largest_minute_changes(call, transport):
    result = await call("get_rotation", {"team": "Pistons", "without": ["Cade Cunningham"]})
    assert not result.is_error
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[:10] == [
        "DET rotation without Cade Cunningham, 2025-26 regular season: 6 games without and 70 games with.",
        DEFINITION,
        "Started in the 6 games without Cade Cunningham, most starts first:",
        "- Ausar Thompson: started 6 of 6 games without vs 54 of 70 games with",
        "- Jalen Duren: started 6 of 6 games without vs 60 of 70 games with",
        "- Tobias Harris: started 5 of 6 games without vs 50 of 70 games with",
        "- Duncan Robinson: started 4 of 6 games without vs 30 of 70 games with",
        "- Caris LeVert: started 3 of 6 games without vs 12 of 70 games with",
        "Minutes per game without vs with, each over his own games for DET, largest change first (the order "
        "CourtAI gives):",
        "- Ausar Thompson: without 34.2 min over 6 games (played 6, starts 6, closed 5); with 27.1 min over "
        "70 games (played 64, starts 54, closed 40); change +7.1 min",
    ]
    players = result.structured_content["without"]["players"]
    assert [p["name"] for p in players] == [
        "Ausar Thompson",
        "Wendell Moore Jr.",
        "Ron Holland II",
        "Javonte Green",
        "Daniss Jenkins",
        "Isaiah Stewart",
        "Marcus Sasser",
        "Tobias Harris",
        "Jalen Duren",
        "Caris LeVert",
    ]
    assert lines[-1] == "Showing the 10 largest minute changes of 11 players who appeared for DET."
    assert transport.rotation_params() == [{"team": "DET", "without": "Cade Cunningham"}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_two_absent_players_go_as_a_repeated_param_and_a_team_suffix_is_split_off(call, transport):
    await call(
        "get_rotation",
        {"player": "Ausar Thompson", "without": ["Cade Cunningham (DET)", "Jalen Duren"]},
    )
    request = next(r for r in transport.requests if r.url.path == "/api/games/rotation")
    assert request.url.params.get_list("without") == ["Cade Cunningham", "Jalen Duren"]
    assert "last_n" not in request.url.params


async def test_the_text_names_every_absent_player(call):
    body = load("rotation-without-player-ausar-thompson.json")
    body["without"]["absent"] = ["Cade Cunningham", "Jalen Duren"]
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    text = text_of(
        await call(
            "get_rotation",
            {"player": "Ausar Thompson", "without": ["Cade Cunningham", "Jalen Duren"]},
            via=via,
        )
    )
    assert "rotation without Cade Cunningham and Jalen Duren." in text
    assert "Without Cade Cunningham and Jalen Duren: 6 games," in text


async def test_an_insufficient_split_says_so_in_the_same_sentence_as_its_numbers(call):
    body = load("rotation-without-player-ausar-thompson.json")
    body["without"]["insufficient"] = True
    body["without"]["without"]["games"] = 2
    body["without"]["games"] = body["without"]["games"][:2]
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    result = await call("get_rotation", {"player": "Ausar Thompson", "without": "Cade Cunningham"}, via=via)
    lines = text_of(result).splitlines()
    assert (
        "Without Cade Cunningham: 2 games, played 6, starts 6, closed 5; per game 34.2 min (insufficient "
        "sample: 2 games without, under the 3 needed; not a finding)."
    ) in lines
    assert (
        "Minutes change, without vs with: +7.1 min per game, over 2 games without and 70 games with "
        "(insufficient sample: 2 games without, under the 3 needed; not a finding)."
    ) in lines
    assert result.structured_content["without"]["insufficient"] is True


async def test_an_insufficient_team_split_marks_the_starters_and_the_players(call):
    body = load("rotation-without-team-det.json")
    body["without"]["insufficient"] = True
    body["without"]["games_without"] = 2
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    lines = text_of(
        await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=via)
    ).splitlines()
    note = " (insufficient sample: 2 games without, under the 3 needed; not a finding)"
    assert (
        f"DET rotation without Cade Cunningham, 2025-26 regular season: 2 games without and 70 games with{note}."
        in lines
    )
    assert f"Started in the 2 games without Cade Cunningham{note}, most starts first:" in lines
    assert (
        "Minutes per game without vs with, each over his own games for DET, largest change first (the order "
        f"CourtAI gives){note}:"
    ) in lines


async def test_a_dnp_game_without_is_a_game_at_zero_minutes(call):
    body = load("rotation-without-player-ausar-thompson.json")
    body["without"]["games"][1] = {
        **body["without"]["games"][1],
        "started": False,
        "minutes": 0.0,
        "closed": False,
    }
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    text = text_of(
        await call("get_rotation", {"player": "Ausar Thompson", "without": "Cade Cunningham"}, via=via)
    )
    assert "- 2026-02-25 DET vs. NYK: did not play (0.0 min)" in text.splitlines()


async def test_without_is_rejected_with_game_before_any_request(call, transport):
    result = await call(
        "get_rotation", {"game": "DET @ CHA", "date": "2026-04-10", "without": ["Cade Cunningham"]}
    )
    assert result.is_error
    assert (
        text_of(result)
        == "`without` cannot be combined with `game`: pass `game` and `date` alone for one game."
    )
    assert transport.rotation_params() == []


async def test_without_needs_a_player_or_a_team(call):
    result = await call("get_rotation", {"without": ["Cade Cunningham"]})
    assert result.is_error
    assert text_of(result) == "Name a player or a team to read a rotation for."


async def test_an_unknown_without_name_is_the_backends_refusal_in_words(call):
    result = await call("get_rotation", {"team": "DET", "without": ["Nobody Here"]})
    assert not result.is_error
    assert text_of(result) == (
        "CourtAI could not read the rotation without that player: No player named Nobody Here has a "
        "box-score line for the team."
    )
    assert result.structured_content == {
        "without_rejected": "No player named Nobody Here has a box-score line for the team."
    }


async def test_an_ambiguous_without_name_lists_the_namesakes(call):
    result = await call("get_rotation", {"team": "DET", "without": ["Jalen Williams"]})
    assert text_of(result) == (
        "A `without` name matches 2 players on this team's box scores. Ask the user which one they mean:\n"
        "- Jalen Williams (DEN)\n- Jalen Williams (OKC)"
    )
    assert result.structured_content["needs_choice"] == [
        {"name": "Jalen Williams", "team": "DEN"},
        {"name": "Jalen Williams", "team": "OKC"},
    ]


async def test_the_subject_named_in_without_is_the_backends_refusal(call):
    result = await call("get_rotation", {"player": "Ausar Thompson", "without": ["Ausar Thompson"]})
    assert text_of(result) == (
        "CourtAI could not read the rotation without that player: A player cannot be compared without himself."
    )


async def test_the_existing_views_send_last_n_and_no_without(call, transport):
    await call("get_rotation", {"player": "Ausar Thompson"})
    assert transport.rotation_params() == [{"player_name": "Ausar Thompson", "last_n": "5"}]


async def test_the_routing_and_the_vocabulary_name_without(server_for, transport):
    async with Client(server_for(transport)) as client:
        told = client.instructions
        vocabulary = (await client.read_resource("statsplus://vocabulary")).contents[0].text
    assert (
        "For who starts or whose minutes go up when a player is out, call get_injury_scenarios when he is on "
        "today's injury report, otherwise get_rotation with `without`."
    ) in told
    assert "**Without** (`without`, one or more players) splits the whole season into games" in vocabulary


EMPTY = {"games": 0, "played": 0, "starts": 0, "minutes": None, "closed": 0}


async def test_a_player_with_no_games_with_him_reads_plainly_and_states_no_change(call):
    body = load("rotation-without-player-ausar-thompson.json")
    body["without"]["with"] = {**EMPTY, "minutes_by_period": None, "stints": None}
    body["without"]["minutes_change"] = None
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    result = await call("get_rotation", {"player": "Ausar Thompson", "without": "Cade Cunningham"}, via=via)
    assert not result.is_error
    lines = text_of(result).splitlines()
    assert (
        "With Cade Cunningham: 0 games, played 0, starts 0, closed 0; no per-game minutes (no games)."
    ) in lines
    assert (
        "Minutes change, without vs with: no minutes change to state (a side has no games), over 6 games "
        "without and 0 games with."
    ) in lines
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_team_player_with_an_empty_side_and_a_null_change_keeps_the_backends_order(call):
    body = load("rotation-without-team-det.json")
    body["without"]["players"][0] = {
        "name": "Ausar Thompson",
        "without": {"games": 6, "played": 6, "starts": 6, "minutes": 34.2, "closed": 5},
        "with": EMPTY,
        "minutes_change": None,
    }
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})
    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=via)
    assert not result.is_error
    lines = text_of(result).splitlines()
    assert (
        "- Ausar Thompson: without 34.2 min over 6 games (played 6, starts 6, closed 5); with no minutes "
        "figure over 0 games (played 0, starts 0, closed 0); change not available (a side has no games)"
    ) in lines
    assert result.structured_content["without"]["players"][0]["name"] == "Ausar Thompson"
    assert missing_from_text(result.structured_content, text_of(result)) == []


def served_team(mutate):
    body = load("rotation-without-team-det.json")
    mutate(body["without"])
    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})


def entry(body, name):
    return next(p for p in body["players"] if p["name"] == name)


async def test_a_starter_line_uses_his_own_games_not_the_teams(call):
    def own(body):
        harris = entry(body, "Tobias Harris")
        harris["without"] = {"games": 2, "played": 2, "starts": 2, "minutes": 30.0, "closed": 1}
        harris["with"] = {"games": 5, "played": 5, "starts": 4, "minutes": 28.0, "closed": 3}
        next(s for s in body["starters"] if s["name"] == "Tobias Harris").update(
            starts_without=2, starts_with=4
        )
        # Harris is not among the ten largest changes shown, but his starter line still finds his entry.
        harris["minutes_change"] = 0.1
        body["players"].remove(harris)
        body["players"].append(harris)
        assert body["players"].index(harris) >= 10

    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=served_team(own))
    lines = text_of(result).splitlines()
    assert "- Tobias Harris: started 2 of 2 games without vs 4 of 5 games with" in lines
    assert "- Ausar Thompson: started 6 of 6 games without vs 54 of 70 games with" in lines
    harris = next(s for s in result.structured_content["without"]["starters"] if s["name"] == "Tobias Harris")
    assert (harris["games_without"], harris["games_with"]) == (2, 5)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_an_insufficient_player_row_and_his_starter_line_say_so(call):
    def thin(body):
        levert = entry(body, "Caris LeVert")
        levert["without"] = {"games": 2, "played": 2, "starts": 2, "minutes": 25.0, "closed": 1}
        levert["insufficient"] = True
        next(s for s in body["starters"] if s["name"] == "Caris LeVert")["starts_without"] = 2

    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=served_team(thin))
    lines = text_of(result).splitlines()
    note = " (insufficient sample: 2 games without, under the 3 needed; not a finding)"
    assert f"- Caris LeVert: started 2 of 2 games without vs 12 of 70 games with{note}" in lines
    assert (
        "- Caris LeVert: without 25.0 min over 2 games (played 2, starts 2, closed 1); with 23.0 min over "
        f"70 games (played 55, starts 12, closed 12); change +1.0 min{note}"
    ) in lines
    assert not any("Ausar Thompson" in line and "insufficient" in line for line in lines)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_backends_minutes_change_is_never_recomputed_from_the_rounded_sides(call):
    # 34.2 - 27.1 is 7.1; the backend rounds once from exact values and says 7.0.
    player = load("rotation-without-player-ausar-thompson.json")
    player["without"]["minutes_change"] = 7.0
    via = FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=player)})
    result = await call("get_rotation", {"player": "Ausar Thompson", "without": "Cade Cunningham"}, via=via)
    assert "Minutes change, without vs with: +7.0 min per game, over 6 games without" in text_of(result)
    assert result.structured_content["without"]["minutes_change"] == 7.0

    def team(body):
        entry(body, "Ausar Thompson")["minutes_change"] = 7.0

    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=served_team(team))
    assert "with 27.1 min over 70 games (played 64, starts 54, closed 40); change +7.0 min" in text_of(result)
    assert result.structured_content["without"]["players"][0]["minutes_change"] == 7.0
