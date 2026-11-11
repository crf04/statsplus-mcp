"""Why a player missed a game (crf04/statsplus#494, crf04/statsplus-mcp#269): get_injuries with `player` and
`from_date` lists his statuses on the stored official reports (crf04/statsplus-backend#781), and get_rotation's
player view carries each missed game's status and reason.

The report says only what it listed. A game whose stored report does not list him has no row, so each answer
states how many of his team's games had a stored report, and never says he was healthy.
"""

from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from test_rotation_team_games import team_window_player

pytestmark = pytest.mark.anyio

ASK = {"player": "Isaiah Jackson", "from_date": "2026-11-01", "to_date": "2026-11-09"}
HEAD = "Isaiah Jackson (LAC) on the stored official NBA injury reports, 2026-11-01 to 2026-11-09 (2026-27)"
NO_ROW = (
    "Limit: A game whose stored report does not list him has no row; the report gives no reason for that game, "
    "and it does not mean he was healthy."
)
WORDS = "Limit: Statuses are the official NBA report's own words, not a prediction of who plays."


def text_of(result) -> str:
    return result.content[0].text


def lines_of(result) -> list[str]:
    return strip_opening(text_of(result)).splitlines()


def history(mutate=None) -> FixtureTransport:
    body = load("injuries-player-isaiah-jackson.json")
    if mutate:
        mutate(body)
    return FixtureTransport({"/injuries": lambda r: httpx.Response(200, json=deepcopy(body))})


def refusing(parameters: list[str], message: str, **details) -> FixtureTransport:
    body = {
        "error": {
            "code": "invalid_input",
            "message": message,
            "details": {"parameters": parameters, **details},
        }
    }
    return FixtureTransport({"/injuries": lambda r: httpx.Response(400, json=body)})


async def test_a_player_range_lists_each_stored_status_oldest_first_then_each_teams_coverage(call):
    transport = history()
    result = await call("get_injuries", ASK, via=transport)

    assert not result.is_error, text_of(result)
    assert lines_of(result) == [
        f"{HEAD}: listed for 2 games, oldest first.",
        "- 2026-11-06 LAC vs. MEM (LAC): Questionable (Right ankle sprain); report time "
        "2026-11-06T17:30:00-05:00.",
        "- 2026-11-08 LAC @ DEN (LAC): Out (Right ankle sprain); report time 2026-11-08T17:30:00-05:00.",
        "3 of 4 LAC games in the range had a stored report.",
        WORDS,
        NO_ROW,
    ]
    assert transport.injuries_params() == [ASK]
    data = result.structured_content
    assert data["statuses"][1] == {
        "game_date": "2026-11-08",
        "matchup": "LAC @ DEN",
        "team": "LAC",
        "status": "Out",
        "reason": "Right ankle sprain",
        "report_time": "2026-11-08T17:30:00-05:00",
    }
    assert data["report_coverage"] == [{"team": "LAC", "team_games": 4, "games_with_report": 3}]
    assert data["player"] == {"name": "Isaiah Jackson", "team": "LAC"}
    assert missing_from_text(data, text_of(result)) == []


async def test_a_player_range_never_shows_ids(call):
    result = await call("get_injuries", ASK, via=history())

    assert not result.is_error and len(result.structured_content["statuses"]) == 2
    blob = text_of(result) + json.dumps(result.structured_content)
    assert "0022600150" not in blob and "1628402" not in blob and "_id" not in blob


async def test_to_date_is_left_to_the_backend_when_omitted(call):
    transport = history()
    await call("get_injuries", {"player": "Isaiah Jackson", "from_date": "2026-11-01"}, via=transport)

    assert transport.injuries_params() == [{"player": "Isaiah Jackson", "from_date": "2026-11-01"}]


