"""Dabble's free throws attempted (FTA), free throws made (FTM), field goals made (FGM) and two-pointers
made (FG2M) lines (crf04/statsplus#370): get_matchup and query_game_logs take each as a `market` and quote
its Dabble line and prices as posted; the Matchup scores none of them. Targets backtest FG2M.
"""

from __future__ import annotations

from copy import deepcopy

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER = {"player": "Cade Cunningham"}

# Dabble's lines and per-pick prices for the four stats, keyed as the backend's `market_category`.
DABBLE = {
    "FTA": (6.5, -128, 102),
    "FTM": (5.5, -110, -116),
    "FGM": (10.5, 105, -137),
    "FG2M": (7.5, -122, -106),
}


# The backend sends each unscored category both score windows, empty (crf04/statsplus-backend#637).
UNSCORED_WINDOW = {"components": {}, "blend": None, "missing_inputs": []}


def text_of(result) -> str:
    return result.content[0].text


def matchup_with_dabble() -> FixtureTransport:
    """The scheduled DET @ CHA Matchup where Dabble also posts the four stats for Cade Cunningham, as the
    backend sends them: in `lines`, `line_prices` and `posted_markets`, each with empty score windows and no
    book quote.
    PrizePicks also posts STL, which reads after them."""

    matchup = load("matchup-injuries-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    for market, (line, over, under) in DABBLE.items():
        cade["lines"]["dabble"][market] = line
        cade["line_prices"]["dabble"][market] = {"over": over, "under": under}
        cade["scores"][market] = {window: deepcopy(UNSCORED_WINDOW) for window in ("season", "last_15")}
    cade["lines"]["prizepicks"]["STL"] = 1.5
    cade["posted_markets"] = sorted({*cade["posted_markets"], *DABBLE, "STL"})
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


def asked_only(data):
    return {**data, "markets": [m for m in data["markets"] if m["market"] == data["asked_market"]]}


@pytest.mark.parametrize(
    ("market", "quote"),
    [
        ("FTA", "  Dabble 6.5: Over -128, Under +102."),
        ("FTM", "  Dabble 5.5: Over -110, Under -116."),
        ("FGM", "  Dabble 10.5: Over +105, Under -137."),
        ("FG2M", "  Dabble 7.5: Over -122, Under -106."),
    ],
)
async def test_matchup_quotes_the_dabble_line_and_prices_with_no_score(call, market, quote):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": market}, via=matchup_with_dabble())
    data, text = result.structured_content, text_of(result)
    line, over, under = DABBLE[market]
    assert data["posted_lines"] == [
        {
            "market": market,
            "books_as_of": None,
            "books_closing": None,
            "providers": [{"provider": "Dabble", "line": line, "over": over, "under": under}],
            "books": [],
        }
    ]
    assert market not in [m["market"] for m in data["markets"]]
    assert f"Limit: Cade Cunningham has no {market} score in this Matchup." in text
    assert not [
        t for t in text.splitlines() if t.startswith(f"{market}: ") or t.startswith(f"  {market} driven")
    ]
    lines = text.splitlines()
    at = lines.index(f"{market} posted lines, American odds as posted (providers):")
    assert lines[at + 1 : at + 2] == [quote]
    assert missing_from_text(asked_only(data), text) == []


async def test_matchup_without_market_lists_the_four_lines_beside_the_scored_ones(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_with_dabble())
    data, text = result.structured_content, text_of(result)
    assert [m["market"] for m in data["posted_lines"]] == [
        "PTS", "REB", "3PM", "PRA", "FGA", "FGM", "FG2M", "FTA", "FTM", "STL",
    ]  # fmt: skip
    assert not {"FTA", "FTM", "FGM", "FG2M"} & {m["market"] for m in data["markets"]}
    assert missing_from_text(data, text) == []


PTS_LINE = (
    "PTS: Season +8% vs league (favourable). By Base: Shot types +5%, Shot zones +7%, Play types +12%, "
    "Assist locations none, Traditional none."
)


async def test_points_score_is_unchanged_beside_the_unscored_categories(call):
    unchanged = FixtureTransport()
    unchanged.matchups["0022501151"] = load("matchup-injuries-0022501151.json")
    plain = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=unchanged)
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_with_dabble())
    data, text = result.structured_content, text_of(result)
    assert data["markets"][0]["season"] == {
        "value": 0.08,
        "label": "+8% vs league (favourable)",
        "thin": False,
    }
    assert data["markets"] == plain.structured_content["markets"]
    assert PTS_LINE in text.splitlines()
    assert "has no PTS score" not in text


