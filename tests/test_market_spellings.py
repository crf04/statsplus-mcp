"""Both spellings of the three-point stats in every market input, and attempts beside makes in game logs
(crf04/statsplus#498): `FG3A` and `3PA`, `FG3M` and `3PM` are aliases; each answer keeps its own spelling."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from test_board import DATE, board_api, full_slate, lines_of
from test_board import board as board

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
PLAYER = {"player": "Cade Cunningham"}
DRAFT = {
    "opponent": "OKC",
    "qualifiers": [
        {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
    ],
}
CURSOR = re.compile(r'Next page: cursor "([A-Za-z0-9_-]+)"\.$')


def text_of(result) -> str:
    return result.content[0].text


async def _same_answer(call, tool: str, arguments: dict[str, Any], alias: str, spelled: str):
    by_alias = await call(tool, {**arguments, "market": alias})
    by_spelling = await call(tool, {**arguments, "market": spelled})
    assert not by_alias.is_error, text_of(by_alias)
    assert text_of(by_alias) == text_of(by_spelling)
    assert by_alias.structured_content == by_spelling.structured_content
    return by_alias


@pytest.mark.parametrize(("alias", "spelled"), [("3PA", "FG3A"), ("FG3M", "3PM")])
async def test_get_matchup_takes_either_spelling_and_answers_in_its_own(call, alias, spelled):
    result = await _same_answer(call, "get_matchup", GAME, alias, spelled)
    assert result.structured_content["asked_market"] == spelled
    assert f"Asked market: {spelled}. The card carries every market; only {spelled} is stated here." in (
        text_of(result)
    )


@pytest.mark.parametrize(("alias", "spelled"), [("3PA", "FG3A"), ("FG3M", "3PM")])
async def test_get_slate_takes_either_spelling_and_answers_in_its_own(call, alias, spelled):
    result = await _same_answer(call, "get_slate", {"date": "2026-04-10"}, alias, spelled)
    assert result.structured_content["market"] == spelled


@pytest.mark.parametrize(("alias", "spelled"), [("3pa", "FG3A"), ("FG3M", "3PM")])
async def test_get_board_reads_the_backends_market_for_either_spelling(board, alias, spelled):
    transport = board_api({spelled: full_slate()})
    result = await board({"date": DATE, "market": alias}, via=transport)
    assert not result.is_error, text_of(result)
    assert lines_of(result)[0].startswith(f"{spelled} board for 2026-10-29: ")
    assert [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/board"] == [
        {"date": DATE, "market": spelled}
    ]

    # A cursor from the board is the same board under the other spelling, never a clash.
    cursor = CURSOR.search(next(line for line in lines_of(result) if line.startswith("Shown: "))).group(1)
    second = await board({"market": spelled, "cursor": cursor}, via=transport)
    assert not second.is_error, text_of(second)
    assert "(players 61-120)" in text_of(second)


@pytest.mark.parametrize(("alias", "spelled", "column"), [("FG3M", "3PM", "FG3M"), ("3PA", "FG3A", "FG3A")])
async def test_query_game_logs_charts_either_spelling_in_its_own(call, transport, alias, spelled, column):
    result = await _same_answer(call, "query_game_logs", PLAYER, alias, spelled)
    data = result.structured_content
    assert data["chart_stat"] == spelled
    assert data["markets"][0] == spelled
    # Cade's newest game: 3 threes made on 7 attempts.
    assert data["games"][-1][spelled] == {"FG3M": 3, "FG3A": 7}[column]


async def test_a_stat_range_on_3pa_filters_the_backends_fg3a(call, transport):
    result = await call("query_game_logs", {**PLAYER, "stats": [{"stat": "3PA", "min": 5}]})
    assert not result.is_error, text_of(result)
    assert transport.game_log_params()[0][1:] == [("self_filters[FG3A]", "5,999")]


@pytest.mark.parametrize(
    ("columns", "graded_by", "sent", "graded"),
    [
        (["FG3A"], None, ["3PA", "3PA/36"], "3PA"),
        (["FG3M/36", "PTS"], "FG3M/36", ["3PM", "3PM/36", "PTS", "PTS/36"], "3PM/36"),
        (["3PM", "PTS"], "FG3M", ["3PM", "3PM/36", "PTS", "PTS/36"], "3PM"),
        (["FG3A/36"], "3PA/36", ["3PA", "3PA/36"], "3PA/36"),
    ],
)
async def test_backtest_columns_take_either_spelling_and_send_the_catalogues(
    call, transport, columns, graded_by, sent, graded
):
    arguments = {**DRAFT, "columns": columns} | ({"graded_by": graded_by} if graded_by else {})
    result = await call("backtest_draft_target", arguments)
    assert not result.is_error, text_of(result)
    assert transport.preview_bodies()[0]["stat_preferences"] == {"columns": sent, "graded_by": graded}


@pytest.mark.parametrize(("stat", "sent"), [("FG3A", "3PA"), ("FG3M", "3PM"), ("FG3A/36", "3PA/36")])
async def test_a_season_average_qualifier_takes_either_spelling(call, transport, stat, sent):
    qualifier = {"base": "season_average", "stat": stat, "comparator": "at_or_above", "threshold": 0.3}
    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": [qualifier]})
    assert not result.is_error, text_of(result)
    assert transport.preview_bodies()[0]["qualifiers"] == [{**qualifier, "stat": sent}]


@pytest.mark.parametrize(
    ("tool", "argument"),
    [
        ("get_matchup", "market"),
        ("get_slate", "market"),
        ("query_game_logs", "market"),
        ("backtest_draft_target", "graded_by"),
    ],
)
async def test_the_input_schema_lists_both_spellings(server_for, transport, tool, argument):
    server = server_for(transport)
    listed = next(t for t in await server.list_tools() if t.name == tool)
    schema = listed.input_schema["properties"][argument]
    enums = [s["enum"] for s in schema.get("anyOf", [schema]) if "enum" in s]
    assert len(enums) == 1
    assert {"3PA", "FG3A", "3PM", "FG3M"} <= set(enums[0])


# --- attempts beside makes ----------------------------------------------------


# Cade's games oldest first, and season averages set apart from the filtered ones so a swapped block shows.
ATTEMPTS = {
    "FG3A": [7, 6, 7, 7, 6, 6, 7, 6, 7, 6, 7],
    "FGA": [21, 20, 21, 21, 18, 20, 23, 19, 21, 20, 22],
    "FTA": [6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6],
    "FG2A": [14, 14, 14, 14, 12, 14, 16, 13, 14, 14, 15],
}
SEASON_ATTEMPTS = {"FG3A": 5.9, "FGA": 19.8, "FTA": 7.1, "FG2A": 13.9}


def season_apart() -> FixtureTransport:
    body = load("game-logs-cade-cunningham.json")
    body["season_averages"] = [{**body["season_averages"][0], **SEASON_ATTEMPTS}]
    return FixtureTransport({"/games/game_logs": lambda request: httpx.Response(200, json=body)})


@pytest.mark.parametrize(
    ("market", "attempts", "averaged"),
    [("3PM", "FG3A", 6.55), ("FGM", "FGA", 20.55), ("FTM", "FTA", 6.0), ("FG2M", "FG2A", 14.0)],
)
async def test_a_makes_market_lists_its_attempts_on_every_game_and_both_averages(
    call, market, attempts, averaged
):
    result = await call("query_game_logs", {**PLAYER, "market": market}, via=season_apart())
    data, text = result.structured_content, text_of(result)
    assert data["companions"] == [attempts]
    assert [game[attempts] for game in data["games"]] == ATTEMPTS[attempts]
    assert data["averages"][attempts] == averaged
    assert data["season_averages"][attempts] == SEASON_ATTEMPTS[attempts]
    game_lines = [line for line in text.splitlines() if re.match(r"^20\d\d-\d\d-\d\d (vs|@) ", line)]
    assert [line.rsplit(f", {attempts} ", 1)[-1] for line in game_lines] == [
        str(v) for v in ATTEMPTS[attempts]
    ]
    season_line = next(line for line in text.splitlines() if line.startswith("Season averages (CourtAI"))
    assert f"; {attempts} {SEASON_ATTEMPTS[attempts]}." in season_line
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize("market", ["PTS", "FG3A", "PRA"])
async def test_other_markets_carry_no_attempts_companion(call, market):
    data = (await call("query_game_logs", {**PLAYER, "market": market})).structured_content
    assert "companions" not in data