async def test_a_traded_player_lists_both_teams_rows_and_both_coverage_lines(call):
    def traded(body):
        body["player"]["team"] = "PHX"
        body["statuses"][1].update(team="PHX", matchup="PHX @ DEN")
        body["report_coverage"] = [
            {"team": "LAC", "team_games": 4, "games_with_report": 3},
            {"team": "PHX", "team_games": 5, "games_with_report": 5},
        ]

    result = await call("get_injuries", ASK, via=history(traded))

    lines = lines_of(result)
    assert lines[1:5] == [
        "- 2026-11-06 LAC vs. MEM (LAC): Questionable (Right ankle sprain); report time "
        "2026-11-06T17:30:00-05:00.",
        "- 2026-11-08 PHX @ DEN (PHX): Out (Right ankle sprain); report time 2026-11-08T17:30:00-05:00.",
        "3 of 4 LAC games in the range had a stored report.",
        "5 of 5 PHX games in the range had a stored report.",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_status_with_no_reason_says_the_status_alone(call):
    def bare(body):
        body["statuses"][1]["reason"] = ""

    result = await call("get_injuries", ASK, via=history(bare))

    assert "- 2026-11-08 LAC @ DEN (LAC): Out; report time 2026-11-08T17:30:00-05:00." in lines_of(result)
    assert result.structured_content["statuses"][1]["reason"] is None


@pytest.mark.parametrize(
    ("coverage", "sentence"),
    [
        (
            [{"team": "LAC", "team_games": 4, "games_with_report": 4}],
            "Limit: Every one of those games had a stored report and none listed him; the report gives no "
            "reason for a game he missed, and it does not mean he was healthy.",
        ),
        (
            [{"team": "LAC", "team_games": 4, "games_with_report": 0}],
            "Limit: None of those games has a stored report, so the report cannot say whether he was listed "
            "or why he missed a game; do not read this as healthy.",
        ),
        (
            [{"team": "LAC", "team_games": 4, "games_with_report": 2}],
            "Limit: The 2 stored reports do not list him, and the 2 games without one say nothing about him; "
            "do not read this as healthy.",
        ),
        (
            [{"team": "LAC", "team_games": 0, "games_with_report": 0}],
            "Limit: No LAC game in the range is stored, so there is no report to read.",
        ),
    ],
    ids=["full-coverage", "no-coverage", "partial-coverage", "no-games"],
)
async def test_an_empty_history_says_what_the_coverage_means(call, coverage, sentence):
    def empty(body):
        body["statuses"] = []
        body["report_coverage"] = coverage

    result = await call("get_injuries", ASK, via=history(empty))

    lines = lines_of(result)
    assert lines[0] == f"{HEAD}: not listed on any stored report."
    assert lines[-2:] == [WORDS, sentence]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_an_ambiguous_name_asks_which_player(call):
    transport = refusing(
        ["player"],
        "player matches more than one athlete",
        candidates=[
            {"player_id": 1630000, "name": "Jalen Williams", "team": "MEM"},
            {"player_id": 1631114, "name": "Jalen Williams", "team": "OKC"},
        ],
    )
    result = await call("get_injuries", {**ASK, "player": "Jalen Williams"}, via=transport)

    assert result.structured_content["needs_choice"] == [
        {"name": "Jalen Williams", "team": "MEM"},
        {"name": "Jalen Williams", "team": "OKC"},
    ]
    assert lines_of(result)[0].startswith('"Jalen Williams" matches 2 active players')
    assert lines_of(result)[-1] == "Range asked: 2026-11-01 to 2026-11-09."
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_name_with_a_team_picks_the_candidate_and_asks_again_by_id(call):
    candidates = [
        {"player_id": 1630000, "name": "Jalen Williams", "team": "MEM"},
        {"player_id": 1631114, "name": "Jalen Williams", "team": "OKC"},
    ]
    refused = {
        "error": {
            "code": "invalid_input",
            "message": "ambiguous",
            "details": {"parameters": ["player"], "candidates": candidates},
        }
    }
    body = load("injuries-player-isaiah-jackson.json")

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params["player"] == "1631114":
            return httpx.Response(200, json=deepcopy(body))
        return httpx.Response(400, json=refused)

    transport = FixtureTransport({"/injuries": respond})
    result = await call("get_injuries", {**ASK, "player": "Jalen Williams (OKC)"}, via=transport)

    assert not result.is_error, text_of(result)
    assert [p["player"] for p in transport.injuries_params()] == ["Jalen Williams", "1631114"]
    assert "1631114" not in text_of(result) + json.dumps(result.structured_content)


async def test_a_refusal_of_the_retry_by_id_is_a_limit_too(call):
    candidates = [
        {"player_id": 1630000, "name": "Jalen Williams", "team": "MEM"},
        {"player_id": 1631114, "name": "Jalen Williams", "team": "OKC"},
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        refused = (
            {"parameters": ["to_date"]}
            if request.url.params["player"] == "1631114"
            else {"parameters": ["player"], "candidates": candidates}
        )
        body = {"error": {"code": "invalid_input", "message": "bad range", "details": refused}}
        return httpx.Response(400, json=body)

    transport = FixtureTransport({"/injuries": respond})
    result = await call("get_injuries", {**ASK, "player": "Jalen Williams (OKC)"}, via=transport)

    assert lines_of(result) == [
        "Jalen Williams (OKC)'s stored injury report statuses, 2026-11-01 to 2026-11-09: not read.",
        "Limit: CourtAI refused `to_date`: bad range.",
    ]
    assert len(transport.injuries_params()) == 2


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        (["to_date"], "to_date must be in from_date's season"),
        (["player"], "no player named Nobody Atall"),
        (["date", "team"], "player cannot be combined with date or team"),
    ],
)
async def test_a_refused_request_is_a_limit_naming_the_parameter(call, parameters, message):
    asked = {**ASK, "player": "Nobody Atall"} if parameters == ["player"] else ASK
    result = await call("get_injuries", asked, via=refusing(parameters, message))

    names = " and ".join(f"`{p}`" for p in parameters)  # at most two here
    assert lines_of(result) == [
        f"{asked['player']}'s stored injury report statuses, 2026-11-01 to 2026-11-09: not read.",
        f"Limit: CourtAI refused {names}: {message}.",
    ]
    assert result.structured_content["refused"] == parameters
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_date_and_team_are_sent_with_player_only_when_given(call):
    transport = refusing(["date", "team"], "player cannot be combined with date or team")
    await call("get_injuries", {**ASK, "date": "2026-11-08", "team": "Clippers"}, via=transport)

    assert transport.injuries_params() == [{**ASK, "date": "2026-11-08", "team": "Clippers"}]


