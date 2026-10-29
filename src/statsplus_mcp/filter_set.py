"""A Log Workspace Filter Set, in the web app's own parameter names, as `query_game_logs` args
(crf04/statsplus#382).

The Report Builder's game-log picker is the web app's filter panel, so it hands over what statsplus-frontend
`src/filterPanel/useFilterPanel.js` `buildParams` writes, plus the chart's `line_type` and `line`. This is
the inverse of `game_logs._plan` for those parameters, so the Card is the one an assistant's call with
these args would draw:

- `rank_filter[]` holds the backend's positions (1 = allows the most); `vs` ranks run 1-30 with 30 = allows
  the most. statsplus-frontend `src/opponentFilters.js` `rankRangeOf` and `mirrorRankRange` translate.
- A `sheet:` token (every Play type, and the Defense Sheet shot rows) is sent as its `row`; any other token
  as its readable `filter` label.
- A column or market goes by its MCP spelling: `FG3M` is `3PM` and `USG_PCT` is `USG%`.

A filter with no game-log equivalent (the playtype rating range, `PLAYTYPE_RTG`) or a value the web app would
not write is refused, naming the field. The args are then checked as the tool checks its own.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from typing import Any

from statsplus_mcp.tools.game_logs import (
    MARKET_COLUMNS,
    MAX_LAST_N,
    MAX_LINE,
    MAX_MINUTES,
    OPEN_MAX,
    STAT_COLUMNS,
)
from statsplus_mcp.vocabulary import FILTER_BY_TOKEN, RANK_TEAMS, parse_sheet_reference
from statsplus_mcp.web_app import SELF_FILTER_PREFIX, market_of

# Longer than any rank the web app writes ("-5", "21,30"); int() refuses a string of over 4,300 digits.
MAX_RANK_CHARS = 20


class Unconvertible(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def _text(field: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Unconvertible(field, f"{field} must be text, got {value!r}.")
    return value.strip()


def _number(field: str, value: Any, limit: int) -> int | float:
    """A finite number within `limit` either side of 0. An integer's size is checked before float(), which
    overflows on a huge one; a string of digits too long for a float reads as infinite."""

    refused = Unconvertible(field, f"{field} must be a number from -{limit} to {limit}, got {value!r}.")
    if isinstance(value, bool) or (isinstance(value, int) and abs(value) > limit):
        raise refused
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise refused from None
    if not math.isfinite(number) or abs(number) > limit:
        raise refused
    return int(number) if number.is_integer() else number


def _whole(field: str, value: Any, limit: int) -> int:
    number = _number(field, value, limit)
    if not isinstance(number, int):
        raise Unconvertible(field, f"{field} must be a whole number, got {value!r}.")
    return number


def _pair(field: str, value: Any, parse: Callable[[str, Any], Any]) -> list[Any]:
    parts = value.split(",") if isinstance(value, str) else []
    if len(parts) != 2:
        raise Unconvertible(field, f"{field} must be 'low,high', got {value!r}.")
    return [parse(field, part) for part in parts]


def _minutes(field: str, value: Any) -> list[int]:
    return _pair(field, value, lambda field, part: _whole(field, part, MAX_MINUTES))


def _location(field: str, value: Any) -> str | None:
    locations = {"Home": "home", "Away": "away", "Both": None}
    if not isinstance(value, str) or value not in locations:
        raise Unconvertible(field, f"{field} must be Home, Away or Both, got {value!r}.")
    return locations[value]


def _market(field: str, value: Any) -> str:
    market = market_of(_text(field, value))
    if market not in MARKET_COLUMNS:
        raise Unconvertible(field, f"{field} {value!r} is not a market a game-log Card can chart.")
    return market


def _names(field: str, value: Any) -> list[str]:
    if not isinstance(value, list):
        raise Unconvertible(field, f"{field} must be a list of names, got {value!r}.")
    return [_text(field, name) for name in value]


# Each web parameter -> the query_game_logs argument it sets and how its value is read; None leaves it out.
SCALARS: dict[str, tuple[str, Callable[[str, Any], Any]]] = {
    "player_name": ("player", _text),
    "line_type": ("market", _market),
    "line": ("line", lambda field, value: _number(field, value, MAX_LINE)),
    "season_filter": ("season", _text),
    "game_filter": ("last_n", lambda field, value: _whole(field, value, MAX_LAST_N)),
    "date_filter": ("from_date", _text),
    "date_to": ("to_date", _text),
    "minutes_filter": ("minutes", _minutes),
    "location_filter": ("location", _location),
    "opponent_tricode": ("opponent", _text),
    "players_on[]": ("with", _names),
    "players_off[]": ("without", _names),
}
# The web app's filters a game-log Card cannot draw.
REFUSED = {
    "playstyle_RTG_min": "The playtype rating range has no game-log equivalent, so a Card cannot use it.",
    "playstyle_RTG_max": "The playtype rating range has no game-log equivalent, so a Card cannot use it.",
}
TEAMS, RANKS = "teams_against[]", "rank_filter[]"
# A backend column -> the stat that names it; the aliases come last in STAT_COLUMNS, so FG3M is 3PM.
STAT_OF_COLUMN = {column: stat for stat, column in STAT_COLUMNS.items()}
_SIGNED = re.compile(r"[+-]?\d+")
_RANGE = re.compile(r"(\d+),(\d+)")


def _positions(rank: Any) -> tuple[int, int]:
    """A `rank_filter[]` entry's positions within 1-30, as the web app reads it (`parseRank`, `rankRangeOf`)."""

    text = re.sub(r"\s+", "", str(rank)) if isinstance(rank, int | str) and not isinstance(rank, bool) else ""
    if len(text) > MAX_RANK_CHARS:
        raise Unconvertible(RANKS, f"{RANKS} entry {rank!r} is not a rank the web app writes.")
    if _SIGNED.fullmatch(text) and (n := int(text)) != 0:
        return (1, min(n, RANK_TEAMS)) if n > 0 else (max(1, RANK_TEAMS + n + 1), RANK_TEAMS)
    if (
        (match := _RANGE.fullmatch(text))
        and 1 <= int(match[1]) <= int(match[2])
        and int(match[1]) <= RANK_TEAMS
    ):
        return int(match[1]), min(int(match[2]), RANK_TEAMS)
    raise Unconvertible(RANKS, f"{RANKS} entry {rank!r} is not a rank the web app writes.")


