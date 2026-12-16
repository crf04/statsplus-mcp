"""Sportsbook lines in the five markets BestBook adds (crf04/statsplus#544): FGM, STL, BLK, STKS and TOV
reach get_board, get_matchup and query_game_logs through the same `book_lines` reading as PTS."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import httpx
import pytest

from fixture_api import (
    MIXED_CLOSING_LINES,
    POSTED_LINE,
    FixtureTransport,
    game_logs_with_closing,
    load,
    strip_opening,
)

pytestmark = pytest.mark.anyio

DATE = "2026-10-29"
NOW = datetime(2026, 10, 29, 23, 0, tzinfo=UTC)


def text_of(result) -> str:
    return result.content[0].text


def book(key: str, line: float, over: int, under: int, **flags) -> dict:
    return {
        "book": key,
        "line": line,
        "over": over,
        "under": under,
        "updated_at": "2026-10-29T22:58:00Z",
        **flags,
    }


STL_BOARD = {
    "date": DATE,
    "season": "2026-27",
    "games": [
        {
            "game_id": "0022600123",
            "label": "GSW @ LAL",
            "tip": "2026-10-30T02:00:00Z",
            "status": "scheduled",
            "players": [
                {
                    "player_id": 201939,
                    "name": "Stephen Curry",
                    "team": "GSW",
                    "injury_status": None,
                    "lines": {"underdog": 1.5},
                    "line_prices": {"underdog": {"over": 120, "under": -150}},
                    "book_lines": {
                        "as_of": "2026-10-29T22:58:00Z",
                        "closing": False,
                        "books": [
                            book("draftkings", 1.5, 135, -175),
                            book("fanduel", 0.5, -250, 190),
                        ],
                    },
                },
                {
                    "player_id": 1629029,
                    "name": "Luka Dončić",
                    "team": "LAL",
                    "injury_status": None,
                    "lines": {},
                    "line_prices": {},
                    "book_lines": {
                        "as_of": "2026-10-29T22:58:00Z",
                        "closing": False,
                        "books": [book("draftkings", 1.5, -110, -120)],
                    },
                },
            ],
        }
    ],
    "sources": [
        {"source": "underdog", "kind": "provider", "status": "fresh", "retrieved_at": "2026-10-29T22:48:00Z"},
        {
            "source": "draftkings",
            "kind": "sportsbook",
            "status": "fresh",
            "retrieved_at": "2026-10-29T22:58:00Z",
        },
        {
            "source": "fanduel",
            "kind": "sportsbook",
            "status": "fresh",
            "retrieved_at": "2026-10-29T22:59:00Z",
        },
    ],
    "players_total": 2,
}


async def test_get_board_for_stl_shows_each_books_line_and_prices(call):
    transport = FixtureTransport({"/games/board": lambda request: httpx.Response(200, json=STL_BOARD)})
    result = await call("get_board", {"date": DATE, "market": "STL"}, via=transport, clock=NOW.timestamp)

    lines = strip_opening(text_of(result)).splitlines()
    table = lines[lines.index("## GSW @ LAL (10:00 PM ET)") :][:5]
    assert table == [
        "## GSW @ LAL (10:00 PM ET)",
        "| player | team | Underdog | DraftKings | FanDuel |",
        "|---|---|---|---|---|",
        "| ≠ Stephen Curry | GSW | 1.5 +120/-150 | 1.5 +135/-175 | 0.5 -250/+190 |",
        "| Luka Dončić | LAL | — | 1.5 -110/-120 | — |",
    ]
    assert [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/board"] == [
        {"date": DATE, "market": "STL"}
    ]


GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER = {"player": "Cade Cunningham"}
STL_BOOK_LINES = {
    "as_of": "2026-04-10T21:04:11Z",
    "closing": False,
    "books": [
        {
            "book": "draftkings",
            "line": 1.5,
            "over": 140,
            "under": -185,
            "best_over": True,
            "best_under": False,
        },
        {"book": "fanduel", "line": 1.5, "over": 125, "under": -160, "best_over": False, "best_under": True},
    ],
}


def matchup_with_stl_books() -> FixtureTransport:
    matchup = load("matchup-injuries-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["book_lines"]["STL"] = deepcopy(STL_BOOK_LINES)
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    return transport


async def test_get_matchup_lists_stl_book_lines_with_prices(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_with_stl_books())
    data, lines = result.structured_content, text_of(result).splitlines()

    stl = next(m for m in data["posted_lines"] if m["market"] == "STL")
    assert stl == {
        "market": "STL",
        "books_as_of": "2026-04-10T21:04:11Z",
        "books_closing": False,
        "providers": [],
        "books": [
            {
                "book": "DraftKings",
                "line": 1.5,
                "over": 140,
                "under": -185,
                "best_over": True,
                "best_under": False,
            },
            {
                "book": "FanDuel",
                "line": 1.5,
                "over": 125,
                "under": -160,
                "best_over": False,
                "best_under": True,
            },
        ],
    }
    at = lines.index("STL posted lines, American odds as posted (sportsbooks as of 2026-04-10T21:04:11Z):")
    assert lines[at + 1 : at + 3] == [
        "  DraftKings 1.5: Over +140, Under -185 (best Over).",
        "  FanDuel 1.5: Over +125, Under -160 (best Under).",
    ]


async def test_game_logs_charting_stl_give_the_posted_lines_stl_book_prices(call):
    posted = {
        **POSTED_LINE,
        "lines": {"STL": {"value": 1.5, "provider": "draftkings"}},
        "provider_lines": {},
        "line_prices": {},
        "book_lines": {"STL": deepcopy(STL_BOOK_LINES)},
    }
    result = await call(
        "query_game_logs",
        {**PLAYER, "market": "STL"},
        via=game_logs_with_closing(MIXED_CLOSING_LINES, posted_line=posted),
    )
    assert result.structured_content["line"]["prices"]["books"] == [
        {
            "book": "DraftKings",
            "line": 1.5,
            "over": 140,
            "under": -185,
            "best_over": True,
            "best_under": False,
        },
        {"book": "FanDuel", "line": 1.5, "over": 125, "under": -160, "best_over": False, "best_under": True},
    ]
