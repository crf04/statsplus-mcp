"""A Backtest body read the way the web app's Target record reads it (crf04/statsplus#154).

Display arithmetic over backend values, ported line for line from statsplus-frontend
`src/targets/statValues.js` (`lineStat`, `gameStat`, `seasonStat`, `aggregateEvidence`) and
`src/targets/TargetRecord.js` (`recordGames`, `aggregateColumn` and the summary strip's hit rate), so
the tool text, the card and the web app's Targets page state the same numbers:

- a game's margin in a column is its value minus the player's own season value;
- a column's mean difference is the raw mean of those margins for box and combo columns; for /36
  columns, the production over what his season rate expects at the game's minutes, divided by the
  minutes, x 36; for % columns, the makes over what his season rate expects at the game's attempts,
  divided by the attempts, x 100;
- its relative difference is that excess over the expected production, as a percent;
- its hit rate is the share of player-games whose margin is > 0.

Used by `get_targets` (each saved Target's Backtest) and `backtest_draft_target` (one Draft's).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from statsplus_mcp.vocabulary import share_text

BOX_FIELDS = {
    "PTS": "points",
    "REB": "rebounds",
    "AST": "assists",
    "3PM": "threes_made",
    "3PA": "threes_attempted",
    "FGM": "field_goals_made",
    "FGA": "field_goals_attempted",
    "FTM": "free_throws_made",
    "FTA": "free_throws_attempted",
    "STL": "steals",
    "BLK": "blocks",
    "TOV": "turnovers",
    "OREB": "offensive_rebounds",
    "DREB": "defensive_rebounds",
    "PF": "fouls",
    "MIN": "minutes",
}
COMBINATIONS = {
    "PA": ("PTS", "AST"),
    "PR": ("PTS", "REB"),
    "RA": ("REB", "AST"),
    "PRA": ("PTS", "REB", "AST"),
    "SB": ("STL", "BLK"),
}
TWO_POINTERS = {"FG2A": ("FGA", "3PA"), "FG2M": ("FGM", "3PM")}
_RatioParts = Callable[[dict[str, Any]], tuple[Any, Any, float]]
EFFICIENCY: dict[str, _RatioParts] = {
    "FG%": lambda line: (line.get("field_goals_made"), line.get("field_goals_attempted"), 100),
    "3P%": lambda line: (line.get("threes_made"), line.get("threes_attempted"), 100),
    "TS%": lambda line: (
        line.get("points"),
        2 * (_num(line.get("field_goals_attempted")) + 0.44 * _num(line.get("free_throws_attempted"))),
        100,
    ),
    "PTS/FGA": lambda line: (line.get("points"), line.get("field_goals_attempted"), 1),
}
# The result `_meta` key the cards read the per-game record from: card-only, never in the text or
# `structuredContent` (crf04/statsplus#154).
META_KEY = "courtai/record"
HIT_RATE = "hit rate = the share of player-games above his own season average"
RECORD_LINE = (
    "The per-game record (each player-game's value and margin) is drawn on the card, not listed here: use "
    "query_game_logs for a player's game rows."
)


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _num(value: Any) -> float:
    return float(value) if _finite(value) else math.nan


def _js_sum(values: Any) -> float:
    """Left-to-right addition, as JavaScript's `reduce` does: Python 3.12+'s `sum` of floats is
    compensated, and can differ from the web's total in the last bit."""

    total = 0.0
    for value in values:
        total += value
    return total


def _ratio(numerator: Any, denominator: Any, multiplier: float = 1) -> float | None:
    if _finite(numerator) and _finite(denominator) and denominator > 0:
        return numerator / denominator * multiplier
    return None


def line_stat(line: dict[str, Any] | None, key: str) -> float | None:
    if not line:
        return None
    if key.endswith("/36"):
        return _ratio(line_stat(line, key[:-3]), line.get("minutes"), 36)
    if key in EFFICIENCY:
        return _ratio(*EFFICIENCY[key](line))
    if key in COMBINATIONS:
        values = [line_stat(line, part) for part in COMBINATIONS[key]]
        return _js_sum(values) if all(_finite(v) for v in values) else None
    if key in TWO_POINTERS:
        total, threes = (line_stat(line, part) for part in TWO_POINTERS[key])
        return total - threes if _finite(total) and _finite(threes) else None  # type: ignore[operator]
    value = line.get(BOX_FIELDS.get(key, ""))
    return value if _finite(value) else None


def game_stat(game: dict[str, Any], key: str) -> float | None:
    """`statValues.gameStat`: the complete box line when the game carries one, else the backend's `stats`."""

    if game.get("line"):
        return line_stat(game["line"], key)
    value = (game.get("stats") or {}).get(key)
    return value if _finite(value) else None


