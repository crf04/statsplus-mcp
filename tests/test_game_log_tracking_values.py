"""query_game_logs' tracking values that are not markets: touches, passes and the rest (crf04/statsplus#652)."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load, text_of
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
# The backend's keys (statsplus-backend docs/API_DOCUMENTATION.md, crf04/statsplus#564), with one game's values.
VALUES = {
    "TOUCHES": 99, "PASSES_MADE": 81, "PASSES_RECEIVED": 90, "SECONDARY_AST": 1, "FT_AST": 2, "AST_PTS_CREATED": 18,
    "CONTESTED_FGM": 3, "CONTESTED_FGA": 4, "UNCONTESTED_FGM": 5, "UNCONTESTED_FGA": 12, "RIM_DFGM": 0,
    "RIM_DFGA": 6, "DIST_MILES": 2.13, "AVG_SPEED": 4.11,
}  # fmt: skip


def tracked(games: int, without: str | None = None) -> FixtureTransport:
    """The newest `games` of Cade's 11 hold every value, the older ones none; `without` is a key never collected."""

    body = load("game-logs-cade-cunningham.json")
    held = {**VALUES, **({without: None} if without else {})}
    none = dict.fromkeys(VALUES)
    body["game_logs"] = [{**row, **(held if i < games else none)} for i, row in enumerate(body["game_logs"])]
    body["averages"][0] |= held
    body["season_averages"][0] |= {**held, "TOUCHES": 71.5}
    return FixtureTransport({"/games/game_logs": lambda request: httpx.Response(200, json=body)})


async def test_columns_ride_every_row_and_both_averages_and_a_missing_value_is_never_0(call):
    result = await call(
        "query_game_logs", {**PLAYER, "columns": ["TOUCHES", "RIM_DFGM", "DIST_MILES"]}, via=tracked(2)
    )

    data, text = result.structured_content, text_of(result)
    assert not result.is_error, text
    assert [g["TOUCHES"] for g in data["games"]] == [None] * 9 + [99, 99]
    assert "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, TOUCHES 99, RIM_DFGM 0, DIST_MILES 2.13" in text
    assert (
        "2025-11-21 @ WAS: MIN 38, PTS 31, REB 6, AST 10, TOUCHES n/a, RIM_DFGM n/a, DIST_MILES n/a" in text
    )
    assert (data["averages"]["TOUCHES"], data["season_averages"]["TOUCHES"]) == (99, 71.5)
    assert (
        "Tracking columns (NBA.com, per game): TOUCHES = touches; RIM_DFGM = opponents' makes at the rim with him "
        "defending; DIST_MILES = miles run." in text
    )
    assert data["limits"][-1] == (
        "TOUCHES, RIM_DFGM and DIST_MILES: collected for 2 of these 11 games; the rest read n/a, and averages use "
        "only games that have it."
    )
    assert missing_from_text(data, text) == []


async def test_only_the_values_some_game_lacks_are_named_as_uncollected(call):
    columns = {"columns": ["TOUCHES", "PASSES_MADE"]}
    full = await call("query_game_logs", {**PLAYER, **columns}, via=tracked(11))
    assert "collected for" not in text_of(full)

    part = await call("query_game_logs", {**PLAYER, **columns}, via=tracked(11, without="PASSES_MADE"))
    assert "PASSES_MADE: collected for 0 of these 11 games" in text_of(part)
    assert "TOUCHES: collected" not in text_of(part)


@pytest.mark.parametrize("key", VALUES)
async def test_each_value_is_a_column_and_a_range(call, key):
    transport = tracked(11)
    result = await call(
        "query_game_logs", {**PLAYER, "columns": [key], "stats": [{"stat": key, "min": 1}]}, via=transport
    )

    assert not result.is_error, text_of(result)
    assert (f"self_filters[{key}]", "1,999") in transport.game_log_params()[0]
    assert result.structured_content["games"][-1][key] == VALUES[key]
    assert f"Tracking columns (NBA.com, per game): {key} = " in text_of(result)
    assert "a game it was not collected for fails the range." in text_of(result)


async def test_a_range_alone_says_whose_shots_they_are(call):
    ranged = {"stats": [{"stat": "RIM_DFGA", "min": 1}]}
    words = "RIM_DFGA 1 or more (opponents' shots at the rim with him defending)"
    assert words in text_of(await call("query_game_logs", {**PLAYER, **ranged}, via=tracked(11)))

    both = {"players": ["Cade Cunningham", "Jalen Duren"], **ranged}
    assert words in text_of(await call("query_game_logs", both, via=tracked(11)))


async def test_a_tracking_value_is_not_a_market(call):
    assert (await call("query_game_logs", {**PLAYER, "market": "TOUCHES"}, via=tracked(11))).is_error


async def test_each_player_states_his_own_count_of_collected_games(call):
    held = {"Cade Cunningham": 2, "Jalen Duren": 8}

    def respond(request: httpx.Request) -> httpx.Response:
        return tracked(held[request.url.params["player_name"]]).overrides["/games/game_logs"](request)

    result = await call(
        "query_game_logs",
        {"players": list(held), "columns": ["TOUCHES"]},
        via=FixtureTransport({"/games/game_logs": respond}),
    )

    data, text = result.structured_content, text_of(result)
    assert [p["limits"][0][:42] for p in data["players"]] == [
        "TOUCHES: collected for 2 of these 11 games",
        "TOUCHES: collected for 8 of these 11 games",
    ]
    assert not any("collected for" in limit for limit in data["limits"])
    assert text.index("Cade Cunningham (") < text.index("for 2 of these") < text.index("Jalen Duren (")
    assert missing_from_text(data, text) == []


async def test_the_players_path_carries_the_values_their_meaning_and_what_is_missing(call):
    result = await call(
        "query_game_logs",
        {"players": ["Cade Cunningham", "Jalen Duren"], "columns": ["TOUCHES", "RIM_DFGA"]},
        via=tracked(2),
    )

    data, text = result.structured_content, text_of(result)
    assert not result.is_error, text
    assert [p["season_averages"]["TOUCHES"] for p in data["players"]] == [71.5, 71.5]
    assert data["players"][0]["rows"][-1]["RIM_DFGA"] == 6
    assert text.count("RIM_DFGA = opponents' shots at the rim with him defending.") == 1
    assert "TOUCHES and RIM_DFGA: collected for 2 of these 11 games" in text
    assert missing_from_text(data, text) == []
