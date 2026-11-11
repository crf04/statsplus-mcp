"""get_rotation reads CourtAI's default season with none named, and says when a side's game logs are
missing rather than that it has no games (crf04/statsplus-mcp#249)."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from test_default_season import IN_OCTOBER, offering
from test_rotation_without import served_stats, stats, with_stats

pytestmark = pytest.mark.anyio


def text_of(result) -> str:
    return result.content[0].text


def echoing_season(transport: FixtureTransport) -> FixtureTransport:
    """The rotation of the season the request names (2025-26 with none), as the backend answers it."""

    def respond(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        body = load("rotation-team-det.json" if "team" in params else "rotation-player-ausar-thompson.json")
        return httpx.Response(200, json={**body, "season": params.get("season", "2025-26")})

    transport.overrides["/games/rotation"] = respond
    return transport


@pytest.mark.parametrize(
    ("arguments", "opening"),
    [
        ({"player": "Ausar Thompson"}, "Ausar Thompson (DET), 2026-27 regular season rotation."),
        ({"team": "DET"}, "DET rotation, 2026-27 regular season, last 5 team games with rotation data."),
    ],
    ids=["player", "team"],
)
async def test_no_season_reads_courtais_default_season_and_names_it(call, transport, arguments, opening):
    via = offering(echoing_season(transport))

    result = await call("get_rotation", arguments, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert [params.get("season") for params in via.rotation_params()] == ["2026-27"]
    assert strip_opening(text_of(result)).splitlines()[0] == opening


async def test_a_named_season_is_sent_as_named(call, transport):
    via = offering(echoing_season(transport))

    await call("get_rotation", {"player": "Ausar Thompson", "season": "2025-26"}, via=via, **IN_OCTOBER)

    assert [params.get("season") for params in via.rotation_params()] == ["2025-26"]


async def test_without_reads_the_default_season_too(call, transport):
    via = offering(transport)

    await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=via, **IN_OCTOBER)

    assert [params.get("season") for params in via.rotation_params()] == ["2026-27"]


async def test_the_description_states_the_default_season(server_for, transport):
    tools = {tool.name: tool for tool in await server_for(transport).list_tools()}
    rotation = tools["get_rotation"]

    assert "omit it for CourtAI's default season" in rotation.description
    assert "CourtAI's default season" in rotation.input_schema["properties"]["season"]["description"]


async def test_a_side_with_minutes_and_no_stats_says_its_game_logs_are_missing(call):
    def edit(body):
        with_stats(body, "Ron Holland II", stats(4, 28.0, 14.0, 5.0, 3.0, 1.0, 22.0, 11.0), None)

    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=served_stats(edit))

    holland = next(line for line in text_of(result).splitlines() if line.startswith("- Ron Holland II:"))
    assert holland.endswith("; with game logs missing for the 50 games he played")
    assert "no games played" not in holland


async def test_a_side_with_no_games_played_still_says_no_games_played(call):
    def edit(body):
        holland = next(p for p in body["players"] if p["name"] == "Ron Holland II")
        holland["with"].update(games=0, played=0, starts=0, minutes=None, closed=0)
        with_stats(body, "Ron Holland II", stats(4, 28.0, 14.0, 5.0, 3.0, 1.0, 22.0, 11.0), None)

    result = await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=served_stats(edit))

    holland = next(line for line in text_of(result).splitlines() if line.startswith("- Ron Holland II:"))
    assert holland.endswith("; with no games played")