def season_stat(player: dict[str, Any], key: str) -> float | None:
    """`statValues.seasonStat`: from the season totals when present, else the backend's `season_averages`."""

    totals = player.get("season_totals")
    if not totals:
        value = (player.get("season_averages") or {}).get(key)
        return value if _finite(value) else None
    value = line_stat(totals, key)
    if key.endswith("/36") or key in EFFICIENCY:
        return value
    return _ratio(value, player.get("season_games"))


@dataclass(frozen=True)
class _Evidence:
    weighted: bool
    excess: float
    expected: float
    weight: float
    multiplier: float = 1


def _evidence(game: dict[str, Any], player: dict[str, Any], key: str) -> _Evidence | None:
    """`statValues.aggregateEvidence`: one player-game's contribution to a column's aggregate."""

    line, totals = game.get("line"), player.get("season_totals")
    if key.endswith("/36"):
        if not line or not totals:
            return None
        production = key[:-3]
        actual, season = line_stat(line, production), line_stat(totals, production)
        game_minutes, season_minutes = line.get("minutes"), totals.get("minutes")
        if not all(_finite(v) for v in (actual, season, game_minutes, season_minutes)):
            return None
        if game_minutes <= 0 or season_minutes <= 0:
            return None
        expected = season / season_minutes * game_minutes  # type: ignore[operator]
        if not _finite(expected):
            return None
        return _Evidence(True, actual - expected, expected, game_minutes, 36)  # type: ignore[operator]
    if key in EFFICIENCY:
        if not line or not totals:
            return None
        numerator, denominator, multiplier = EFFICIENCY[key](line)
        season_numerator, season_denominator, _ = EFFICIENCY[key](totals)
        if not all(_finite(v) for v in (numerator, denominator, season_numerator, season_denominator)):
            return None
        if denominator <= 0 or season_denominator <= 0:
            return None
        expected = season_numerator / season_denominator * denominator
        excess = numerator - expected
        if not (_finite(expected) and _finite(excess)):
            return None
        return _Evidence(True, excess, expected, denominator, multiplier)
    actual, expected = game_stat(game, key), season_stat(player, key)
    if _finite(actual) and _finite(expected):
        return _Evidence(False, actual - expected, expected, 1)  # type: ignore[operator]
    return None


@dataclass(frozen=True)
class Row:
    """One player-game of the record: `TargetRecord.recordGames`."""

    player: dict[str, Any]
    game: dict[str, Any]
    margins: dict[str, float | None]


def record_rows(body: dict[str, Any], columns: list[str]) -> list[Row]:
    """Every player-game, oldest first (a stable sort, as the web's), with its margin in each column."""

    rows = []
    for player in body.get("players") or []:
        for game in player.get("games") or []:
            margins: dict[str, float | None] = {}
            for column in columns:
                value, average = game_stat(game, column), season_stat(player, column)
                margins[column] = value - average if _finite(value) and _finite(average) else None  # type: ignore[operator]
            rows.append(Row(player, game, margins))
    return sorted(rows, key=lambda row: str(row.game.get("game_date") or ""))


@dataclass(frozen=True)
class Aggregate:
    difference: float | None
    relative: float | None
    count: int


def aggregate(rows: list[Row], column: str) -> Aggregate:
    """`TargetRecord.aggregateColumn`."""

    evidence = [e for row in rows if (e := _evidence(row.game, row.player, column)) is not None]
    if not evidence:
        return Aggregate(None, None, 0)
    excess = _js_sum(e.excess for e in evidence)
    expected = _js_sum(e.expected for e in evidence)
    first = evidence[0]
    if first.weighted:
        weight = _js_sum(e.weight for e in evidence)
        difference = excess / weight * first.multiplier if weight else math.nan
    else:
        difference = excess / len(evidence)
    relative = None if expected == 0 else excess / expected * 100
    return Aggregate(
        difference if _finite(difference) else None,
        relative if relative is None or _finite(relative) else None,
        len(evidence),
    )


def signed(value: float | None) -> str | None:
    """The web's one-decimal signed figure: +1.0, -0.3, 0.0 (never -0.0).

    JavaScript's `toFixed(1)` rounds the float's exact value half away from zero, so 1.25 -> 1.3
    where Python's `round` gives 1.2; `Decimal(value)` is that exact value.
    """

    if not _finite(value):
        return None
    display = Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)  # type: ignore[arg-type]
    if display == 0:
        return "0.0"
    return f"{'+' if display > 0 else ''}{display}"


def signed_percent(value: float | None) -> str | None:
    """`TargetRecord.formatAggregatePercent`: +12.3%, -4%, 0% (a whole value drops its .0)."""

    text = signed(value)
    return None if text is None else f"{text.removesuffix('.0')}%"


def hit_share(rows: list[Row], column: str) -> float | None:
    """The summary strip's hit rate: the share of player-games with a margin whose margin is > 0."""

    margins = [m for row in rows if (m := row.margins[column]) is not None]
    return sum(m > 0 for m in margins) / len(margins) if margins else None


