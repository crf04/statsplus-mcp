"""get_rotation for one game (crf04/statsplus#233, crf04/statsplus-mcp#87) over an in-process MCP client.

The game fixtures follow the contract of crf04/statsplus-backend#445 (not yet deployed); the small bodies
below pin exact text, so a change to a stint's wording or order fails a literal comparison.
"""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}


def stint(p_in, c_in, p_out, c_out, minutes):
    return {
        "in": {"period": p_in, "clock": c_in},
        "out": {"period": p_out, "clock": c_out},
        "minutes": minutes,
    }


def small_game(periods: int = 4) -> dict:
    """Two teams, away first: DET's starter and bench player, one DET DNP; CHA's lone player."""

    def player(name, started, minutes, closed, by_period, stints):
        return {
            "name": name,
            "started": started,
            "minutes": minutes,
            "closed": closed,
            "minutes_by_period": by_period,
            "stints": stints,
        }

    zero = {"Q1": 0.0, "Q2": 0.0, "Q3": 0.0, "Q4": 0.0, "OT": 0.0}
    return {
        "game": {
            "game_id": "0022501151",
            "game_date": "2026-04-10",
            "season": "2025-26",
            "away": "DET",
            "home": "CHA",
            "periods": periods,
        },
        "teams": [
            {
                "team": "DET",
                "players": [
                    player(
                        "Cade Cunningham",
                        True,
                        14.6,
                        False,
                        {"Q1": 9.4, "Q2": 5.2, "Q3": 0.0, "Q4": 0.0, "OT": 0.0},
                        [stint(1, "12:00", 1, "2:36", 9.4), stint(2, "7:12", 2, "2:00", 5.2)],
                    ),
                    player(
                        "Ronald Holland II",
                        False,
                        3.0,
                        True,
                        {"Q1": 0.0, "Q2": 0.0, "Q3": 0.0, "Q4": 3.0, "OT": 0.0},
                        [stint(4, "3:00", 4, "0:00", 3.0)],
                    ),
                    player("Tolu Smith", False, 0.0, False, dict(zero), []),
                ],
            },
            {
                "team": "CHA",
                "players": [
                    player(
                        "LaMelo Ball",
                        True,
                        2.5,
                        False,
                        {"Q1": 2.5, "Q2": 0.0, "Q3": 0.0, "Q4": 0.0, "OT": 0.0},
                        [stint(1, "12:00", 1, "9:30", 2.5)],
                    )
                ],
            },
        ],
    }


def serving(body: dict) -> FixtureTransport:
    return FixtureTransport({"/games/rotation": lambda r: httpx.Response(200, json=body)})


def text_of(result) -> str:
    return result.content[0].text


async def test_one_game_is_both_teams_away_first_with_every_stint_stated(call):
    result = await call("get_rotation", GAME, via=serving(small_game()))

    assert not result.is_error
    assert strip_opening(text_of(result)).splitlines()[2:] == [
        "DET: 2 played, 1 DNP.",
        "- Cade Cunningham: started, 14.6 min, did not close; by period Q1 9.4, Q2 5.2, Q3 0.0, Q4 0.0, OT 0.0; "
        "stints: in Q1 12:00 → out Q1 2:36 (9.4 min); in Q2 7:12 → out Q2 2:00 (5.2 min)",
        "- Ronald Holland II: bench, 3.0 min, closed; by period Q1 0.0, Q2 0.0, Q3 0.0, Q4 3.0, OT 0.0; "
        "stints: in Q4 3:00 → out Q4 0:00 (3.0 min)",
        "DNP: Tolu Smith.",
        "CHA: 1 played, 0 DNP.",
        "- LaMelo Ball: started, 2.5 min, did not close; by period Q1 2.5, Q2 0.0, Q3 0.0, Q4 0.0, OT 0.0; "
        "stints: in Q1 12:00 → out Q1 9:30 (2.5 min)",
    ]


