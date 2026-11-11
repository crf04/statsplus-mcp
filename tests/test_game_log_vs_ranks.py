"""With a `vs` filter, query_game_logs gives every game its opponent's rank on each filtered row, from the
row's `teams_against_ranks`, keyed by the `teams_against[]` value the MCP sent (crf04/statsplus#498,
crf04/statsplus-backend#785).
"""

from __future__ import annotations

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

ARC3 = "sheet:assist_locations:Arc3Assists"
# The production call of 2026-11-10 that printed only the assists-allowed rank on its three games.
FRANZ = {"player": "Franz Wagner", "market": "AST", "line": 8.5, "vs": [{"row": ARC3, "ranks": [21, 30]}]}
GAMES = [("2026-11-01", "ORL vs. NYK"), ("2026-11-04", "ORL @ MIA"), ("2026-11-08", "ORL vs. CHI")]
OPPONENT_RANKS = {"AST": {"label": "Assists Allowed", "ranks": {"NYK": 11, "MIA": 10, "CHI": 16}}}
HEADER = (
    "Filter rank: each game's opponent's whole-season rank on each vs filter's row as of 2026-09-24, 1-30 "
    "(30 = allows the most), the number the filter's range was compared with; it ranks by position with "
    "ties broken by team code, so a tied team's filter rank can differ from its opp rank."
)


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content)


def logs(ranks: list[dict | None] | None, *, captured: list | None = None) -> FixtureTransport:
    """Three Franz Wagner games built from the fixture's first three rows; `ranks[i]` is game i's
    `teams_against_ranks` (None leaves the key out, as a backend without the field does)."""

    body = load("game-logs-cade-cunningham.json")
    rows = []
    for i, (day, matchup) in enumerate(GAMES):
        row = {**body["game_logs"][i], "GAME_DATE": day, "MATCHUP": matchup}
        if ranks is not None and ranks[i] is not None:
            row["teams_against_ranks"] = ranks[i]
        rows.append(row)
    body = {**body, "game_logs": rows, "opponent_ranks": OPPONENT_RANKS}

    def game_logs(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request.url.params.get_list("teams_against[]"))
        return httpx.Response(200, json=body)

    return FixtureTransport(
        {
            "/games/game_logs": game_logs,
            "/players": lambda r: httpx.Response(200, json=[*load("players.json"), "Franz Wagner"]),
        }
    )


async def test_each_franz_wagner_game_keeps_its_assists_rank_and_adds_its_arc3_rank(call):
    ranks = [{ARC3: 27}, {ARC3: 22}, {ARC3: 30}]
    result = await call("query_game_logs", FRANZ, via=logs(ranks), sheet_filters=True)
    data = result.structured_content
    assert [(g["date"], g["opp"], g["opp_rank"], g["vs_ranks"]) for g in data["games"]] == [
        ("2026-11-01", "NYK", 11, [{"metric": "arc 3 assists allowed per 48", "rank": 27}]),
        ("2026-11-04", "MIA", 10, [{"metric": "arc 3 assists allowed per 48", "rank": 22}]),
        ("2026-11-08", "CHI", 16, [{"metric": "arc 3 assists allowed per 48", "rank": 30}]),
    ]
    text = text_of(result)
    assert "2026-11-01 vs NYK (opp rank 11; arc 3 assists allowed per 48 rank 27): MIN " in text
    assert "2026-11-04 @ MIA (opp rank 10; arc 3 assists allowed per 48 rank 22): MIN " in text
    assert "2026-11-08 vs CHI (opp rank 16; arc 3 assists allowed per 48 rank 30): MIN " in text
    assert HEADER in text
    assert missing_from_text(data, text) == []


async def test_two_filters_give_each_game_both_ranks_in_the_order_asked(call):
    vs = [
        {"filter": "Traditional: Points allowed", "ranks": [11, 30]},
        {"row": ARC3, "ranks": [21, 30]},
    ]
    sent: list = []
    ranks = [{ARC3: 27, "OPP_PTS": 12}, {"OPP_PTS": 3, ARC3: 21}, {ARC3: 30, "OPP_PTS": 18}]
    result = await call(
        "query_game_logs", {**FRANZ, "vs": vs}, via=logs(ranks, captured=sent), sheet_filters=True
    )
    assert sent == [["OPP_PTS", ARC3]]
    data = result.structured_content
    assert [g["vs_ranks"] for g in data["games"]] == [
        [
            {"metric": "points allowed per 48", "rank": 12},
            {"metric": "arc 3 assists allowed per 48", "rank": 27},
        ],
        [
            {"metric": "points allowed per 48", "rank": 3},
            {"metric": "arc 3 assists allowed per 48", "rank": 21},
        ],
        [
            {"metric": "points allowed per 48", "rank": 18},
            {"metric": "arc 3 assists allowed per 48", "rank": 30},
        ],
    ]
    text = text_of(result)
    assert (
        "2026-11-04 @ MIA (opp rank 10; points allowed per 48 rank 3; arc 3 assists allowed per 48 rank 21): "
        in text
    )
    assert text.count("Filter rank:") == 1
    assert missing_from_text(data, text) == []