def mirror(rank: Any) -> list[int]:
    """`mirrorRankRange`: positions (1 = allows the most) as ranks on the 1-30 scale (30 = allows the most)."""

    low, high = _positions(rank)
    return [RANK_TEAMS + 1 - high, RANK_TEAMS + 1 - low]


def _opponent(token: Any) -> dict[str, str]:
    if isinstance(token, str) and parse_sheet_reference(token) is not None:
        return {"row": token}
    if isinstance(token, str) and (found := FILTER_BY_TOKEN.get(token)) is not None:
        return {"filter": found.label}
    raise Unconvertible(TEAMS, f"{TEAMS} {token!r} is not an opponent filter a game-log Card can use.")


def _vs(teams: Any, ranks: Any) -> list[dict[str, Any]]:
    teams = [] if _empty(teams) else teams
    ranks = [] if _empty(ranks) else ranks
    if not isinstance(teams, list) or not isinstance(ranks, list) or len(teams) != len(ranks):
        raise Unconvertible(RANKS, f"{TEAMS} and {RANKS} must be lists of the same length.")
    return [{**_opponent(token), "ranks": mirror(rank)} for token, rank in zip(teams, ranks, strict=True)]


def _stat(key: str, value: Any) -> dict[str, Any]:
    stat = STAT_OF_COLUMN.get(key[len(SELF_FILTER_PREFIX) : -1]) if key.endswith("]") else None
    if stat is None:
        raise Unconvertible(key, f"{key} is not a stat a game-log Card can filter on.")
    low, high = _pair(key, value, lambda field, part: _number(field, part, OPEN_MAX))
    return {"stat": stat, "min": low, "max": high}


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def query_game_logs_args(filter_set: Mapping[str, Any]) -> dict[str, Any]:
    """The `query_game_logs` args for a Filter Set, or `Unconvertible` naming the first field that has none."""

    args: dict[str, Any] = {}
    stats: list[dict[str, Any]] = []
    for key, value in filter_set.items():
        if key in REFUSED:
            if not _empty(value):
                raise Unconvertible(key, REFUSED[key])
        elif _empty(value) or key in (TEAMS, RANKS):
            continue
        elif key in SCALARS:
            name, read = SCALARS[key]
            if (converted := read(key, value)) is not None:
                args[name] = converted
        elif key.startswith(SELF_FILTER_PREFIX):
            stats.append(_stat(key, value))
        else:
            raise Unconvertible(key, f"{key} is not a Filter Set parameter.")
    if vs := _vs(filter_set.get(TEAMS), filter_set.get(RANKS)):
        args["vs"] = vs
    if stats:
        args["stats"] = stats
    return args
