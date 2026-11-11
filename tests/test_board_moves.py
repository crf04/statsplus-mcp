"""get_board's line history (crf04/statsplus#491, crf04/statsplus-mcp#281): `moves: true` with a `market` asks the
board with `moves=true`, as crf04/statsplus-backend#788 documents it: sportsbooks only, each book cell's opening and
previous values, and each book's pulled lines.

The body is `board-2026-01-15-pts.json` with the fields #788 adds (`with_moves`). The ET day of 2026-01-15 starts
at 05:00 UTC; the clock is 00:00 UTC on the 16th.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.results import MAX_RESULT_CHARS
from test_board import BOOKS, CURSOR, closing, full_slate, names

pytestmark = pytest.mark.anyio

DAY = "2026-01-15"
NOW = datetime(2026, 1, 16, 0, 0, tzinfo=UTC)
MOVES_SOURCES = ["betmgm", "betrivers", "draftkings", "fanatics", "fanduel", "williamhill_us"]


def value(line: float, over: int | None, under: int | None) -> dict[str, Any]:
    return {"line": line, "over": over, "under": under}


def opened(v: dict[str, Any], seen_at: str) -> dict[str, Any]:
    return {**v, "seen_at": seen_at}


def moved(open_: dict[str, Any], previous: dict[str, Any], changed_at: str) -> dict[str, Any]:
    return {"open": open_, "previous": {**previous, "changed_at": changed_at}, "unchanged": False}


def still(open_: dict[str, Any]) -> dict[str, Any]:
    return {"open": open_, "previous": None, "unchanged": True}


# Each player's `moves`, as #788 keys them: one per book in his `book_lines.books`, never a provider.
MOVES = {
    "Stephen Curry": {"draftkings": still(opened(value(29.5, -115, -105), "2026-01-15T03:00:00Z"))},
    "LeBron James": {},
    "Jayson Tatum": {
        "draftkings": moved(
            opened(value(27.5, -110, -110), "2026-01-15T03:00:00Z"),
            value(28.5, -115, -105),
            "2026-01-15T23:57:00Z",
        ),
        # Moved and moved back: the open is the current value, the previous is the line in between.
        "fanduel": moved(
            opened(value(28.5, -105, -115), "2026-01-15T03:00:00Z"),
            value(29.5, -110, -110),
            "2026-01-15T23:54:00Z",
        ),
    },
    "Jordan Walsh": {
        "draftkings": still(opened(value(6.5, -110, -110), "2026-01-15T15:00:00Z")),
        # First posted after the day began, and only the Over price moved since.
        "fanduel": moved(
            opened(value(6.5, -110, -106), "2026-01-15T14:00:00Z"),
            value(6.5, -110, -106),
            "2026-01-15T23:48:00Z",
        ),
    },
    "Jalen Brunson": {},
}
PULLED = {
    "draftkings": [
        {
            "game_id": "0022500602",
            "player_id": 1630573,
            "name": "Sam Hauser",
            "team": "BOS",
            "line": 9.5,
            "over": -120,
            "under": 100,
            "seen_at": "2026-01-15T15:00:00Z",
        }
    ],
    "fanduel": [
        {
            "game_id": "0022500602",
            "player_id": 1628404,
            "name": "Josh Hart",
            "team": "NYK",
            "line": 5.5,
            "over": -115,
            "under": -105,
            "seen_at": "2026-01-15T02:30:00Z",
        }
    ],
}


def with_moves(body: dict[str, Any], moves: dict[str, Any] = MOVES, pulled: dict[str, Any] = PULLED) -> dict:
    """The body as #788 answers `moves=true`: `moves` on every row, `moves_sources` and `pulled` on the board."""

    body = copy.deepcopy(body)
    for game in body["games"]:
        for player in game["players"]:
            player["moves"] = copy.deepcopy(moves[player["name"]])
    return body | {"moves_sources": MOVES_SOURCES, "pulled": copy.deepcopy(pulled)}


