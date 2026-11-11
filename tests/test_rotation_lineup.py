"""get_rotation's team view prints the team's game today or next as NBA.com's daily lineups feed lists it
(crf04/statsplus#492).

crf04/statsplus-backend#783 adds `lineup` to the team view, and to `details.lineup` of a team view's
`404 no_rotation_data`. A response without it reads exactly as before.
"""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from test_rotation_with import team_split

pytestmark = pytest.mark.anyio

FEED = "Lineup for DET @ CHA, 2026-11-11 (DET's game today or next), from NBA.com's daily lineups feed at 2026-11-11 6:29 PM ET."
INACTIVE = "Inactive on the feed: Jaden Ivey, Isaiah Stewart."


def starter(player_id: int, name: str, position: str, status: str = "Expected") -> dict:
    return {"player_id": player_id, "name": name, "position": position, "lineup_status": status}


def posted(*statuses: str) -> dict:
    """DET's lineup as crf04/statsplus-backend#783 sends it, each starter with the given NBA.com word."""

    five = [
        (1630595, "Cade Cunningham", "PG"),
        (1631111, "Duncan Robinson", "SG"),
        (1641709, "Ausar Thompson", "SF"),
        (202699, "Tobias Harris", "PF"),
        (1631105, "Jalen Duren", "C"),
    ]
    return {
        "status": "posted",
        "game_id": "0022600230",
        "game_date": "2026-11-11",
        "matchup": "DET @ CHA",
        "feed_timestamp": "2026-11-11T18:29:43-05:00",
        "collected_at": "2026-11-11T23:30:00+00:00",
        "starters": [starter(*player, status) for player, status in zip(five, statuses, strict=False)],
        "inactive": [
            {"player_id": 1630546, "name": "Jaden Ivey"},
            {"player_id": 1630191, "name": "Isaiah Stewart"},
        ],
    }


def text_of(result) -> str:
    return result.content[0].text


def team_view(lineup: dict | None) -> dict:
    body = load("rotation-team-det.json")
    if lineup is not None:
        body["lineup"] = lineup
    return body


def serving(body: dict, status: int = 200) -> FixtureTransport:
    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(status, json=body)})


async def test_a_posted_lineup_reads_before_the_past_starters_with_the_feed_and_its_time(call):
    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(posted(*["Expected"] * 5))))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[:5] == [
        "DET rotation, 2025-26 regular season, last 5 team games with rotation data.",
        FEED,
        "Expected starters (NBA.com's word: not yet confirmed by the team): Cade Cunningham (PG), "
        "Duncan Robinson (SG), Ausar Thompson (SF), Tobias Harris (PF), Jalen Duren (C).",
        INACTIVE,
        "Starters are the team's own games: its last 5 games with rotation data, newest first:",
    ]


async def test_a_confirmed_lineup_says_confirmed_once(call):
    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(posted(*["Confirmed"] * 5))))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[2] == (
        "Confirmed starters (NBA.com's word): Cade Cunningham (PG), Duncan Robinson (SG), Ausar Thompson (SF), "
        "Tobias Harris (PF), Jalen Duren (C)."
    )
    assert "Expected" not in strip_opening(text_of(result))


async def test_a_mixed_lineup_gives_each_starter_his_own_word(call):
    lineup = posted("Confirmed", "Expected", "Confirmed", "Confirmed", "Confirmed")

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[2] == (
        "Starters, each with NBA.com's word (Expected = not yet confirmed by the team): Cade Cunningham "
        "(PG, Confirmed), Duncan Robinson (SG, Expected), Ausar Thompson (SF, Confirmed), Tobias Harris "
        "(PF, Confirmed), Jalen Duren (C, Confirmed)."
    )
    assert "Confirmed starters" not in text_of(result)


@pytest.mark.parametrize("count", [4, 6])
async def test_a_lineup_without_five_starters_prints_them_and_says_how_many(call, count):
    lineup = posted(*["Expected"] * 5)
    lineup["starters"] = lineup["starters"][:4]
    if count == 6:
        lineup["starters"] += [
            starter(1642273, "Ron Holland II", "SF"),
            starter(1630587, "Caris LeVert", "SG"),
        ]

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)))

    line = strip_opening(text_of(result)).splitlines()[2]
    assert line.endswith(f"The feed lists {count} starters, not five.")
    assert [s["name"] in line for s in lineup["starters"]] == [True] * count


async def test_a_starter_the_feed_also_lists_inactive_is_marked(call):
    lineup = posted(*["Expected"] * 5)
    lineup["inactive"].append({"player_id": 1631105, "name": "Jalen Duren"})

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[2].endswith("Tobias Harris (PF), Jalen Duren (C, also listed inactive).")
    assert lines[3] == "Inactive on the feed: Jaden Ivey, Isaiah Stewart, Jalen Duren."


