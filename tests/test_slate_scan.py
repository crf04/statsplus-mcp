"""get_slate with `markets` or `min_score` scans the whole Slate: every player past a score in each market
(crf04/statsplus#671)."""

from __future__ import annotations

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, full_slate, load, size_of, text_of
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.results import MAX_RESULT_CHARS

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"


def rows(result) -> list[tuple[str, str, float]]:
    return [(r["market"], r["player"], r["score"]) for r in result.structured_content["scores"]]


def crowd(players: int, pts) -> FixtureTransport:
    """One game of `players` players, player i scored `pts(i)` in PTS."""

    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    matchup["players"] = [
        {
            **cade,
            "name": f"Player {i:04d}",
            "scores": {"PTS": {"season": {"blend": {"value": pts(i), "thin": False}}}},
        }
        for i in range(players)
    ]
    transport = full_slate(1)
    transport.overrides["/games/matchup"] = lambda _request: httpx.Response(200, json=matchup)
    return transport


async def test_one_call_lists_every_score_past_the_threshold_in_each_market(call, transport):
    result = await call(
        "get_slate", {"date": DATE, "markets": ["REB", "AST", "STL"], "min_score": 2}, via=transport
    )
    data = result.structured_content
    assert rows(result)[:3] == [
        ("REB", "Jalen Duren", 0.09),
        ("REB", "Miles Bridges", 0.02),
        ("REB", "Cade Cunningham", -0.05),
    ]
    assert data["scores"][0] == {
        "player": "Jalen Duren",
        "team": "DET",
        "opponent": "CHA",
        "home": False,
        "market": "REB",
        "score": 0.09,
    }
    assert data["markets_without"] == ["STL"]
    text = text_of(result)
    assert "\n- Jalen Duren (DET @ CHA): REB +9%\n- Miles Bridges (CHA vs DET): REB +2%\n" in text
    assert "No such score in the Matchups read: STL." in text
    # Ron Holland II's +11% REB is low confidence: counted, never listed.
    assert "Ron Holland II" not in text
    assert "(1 low-confidence score(s) excluded)" in text
    assert missing_from_text(data, text) == []
    # Each game's Matchup is read once for all the markets.
    assert transport.paths().count("/api/games/matchup") == 2


@pytest.mark.parametrize("market", ["PTS", "REB", "AST", "3PM", "TOV"])
async def test_a_scan_scores_each_player_as_the_single_market_call_does(call, market):
    single = (await call("get_slate", {"date": DATE, "market": market})).structured_content
    scan = await call("get_slate", {"date": DATE, "markets": ["BLK", market], "min_score": 1})
    listed = {e["player"]: e["score"]["value"] for e in single["top"] + single["bottom"]}
    listed = {player: score for player, score in listed.items() if abs(score) >= 0.01}
    assert listed
    assert {name: score for m, name, score in rows(scan) if m == market} == listed


async def test_a_score_shown_below_one_percent_is_not_past_one(call):
    values = [0.0096, 0.0094, 0.0051, -0.0094, -0.0096]
    result = await call("get_slate", {"date": DATE, "min_score": 1}, via=crowd(5, values.__getitem__))
    assert rows(result) == [("PTS", "Player 0000", 0.0096), ("PTS", "Player 0004", -0.0096)]


async def test_a_score_is_compared_as_the_percent_shown(call):
    values = [0.0649, 0.0551, 0.0549, -0.0549, -0.0551]
    result = await call("get_slate", {"date": DATE, "min_score": 6}, via=crowd(5, values.__getitem__))
    assert rows(result) == [
        ("PTS", "Player 0000", 0.0649),
        ("PTS", "Player 0001", 0.0551),
        ("PTS", "Player 0004", -0.0551),
    ]
    assert [line[-3:] for line in text_of(result).splitlines() if line.startswith("- ")] == [
        "+6%",
        "+6%",
        "-6%",
    ]


@pytest.mark.parametrize(
    ("arguments", "markets", "min_score"),
    [
        ({"markets": ["PTS", "REB"]}, ["PTS", "REB"], 6),
        ({"min_score": 3}, ["PTS"], 3),
        ({"market": "AST", "min_score": 3}, ["AST"], 3),
        ({"market": "AST", "markets": ["REB", "AST", "REB"]}, ["AST", "REB"], 6),
    ],
)
async def test_either_argument_makes_a_scan(call, arguments, markets, min_score):
    data = (await call("get_slate", {"date": DATE, **arguments})).structured_content
    assert (data["markets"], data["min_score"]) == (markets, min_score)


async def test_each_scan_is_cached_apart(call, transport):
    cache = SharedCache()
    asked = [
        {"market": "REB"},
        {"market": "REB", "min_score": 2},
        {"market": "REB", "min_score": 9},
        {"markets": ["REB", "AST"], "min_score": 9},
    ]
    answers = [
        text_of(await call("get_slate", {"date": DATE, **a}, cache=cache)) for a in asked for _ in range(2)
    ]
    assert len(set(answers)) == 4
    assert transport.paths().count("/api/games/slate") == 4


async def test_a_scan_past_the_size_limit_keeps_the_largest_scores_and_says_how_many_it_left_out(call):
    def score(i: int) -> float:
        return (0.06 + i / 10_000) * (-1 if i % 2 else 1)

    result = await call("get_slate", {"date": DATE, "min_score": 6}, via=crowd(3000, score))
    assert not result.is_error, text_of(result)
    assert MAX_RESULT_CHARS * 0.85 < size_of(result) < MAX_RESULT_CHARS
    kept = [abs(score) for _, _, score in rows(result)]
    left_out = 3000 - len(kept)
    assert len(kept) > 500
    assert min(kept) == pytest.approx(0.06 + left_out / 10_000)
    assert (
        f"Limit: To keep the result within its size limit, {left_out} of 3000 scores are left out, the smallest "
        "either way (name fewer `markets` or a higher `min_score` for all of them)."
    ) in text_of(result)


async def test_a_game_whose_matchup_failed_is_named(call):
    down = {"error": {"code": "unavailable", "message": "down"}}
    failing = FixtureTransport({"/games/matchup": lambda _request: httpx.Response(503, json=down)})
    text = text_of(await call("get_slate", {"date": DATE, "markets": ["PTS"]}, via=failing))
    assert "Limit: Matchup for DET @ CHA unavailable (unavailable)." in text
    assert "No such score" not in text


@needs_node
async def test_a_scan_is_text_only(call):
    result = await call("get_slate", {"date": DATE, "markets": ["PTS", "REB"]}, apps=True)
    assert "The user sees this answer's card" not in text_of(result)
    assert render_card("slate", result.structured_content) == ""
