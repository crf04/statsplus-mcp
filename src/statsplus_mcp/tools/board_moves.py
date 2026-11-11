"""get_board's line history behind `moves: true` (crf04/statsplus#491): sportsbooks only, as crf04/statsplus-backend#788
serves it.

Each row's `moves` gives, per sportsbook cell, its opening value today (in force at 00:00 ET, or its first value if
posted later, with when that value was stored), and the value before its current one with when the current one
replaced it. The board's `moves_sources` names the sources with history and `pulled` each book's lines posted today
and no longer posted, with when the last value was stored: a pull itself is not stored. This reports what was posted
and when; it never reads a move as a direction, a signal or a side.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from statsplus_mcp.tools.line_prices import BOOK_NAMES, line_text, price_text

EASTERN = ZoneInfo("America/New_York")
NEEDS_MARKET = (
    "`moves` needs `market`: line history is read one market at a time. Call get_board with `market` (and `game` "
    "for one game) and `moves: true`."
)
LEGEND = (
    "(opened LINE O/U, stored TIME; was LINE O/U until TIME) after a sportsbook cell = its value at 00:00 ET, or its "
    "first value if posted later, with when that value was stored, then the value before the current one with when "
    "the current one replaced it. Times are ET. A cell from a sportsbook with line history and no such note has not "
    "changed today."
)
PULLED_HEAD = (
    "Pulled today: lines a sportsbook posted earlier today and no longer posts, each with its last value and when "
    "that value was stored (when the book pulled it is not recorded)."
)
UNREPORTED = "(no history reported)"
# Room the pulled list may fill on a page, text and structured data together: the backend sets no limit on it,
# and 40 rows with every book cell moved and no-vig on take 79,955 characters of the 150,000 cap, so a page
# measures at most about 110,200 however many lines are pulled. A line past it is counted and named to read with
# `team` and one book in `sources`: a book pulls at most one line per player in a market, so that read lists at most
# one team's players.
PULLED_BUDGET = 30_000
# structuredContent.moves names its cell fields once, as `no_vig` does: positional cells keep a full page small.
FIELDS = [
    "source",
    "open_line",
    "open_over",
    "open_under",
    "open_stored",
    "previous_line",
    "previous_over",
    "previous_under",
    "changed",
]


@dataclass(frozen=True)
class History:
    """The board's line history: the sources that have it (backend keys) and the slate date its times are told
    against."""

    sources: frozenset[str]
    day: str


def history(body: dict[str, Any], day: str) -> History | None:
    """The body's line history, or None from a backend that sent none."""

    sources = body.get("moves_sources")
    if not isinstance(sources, list):
        return None
    return History(frozenset(s for s in sources if isinstance(s, str)), day)


def unavailable_text(market: str, day: str) -> str:
    return (
        f"Line history is not available from CourtAI yet: no opening, previous or pulled lines for the {market} "
        f"board on {day}. Call get_board without `moves` for the current lines."
    )


def coverage(found: History) -> str:
    names = [name for key, name in BOOK_NAMES.items() if key in found.sources]
    names += sorted(key for key in found.sources if key not in BOOK_NAMES)
    if not names:
        return (
            "Line history: no source on this board has any (CourtAI keeps it for sportsbooks only, and serves none "
            "here); the DFS and prediction-market sources have none yet."
        )
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return (
        f"Line history covers the sportsbook{'s' if len(names) > 1 else ''} {listed}; the DFS and "
        "prediction-market sources have none yet."
    )


def legend(found: History) -> list[str]:
    return [coverage(found), *([LEGEND] if found.sources else [])]


def notes(found: History, moves: Any, books: frozenset[str]) -> dict[str, str]:
    """Each shown sportsbook column's note, by display name: its open and previous values when it changed today, or
    that no history was reported for it. A column with no note never changed; a source without history has none."""

    moves = moves if isinstance(moves, dict) else {}
    found_notes = {}
    for key in found.sources:
        name = BOOK_NAMES.get(key, key)
        if name not in books:
            continue
        cell = _cell(moves.get(key), found.day)
        if cell is None:
            found_notes[name] = UNREPORTED
        elif cell:
            open_line, open_over, open_under, stored, line, over, under, changed = cell
            found_notes[name] = (
                f"(opened {_value_text(open_line, open_over, open_under)}, stored {stored}; was "
                f"{_value_text(line, over, under)} until {changed})"
            )
    return found_notes


def row_data(
    found: History, moves: Any, books: frozenset[str], game: str, player: str, team: str
) -> dict[str, Any] | None:
    """A row's changed cells as `FIELDS`, in book order, and the books with no history reported; None when every
    cell with history is unchanged."""

    moves = moves if isinstance(moves, dict) else {}
    cells, unreported = [], []
    for key, name in _books(found):
        if name not in books:
            continue
        cell = _cell(moves.get(key), found.day)
        if cell is None:
            unreported.append(name)
        elif cell:
            cells.append([name, *cell])
    if not cells and not unreported:
        return None
    row = {"game": game, "player": player, "team": team, "cells": cells}
    return row | ({"unreported": unreported} if unreported else {})


def moves_data(found: History, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"sources": [name for _, name in _books(found)], "fields": FIELDS, "rows": rows}


def pulled(found: History, body: dict[str, Any], market: str) -> tuple[list[str], list[dict[str, Any]], int]:
    """The pulled lines' text and data, per book in book order, each entry in the backend's order, up to
    `PULLED_BUDGET`, and how many lines past it were left out."""

    if not found.sources:
        return [], [], 0
    labels = {str(g.get("game_id")): str(g.get("label")) for g in body.get("games") or []}
    by_book = body.get("pulled") if isinstance(body.get("pulled"), dict) else {}
    data: list[dict[str, Any]] = []
    lines = ["", PULLED_HEAD]
    size, left_out = 0, 0
    for key, name in _books(found):
        entries = [
            e for e in by_book.get(key) or [] if isinstance(e, dict) and _number(e.get("line")) is not None
        ]
        texts = []
        for entry in entries:
            game = labels.get(str(entry.get("game_id")))
            stored = _when(entry.get("seen_at"), found.day)
            item = {
                "source": name,
                **({"game": game} if game else {}),
                "player": str(entry.get("name")),
                "team": str(entry.get("team")),
                "line": float(entry["line"]),
                "over_price": _price(entry.get("over")),
                "under_price": _price(entry.get("under")),
                "stored": stored,
            }
            where = f"{item['team']}, {game}" if game else item["team"]
            text = (
                f"{item['player']} ({where}) "
                f"{_value_text(item['line'], item['over_price'], item['under_price'])}, stored {stored}"
            )
            size += len(text) + len(json.dumps(item)) + 4
            if size > PULLED_BUDGET:
                left_out += 1
                continue
            data.append(item)
            texts.append(text)
        if texts:
            lines.append(f"{name}: {'; '.join(texts)}.")
    if not data:
        return (
            [
                "",
                f"Pulled today: no sportsbook with line history pulled a {market} line on this board.",
            ],
            [],
            0,
        )
    if left_out:
        lines.append(
            f"Left out to keep this answer under its size limit: {left_out} more pulled lines; call get_board with "
            "`team` and one sportsbook in `sources`, with `moves: true`, for that book's pulled lines for one team."
        )
    return lines, data, left_out


def _books(found: History) -> list[tuple[str, str]]:
    known = [(key, name) for key, name in BOOK_NAMES.items() if key in found.sources]
    return known + [(key, key) for key in sorted(found.sources) if key not in BOOK_NAMES]


def _cell(moves: Any, day: str) -> list[Any] | None:
    """A cell's open and previous values with their times, [] when it never changed today, None without history."""

    if not isinstance(moves, dict) or not isinstance(moves.get("open"), dict):
        return None
    previous = moves.get("previous")
    if not isinstance(previous, dict):
        return []
    opening = moves["open"]
    open_line, line = _number(opening.get("line")), _number(previous.get("line"))
    if open_line is None or line is None:
        return None
    return [
        open_line,
        _price(opening.get("over")),
        _price(opening.get("under")),
        _when(opening.get("seen_at"), day),
        line,
        _price(previous.get("over")),
        _price(previous.get("under")),
        _when(previous.get("changed_at"), day),
    ]


def _value_text(line: float, over: int | None, under: int | None) -> str:
    if over is None and under is None:
        return line_text(line)
    return f"{line_text(line)} {_side(over)}/{_side(under)}"


def _side(price: int | None) -> str:
    return "—" if price is None else price_text(price)


def _when(value: Any, day: str) -> str:
    """A stored time in US Eastern: '6:57 PM' on the slate date, '10:00 PM Jan 14' on another."""

    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return "time not reported"
    if at.tzinfo is None:
        return "time not reported"
    local = at.astimezone(EASTERN)
    clock = local.strftime("%-I:%M %p")
    return clock if local.date().isoformat() == day else f"{clock} {local.strftime('%b')} {local.day}"


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _price(value: Any) -> int | None:
    return value if type(value) is int else None
