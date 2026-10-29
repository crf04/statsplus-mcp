"""A season chosen by name (crf04/statsplus#330 AC5, AC8): the answer says it was chosen, that CourtAI's
default is still 2025-26, its sample, and each trailing input's season and games. A season CourtAI does
not offer is said in words, never answered from 2025-26."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qsl

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from test_omitted_season_golden import OMITTED, name_of
from test_save import saved_response

pytestmark = pytest.mark.anyio

LOGS = {"player": "Cade Cunningham", "season": "2026-27"}
SELECTED = {"selected_season": "2026-27", "published_season": "2025-26"}


# The 2026-27 logs from their held candidate; the Diets and play-type defense trail on 2025-26.
NEXT_SEASON = load("provenance-next-season.json")["game_logs"]["generation"]


def read(stream_key: str, season: str, cutoff: str, status: str) -> dict:
    return {
        **NEXT_SEASON[0],
        "stream_key": stream_key,
        "season": season,
        "coverage_cutoff": cutoff,
        "status": status,
    }


# The backend's `trailing` (crf04/statsplus#330, B2): each family's season and its own sample.
TRAILING = [
    {
        "family": "player_diets",
        "serving_season": "2025-26",
        "rule": "every team has played 10 games",
        "team_games": {"min": 70, "max": 72},
    },
    {
        "family": "synergy",
        "serving_season": "2025-26",
        "rule": "every team has played 10 games",
        "team_games": {"min": 82, "max": 82},
    },
    {"family": "team_defense", "serving_season": "2025-26", "rule": "every team has played 10 games"},
]


def serving(
    season_context: dict | None, generation: list[dict], games: int = 3, trailing: list[dict] | None = None
) -> FixtureTransport:
    body = load("game-logs-cade-cunningham.json")
    body = {**body, "season_game_count": games, "game_logs": body["game_logs"][:games]}
    body["provenance"] = {"generation": generation, "sources": {}}
    if season_context is not None:
        body["season_context"] = season_context
    if trailing is not None:
        body["trailing"] = trailing
    respond = lambda request: httpx.Response(200, json=body)  # noqa: E731
    return FixtureTransport({"/games/game_logs": respond, "/user/saved-filter-sets": saved_response()})


def text_of(result) -> str:
    return result.content[0].text


def game_log_requests(transport: FixtureTransport) -> list[dict[str, str]]:
    return [
        dict(parse_qsl(r.url.query.decode()))
        for r in transport.requests
        if r.url.path == "/api/games/game_logs"
    ]


async def test_a_chosen_2026_27_says_so_with_its_sample_and_each_trailing_input(call):
    via = serving(SELECTED, NEXT_SEASON)
    result = await call("query_game_logs", LOGS, via=via)

    assert not result.is_error, text_of(result)
    assert game_log_requests(via)[0]["season_filter"] == "2026-27"
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1:5] == [
        "Season 2026-27 was chosen; CourtAI's default season is still 2025-26.",
        "Sample: 3 2026-27 games for him, 3 matching the filters.",
        "Trailing input: Diets, 2025-26 season, sample not reported.",
        "Trailing input: play-type defense, 2025-26 season, sample not reported.",
    ]
    assert lines[-2:] == [
        "Season 2026-27 was chosen; CourtAI's default season is still 2025-26.",
        "Data as of the 2026-09-24 game logs, the 2025-26 season's 2026-04-13 Diets, and the 2025-26 "
        "season's 2026-04-12 play-type defense.",
    ]
    data = result.structured_content
    assert data["season_choice"] == {
        "selected_season": "2026-27",
        "published_season": "2025-26",
        "sample": {"season_games": 3, "matched_games": 3},
        "trailing": [
            {"input": "Diets", "season": "2025-26", "team_games": None},
            {"input": "play-type defense", "season": "2025-26", "team_games": None},
        ],
        "words": lines[1:5],
    }
    assert data["data_as_of"] == lines[-2:]
    assert missing_from_text(data, text_of(result)) == []


@needs_node
async def test_the_card_says_the_season_was_chosen_beside_its_title(call):
    data = (await call("query_game_logs", LOGS, via=serving(SELECTED, NEXT_SEASON))).structured_content

    html = render_card("game-logs", data)

    assert (
        '<p class="season-choice">Season 2026-27 was chosen; CourtAI&#39;s default season is still 2025-26.</p>'
        '<p class="season-choice">Sample: 3 2026-27 games for him, 3 matching the filters.</p>'
    ) in html
    assert "Trailing input: play-type defense, 2025-26 season, sample not reported." in html


async def test_an_unoffered_season_is_said_in_words_and_never_answered_from_another(call):
    refused = {
        "error": {
            "code": "season_unavailable",
            "message": "That season is not available.",
            "details": SELECTED,
        }
    }
    via = FixtureTransport({"/games/game_logs": lambda request: httpx.Response(503, json=refused)})

    result = await call("query_game_logs", LOGS, via=via)

    assert result.is_error
    assert text_of(result) == (
        "Season 2026-27 is not available in CourtAI yet, so there is no 2026-27 answer, and none from another "
        "season in its place. CourtAI's published season is 2025-26; ask again with `season` '2025-26' to read it."
    )
    assert [r.get("season_filter") for r in game_log_requests(via)] == ["2026-27"]


async def test_choosing_the_default_season_in_october_labels_no_stream_with_its_season(call):
    # 2026-10-25 is in the 2026-27 calendar season; the answer's season is the 2025-26 it chose.
    october = datetime(2026, 10, 25, 16, 0, tzinfo=UTC)
    published = [read("player_game_logs", "2025-26", "2026-04-13T09:00:00+00:00", "active")]
    via = serving({"selected_season": "2025-26", "published_season": "2025-26"}, published)

    result = await call("query_game_logs", {**LOGS, "season": "2025-26"}, via=via, clock=october.timestamp)

    assert "season_choice" not in result.structured_content
    assert result.structured_content["data_as_of"] == ["Data as of the 2026-04-13 game logs."]


async def test_a_filter_set_saved_on_a_chosen_2026_27_says_the_default_is_still_2025_26(call):
    via = serving(SELECTED, NEXT_SEASON)

    result = await call("save_filter_set", {"name": "Cade next season", **LOGS}, via=via)

    assert not result.is_error, text_of(result)
    assert "Limit: Season 2026-27 was chosen; CourtAI's default season is still 2025-26." in text_of(result)
    assert result.structured_content["limits"][0] == (
        "Season 2026-27 was chosen; CourtAI's default season is still 2025-26."
    )


async def test_each_trailing_input_states_its_own_team_games_never_its_cutoff(call):
    result = await call("query_game_logs", LOGS, via=serving(SELECTED, NEXT_SEASON, trailing=TRAILING))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[3:6] == [
        "Trailing input: Diets, 2025-26 season, 70–72 games per team.",
        "Trailing input: play types, 2025-26 season, 82 games per team.",
        "Trailing input: team defense, 2025-26 season, sample not reported.",
    ]
    assert result.structured_content["season_choice"]["trailing"] == [
        {"input": "Diets", "season": "2025-26", "team_games": {"min": 70, "max": 72}},
        {"input": "play types", "season": "2025-26", "team_games": {"min": 82, "max": 82}},
        {"input": "team defense", "season": "2025-26", "team_games": None},
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_saved_2026_27_filter_set_names_each_trailing_input_with_its_sample(call):
    via = serving(SELECTED, NEXT_SEASON, trailing=TRAILING)

    result = await call("save_filter_set", {"name": "Cade next season", **LOGS}, via=via)

    assert not result.is_error, text_of(result)
    assert [line for line in text_of(result).splitlines() if line.startswith("Limit: ")][:4] == [
        "Limit: Season 2026-27 was chosen; CourtAI's default season is still 2025-26.",
        "Limit: Trailing input: Diets, 2025-26 season, 70–72 games per team.",
        "Limit: Trailing input: play types, 2025-26 season, 82 games per team.",
        "Limit: Trailing input: team defense, 2025-26 season, sample not reported.",
    ]
    assert result.structured_content["season_choice"]["trailing"][0] == {
        "input": "Diets",
        "season": "2025-26",
        "team_games": {"min": 70, "max": 72},
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []


class Selecting(FixtureTransport):
    """Every object answer carries `season_context` for a chosen 2026-27."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        if response.status_code != 200:
            return response
        await response.aread()
        body = response.json()
        if not isinstance(body, dict):
            return response
        return httpx.Response(200, json={**body, "season_context": SELECTED})


@pytest.mark.parametrize("key", ["get_rotation_player", "get_on_off", "backtest_draft_target"])
async def test_the_chosen_season_survives_hiding_the_data_age(call, key):
    result = await call(name_of(key), OMITTED[key], via=Selecting(), hide_data_age=True)

    assert not result.is_error, text_of(result)
    assert strip_opening(text_of(result)).splitlines()[1] == (
        "Season 2026-27 was chosen; CourtAI's default season is still 2025-26."
    )
    assert result.structured_content["season_choice"] == {
        **SELECTED,
        "trailing": [],
        "words": ["Season 2026-27 was chosen; CourtAI's default season is still 2025-26."],
    }
    assert "data_as_of" not in result.structured_content