async def test_a_backend_before_the_player_form_is_a_limit_naming_its_parameters(call):
    # The released backend refuses every parameter but `date` and `team` (crf04/statsplus-backend#781 adds them).
    transport = refusing(["from_date", "player", "to_date"], "The injuries parameters are invalid.")
    result = await call("get_injuries", ASK, via=transport)

    assert lines_of(result) == [
        "Isaiah Jackson's stored injury report statuses, 2026-11-01 to 2026-11-09: not read.",
        "Limit: CourtAI refused `from_date`, `player` and `to_date`: The injuries parameters are invalid.",
    ]


async def test_an_answer_without_statuses_says_the_history_is_not_served(call):
    result = await call("get_injuries", ASK, via=history(lambda body: body.pop("statuses")))

    assert lines_of(result) == [
        "Isaiah Jackson's stored injury report statuses, 2026-11-01 to 2026-11-09: not read.",
        "Limit: This CourtAI backend does not serve a player's injury report history yet; say so, and do not "
        "infer why he missed a game.",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_full_season_range_stays_well_under_the_size_limit(call):
    def season(body):
        row = body["statuses"][1]
        body["from_date"], body["to_date"] = "2025-10-21", "2026-04-12"
        body["statuses"] = [
            {
                **row,
                "game_date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}",
                "reason": "Right ankle sprain; recovery from surgery",
            }
            for i in range(82)
        ]
        body["report_coverage"] = [{"team": "LAC", "team_games": 82, "games_with_report": 82}]

    result = await call("get_injuries", ASK, via=history(season))

    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert len(result.structured_content["statuses"]) == 82
    assert size < 30_000


@needs_node
async def test_the_injury_card_draws_nothing_for_a_player_history(call):
    result = await call("get_injuries", ASK, via=history())

    assert render_card("injuries", result.structured_content) == ""


# --- get_rotation: each missed game's report status ------------------------------------------------------

MISSED = "- 2026-04-12 DET @ CHA: missed, not on the box score (0.0 min)"


def serving(body: dict) -> FixtureTransport:
    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})


async def test_a_missed_game_carries_the_reports_status_and_reason(call):
    body = team_window_player()
    for game in body["games"]:
        game.update(injury_status=None, injury_reason=None)
    body["games"][0].update(injury_status="Out", injury_reason="Right ankle sprain")
    body["games"][1].update(injury_status="Out", injury_reason="")

    result = await call("get_rotation", {"player": "Ron Holland II"}, via=serving(body))

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[5:7] == [
        "- 2026-04-12 DET @ CHA: missed: Out, Right ankle sprain; not on the box score (0.0 min)",
        "- 2026-04-10 DET vs. BOS: missed: Out; not on the box score (0.0 min)",
    ]
    games = result.structured_content["games"]
    assert (games[0]["injury_status"], games[0]["injury_reason"]) == ("Out", "Right ankle sprain")
    assert (games[1]["injury_status"], games[1]["injury_reason"]) == ("Out", None)
    assert "injury_status" not in games[2]
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize(
    "fields", [{}, {"injury_status": None, "injury_reason": None}], ids=["absent", "null"]
)
async def test_a_missed_game_without_a_report_status_reads_as_before(call, fields):
    body = team_window_player()
    for game in body["games"]:
        game.update(fields)

    result = await call("get_rotation", {"player": "Ron Holland II"}, via=serving(body))
    before = await call("get_rotation", {"player": "Ron Holland II"}, via=serving(team_window_player()))

    assert strip_opening(text_of(result)).splitlines()[5] == MISSED
    assert text_of(result) == text_of(before)
    assert result.structured_content == before.structured_content


async def test_an_empty_argument_is_sent_as_given_for_the_backend_to_judge(call):
    transport = refusing(["to_date"], "to_date must use YYYY-MM-DD")
    result = await call("get_injuries", {**ASK, "to_date": ""}, via=transport)

    assert transport.injuries_params() == [{**ASK, "to_date": ""}]
    assert lines_of(result)[1] == "Limit: CourtAI refused `to_date`: to_date must use YYYY-MM-DD."


async def test_an_empty_player_is_the_player_form_not_the_days_report(call):
    transport = refusing(["player", "from_date"], "player and from_date are required together")
    result = await call("get_injuries", {"player": ""}, via=transport)

    assert transport.injuries_params() == [{"player": ""}]
    assert not result.is_error, text_of(result)
    assert lines_of(result) == [
        "The player's stored injury report statuses: not read.",
        "Limit: CourtAI refused `player` and `from_date`: player and from_date are required together.",
    ]
    assert result.structured_content["refused"] == ["player", "from_date"]
