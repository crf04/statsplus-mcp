"""The web app's URL vocabulary: the Log Workspace link a game-log answer or a Saved Filter Set opens.

Mirrors statsplus-frontend `src/filterUtils.js`: `filterSetToSearchParams` writes the Filter Set, then
`withLineType` and `withLine` add the two view parameters a shared link carries (crf04/statsplus#285).
Neither view parameter is ever part of a Filter Set.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus

WEB_APP = "https://courtai.app"

# The web app's canonical order (`filterSetToSearchParams`): these scalars, then each repeated parameter
# in turn, then the `self_filters[...]` keys sorted. A parameter outside it is dropped. `date_to` follows
# `date_filter` (crf04/statsplus-frontend#265).
SCALAR_ORDER = (
    "player_name",
    "season_filter",
    "minutes_filter",
    "date_filter",
    "date_to",
    "location_filter",
    "game_filter",
    "opponent_tricode",
    "playstyle_RTG_min",
    "playstyle_RTG_max",
)
REPEATED_ORDER = ("players_on[]", "players_off[]", "teams_against[]", "rank_filter[]")
SELF_FILTER_PREFIX = "self_filters["

# `lineTypeOptions`: the stats the Log Workspace can chart. A `line_type` outside it opens on PTS.
LINE_TYPES = (
    "None", "PTS", "FD_PTS", "PRA", "PA", "RA", "PR", "AST", "REB", "FTM", "FTA", "STL", "BLK", "STKS",
    "FG3M", "FG3A", "FG2M", "FG2A", "FGM", "FGA", "TOV",
)  # fmt: skip
DEFAULT_LINE_TYPE = "PTS"
# An MCP `market` whose web code differs from its own name; every other market is its own code.
_LINE_TYPE_ALIASES = {"3PM": "FG3M"}
# `LINE_PATTERN` in filterUtils.js: a line the URL can carry, above 0.
_LINE_PATTERN = re.compile(r"^\d{1,3}(\.\d{1,2})?$")


def line_type(market: str) -> str | None:
    """The web app's `line_type` for an MCP market, or None when the Log Workspace cannot chart it."""

    code = _LINE_TYPE_ALIASES.get(market, market)
    return code if code in LINE_TYPES else None


def market_of(line_type: str) -> str:
    """The MCP `market` spelling of a web `line_type` code (`FG3M` is `3PM`), whether or not it is a market."""

    return {code: market for market, code in _LINE_TYPE_ALIASES.items()}.get(line_type, line_type)


def link_line(value: float) -> str | None:
    """A line as the link carries it, written as the web app shows it (`24.50` is `24.5`, `30.0` is
    `30`), or None when `parseLine` would refuse it."""

    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text if float(text) == value and _LINE_PATTERN.match(text) and value > 0 else None


def _encode(text: str) -> str:
    """One query component as the web app's `URLSearchParams` writes it: a space is `+`, `*-._` stay and
    every other byte, `~` included, is percent-encoded in upper-case hex."""

    return quote_plus(text, safe="*").replace("~", "%7E")


def _join(pairs: list[tuple[str, str]]) -> str:
    return "&".join(f"{_encode(key)}={_encode(value)}" for key, value in pairs)


def _canonical_pairs(params: list[tuple[str, str]]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for name in SCALAR_ORDER:
        values = [value for key, value in params if key == name]
        if values:
            pairs.append((name, values[-1]))  # a scalar is `set`: the last value wins
    for name in REPEATED_ORDER:
        pairs += [(name, value) for key, value in params if key == name]
    own = {key: value for key, value in params if key.startswith(SELF_FILTER_PREFIX)}
    return pairs + sorted(own.items())


def canonical_query_string(params: list[tuple[str, str]]) -> str:
    """The Filter Set's query string, as the web app writes it for the same parameters."""

    return _join(_canonical_pairs(params))


def log_workspace_url(
    filter_params: list[tuple[str, str]], *, line_type: str | None = None, line: float | None = None
) -> str:
    """The Log Workspace link for a Filter Set, charting `line_type` over `line`.

    With no `line_type` the link carries neither view parameter: a line without its stat would be drawn
    on PTS. PTS itself is the default and omitted, and a line `link_line` refuses is left out, so the web
    app draws its own default line."""

    pairs = _canonical_pairs(filter_params)
    if line_type is not None:
        if line_type != DEFAULT_LINE_TYPE:
            pairs.append(("line_type", line_type))
        if line is not None and (text := link_line(line)) is not None:
            pairs.append(("line", text))
    return f"{WEB_APP}/?{_join(pairs)}"
