"""get_matchup with only a `player` reads his team's game on the Slate, instead of refusing to answer.

The Slate is the fixtures' 2026-04-10 DET @ CHA; the rotation fixtures place Ausar Thompson on DET.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from fixture_api import FixtureTransport, load

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
IN_2026_27 = datetime(2026, 12, 26, 17, tzinfo=UTC).timestamp


async def test_a_player_alone_reads_his_teams_game(call):
    result = await call("get_matchup", {"player": "Ron Holland II", "date": DATE, "market": "PTS"})
    data = result.structured_content

    assert not result.is_error, result.content[0].text
    assert (data["game"]["label"], data["game"]["date"]) == ("DET @ CHA", DATE)
    assert (data["player"]["name"], data["player"]["opponent"]) == ("Ron Holland II", "CHA")
    assert data["markets"][0]["market"] == "PTS" and data["markets"][0]["season"] is not None


async def test_a_past_slate_takes_his_team_from_its_own_season(call):
    """In 2026-27 a 2026-04-10 Slate is last season's: his 2026-27 rotation, here empty, is not read."""

    offered = load("seasons-next-offered.json")
    via = FixtureTransport({"/games/seasons": lambda r: httpx.Response(200, json=offered)})
    result = await call(
        "get_matchup", {"player": "Ron Holland II", "date": DATE, "market": "PTS"}, via=via, clock=IN_2026_27
    )

    assert not result.is_error and "no_rotation_data" not in result.structured_content
    assert result.structured_content["player"]["name"] == "Ron Holland II"


async def test_a_team_suffix_names_the_team_without_a_rotation_read(call, transport):
    result = await call("get_matchup", {"player": "Cade Cunningham (DET)", "date": DATE}, via=transport)

    assert result.structured_content["game"]["label"] == "DET @ CHA"
    assert transport.rotation_params() == []


async def test_namesakes_are_asked_apart(call):
    result = await call("get_matchup", {"player": "Jalen Williams", "date": DATE})

    assert result.structured_content["needs_choice"] == [
        {"name": "Jalen Williams", "team": "DEN"},
        {"name": "Jalen Williams", "team": "OKC"},
    ]


async def test_a_player_no_rotation_names_asks_for_his_game(call):
    result = await call("get_matchup", {"player": "Nobody Here", "date": DATE})
    text = result.content[0].text

    assert "CourtAI has no player Nobody Here with rotation data" in text
    assert "call again with his `game`" in text


@pytest.mark.parametrize("date", [DATE, None])
async def test_a_team_with_no_game_is_said_without_offering_an_opponent_nobody_named(call, date):
    slate = load("slate-2026-04-10.json")
    slate["games"] = [g for g in slate["games"] if g["away_team"]["tricode"] != "DET"]
    via = FixtureTransport({"/games/slate": lambda r: httpx.Response(200, json=slate)})
    result = await call("get_matchup", {"player": "Ausar Thompson", "date": date}, via=via)
    text = result.content[0].text

    assert "Ausar Thompson's team, DET, has no game on the 2026-04-10 Slate." in text
    assert "`opponent`" not in text