def moves_api(plain: dict[str, Any], moving: dict[str, Any] | None) -> FixtureTransport:
    """`/games/board` with `moves=true` answered by `moving` (None: the backend before #788, whose parameter allowlist
    refuses `moves` with its 400), and without it by `plain`."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("moves") != "true":
            return httpx.Response(200, json=plain)
        if moving is None:
            error = {
                "code": "invalid_input",
                "message": "Unknown parameter.",
                "details": {"parameters": ["moves"]},
            }
            return httpx.Response(400, json={"error": error})
        return httpx.Response(200, json=moving)

    return FixtureTransport({"/games/board": handle})


def board_params(transport: FixtureTransport) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/board"]


def text_of(result) -> str:
    return result.content[0].text


def lines_of(result) -> list[str]:
    return strip_opening(text_of(result)).splitlines()


@pytest.fixture
def board(call):
    async def run(arguments: dict[str, Any], via: FixtureTransport | None = None, **options: Any):
        body = load("board-2026-01-15-pts.json")
        transport = via or moves_api(body, with_moves(body))
        return await call(
            "get_board", {"date": DAY, **arguments}, via=transport, clock=NOW.timestamp, **options
        )

    return run


SOURCES = (
    "Sources (status, age): PrizePicks stale-served, 20 min old; Dabble fresh, 2 min old; DraftKings fresh, 3 min "
    "old; FanDuel fresh, 6 min old."
)
LEGEND = (
    "Each cell: line over/under; — = no line, or no price on that side; a line alone = no per-pick price; ≠ "
    "before a name = sources post different lines."
)
COVERAGE = (
    "Line history covers the sportsbooks DraftKings, FanDuel, BetMGM, Caesars, BetRivers and Fanatics; the DFS "
    "and prediction-market sources have none yet."
)
MOVES_LEGEND = (
    "(opened LINE O/U, stored TIME; was LINE O/U until TIME) after a sportsbook cell = its value at 00:00 ET, or "
    "its first value if posted later, with when that value was stored, then the value before the current one "
    "with when the current one replaced it. Times are ET. A cell from a sportsbook with line history and no such "
    "note has not changed today."
)
HEAD = "| player | team | PrizePicks | Dabble | DraftKings | FanDuel |"
RULE = "|---|---|---|---|---|---|"
TATUM = (
    "| ≠ Jayson Tatum (Questionable) | BOS | 28.5 | 27.5 -122/-104 | 27.5 -128/+100 (opened 27.5 -110/-110, stored "
    "10:00 PM Jan 14; was 28.5 -115/-105 until 6:57 PM) | 28.5 -105/-115 (opened 28.5 -105/-115, stored 10:00 PM "
    "Jan 14; was 29.5 -110/-110 until 6:54 PM) |"
)
WALSH = (
    "| Jordan Walsh | BOS | — | — | 6.5 -110/-110 | 6.5 -114/-106 (opened 6.5 -110/-106, stored 9:00 AM; was 6.5 "
    "-110/-106 until 6:48 PM) |"
)
PULLED_LINES = [
    "",
    "Pulled today: lines a sportsbook posted earlier today and no longer posts, each with its last value and when "
    "that value was stored (when the book pulled it is not recorded).",
    "DraftKings: Sam Hauser (BOS, BOS @ NYK) 9.5 -120/+100, stored 10:00 AM.",
    "FanDuel: Josh Hart (NYK, BOS @ NYK) 5.5 -115/-105, stored 9:30 PM Jan 14.",
]


async def test_moves_prints_each_changed_book_cells_open_and_previous_and_the_books_pulled_lines(board):
    body = load("board-2026-01-15-pts.json")
    transport = moves_api(body, with_moves(body))
    result = await board({"market": "PTS", "moves": True}, via=transport)

    assert not result.is_error, text_of(result)
    lines = lines_of(result)
    assert lines[: next(i for i, line in enumerate(lines) if line.startswith("Shown: ")) + 1] == [
        "PTS board for 2026-01-15: 5 players in 2 games. Prices are American odds as posted.",
        SOURCES,
        LEGEND,
        COVERAGE,
        MOVES_LEGEND,
        "",
        "## GSW @ LAL (6:30 PM ET; live, closing lines)",
        HEAD,
        RULE,
        "| Stephen Curry | GSW | — | 29.5 -122/-104 | 29.5 -115/-105 | — |",
        "| LeBron James | LAL | — | 24.5 -115/-111 | — | — |",
        "",
        "## BOS @ NYK (7:30 PM ET)",
        HEAD,
        RULE,
        TATUM,
        WALSH,
        "| Jalen Brunson (Out) | NYK | 26.5 | 26.5 -120/-106 | — | — |",
        *PULLED_LINES,
        "",
        "Shown: 5 of 5 players (players 1-5). Omitted: 0 players. ≠ on 1 of the 5 shown. Last page: no cursor.",
    ]
    assert board_params(transport) == [{"date": DAY, "market": "PTS", "moves": "true"}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_structured_content_carries_the_same_moves_and_pulled_values(board):
    result = await board({"market": "PTS", "moves": True})

    data = result.structured_content
    assert data["moves"] == {
        "sources": ["DraftKings", "FanDuel", "BetMGM", "Caesars", "BetRivers", "Fanatics"],
        "fields": [
            "source",
            "open_line",
            "open_over",
            "open_under",
            "open_stored",
            "previous_line",
            "previous_over",
            "previous_under",
            "changed",
        ],
        "rows": [
            {
                "game": "BOS @ NYK",
                "player": "Jayson Tatum",
                "team": "BOS",
                "cells": [
                    ["DraftKings", 27.5, -110, -110, "10:00 PM Jan 14", 28.5, -115, -105, "6:57 PM"],
                    ["FanDuel", 28.5, -105, -115, "10:00 PM Jan 14", 29.5, -110, -110, "6:54 PM"],
                ],
            },
            {
                "game": "BOS @ NYK",
                "player": "Jordan Walsh",
                "team": "BOS",
                "cells": [["FanDuel", 6.5, -110, -106, "9:00 AM", 6.5, -110, -106, "6:48 PM"]],
            },
        ],
    }
    assert data["pulled"] == [
        {
            "source": "DraftKings",
            "game": "BOS @ NYK",
            "player": "Sam Hauser",
            "team": "BOS",
            "line": 9.5,
            "over_price": -120,
            "under_price": 100,
            "stored": "10:00 AM",
        },
        {
            "source": "FanDuel",
            "game": "BOS @ NYK",
            "player": "Josh Hart",
            "team": "NYK",
            "line": 5.5,
            "over_price": -115,
            "under_price": -105,
            "stored": "9:30 PM Jan 14",
        },
    ]


async def test_without_moves_the_answer_and_request_are_the_boards_own(board, call):
    from test_board import board_api

    plain = await call(
        "get_board",
        {"date": DAY, "market": "PTS"},
        via=board_api({"PTS": load("board-2026-01-15-pts.json")}),
        clock=NOW.timestamp,
    )
    transport = moves_api(load("board-2026-01-15-pts.json"), None)
    flag_off = await board({"market": "PTS", "moves": False}, via=transport)

    assert text_of(flag_off) == text_of(plain)
    assert flag_off.structured_content == plain.structured_content
    assert board_params(transport) == [{"date": DAY, "market": "PTS"}]


async def test_a_backend_that_refuses_moves_says_line_history_is_not_available(board):
    transport = moves_api(load("board-2026-01-15-pts.json"), None)
    result = await board({"market": "PTS", "moves": True}, via=transport)

    assert not result.is_error
    assert lines_of(result) == [
        "Line history is not available from CourtAI yet: no opening, previous or pulled lines for the PTS board "
        "on 2026-01-15. Call get_board without `moves` for the current lines."
    ]
    assert "moves" not in result.structured_content and "pulled" not in result.structured_content


async def test_a_backend_that_ignores_moves_says_line_history_is_not_available(board):
    body = load("board-2026-01-15-pts.json")
    result = await board({"market": "PTS", "moves": True}, via=moves_api(body, body))

    assert lines_of(result)[0].startswith("Line history is not available from CourtAI yet")
    assert not any(line.startswith("| ") for line in lines_of(result))


async def test_one_games_market_with_moves_reads_that_game_with_moves(board):
    body = load("board-2026-01-15-pts.json")
    transport = moves_api(body, with_moves(body))
    result = await board({"market": "PTS", "game": "Celtics at Knicks", "moves": True}, via=transport)

    assert not result.is_error, text_of(result)
    assert board_params(transport) == [
        {"date": DAY},
        {"date": DAY, "market": "PTS", "game": "0022500602", "moves": "true"},
    ]
    assert TATUM in lines_of(result)


@pytest.mark.parametrize(
    "arguments",
    [{}, {"game": "BOS @ NYK"}, {"team": "BOS"}],
    ids=["index", "one game", "team"],
)
async def test_moves_without_a_market_says_it_needs_one_without_reading_the_board(board, arguments):
    transport = moves_api(load("board-2026-01-15-pts.json"), None)
    result = await board({**arguments, "moves": True}, via=transport)

    assert result.is_error
    assert text_of(result) == (
        "`moves` needs `market`: line history is read one market at a time. Call get_board with `market` (and "
        "`game` for one game) and `moves: true`."
    )
    assert board_params(transport) == []


async def test_a_cell_with_no_history_reported_says_so_and_is_not_called_unchanged(board):
    body = load("board-2026-01-15-pts.json")
    moves = copy.deepcopy(MOVES)
    moves["Jordan Walsh"]["draftkings"] = None
    del moves["Jordan Walsh"]["fanduel"]
    result = await board({"market": "PTS", "moves": True}, via=moves_api(body, with_moves(body, moves)))

    assert (
        "| Jordan Walsh | BOS | — | — | 6.5 -110/-110 (no history reported) | 6.5 -114/-106 (no history reported) |"
        in (lines_of(result))
    )
    walsh = next(r for r in result.structured_content["moves"]["rows"] if r["player"] == "Jordan Walsh")
    assert walsh == {
        "game": "BOS @ NYK",
        "player": "Jordan Walsh",
        "team": "BOS",
        "cells": [],
        "unreported": ["DraftKings", "FanDuel"],
    }


async def test_a_book_outside_moves_sources_gets_no_note_and_is_not_in_the_coverage(board):
    body = load("board-2026-01-15-pts.json")
    moving = with_moves(body) | {
        "moves_sources": ["draftkings"],
        "pulled": {"draftkings": PULLED["draftkings"]},
    }
    for game in moving["games"]:
        for player in game["players"]:
            player["moves"].pop("fanduel", None)
    result = await board({"market": "PTS", "moves": True}, via=moves_api(body, moving))

    lines = lines_of(result)
    assert (
        "Line history covers the sportsbook DraftKings; the DFS and prediction-market sources have none yet."
    ) in lines
    assert (
        "| ≠ Jayson Tatum (Questionable) | BOS | 28.5 | 27.5 -122/-104 | 27.5 -128/+100 (opened 27.5 -110/-110, "
        "stored 10:00 PM Jan 14; was 28.5 -115/-105 until 6:57 PM) | 28.5 -105/-115 |"
    ) in lines
    assert "| Jordan Walsh | BOS | — | — | 6.5 -110/-110 | 6.5 -114/-106 |" in lines


async def test_with_no_book_history_served_the_board_says_no_source_has_line_history(board):
    body = load("board-2026-01-15-pts.json")
    moving = with_moves(body, {name: {} for name in MOVES}, {}) | {"moves_sources": []}
    result = await board({"market": "PTS", "moves": True}, via=moves_api(body, moving))

    lines = lines_of(result)
    assert (
        "Line history: no source on this board has any (CourtAI keeps it for sportsbooks only, and serves none "
        "here); the DFS and prediction-market sources have none yet."
    ) in lines
    assert MOVES_LEGEND not in lines
    assert not any(line.startswith("Pulled today") for line in lines)
    assert "| Jordan Walsh | BOS | — | — | 6.5 -110/-110 | 6.5 -114/-106 |" in lines


async def test_nothing_pulled_says_so(board):
    body = load("board-2026-01-15-pts.json")
    result = await board({"market": "PTS", "moves": True}, via=moves_api(body, with_moves(body, pulled={})))

    assert "Pulled today: no sportsbook with line history pulled a PTS line on this board." in lines_of(
        result
    )
    assert result.structured_content["pulled"] == []


async def test_no_vig_and_moves_together_print_the_percents_then_the_note(board):
    result = await board({"market": "PTS", "moves": True, "no_vig": True})

    assert (
        "| Jordan Walsh | BOS | — | — | 6.5 -110/-110 (50.0%/50.0%) | 6.5 -114/-106 (50.9%/49.1%) (opened 6.5 "
        "-110/-106, stored 9:00 AM; was 6.5 -110/-106 until 6:48 PM) |"
    ) in lines_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_answer_reports_posts_and_times_and_never_reads_a_move(board):
    from statsplus_mcp.tools import board as board_tool

    result = await board({"market": "PTS", "moves": True})
    words = ("\n".join(lines_of(result)) + board_tool.DESCRIPTION).lower()
    for banned in ("sharp", "steam", "signal", "moving toward", "favor", "favour"):
        assert banned not in words


# --- paging ------------------------------------------------------------------


def slate_with_moves() -> dict[str, Any]:
    """The 150-player slate with every book cell moved today, and 30 lines pulled per book: the largest page."""

    body = full_slate()
    for game in body["games"]:
        for player in game["players"]:
            player["moves"] = {
                book: moved(
                    opened(value(99.5, -105, -125), "2026-10-29T03:00:00Z"),
                    value(100.5, -115, -105),
                    "2026-10-29T22:59:00Z",
                )
                for book in BOOKS
            }
    pulled = {
        book: [
            {
                "game_id": body["games"][n % 10]["game_id"],
                "player_id": 1_700_000 + n,
                "name": f"Pulled Player {n:03d}",
                "team": "BOS",
                "line": 20.5,
                "over": -110,
                "under": -110,
                "seen_at": "2026-10-29T16:00:00Z",
            }
            for n in range(30)
        ]
        for book in BOOKS
    }
    return body | {"moves_sources": sorted(BOOKS), "pulled": pulled}


async def test_the_cursor_carries_moves_and_every_page_stays_under_the_result_cap(call):
    body = slate_with_moves()
    transport = moves_api(full_slate(), body)
    cache = SharedCache(clock=NOW.timestamp)
    arguments: dict[str, Any] = {"date": "2026-10-29", "market": "PTS", "moves": True, "no_vig": True}
    seen: list[str] = []
    pages: list[list[str]] = []
    sizes = []
    while True:
        result = await call("get_board", arguments, via=transport, cache=cache, clock=NOW.timestamp)
        assert not result.is_error, text_of(result)
        sizes.append(len(text_of(result)) + len(json.dumps(result.structured_content)))
        assert missing_from_text(result.structured_content, text_of(result)) == []
        assert len(result.structured_content["moves"]["rows"]) == len(names(result))
        seen += names(result)
        pages.append(names(result))
        found = CURSOR.search(closing(result))
        if found is None:
            break
        arguments = {"cursor": found.group(1), "no_vig": True}

    assert seen == [f"Player {n:03d}" for n in range(1, 151)]
    assert [len(page) for page in pages] == [40, 40, 40, 30]
    assert all(size < MAX_RESULT_CHARS for size in sizes), sizes
    assert board_params(transport) == [{"date": "2026-10-29", "market": "PTS", "moves": "true"}]


async def test_a_cursor_without_moves_is_unchanged_and_refuses_moves(call):
    transport = moves_api(full_slate(), slate_with_moves())
    first = await call(
        "get_board", {"date": "2026-10-29", "market": "PTS"}, via=transport, clock=NOW.timestamp
    )
    cursor = CURSOR.search(closing(first)).group(1)
    assert json.loads(_b64(cursor))[0] == 4 and len(json.loads(_b64(cursor))) == 9

    refused = await call("get_board", {"cursor": cursor, "moves": True}, via=transport, clock=NOW.timestamp)
    assert refused.is_error
    assert text_of(refused) == (
        "This cursor pages the PTS board for 2026-10-29 without line history; call get_board again with "
        "`moves: true` and no cursor to start over."
    )


def _b64(cursor: str) -> bytes:
    import base64

    return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))


async def test_a_cursor_with_moves_and_an_explicit_moves_false_still_pages_moves(call):
    transport = moves_api(full_slate(), slate_with_moves())
    first = await call(
        "get_board",
        {"date": "2026-10-29", "market": "PTS", "moves": True},
        via=transport,
        clock=NOW.timestamp,
    )
    cursor = CURSOR.search(closing(first)).group(1)
    second = await call("get_board", {"cursor": cursor, "moves": False}, via=transport, clock=NOW.timestamp)

    assert not second.is_error, text_of(second)
    assert "moves" in second.structured_content
    assert any(re.search(r"\(opened 99\.5 -105/-125", line) for line in lines_of(second))


def pulled_entries(body: dict[str, Any], count: int) -> dict[str, list[dict[str, Any]]]:
    return {
        book: [
            {
                "game_id": body["games"][n % 10]["game_id"],
                "player_id": 1_700_000 + n,
                "name": f"Pulled Player {n:03d}",
                "team": "BOS",
                "line": 20.5,
                "over": -110,
                "under": -110,
                "seen_at": "2026-10-29T16:00:00Z",
            }
            for n in range(count)
        ]
        for book in BOOKS
    }


LEFT_OUT = (
    "Left out to keep this answer under its size limit: {n} more pulled lines; call get_board with `team` and one "
    "sportsbook in `sources`, with `moves: true`, for that book's pulled lines for one team."
)


async def test_pulled_lines_past_the_size_budget_are_counted_and_named_to_read_by_team_and_book(call):
    body = slate_with_moves()
    body["pulled"] = pulled_entries(body, 50)
    result = await call(
        "get_board",
        {"date": "2026-10-29", "market": "PTS", "moves": True, "no_vig": True},
        via=moves_api(full_slate(), body),
        clock=NOW.timestamp,
    )

    assert not result.is_error, text_of(result)
    assert len(text_of(result)) + len(json.dumps(result.structured_content)) < MAX_RESULT_CHARS
    # 127 lines fit the budget: DraftKings's 50 and FanDuel's 50, then BetMGM's first 27, in the backend's order.
    assert [(e["source"], e["player"]) for e in result.structured_content["pulled"]] == [
        *((book, f"Pulled Player {n:03d}") for book in ("DraftKings", "FanDuel") for n in range(50)),
        *(("BetMGM", f"Pulled Player {n:03d}") for n in range(27)),
    ]
    assert result.structured_content["pulled_left_out"] == 173
    assert LEFT_OUT.format(n=173) in lines_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_pulled_lines_within_the_budget_leave_none_out(board):
    result = await board({"market": "PTS", "moves": True})

    assert "pulled_left_out" not in result.structured_content
    assert not any(line.startswith("Left out") for line in lines_of(result))


async def test_pulled_lines_past_the_budget_on_a_board_without_rows_are_counted_too(call):
    body = slate_with_moves()
    for game in body["games"]:
        game["players"] = []
    body["pulled"] = pulled_entries(body, 50)
    result = await call(
        "get_board",
        {"date": "2026-10-29", "market": "PTS", "moves": True},
        via=moves_api(full_slate(), body),
        clock=NOW.timestamp,
    )

    assert result.structured_content["pulled_left_out"] == 173
    assert len(result.structured_content["pulled"]) == 127
    assert LEFT_OUT.format(n=173) in lines_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_left_out_advice_sends_team_and_one_book_with_moves(board):
    body = load("board-2026-01-15-pts.json")
    transport = moves_api(body, with_moves(body))
    result = await board(
        {"market": "PTS", "team": "BOS", "sources": ["DraftKings"], "moves": True}, via=transport
    )

    assert not result.is_error, text_of(result)
    assert board_params(transport) == [
        {"date": DAY, "market": "PTS", "team": "BOS", "sources": "draftkings", "moves": "true"}
    ]
