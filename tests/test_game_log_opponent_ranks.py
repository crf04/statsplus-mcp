"""query_game_logs gives every game its opponent's whole-season rank in the charted stat, the number the
web app's Game Logs tooltip shows (crf04/statsplus-mcp#226), from the body's `opponent_ranks`.
"""

from __future__ import annotations

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
# The backend's documented example (BOS 27th in Points Allowed), with a 3PT entry whose ranks differ.
# SAC has no rank in either.
OPPONENT_RANKS = {
    "PTS": {
        "label": "Points Allowed",
        "ranks": {"BOS": 27, "WAS": 3, "UTA": 30, "CHA": 12, "TOR": 1, "NOP": 18, "POR": 22},
    },
    "FG3M": {
        "label": "3PT Made Allowed",
        "ranks": {"BOS": 8, "WAS": 14, "UTA": 25, "CHA": 2, "TOR": 19, "NOP": 6, "POR": 11},
    },
}


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content)


def ranked_logs(opponent_ranks=OPPONENT_RANKS) -> FixtureTransport:
    """The Cade Cunningham logs with his 2026-01-15 home game against BOS instead of BKN, and the
    backend's `opponent_ranks`."""

    body = load("game-logs-cade-cunningham.json")
    rows = [
        {**row, "MATCHUP": "DET vs. BOS"} if row["GAME_DATE"] == "2026-01-15" else row
        for row in body["game_logs"]
    ]
    body = {**body, "game_logs": rows, "opponent_ranks": opponent_ranks}
    return FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})


async def test_a_points_answer_ranks_every_opponent_in_points_allowed_without_a_filter(call):
    result = await call("query_game_logs", PLAYER, via=ranked_logs())
    data = result.structured_content
    assert data["opp_rank_metric"] == "Points Allowed"
    assert [(g["date"], g["opp"], g["opp_rank"]) for g in data["games"]] == [
        ("2025-11-21", "WAS", 3),
        ("2025-12-12", "UTA", 30),
        ("2025-12-30", "CHA", 12),
        ("2026-01-15", "BOS", 27),
        ("2026-01-28", "TOR", 1),
        ("2026-02-09", "NOP", 18),
        ("2026-02-22", "SAC", None),
        ("2026-03-06", "POR", 22),
        ("2026-03-18", "WAS", 3),
        ("2026-03-27", "CHA", 12),
        ("2026-04-12", "UTA", 30),
    ]
    text = text_of(result)
    assert "2026-01-15 vs BOS (opp rank 27): MIN " in text
    assert "2026-02-22 @ SAC: MIN " in text
    assert (
        "Opp rank: each game's opponent's whole-season rank in Points Allowed as of 2026-09-24, 1-30 "
        "(30 = allows the most), for the charted stat PTS only." in text
    )
    assert missing_from_text(data, text) == []


async def test_a_3pm_answer_reads_the_fg3m_ranks(call):
    data = (await call("query_game_logs", {**PLAYER, "market": "3PM"}, via=ranked_logs())).structured_content
    assert data["opp_rank_metric"] == "3PT Made Allowed"
    assert [g["opp_rank"] for g in data["games"]] == [14, 25, 2, 8, 19, 6, None, 11, 14, 2, 25]


async def test_a_combo_answer_has_no_opponent_rank(call):
    result = await call("query_game_logs", {**PLAYER, "market": "PRA"}, via=ranked_logs())
    data = result.structured_content
    assert data["opp_rank_metric"] is None
    assert [g["opp_rank"] for g in data["games"]] == [None] * 11
    assert "opp rank" not in text_of(result).lower()


async def test_a_filtered_answer_keeps_the_charted_stats_rank_and_says_it_is_not_the_filters(call):
    vs = [{"filter": "Traditional: Rebounds allowed", "ranks": [1, 30]}]
    result = await call("query_game_logs", {**PLAYER, "vs": vs}, via=ranked_logs())
    data = result.structured_content
    assert data["opp_rank_metric"] == "Points Allowed"
    assert next(g["opp_rank"] for g in data["games"] if g["opp"] == "BOS") == 27
    assert "for the charted stat PTS only; it is not the filter's rank." in text_of(result)


async def test_an_older_backend_without_opponent_ranks_claims_no_rank(call):
    result = await call("query_game_logs", PLAYER, via=ranked_logs(opponent_ranks=None))
    data = result.structured_content
    assert data["opp_rank_metric"] is None
    assert [g["opp_rank"] for g in data["games"]] == [None] * 11
    assert data["applied"]["rankings_as_of"] is None
    text = text_of(result)
    assert "opp rank" not in text.lower() and "None" not in text
    assert not any("rank" in limit for limit in data["limits"])


@needs_node
async def test_the_card_names_the_rank_as_the_web_app_does(call):
    data = (await call("query_game_logs", PLAYER, via=ranked_logs())).structured_content
    tip = "window.gameTip(input.games[3], 'PTS', 25.8, ['REB', 'AST'], false, input.opp_rank_metric)"
    assert run_js(card_scripts("game-logs"), tip, data).startswith(
        '<div class="tip-h">Jan 15 · vs BOS · 27th of 30 Points Allowed</div>'
    )
    svg = run_js(
        card_scripts("game-logs"),
        '(window.renderCard(input), document.getElementById("chart").innerHTML)',
        data,
    )
    assert 'aria-label="Jan 15 vs BOS (27th of 30 Points Allowed): ' in svg
    assert 'aria-label="Feb 22 @ SAC: ' in svg
