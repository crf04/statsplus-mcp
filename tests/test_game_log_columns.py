"""query_game_logs `columns` (crf04/statsplus#504): more of his own stats on every game row and in both averages,
beside the charted market and its companions, in one call."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, lines_of, load, text_of
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
VOLUME = ["FGA", "FG3A", "FTA", "POTENTIAL_AST"]


def tracked() -> FixtureTransport:
    """The fixture with potential assists on the two newest games (one a real 0) and none collected before,
    in the filtered averages but not the season averages."""

    body = load("game-logs-cade-cunningham.json")
    rows = [{**row, "POTENTIAL_AST": None} for row in body["game_logs"]]
    rows[0]["POTENTIAL_AST"] = 14  # 2026-04-12, newest first
    rows[1]["POTENTIAL_AST"] = 0
    body = {**body, "game_logs": rows, "averages": [{**body["averages"][0], "POTENTIAL_AST": 7.0}]}
    return FixtureTransport({"/games/game_logs": lambda request: httpx.Response(200, json=body)})


async def test_columns_ride_every_game_row_and_both_averages(call):
    result = await call("query_game_logs", {**PLAYER, "columns": VOLUME}, via=tracked())

    assert not result.is_error, text_of(result)
    lines = lines_of(result)
    assert lines[1] == (
        "11 games. Filtered averages (CourtAI): MIN 35.73; PTS 29.36; REB 5.91; AST 9.55; FGA 20.55; FG3A 6.55; "
        "FTA 6; POTENTIAL_AST 7."
    )
    assert lines[2] == (
        "Season averages (CourtAI, 64 games): MIN 35.1; PTS 25.8; REB 6.2; AST 9.1; FGA 20.55; FG3A 6.55; FTA 6; "
        "POTENTIAL_AST n/a."
    )
    games = lines[lines.index("Games, oldest first:") + 1 :]
    assert (
        games[0]
        == "2025-11-21 @ WAS: MIN 38, PTS 31, REB 6, AST 10, FGA 21, FG3A 7, FTA 6, POTENTIAL_AST n/a"
    )
    assert (
        games[9] == "2026-03-27 vs CHA: MIN 36, PTS 28, REB 7, AST 9, FGA 20, FG3A 6, FTA 6, POTENTIAL_AST 0"
    )
    assert (
        games[10]
        == "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, FGA 22, FG3A 7, FTA 6, POTENTIAL_AST 14"
    )

    data = result.structured_content
    assert data["columns"] == VOLUME
    assert [g["POTENTIAL_AST"] for g in data["games"]][-3:] == [None, 0, 14]
    assert data["season_averages"]["POTENTIAL_AST"] is None
    assert missing_from_text(data, text_of(result)) == []


async def test_a_column_already_shown_is_not_repeated_and_spellings_are_read(call):
    result = await call(
        "query_game_logs", {**PLAYER, "market": "3PM", "columns": ["MIN", "PTS", "3PA", "FTA", "FTA"]}
    )

    data = result.structured_content
    assert data["columns"] == ["FTA"]
    games = lines_of(result)
    assert games[-2] == "2026-04-12 @ UTA: MIN 34, 3PM 3, PTS 33, REB 5, AST 11, FG3A 7, FTA 6"


async def test_rebound_splits_and_fouls_are_box_score_columns(call):
    result = await call("query_game_logs", {**PLAYER, "columns": ["OREB", "DREB", "PF"]})

    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, OREB 1, DREB 4, PF 2" in text
    data = result.structured_content
    assert data["averages"]["DREB"] == 4.91
    assert data["season_averages"]["PF"] == 2
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize("stat", ["OREB", "DREB", "PF"])
async def test_rebound_splits_and_fouls_cannot_be_the_market(call, transport, stat):
    result = await call("query_game_logs", {**PLAYER, "market": stat})
    assert result.is_error
    assert "market" in text_of(result)
    assert transport.requests == []


async def test_a_combo_column_reads_the_backend_value(call):
    result = await call("query_game_logs", {**PLAYER, "columns": ["PRA", "3PM"]})

    games = lines_of(result)
    assert games[-2] == "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, PRA 49, 3PM 3"


async def test_columns_only_list_shown_stats_and_the_default_answer_is_unchanged(call):
    plain = await call("query_game_logs", PLAYER)
    shown = await call("query_game_logs", {**PLAYER, "columns": ["PTS", "MIN"]})
    empty = await call("query_game_logs", {**PLAYER, "columns": []})

    assert "columns" not in plain.structured_content
    assert text_of(shown) == text_of(plain) == text_of(empty)
    assert shown.structured_content == plain.structured_content == empty.structured_content


async def test_columns_stay_under_brief(call):
    result = await call("query_game_logs", {**PLAYER, "columns": VOLUME, "brief": True}, via=tracked())

    text = text_of(result)
    assert "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, FGA 22, FG3A 7, FTA 6, POTENTIAL_AST 14" in text
    assert "Season averages (CourtAI, 64 games): MIN 35.1; PTS 25.8; REB 6.2; AST 9.1; FGA 20.55; " in text


async def test_an_unknown_column_is_refused(call):
    result = await call("query_game_logs", {**PLAYER, "columns": ["FG_PCT"]})

    assert result.is_error
    assert "columns" in text_of(result)