async def test_a_rebound_types_row_reads_its_opp_reb_rank_labelled_rebounds_allowed(call):
    vs = [{"row": "sheet:rebound_types:DefThreePtRebounds", "ranks": [23, 30]}]
    sent: list = []
    ranks = [{"OPP_REB": 24}, {"OPP_REB": 29}, {"OPP_REB": 23}]
    result = await call(
        "query_game_logs", {**FRANZ, "vs": vs}, via=logs(ranks, captured=sent), sheet_filters=True
    )
    assert sent == [["OPP_REB"]]
    data = result.structured_content
    assert [g["vs_ranks"] for g in data["games"]] == [
        [{"metric": "rebounds allowed per 48", "rank": 24}],
        [{"metric": "rebounds allowed per 48", "rank": 29}],
        [{"metric": "rebounds allowed per 48", "rank": 23}],
    ]
    assert "2026-11-01 vs NYK (opp rank 11; rebounds allowed per 48 rank 24): MIN " in text_of(result)


async def test_a_row_missing_one_requested_key_says_not_reported_for_that_filter(call):
    vs = [{"filter": "Traditional: Points allowed", "ranks": [11, 30]}, {"row": ARC3, "ranks": [21, 30]}]
    ranks = [{ARC3: 27, "OPP_PTS": 12}, {"OPP_PTS": 3}, {ARC3: 30, "OPP_PTS": 18}]
    result = await call("query_game_logs", {**FRANZ, "vs": vs}, via=logs(ranks), sheet_filters=True)
    data = result.structured_content
    assert data["games"][1]["vs_ranks"] == [
        {"metric": "points allowed per 48", "rank": 3},
        {"metric": "arc 3 assists allowed per 48", "rank": None},
    ]
    text = text_of(result)
    assert (
        "2026-11-04 @ MIA (opp rank 10; points allowed per 48 rank 3; arc 3 assists allowed per 48 rank n/a): "
        in text
    )
    assert "None" not in text
    assert missing_from_text(data, text) == []


async def test_a_backend_without_the_field_answers_as_before(call):
    result = await call("query_game_logs", FRANZ, via=logs(None), sheet_filters=True)
    data = result.structured_content
    assert ["vs_ranks" in g for g in data["games"]] == [False, False, False]
    text = text_of(result)
    assert "2026-11-01 vs NYK (opp rank 11): MIN " in text
    assert "Filter rank" not in text and "per 48 rank" not in text


@pytest.mark.parametrize("malformed", [[], "27", 27])
async def test_a_malformed_field_answers_as_before(call, malformed):
    result = await call("query_game_logs", FRANZ, via=logs([malformed] * 3), sheet_filters=True)
    assert ["vs_ranks" in g for g in result.structured_content["games"]] == [False, False, False]
    text = text_of(result)
    assert "2026-11-01 vs NYK (opp rank 11): MIN " in text
    assert "Filter rank" not in text


async def test_without_vs_a_stray_field_is_ignored(call):
    no_vs = {k: v for k, v in FRANZ.items() if k != "vs"}
    result = await call("query_game_logs", no_vs, via=logs([{ARC3: 27}] * 3))
    assert ["vs_ranks" in g for g in result.structured_content["games"]] == [False, False, False]
    assert "Filter rank" not in text_of(result)


@needs_node
async def test_the_card_adds_the_filter_rank_beside_the_opp_rank(call):
    ranks = [{ARC3: 27}, {ARC3: 22}, {ARC3: 30}]
    data = (await call("query_game_logs", FRANZ, via=logs(ranks), sheet_filters=True)).structured_content
    tip = "window.gameTip(input.games[0], 'AST', 8.5, ['PTS', 'REB'], false, input.opp_rank_metric)"
    assert run_js(card_scripts("game-logs"), tip, data).startswith(
        '<div class="tip-h">Nov 1 · vs NYK · 11th of 30 Assists Allowed · 27th of 30 arc 3 assists allowed per 48</div>'
    )
    svg = run_js(
        card_scripts("game-logs"),
        '(window.renderCard(input), document.getElementById("chart").innerHTML)',
        data,
    )
    assert (
        'aria-label="Nov 4 @ MIA (10th of 30 Assists Allowed · 22nd of 30 arc 3 assists allowed per 48): '
        in svg
    )


@needs_node
async def test_the_card_leaves_out_a_filter_rank_the_row_did_not_report(call):
    data = (
        await call("query_game_logs", FRANZ, via=logs([{}, {ARC3: 22}, {}]), sheet_filters=True)
    ).structured_content
    tip = "window.gameTip(input.games[0], 'AST', 8.5, ['PTS', 'REB'], false, input.opp_rank_metric)"
    assert run_js(card_scripts("game-logs"), tip, data).startswith(
        '<div class="tip-h">Nov 1 · vs NYK · 11th of 30 Assists Allowed</div>'
    )
    svg = run_js(
        card_scripts("game-logs"),
        '(window.renderCard(input), document.getElementById("chart").innerHTML)',
        data,
    )
    assert 'aria-label="Nov 1 vs NYK (11th of 30 Assists Allowed): ' in svg
    assert "null" not in svg