async def test_no_inactive_players_says_none_listed(call):
    lineup = posted(*["Confirmed"] * 5)
    lineup["inactive"] = []

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)))

    assert strip_opening(text_of(result)).splitlines()[3] == "Inactive on the feed: none listed."


async def test_a_null_feed_time_falls_back_to_when_courtai_read_the_feed(call):
    lineup = posted(*["Expected"] * 5)
    lineup["feed_timestamp"] = None

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)))

    assert strip_opening(text_of(result)).splitlines()[1] == (
        "Lineup for DET @ CHA, 2026-11-11 (DET's game today or next), from NBA.com's daily lineups feed as "
        "CourtAI read it at 2026-11-11 6:30 PM ET (the feed gave no time)."
    )


async def test_a_lineup_not_posted_is_one_clause(call):
    lineup = {
        "status": "not_posted",
        "game_id": "0022600230",
        "game_date": "2026-11-11",
        "matchup": "DET @ CHA",
        "feed_timestamp": None,
        "collected_at": None,
        "starters": [],
        "inactive": [],
    }

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1:3] == [
        "Lineup for DET @ CHA, 2026-11-11 (DET's game today or next): not posted yet on NBA.com's daily lineups feed.",
        "Starters are the team's own games: its last 5 games with rotation data, newest first:",
    ]


async def test_no_game_is_one_clause(call):
    lineup = {
        "status": "no_game",
        "game_id": None,
        "game_date": None,
        "matchup": None,
        "feed_timestamp": None,
        "collected_at": None,
        "starters": [],
        "inactive": [],
    }

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)), apps=True)

    assert result.structured_content["lineup"] is None
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1:3] == [
        "No DET game today or scheduled after it, so NBA.com's daily lineups feed has no lineup for DET.",
        "Starters are the team's own games: its last 5 games with rotation data, newest first:",
    ]


async def test_the_lineup_is_in_structured_content_without_ids_and_stated_in_the_text(call):
    lineup = posted("Confirmed", "Expected", "Confirmed", "Confirmed", "Confirmed")
    lineup["feed_timestamp"] = None

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)), apps=True)

    assert result.structured_content["lineup"] == {
        "game_date": "2026-11-11",
        "matchup": "DET @ CHA",
        "as_of": "2026-11-11 6:30 PM ET",
        "starters": [
            {"name": "Cade Cunningham", "position": "PG", "lineup_status": "Confirmed"},
            {"name": "Duncan Robinson", "position": "SG", "lineup_status": "Expected"},
            {"name": "Ausar Thompson", "position": "SF", "lineup_status": "Confirmed"},
            {"name": "Tobias Harris", "position": "PF", "lineup_status": "Confirmed"},
            {"name": "Jalen Duren", "position": "C", "lineup_status": "Confirmed"},
        ],
        "inactive": ["Jaden Ivey", "Isaiah Stewart"],
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []
    assert "1630595" not in text_of(result) and "0022600230" not in text_of(result)


async def test_the_reading_asks_for_the_lineup_in_the_feeds_word_only_when_there_is_one(call):
    with_lineup = await call(
        "get_rotation", {"team": "DET"}, via=serving(team_view(posted(*["Expected"] * 5)))
    )
    without = await call("get_rotation", {"team": "DET"}, via=serving(team_view(None)))

    reading = text_of(with_lineup).splitlines()[0]
    assert "never call Expected starters confirmed" in reading
    assert "lineup" not in text_of(without).splitlines()[0]


async def test_a_team_without_split_prints_the_lineup_once_under_its_header(call):
    body = load("rotation-without-team-det.json")
    body["lineup"] = posted(*["Expected"] * 5)

    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(body))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[0].startswith("DET rotation without Cade Cunningham, 2025-26 regular season:")
    assert lines[1:4] == [
        FEED,
        "Expected starters (NBA.com's word: not yet confirmed by the team): Cade Cunningham (PG), "
        "Duncan Robinson (SG), Ausar Thompson (SF), Tobias Harris (PF), Jalen Duren (C).",
        INACTIVE,
    ]
    assert text_of(result).count("NBA.com's daily lineups feed") == 1


async def test_a_team_with_split_prints_the_lineup_once_under_its_header(call):
    body = team_split()
    body["lineup"] = posted(*["Expected"] * 5)

    result = await call("get_rotation", {"team": "DET", "with": "Jalen Duren"}, via=serving(body))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[0].startswith("DET rotation with Jalen Duren and without Cade Cunningham, 2025-26")
    assert lines[1] == FEED
    assert text_of(result).count("NBA.com's daily lineups feed") == 1