async def test_the_heading_says_the_game_its_season_and_its_overtimes(call):
    regular = await call("get_rotation", GAME, via=serving(small_game()))
    overtime = await call("get_rotation", GAME, via=serving(small_game(periods=5)))
    triple = await call("get_rotation", GAME, via=serving(small_game(periods=7)))

    head = lambda r: strip_opening(text_of(r)).splitlines()[0]  # noqa: E731
    assert head(regular) == "DET @ CHA, 2026-04-10, 2025-26 regular season rotation: 4 periods."
    assert head(overtime) == "DET @ CHA, 2026-04-10, 2025-26 regular season rotation: 5 periods, 1 overtime."
    assert head(triple) == "DET @ CHA, 2026-04-10, 2025-26 regular season rotation: 7 periods, 3 overtimes."


async def test_the_structured_content_keeps_the_servers_order_and_every_value_is_in_the_text(call):
    result = await call("get_rotation", GAME, via=serving(small_game()))

    data = result.structured_content
    assert data["game"] == {
        "label": "DET @ CHA",
        "game_date": "2026-04-10",
        "season": "2025-26",
        "away": "DET",
        "home": "CHA",
        "periods": 4,
    }
    assert [(t["team"], len(t["players"]), t["dnp"]) for t in data["teams"]] == [
        ("DET", 2, ["Tolu Smith"]),
        ("CHA", 1, []),
    ]
    assert [p["name"] for p in data["teams"][0]["players"]] == ["Cade Cunningham", "Ronald Holland II"]
    assert data["teams"][0]["players"][0]["stints"][0] == {"in": "Q1 12:00", "out": "Q1 2:36", "minutes": 9.4}
    assert missing_from_text(data, text_of(result)) == []


async def test_a_game_id_never_reaches_the_result(call):
    result = await call("get_rotation", GAME, via=serving(small_game()))

    assert "0022501151" not in text_of(result)
    assert "0022501151" not in str(result.structured_content)


async def test_the_game_is_found_on_the_slate_and_only_its_id_is_sent_to_the_backend(call, transport):
    await call("get_rotation", {**GAME, "game": "Pistons at Hornets"})

    assert transport.rotation_params() == [{"game_id": "0022501151"}]
    slates = [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/slate"]
    assert slates == [{"date": "2026-04-10"}]


async def test_last_n_and_season_are_not_sent_in_game_mode(call, transport):
    await call("get_rotation", {**GAME, "last_n": 9, "season": "2024-25"})

    assert transport.rotation_params() == [{"game_id": "0022501151"}]


async def test_the_recorded_game_counts_who_played_and_who_did_not(call):
    result = await call("get_rotation", GAME)

    lines = strip_opening(text_of(result)).splitlines()
    assert "DET: 14 played, 3 DNP." in lines
    assert "CHA: 13 played, 5 DNP." in lines
    assert "DNP: Wendell Moore Jr., Isaac Jones, Tolu Smith." in lines
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_an_overtime_game_names_its_overtime_period(call):
    result = await call("get_rotation", {"game": "DET @ OKC", "date": "2026-03-30"})

    text = text_of(result)
    assert "DET @ OKC, 2026-03-30, 2025-26 regular season rotation: 5 periods, 1 overtime." in text
    assert "out OT " in text
    assert result.structured_content["game"]["periods"] == 5


async def test_a_game_not_on_that_slate_lists_the_games_that_day_and_asks_the_backend_nothing(
    call, transport
):
    result = await call("get_rotation", {"game": "DET @ BOS", "date": "2026-04-10"})

    assert not result.is_error
    assert text_of(result).splitlines()[-1] == (
        '"DET @ BOS" does not name exactly one game on the 2026-04-10 Slate. Games: DET @ CHA, BOS @ WAS.'
    )
    assert result.structured_content["game_candidates"] == ["DET @ CHA", "BOS @ WAS"]
    assert transport.rotation_params() == []


async def test_a_game_with_no_stored_rotation_says_so_plainly(call):
    gone = FixtureTransport(
        {"/games/rotation": lambda r: httpx.Response(404, json=load("rotation-real-404-season.json"))}
    )

    result = await call("get_rotation", GAME, via=gone)

    assert not result.is_error
    assert text_of(result).splitlines()[-1] == (
        "CourtAI has no stored rotation for DET @ CHA on 2026-04-10: the game may not have been played yet, "
        "may be in progress, or its play-by-play feed was rejected. Do not read this as nobody playing. "
        "Rotation data covers regular-season games only."
    )
    assert result.structured_content == {"no_rotation_data": "DET @ CHA", "date": "2026-04-10"}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {**GAME, "player": "Cade Cunningham"},
            "`game` cannot be combined with `player` or `team`: pass `game` and `date` alone.",
        ),
        (
            {**GAME, "team": "DET"},
            "`game` cannot be combined with `player` or `team`: pass `game` and `date` alone.",
        ),
        (
            {"game": "DET @ CHA"},
            "`game` needs its `date` (YYYY-MM-DD): the Slate it is played on.",
        ),
        (
            {"player": "Ausar Thompson", "date": "2026-04-10"},
            "`date` goes with `game` (one game's rotation); it is not used with `player` or `team`.",
        ),
    ],
)
async def test_an_argument_conflict_is_an_error_naming_it_and_reaches_no_backend(
    call, transport, arguments, message
):
    result = await call("get_rotation", arguments)

    assert result.is_error
    assert text_of(result) == message
    assert transport.requests == []


