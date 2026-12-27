"""Provider and sportsbook lines with their prices (crf04/statsplus#265), shared by get_matchup and
query_game_logs.

A price is a posted fact: American odds as the provider or book states them, shown with its source. This
module never turns one into a probability, a value or an edge, and never compares it with a score.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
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
    "prophetx": "ProphetX",
    "pinnacle": "Pinnacle",
    "hardrockbet": "Hard Rock",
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
# A provider line the backend labels as not that provider's line for the player (crf04/statsplus#495): it never
# counts as a source disagreeing with the others. `line-only` (Dabble, PrizePicks) is still the provider's line.
NOT_MAIN_LINE = ("alternate", "unpriced")


def _number(value: Any) -> float | None:
    """`value` as a finite line of at least 0, else None."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _price(value: Any) -> int | None:
    """An integer American price (never 0), else None: a missing side."""

    return value if isinstance(value, int) and not isinstance(value, bool) and value != 0 else None


def line_text(value: float) -> str:
    """The line exactly as posted or counted: 27.5, 27 (never 27.0). `:g` would print 26.999999 as 27."""

    return repr(float(value)).removesuffix(".0")


def price_text(price: int) -> str:
    """An American price with its sign: -112, +105 (the repo writes a minus as an ASCII hyphen)."""

    return f"{price:+d}"


def provider_entries(
    lines: Any, line_prices: Any, market: str, line_labels: Any = None
) -> list[dict[str, Any]]:
    """Every provider's posted line for `market`, PrizePicks first, as `{provider, line, over, under}` with
    the provider's display name. `over` and `under` are null when the provider states no per-pick price
    (PrizePicks always) or one side only. A line `line_labels` marks `alternate` or `unpriced` also carries
    that `label`."""

    if not isinstance(lines, dict):
        return []
    prices = line_prices if isinstance(line_prices, dict) else {}
    labels = line_labels if isinstance(line_labels, dict) else {}
    order = list(PROVIDER_NAMES)
    found = []
    for key in sorted(lines, key=lambda k: (order.index(k) if k in order else len(order), str(k))):
        markets = lines[key]
        line = _number(markets.get(market)) if isinstance(markets, dict) else None
        if line is None or not isinstance(key, str):
            continue
        priced = (prices.get(key) or {}).get(market) if isinstance(prices.get(key), dict) else None
        priced = priced if isinstance(priced, dict) else {}
        label = labels.get(key).get(market) if isinstance(labels.get(key), dict) else None
        found.append(
            {
                "provider": PROVIDER_NAMES.get(key, key),
                "line": line,
                "over": _price(priced.get("over")),
                "under": _price(priced.get("under")),
            }
            | ({"label": label} if label in NOT_MAIN_LINE else {})
        )
    return found


def read_ago(updated_at: Any, now: datetime) -> str | None:
    """How long ago a quote was updated, in whole minutes under an hour, else whole hours; None when
    `updated_at` is not a UTC-offset ISO time."""

    try:
        at = datetime.fromisoformat(str(updated_at))
    except ValueError:
        return None
    if at.tzinfo is None:
        return None
    minutes = max(0, int((now - at).total_seconds() // 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h"


def book_entries(book_lines: Any, market: str, now: datetime) -> dict[str, Any] | None:
    """The sportsbooks' lines for `market` as `{as_of, closing, books: [{book, line, over, under, best_over,
    best_under}]}` in the backend's order (line ascending, then book), or None when no book has one. A book
    the backend marks `stale` (crf04/statsplus#496) adds `stale` and `read_ago` and is never best."""

    entry = book_lines.get(market) if isinstance(book_lines, dict) else None
    if not isinstance(entry, dict) or not isinstance(entry.get("books"), list):
        return None
    books = []
    for book in entry["books"]:
        line = _number(book.get("line")) if isinstance(book, dict) else None
        if line is None or not isinstance(book.get("book"), str):
            continue
        stale = book.get("stale") is True
        books.append(
            {
                "book": BOOK_NAMES.get(book["book"], book["book"]),
                "line": line,
                "over": _price(book.get("over")),
                "under": _price(book.get("under")),
                "best_over": book.get("best_over") is True and not stale,
                "best_under": book.get("best_under") is True and not stale,
            }
            | ({"stale": True, "read_ago": read_ago(book.get("updated_at"), now)} if stale else {})
        )
    if not books:
        return None
    as_of = entry.get("as_of")
    return {
        "as_of": as_of if isinstance(as_of, str) and as_of else None,
        "closing": entry.get("closing") is True,
        "books": books,
    }


def quotes_market(book_lines: Any, market: str) -> bool:
    """Whether any sportsbook has a line for `market`: `book_entries` with no age to state."""

    return book_entries(book_lines, market, datetime.now(UTC)) is not None


def stale_text(entry: dict[str, Any]) -> str:
    """`stale, read 19 h ago` for a book the backend marks stale."""

    return (
        f"stale, read {entry['read_ago']} ago" if entry["read_ago"] else "stale, read at an unreported time"
    )


def _sides(over: int | None, under: int | None, tags: list[str]) -> str:
    over_text = f"Over {price_text(over)}" if over is not None else "no Over price"
    under_text = f"Under {price_text(under)}" if under is not None else "no Under price"
    return f"{over_text}, {under_text}" + (f" ({', '.join(tags)})" if tags else "")


def provider_text(entry: dict[str, Any]) -> str:
    head = f"{entry['provider']} {line_text(entry['line'])}"
    if entry["over"] is None and entry["under"] is None:
        return f"{head}: no per-pick price"
    return f"{head}: {_sides(entry['over'], entry['under'], [])}"


def book_text(entry: dict[str, Any]) -> str:
    head = f"{entry['book']} {line_text(entry['line'])}"
    stale = [stale_text(entry)] if entry.get("stale") else []
    if entry["over"] is None and entry["under"] is None:
        return f"{head}: no price" + (f" ({stale[0]})" if stale else "")
    best = [w for w, flag in (("best Over", entry["best_over"]), ("best Under", entry["best_under"])) if flag]
    return f"{head}: {_sides(entry['over'], entry['under'], best + stale)}"


def price_header(subject: str, providers: list[dict[str, Any]], books: dict[str, Any] | None) -> str:
    """The line that opens one market's prices: who is listed, and the sportsbooks' `as_of` (or that they
    are closing lines), so the entries below carry only their own line and prices."""

    parts = []
    if providers:
        parts.append("providers")
    if books:
        kind = "sportsbook closing lines" if books["closing"] else "sportsbooks"
        parts.append(f"{kind} as of {books['as_of']}" if books["as_of"] else kind)
        if all(b.get("stale") for b in books["books"]):
            parts[-1] += "; every sportsbook quote is stale, so none is tagged best"
    return f"{subject} ({', then '.join(parts)}):"


def price_lines(providers: list[dict[str, Any]], books: dict[str, Any] | None) -> list[str]:
    """The indented text lines for one market's provider and sportsbook entries, in list order."""

    return [f"  {provider_text(p)}." for p in providers] + [
        f"  {book_text(b)}." for b in (books or {}).get("books", [])
    ]