async def test_the_lineup_follows_the_season_choice_words(call):
    body = team_view(posted(*["Expected"] * 5))
    body["season_context"] = {"selected_season": "2025-26", "published_season": "2026-27"}

    result = await call("get_rotation", {"team": "DET", "season": "2025-26"}, via=serving(body))

    lines = strip_opening(text_of(result)).splitlines()
    feed_at = lines.index(FEED)
    assert feed_at > 1 and "2025-26" in lines[1]
    assert (
        lines[feed_at + 3]
        == "Starters are the team's own games: its last 5 games with rotation data, newest first:"
    )
    assert text_of(result).count("NBA.com's daily lineups feed") == 1


async def test_a_team_with_no_rotation_data_still_prints_its_lineup(call):
    error = {
        "error": {
            "code": "resource_not_found",
            "message": "There is no rotation data for the requested season.",
            "details": {"reason": "no_rotation_data", "lineup": posted(*["Confirmed"] * 5)},
        }
    }

    result = await call(
        "get_rotation", {"team": "DET", "season": "2026-27"}, via=serving(error, 404), apps=True
    )

    assert not result.is_error
    assert text_of(result).splitlines() == [
        "CourtAI has no rotation data for DET in the 2026-27 season. Rotation data covers regular-season games only.",
        FEED,
        "Confirmed starters (NBA.com's word): Cade Cunningham (PG), Duncan Robinson (SG), Ausar Thompson (SF), "
        "Tobias Harris (PF), Jalen Duren (C).",
        INACTIVE,
    ]
    assert result.structured_content["no_rotation_data"] == "DET"
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_404_without_a_lineup_reads_as_before(call):
    result = await call(
        "get_rotation",
        {"team": "DET", "season": "2024-25"},
        via=serving(load("rotation-real-404-season.json"), 404),
        apps=True,
    )

    assert text_of(result) == (
        "CourtAI has no rotation data for DET in the 2024-25 season. Rotation data covers regular-season games only."
    )
    assert result.structured_content == {"no_rotation_data": "DET", "season": "2024-25"}


async def test_a_team_view_without_a_lineup_has_no_lineup_key_or_words(call):
    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(None)), apps=True)

    assert "lineup" not in result.structured_content
    assert "NBA.com" not in text_of(result)


async def test_a_player_view_ignores_a_lineup_key(call):
    plain = await call("get_rotation", {"player": "Ausar Thompson"}, apps=True)
    body = load("rotation-player-ausar-thompson.json")
    body["lineup"] = posted(*["Expected"] * 5)

    with_key = await call("get_rotation", {"player": "Ausar Thompson"}, via=serving(body), apps=True)

    assert not plain.is_error and not with_key.is_error
    assert (
        strip_opening(text_of(plain)).splitlines()[0]
        == "Ausar Thompson (DET), 2025-26 regular season rotation."
    )
    assert text_of(with_key) == text_of(plain)
    assert with_key.structured_content == plain.structured_content


async def test_a_team_and_date_without_a_game_is_still_refused_before_the_backend(call, transport):
    result = await call("get_rotation", {"team": "DET", "date": "2026-11-12"})

    assert result.is_error
    assert text_of(result) == (
        "`date` goes with `game` (one game's rotation); it is not used with `player` or `team`."
    )
    assert transport.rotation_params() == []


async def test_both_times_null_still_names_the_feed_and_says_no_time(call):
    lineup = posted(*["Expected"] * 5)
    lineup["feed_timestamp"] = None
    lineup["collected_at"] = None

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)), apps=True)

    assert strip_opening(text_of(result)).splitlines()[1] == (
        "Lineup for DET @ CHA, 2026-11-11 (DET's game today or next), from NBA.com's daily lineups feed "
        "(no time given)."
    )
    assert result.structured_content["lineup"]["as_of"] is None


async def test_a_lineup_not_posted_still_names_the_players_the_feed_lists_inactive(call):
    lineup = posted(*["Expected"] * 5)
    lineup.update(status="not_posted", starters=[], feed_timestamp=None)

    result = await call("get_rotation", {"team": "DET"}, via=serving(team_view(lineup)), apps=True)

    assert strip_opening(text_of(result)).splitlines()[1] == (
        "Lineup for DET @ CHA, 2026-11-11 (DET's game today or next): not posted yet on NBA.com's daily "
        "lineups feed as of 2026-11-11 6:30 PM ET, which lists inactive: Jaden Ivey, Isaiah Stewart."
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []
