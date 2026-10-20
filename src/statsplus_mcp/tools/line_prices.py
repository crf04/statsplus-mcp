"""Provider and sportsbook lines with their prices (crf04/statsplus#265), shared by get_matchup and
query_game_logs.

A price is a posted fact: American odds as the provider or book states them, shown with its source. This
module never turns one into a probability, a value or an edge, and never compares it with a score.
"""

from __future__ import annotations

import math
from typing import Any

# The Odds API bookmaker keys on a row's `closing_line.book` (crf04/statsplus#216) and on `book_lines`, as
# shown to the user. A key not listed is shown as received.
BOOK_NAMES = {
    "draftkings": "DraftKings",
    "fanduel": "FanDuel",
    "betmgm": "BetMGM",
    "williamhill_us": "Caesars",
    "betrivers": "BetRivers",
    "fanatics": "Fanatics",
}
# Posted-line providers (crf04/statsplus#238), as the backend's pool names them.
PROVIDER_NAMES = {
    "prizepicks": "PrizePicks",
    "underdog": "Underdog",
    "dabble": "Dabble",
    "polymarket": "Polymarket",
    "kalshi": "Kalshi",
    "novig": "Novig",
}
NO_PRICES = "the backend sent no provider prices or sportsbook lines"


def _number(value: Any) -> float | None:
    """`value` as a finite line of at least 0, else None."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _price(value: Any) -> int | None:
    """An integer American price (never 0), else None: a missing side."""

    return value if isinstance(value, int) and not isinstance(value, bool) and value != 0 else None


def line_text(value: float) -> str:
    """The line as posted: 27.5, 27 (never 27.0)."""

    return repr(float(value)).removesuffix(".0")


def price_text(price: int) -> str:
    """An American price with its sign: -112, +105 (the repo writes a minus as an ASCII hyphen)."""

    return f"{price:+d}"


def provider_entries(lines: Any, line_prices: Any, market: str) -> list[dict[str, Any]]:
    """Every provider's posted line for `market`, PrizePicks first, as `{provider, line, over, under}` with
    the provider's display name. `over` and `under` are null when the provider states no per-pick price
    (PrizePicks always) or one side only."""

    if not isinstance(lines, dict):
        return []
    prices = line_prices if isinstance(line_prices, dict) else {}
    order = list(PROVIDER_NAMES)
    found = []
    for key in sorted(lines, key=lambda k: (order.index(k) if k in order else len(order), str(k))):
        markets = lines[key]
        line = _number(markets.get(market)) if isinstance(markets, dict) else None
        if line is None or not isinstance(key, str):
            continue
        priced = (prices.get(key) or {}).get(market) if isinstance(prices.get(key), dict) else None
        priced = priced if isinstance(priced, dict) else {}
        found.append(
            {
                "provider": PROVIDER_NAMES.get(key, key),
                "line": line,
                "over": _price(priced.get("over")),
                "under": _price(priced.get("under")),
            }
        )
    return found


def book_entries(book_lines: Any, market: str) -> dict[str, Any] | None:
    """The sportsbooks' lines for `market` as `{as_of, closing, books: [{book, line, over, under, best_over,
    best_under}]}` in the backend's order (line ascending, then book), or None when no book has one."""

    entry = book_lines.get(market) if isinstance(book_lines, dict) else None
    if not isinstance(entry, dict) or not isinstance(entry.get("books"), list):
        return None
    books = []
    for book in entry["books"]:
        line = _number(book.get("line")) if isinstance(book, dict) else None
        if line is None or not isinstance(book.get("book"), str):
            continue
        books.append(
            {
                "book": BOOK_NAMES.get(book["book"], book["book"]),
                "line": line,
                "over": _price(book.get("over")),
                "under": _price(book.get("under")),
                "best_over": book.get("best_over") is True,
                "best_under": book.get("best_under") is True,
            }
        )
    if not books:
        return None
    as_of = entry.get("as_of")
    return {
        "as_of": as_of if isinstance(as_of, str) and as_of else None,
        "closing": entry.get("closing") is True,
        "books": books,
    }


def _sides(over: int | None, under: int | None, best_over: bool = False, best_under: bool = False) -> str:
    over_text = f"Over {price_text(over)}" if over is not None else "no Over price"
    under_text = f"Under {price_text(under)}" if under is not None else "no Under price"
    best = [w for w, flag in (("best Over", best_over), ("best Under", best_under)) if flag]
    return f"{over_text}, {under_text}" + (f" ({', '.join(best)})" if best else "")


def provider_text(entry: dict[str, Any]) -> str:
    head = f"{entry['provider']} {line_text(entry['line'])}"
    if entry["over"] is None and entry["under"] is None:
        return f"{head}: no per-pick price"
    return f"{head}: {_sides(entry['over'], entry['under'])}"


def book_text(entry: dict[str, Any]) -> str:
    head = f"{entry['book']} {line_text(entry['line'])}"
    if entry["over"] is None and entry["under"] is None:
        return f"{head}: no price"
    return f"{head}: {_sides(entry['over'], entry['under'], entry['best_over'], entry['best_under'])}"


def price_header(subject: str, providers: list[dict[str, Any]], books: dict[str, Any] | None) -> str:
    """The line that opens one market's prices: who is listed, and the sportsbooks' `as_of` (or that they
    are closing lines), so the entries below carry only their own line and prices."""

    parts = []
    if providers:
        parts.append("providers")
    if books:
        kind = "sportsbook closing lines" if books["closing"] else "sportsbooks"
        parts.append(f"{kind} as of {books['as_of']}" if books["as_of"] else kind)
    return f"{subject} ({', then '.join(parts)}):"


def price_lines(providers: list[dict[str, Any]], books: dict[str, Any] | None) -> list[str]:
    """The indented text lines for one market's provider and sportsbook entries, in list order."""

    return [f"  {provider_text(p)}." for p in providers] + [
        f"  {book_text(b)}." for b in (books or {}).get("books", [])
    ]