async def test_only_the_game_view_tells_an_apps_client_to_show_a_card(call):
    game = await call("get_rotation", GAME)
    player = await call("get_rotation", {"player": "Ausar Thompson"})
    team = await call("get_rotation", {"team": "DET"})
    plain = await call("get_rotation", GAME, apps=False)

    card_line = "The user sees this answer's card with the full breakdown"
    assert card_line in text_of(game)
    assert card_line not in text_of(player)
    assert card_line not in text_of(team)
    assert card_line not in text_of(plain)
    assert plain.structured_content is None
    # The player view's structured shape is untouched: it has no game or teams for the card to draw.
    assert "teams" not in player.structured_content and "game" not in player.structured_content


async def test_the_rotation_tool_carries_the_card_and_the_routing_for_one_game(server_for, transport):
    from mcp import Client

    from conftest import APPS

    async with Client(server_for(transport), extensions=[APPS]) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        told = c.instructions

    assert tools["get_rotation"].meta["ui"]["resourceUri"] == "ui://statsplus/rotation.html"
    assert "call get_rotation with `game` and `date`" in told
    assert set(tools["get_rotation"].input_schema["properties"]) >= {"game", "date"}


async def test_every_played_line_says_whether_he_closed(call):
    result = await call("get_rotation", GAME, via=serving(small_game()))

    lines = {line.split(":")[0]: line for line in text_of(result).splitlines() if line.startswith("- ")}
    assert ", closed; by period" in lines["- Ronald Holland II"]
    assert ", did not close; by period" in lines["- Cade Cunningham"]
    assert ", did not close; by period" in lines["- LaMelo Ball"]
    assert "closed" not in lines["- Cade Cunningham"].replace("did not close", "")


async def test_an_empty_slate_names_the_game_that_was_asked_for(call):
    empty = FixtureTransport(
        {"/games/slate": lambda r: httpx.Response(200, json={"slate_date": "2026-07-04", "games": []})}
    )

    result = await call("get_rotation", {"game": "DET @ CHA", "date": "2026-07-04"}, via=empty)

    assert (
        text_of(result)
        .splitlines()[0]
        .startswith('No games on the 2026-07-04 Slate (asked for "DET @ CHA").')
    )
    assert result.structured_content["game"] == "DET @ CHA"