async def test_a_scored_market_missing_an_input_keeps_its_entry(call):
    """Only a market whose windows are all empty is unscored; one with a missing input still reads as scored."""

    transport = matchup_with_dabble()
    cade = next(p for p in transport.matchups["0022501151"]["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["FTA"]["season"]["missing_inputs"] = ["team_defense:shot_types"]
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "FTA"}, via=transport)
    data, text = result.structured_content, text_of(result)
    fta = next(m for m in data["markets"] if m["market"] == "FTA")
    assert (fta["season"], fta["missing_inputs"]) == (None, ["opponent defense for Shot types"])
    assert "has no FTA score" not in text
    assert missing_from_text(asked_only(data), text) == []


# Cade Cunningham's games, newest first as the backend sends them (the answer lists them oldest first). The fixture's free throws are the same every game, so these vary
# them; FGM and FG2M are the fixture's own (FG2M = FGM - FG3M in every row).
FTA = [8, 4, 7, 6, 9, 3, 6, 5, 10, 7, 6]
FTM = [7, 3, 5, 6, 8, 2, 4, 5, 9, 6, 5]
FGM = [12, 10, 11, 9, 13, 10, 8, 11, 11, 10, 11]
FG2M = [9, 8, 8, 7, 10, 8, 6, 8, 8, 8, 8]


def logs_with_dabble() -> FixtureTransport:
    body = load("game-logs-cade-cunningham.json")
    body["game_logs"] = [
        {**row, "FTA": fta, "FTM": ftm} for row, fta, ftm in zip(body["game_logs"], FTA, FTM, strict=True)
    ]
    body["posted_line"] = {
        "game_id": "0022600012",
        "game_date": "2026-09-24",
        "matchup": "DET vs CHA",
        "lines": {m: {"value": line, "provider": "dabble"} for m, (line, _, _) in DABBLE.items()},
        "provider_lines": {"dabble": {m: line for m, (line, _, _) in DABBLE.items()}},
        "line_prices": {"dabble": {m: {"over": o, "under": u} for m, (_, o, u) in DABBLE.items()}},
        "book_lines": {},
    }
    return FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})


@pytest.mark.parametrize(
    ("market", "values", "over_line", "quote"),
    [
        ("FTA", FTA, "5/11", "  Dabble 6.5: Over -128, Under +102."),
        ("FTM", FTM, "5/11", "  Dabble 5.5: Over -110, Under -116."),
        ("FGM", FGM, "6/11", "  Dabble 10.5: Over +105, Under -137."),
        ("FG2M", FG2M, "9/11", "  Dabble 7.5: Over -122, Under -106."),
    ],
)
async def test_game_logs_count_each_game_over_the_dabble_line(call, market, values, over_line, quote):
    result = await call("query_game_logs", {**PLAYER, "market": market}, via=logs_with_dabble())
    data, text = result.structured_content, text_of(result)
    line, over, under = DABBLE[market]
    assert data["markets"][0] == market
    assert [g[market] for g in data["games"]] == values[::-1]
    assert (data["line"]["source"], data["line"]["value"], data["line"]["provider"]) == (
        "posted_line",
        line,
        "Dabble",
    )
    assert data["line"]["prices"]["providers"] == [
        {"provider": "Dabble", "line": line, "over": over, "under": under}
    ]
    assert data["display"]["over_line"] == over_line
    lines = text.splitlines()
    at = next(n for n, t in enumerate(lines) if t.startswith(f"{market} posted prices"))
    assert lines[at + 1] == quote
    assert missing_from_text(data, text) == []