def change_of(column: str) -> str:
    """What kind of change a column's difference is, in the units the web's summary strip labels it
    (`TargetRecord.unitFor`: `PTS/game`, `PTS/36`, `pp`, `PTS/FGA`)."""

    if column.endswith("/36"):
        return "per-36"
    if column == "PTS/FGA":
        return "per-shot"
    if column in EFFICIENCY:
        return "percentage-point"
    return "raw"


def baseline_of(column: str) -> str:
    """What a column's difference is measured against, and how its games are weighted (`aggregate`)."""

    if column.endswith("/36"):
        return f"his own season {column[:-3]} per 36 minutes, weighted by minutes"
    if column == "PTS/FGA":
        return "his own season PTS/FGA, weighted by FGA"
    if column == "TS%":
        return "his own season TS%, weighted by true shooting attempts"
    if column in EFFICIENCY:
        return f"his own season {column}, weighted by attempts"
    return f"his own season {column} a game"


def column_summary(rows: list[Row], column: str) -> dict[str, Any]:
    """One summary-strip tile: mean and relative difference, and hit rate."""

    result = aggregate(rows, column)
    return {
        "column": column,
        "change": change_of(column),
        "baseline": baseline_of(column),
        "mean_difference": signed(result.difference),
        "relative_difference": signed_percent(result.relative),
        "hit_rate": share_text(hit_share(rows, column)),
    }


def summary_text(c: dict[str, Any]) -> str:
    """One `column_summary` in words, every value it carries. The hit rate stands on its own: a column
    whose aggregate can use no game (legacy rows without a box line) still has its margins' hit rate."""

    details = [f"{c['relative_difference']} vs that baseline"] if c["relative_difference"] else []
    if c["hit_rate"]:
        details.append(f"hit rate {c['hit_rate']}")
    head = (
        f"{c['column']} {c['change']} change: no games to compare with {c['baseline']}"
        if c["mean_difference"] is None
        else f"{c['column']} {c['change']} change {c['mean_difference']} vs {c['baseline']}"
    )
    return head + (f" ({'; '.join(details)})" if details else "")


def one_decimal(value: float | None) -> str | None:
    """`toFixed(1)` without a sign, as the web's record shows a value: 34.0, 21.5."""

    if not _finite(value):
        return None
    return str(Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))  # type: ignore[arg-type]


def minutes_sample(rows: list[Row]) -> dict[str, Any]:
    """One player's minutes in his Backtest games, read as the web's MIN column reads them (`gameStat`,
    `seasonStat`): the total (the /36 aggregate's weight), a game, and his own season minutes a game.
    A game without minutes leaves the sample's minutes unreported rather than short."""

    minutes = [game_stat(row.game, "MIN") for row in rows]
    season = season_stat(rows[0].player, "MIN") if rows else None
    known = bool(minutes) and all(_finite(m) for m in minutes)
    total = _js_sum(minutes) if known else None
    return {
        "total": one_decimal(total),
        "per_game": one_decimal(total / len(minutes)) if total is not None else None,
        "season_per_game": one_decimal(season),
    }


def shown_columns(
    body: dict[str, Any], requested: list[str] | None = None, graded_by: str | None = None
) -> tuple[list[str], str | None]:
    """The record's columns and graded column: the Target's (or Draft's) stat preferences as the
    backend echoes them (duplicates kept at their first occurrence), else `requested`, else the
    backend's default `stat_columns`."""

    preferences = (body.get("target") or {}).get("stat_preferences") or {}
    defaults = list(body.get("stat_columns") or [])
    columns = list(preferences.get("columns") or dict.fromkeys(requested or defaults))
    graded = preferences.get("graded_by") or graded_by or (columns[0] if columns else None)
    return columns, graded


def _full(value: float | None) -> float | None:
    """A value for the card at full precision: the card rounds only for display, as the web does
    (rounding here first would turn 20.249999746875 into 20.25 and display 20.3 where the web says 20.2)."""

    return value if _finite(value) else None


def card_record(rows: list[Row], columns: list[str]) -> dict[str, Any]:
    """The card-only per-game record (`_meta["courtai/record"]`): each player once, with his season
    value per column, and each player-game oldest first with its values and margins. Never in the
    text or `structuredContent`; ids stay server-side."""

    players: list[dict[str, Any]] = []
    index: dict[int, int] = {}
    games = []
    for row in rows:
        key = id(row.player)
        if key not in index:
            index[key] = len(players)
            players.append(
                {
                    "name": row.player.get("name"),
                    "team": row.player.get("tricode"),
                    **({"position": row.player["position"]} if "position" in row.player else {}),
                    "season": {c: _full(season_stat(row.player, c)) for c in columns},
                }
            )
        games.append(
            {
                "date": row.game.get("game_date"),
                "player": index[key],
                "values": {c: _full(game_stat(row.game, c)) for c in columns},
                "margins": {c: _full(row.margins[c]) for c in columns},
            }
        )
    return {"columns": columns, "players": players, "games": games}
