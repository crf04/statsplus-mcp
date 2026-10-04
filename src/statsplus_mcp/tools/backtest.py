"""backtest_draft_target: the Backtest of one unsaved Draft Target (crf04/statsplus#103).

The backend backtests the Draft without saving it (`POST /api/user/targets/preview`).
A defender Condition is given by name and resolved against the opponent's season
roster (`GET /api/teams/<tricode>/season-minutes`), the list the Lab's defender
picker reads.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal
from difflib import get_close_matches
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    Candidate,
    needs_choice_lines,
    resolve_player,
    resolve_team,
    team_list,
    valid_date,
)
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools.targets import qualifier_display, share_display
from statsplus_mcp.vocabulary import (
    AssistLocationSlice,
    PlayTypeSlice,
    ShotTypeSlice,
    ShotZoneSlice,
    share_text,
    tip_text,
)

DESCRIPTION = (
    "Backtest one Draft Target, without saving it: an opponent plus 1-10 Qualifiers (Diet-share thresholds, "
    "0-1, on a Base's slice; slice keys and labels are in statsplus://vocabulary) and optional Conditions "
    "(a date range, a defender's minutes, each player's own minutes). Returns the season the Backtest covers, "
    "every player who faced the opponent that season and meets every Qualifier on his season Diet shares, "
    "his games against it and his mean difference from his own season average in each stat column, the "
    "summary over all those games, how many of the opponent's games the Conditions kept, and how many "
    "opposing players fit on today's Slate. `season` ('YYYY-YY') may name the published season or the one "
    "before it; omitted, the Backtest reads the published season, or the previous one while the published "
    "season has no games yet, and says which and why. A past-season Backtest uses that season's shares, games "
    "and averages throughout and says nothing about today's players. To tune a Draft, call again with one "
    "thing changed. Per-game "
    "rows are not listed; use query_game_logs for them. Cannot answer: picks, predictions or "
    "probabilities; creating, editing or saving Targets; sweeping or ranking many Drafts (one Draft per "
    "call)."
)

Comparator = Literal["at_or_above", "at_or_below"]
Threshold = Annotated[float, Field(ge=0, le=1, description="A Diet share, 0-1 (0.4 = 40%).")]


class ShotZoneQualifier(BaseModel):
    base: Literal["shot_zones"]
    slice_key: ShotZoneSlice
    comparator: Comparator
    threshold: Threshold


class PlayTypeQualifier(BaseModel):
    base: Literal["play_types"]
    slice_key: PlayTypeSlice
    comparator: Comparator
    threshold: Threshold


class ShotTypeQualifier(BaseModel):
    base: Literal["shot_types"]
    slice_key: ShotTypeSlice
    comparator: Comparator
    threshold: Threshold


class AssistLocationQualifier(BaseModel):
    base: Literal["assist_locations"]
    slice_key: AssistLocationSlice
    comparator: Comparator
    threshold: Threshold


Qualifier = Annotated[
    ShotZoneQualifier | PlayTypeQualifier | ShotTypeQualifier | AssistLocationQualifier,
    Field(discriminator="base"),
]


class Defender(BaseModel):
    """Keep only the opponent's games in which one of its players played under / at least N minutes."""

    name: str = Field(description="The opponent's player, e.g. 'Chet Holmgren'.")
    comparator: Literal["under", "at_least"] = Field(
        description="`under` keeps games he played fewer than `minutes` (0 when he did not play); "
        "`at_least` keeps games he played `minutes` or more."
    )
    minutes: int = Field(ge=0, le=48)


_DEFENDER_WORDS = {"under": "under", "at_least": "at least"}


async def run(
    api: StatsPlusAPI,
    *,
    opponent: str,
    qualifiers: list[ShotZoneQualifier | PlayTypeQualifier | ShotTypeQualifier | AssistLocationQualifier],
    defender: Defender | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    player_minutes: int | None = None,
    columns: list[str] | None = None,
    graded_by: str | None = None,
    season: str | None = None,
) -> ToolOutput:
    for name, value in (("from_date", from_date), ("to_date", to_date)):
        if not valid_date(value):
            return _error(f"{name} must be YYYY-MM-DD, got {value!r}.", name)
    if graded_by is not None and (not columns or graded_by not in columns):
        return _error("graded_by must be one of the `columns` given with it.", "graded_by")
    tricode = resolve_team(opponent)
    if tricode is None:
        teams = team_list()
        return ToolOutput(
            {"team_not_found": opponent, "valid_teams": teams},
            [f'"{opponent}" does not name one NBA team. Teams: {", ".join(teams)}.'],
        )

    conditions: dict[str, Any] = {"from": from_date, "to": to_date, "player_minutes": player_minutes}
    defender_name = None
    roster: dict[str, Any] = {}
    if defender is not None:
        found = await _defender(api, tricode, defender.name, season)
        if isinstance(found, ToolOutput):
            return found
        player_id, defender_name, roster = found
        conditions["defender"] = {
            "player_id": player_id,
            "comparator": defender.comparator,
            "minutes": defender.minutes,
        }

    draft: dict[str, Any] = {"opponent": tricode, "qualifiers": [q.model_dump() for q in qualifiers]}
    if any(value is not None for value in conditions.values()):
        draft["conditions"] = conditions
    if columns:
        draft["stat_preferences"] = {"columns": list(columns), "graded_by": graded_by or columns[0]}
    # The defender was resolved in the roster's selected season, so the Backtest reads that same
    # season even when the default rule chose it; its reason is then the roster's, not "requested".
    pinned = season or roster.get("season")
    if pinned:
        draft["season"] = pinned
    body = await api.target_preview(draft)
    if not season and roster.get("season") == body.get("season") and roster.get("season_reason"):
        body = {**body, "season_reason": roster["season_reason"]}
        body.setdefault("published_season", roster.get("published_season"))
    data = _data(body, defender_name, columns, graded_by)
    return ToolOutput(data, _lines(data))


def season_unavailable_text(error: APIError) -> str:
    """`503 season_unavailable` in words: unavailable is not empty (crf04/statsplus#104).

    Its `details` name the season, the stream and the published season; when the published season
    itself is unavailable, the previous one may still be requested.
    """

    details = error.details
    season, stream, published = details.get("season"), details.get("stream"), details.get("published_season")
    if not (season and stream):
        cause = error.message
    else:
        cause = f"StatsPlus cannot read the {season} {stream} data."
        if published and season == published:
            cause += f" The {_season_shift(published, -1)} season may be requested with `season`."
    return (
        f"That season's data is unavailable, so there is no Backtest to report: {cause} "
        "This is not a finding that nobody fits."
    )


def _error(message: str, field: str) -> ToolOutput:
    return ToolOutput({"error": field}, [message], error=True)


async def _defender(
    api: StatsPlusAPI, tricode: str, name: str, requested: str | None
) -> tuple[int, str, dict[str, Any]] | ToolOutput:
    """The defender's canonical id and name on the opponent's roster, with the roster, or what to say instead.

    The roster takes the Backtest's season rule (crf04/statsplus#104): the requested season, else the
    published one, else the previous one while the published season has no games.
    """

    roster = await api.team_season_minutes(tricode, requested)
    season = roster.get("season") or "this season"
    players = roster.get("players") or []
    found = resolve_player(name, [Candidate(p["name"], tricode, p["player_id"]) for p in players])
    if found.player is not None:
        return found.player.key, found.player.name, roster
    if found.needs_choice:
        return ToolOutput(
            {"needs_choice": found.needs_choice, "reason": found.reason}, needs_choice_lines(name, found)
        )
    suggestions = get_close_matches(name, [p["name"] for p in players], n=3, cutoff=0.6)
    limit = (
        f"{name} has no Regular Season game logs for {tricode} in {season}, so a defender Condition on him "
        "cannot be applied; nothing was backtested."
    )
    data: dict[str, Any] = {"season": season, "defender_not_found": name, "limits": [limit]}
    lines = limit_lines([limit])
    if suggestions:
        data["suggestions"] = suggestions
        lines.append(f"{tricode} players with close names in {season}: {', '.join(suggestions)}.")
    return ToolOutput(data, lines)


# ---------------------------------------------------------------------------
# Stat columns: the Lab's game-vs-own-season-average margin (statsplus-frontend
# `src/targets/statValues.js`), for a requested column the backend's default
# `stat_columns` do not carry. A default column uses the backend's own `stats`
# and `season_averages`, so its rows agree with the backend's `summary`.
# ---------------------------------------------------------------------------

_BOX_FIELDS = {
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
_COMBINATIONS = {
    "PA": ("PTS", "AST"),
    "PR": ("PTS", "REB"),
    "RA": ("REB", "AST"),
    "PRA": ("PTS", "REB", "AST"),
    "SB": ("STL", "BLK"),
}
_RatioParts = Callable[[dict[str, Any]], tuple[Any, Any, float]]
_EFFICIENCY: dict[str, _RatioParts] = {
    "FG%": lambda line: (line.get("field_goals_made"), line.get("field_goals_attempted"), 100),
    "3P%": lambda line: (line.get("threes_made"), line.get("threes_attempted"), 100),
    "TS%": lambda line: (
        line.get("points"),
        2 * (_num(line.get("field_goals_attempted")) + 0.44 * _num(line.get("free_throws_attempted"))),
        100,
    ),
    "PTS/FGA": lambda line: (line.get("points"), line.get("field_goals_attempted"), 1),
}


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _num(value: Any) -> float:
    return float(value) if _finite(value) else math.nan


def _ratio(numerator: Any, denominator: Any, multiplier: float = 1) -> float | None:
    if _finite(numerator) and _finite(denominator) and denominator > 0:
        return numerator / denominator * multiplier
    return None


def _line_stat(line: dict[str, Any] | None, key: str) -> float | None:
    if not line:
        return None
    if key.endswith("/36"):
        return _ratio(_line_stat(line, key[:-3]), line.get("minutes"), 36)
    if key in _EFFICIENCY:
        return _ratio(*_EFFICIENCY[key](line))
    if key in _COMBINATIONS:
        values = [_line_stat(line, part) for part in _COMBINATIONS[key]]
        return sum(values) if all(_finite(v) for v in values) else None  # type: ignore[arg-type]
    if key == "FG2A":
        attempts, threes_attempted = _line_stat(line, "FGA"), _line_stat(line, "3PA")
        if _finite(attempts) and _finite(threes_attempted):
            return attempts - threes_attempted  # type: ignore[operator]
        return None
    value = line.get(_BOX_FIELDS.get(key, ""))
    return value if _finite(value) else None


def _season_stat(player: dict[str, Any], key: str) -> float | None:
    totals = player.get("season_totals")
    if not totals:
        value = (player.get("season_averages") or {}).get(key)
        return value if _finite(value) else None
    value = _line_stat(totals, key)
    if key.endswith("/36") or key in _EFFICIENCY:
        return value
    return _ratio(value, player.get("season_games"))


def _margin(player: dict[str, Any], game: dict[str, Any], column: str, defaults: list[str]) -> float | None:
    if column in defaults:
        value, average = (
            (game.get("stats") or {}).get(column),
            (player.get("season_averages") or {}).get(column),
        )
    else:
        value, average = _line_stat(game.get("line"), column), _season_stat(player, column)
    return value - average if _finite(value) and _finite(average) else None


def _signed(value: float | None) -> str | None:
    """The Lab's one-decimal signed margin: +1.0, -0.3, 0.0 (never -0.0).

    JavaScript's `toFixed(1)` rounds the float's exact value half away from zero, so 1.25 -> 1.3
    where Python's `round` gives 1.2; `Decimal(value)` is that exact value.
    """

    if not _finite(value):
        return None
    display = Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)  # type: ignore[arg-type]
    if display == 0:
        return "0.0"
    return f"{'+' if display > 0 else ''}{display}"


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


# ---------------------------------------------------------------------------
# Data and text
# ---------------------------------------------------------------------------


def _condition_words(
    conditions: dict[str, Any] | None, defender_name: str | None, opponent: str
) -> list[str]:
    conditions = conditions or {}
    words = []
    start, end = conditions.get("from"), conditions.get("to")
    if start and end:
        words.append(f"{opponent} games from {start} to {end}")
    elif start:
        words.append(f"{opponent} games from {start}")
    elif end:
        words.append(f"{opponent} games through {end}")
    defender = conditions.get("defender")
    if defender:
        minutes = defender.get("minutes")
        words.append(
            f"{opponent} games where {defender_name or 'the defender'} played "
            f"{_DEFENDER_WORDS.get(defender.get('comparator'), defender.get('comparator'))} {minutes} minutes"
        )
    if conditions.get("player_minutes") is not None:
        words.append(f"only appearances of more than {conditions['player_minutes']} minutes")
    return words


# Fewer opponent games than this in the published season is a thin season: the limit line says the
# previous season can be requested instead (crf04/statsplus#104).
THIN_SEASON_GAMES = 10


def _season_shift(season: str | None, years: int) -> str | None:
    """`"2025-26"`, +1 -> `"2026-27"`; anything not 'YYYY-YY' -> None."""

    if not season or len(season) != 7 or not season[:4].isdigit():
        return None
    start = int(season[:4]) + years
    return f"{start}-{(start + 1) % 100:02d}"


# Per `season_reason`: how the season opens the sentence holding the numbers, and why `today` is null.
# The backend nulls `today` for an idle opponent and for any past or retained read; only a past
# season (a fallback, or a season other than `published_season`) names the cause.
_NO_TODAY = (
    "StatsPlus sent no fit count ({opponent} may have no game on the current Slate, or this Backtest read "
    "retained data, which says nothing about today's players)"
)
_SEASON_WORDS: dict[str | None, tuple[str, str]] = {
    "fallback_no_games": (
        "{season} record, because {next_season} has no games yet",
        "no fit count, because a {season} Backtest says nothing about today's players",
    ),
    "published": ("{season} record (the published season)", _NO_TODAY),
    "requested": ("{season} record, as requested", _NO_TODAY),
}


def _season_words(
    season: str | None, reason: str | None, published: str | None, opponent: str | None
) -> tuple[str, str]:
    """(the season and why, opening the sentence that states the numbers; why there is no fit count)."""

    basis, no_today = _SEASON_WORDS.get(reason, ("{season} record", _NO_TODAY))
    if published and season != published:
        no_today = _SEASON_WORDS["fallback_no_games"][1]  # a past season, whatever chose it
    values = {"season": season, "next_season": published or _season_shift(season, 1), "opponent": opponent}
    return basis.format(**values), no_today.format(**values)


def _data(
    body: dict[str, Any],
    defender_name: str | None,
    columns: list[str] | None,
    graded_by: str | None,
) -> dict[str, Any]:
    target = body.get("target") or {}
    season = body.get("season")
    opponent = target.get("opponent")
    defaults = list(body.get("stat_columns") or [])
    # The backend's canonical echo (duplicate columns kept at their first occurrence) wins.
    preferences = target.get("stat_preferences") or {}
    shown = list(preferences.get("columns") or dict.fromkeys(columns or defaults))
    graded = preferences.get("graded_by") or graded_by or (shown[0] if shown else None)
    raw_players = body.get("players") or []

    players = []
    for player in raw_players:
        games = player.get("games") or []
        margins = {
            column: _mean([m for g in games if (m := _margin(player, g, column, defaults)) is not None])
            for column in shown
        }
        players.append(
            {
                "name": player.get("name"),
                "team": player.get("tricode"),
                "games": len(games),
                "shares": [share_display(s) for s in player.get("shares") or []],
                "vs_own_average": [{"column": c, "mean_difference": _signed(margins[c])} for c in shown],
                "_graded": margins.get(graded) if graded else None,
            }
        )
    players.sort(key=lambda p: (p["_graded"] is None, -(p["_graded"] or 0), p["name"] or ""))
    for p in players:
        del p["_graded"]

    backend_summary = (body.get("summary") or {}).get("columns") or {}
    summary_columns = []
    for column in shown:
        if column in defaults and column in backend_summary:
            mean = backend_summary[column].get("mean_difference")
            share = backend_summary[column].get("over_average_share")
        else:
            margins = [
                m
                for p in raw_players
                for g in p.get("games") or []
                if (m := _margin(p, g, column, defaults)) is not None
            ]
            mean = _mean(margins)
            share = sum(m >= 0 for m in margins) / len(margins) if margins else None
        summary_columns.append(
            {"column": column, "mean_difference": _signed(mean), "games_at_or_above": share_text(share)}
        )

    kept_played = body.get("games_considered") or {}
    today = body.get("today")
    reason = body.get("season_reason")
    published = body.get("published_season")
    # The published season, read by default or by request; older bodies without published_season
    # can only show it by the reason.
    # A non-null `today` also proves it: the backend never pairs a past season with today.
    published_read = (season == published if published else reason == "published") or today is not None
    limits = _limits(season, published_read, opponent, kept_played, players)
    basis, no_today = _season_words(season, reason, published, opponent)
    data: dict[str, Any] = {
        "season": season,
        "season_basis": basis,
        "draft": {
            "title": target.get("title"),
            "opponent": opponent,
            "qualifiers": [qualifier_display(q) for q in target.get("qualifiers") or []],
            "conditions": _condition_words(target.get("conditions"), defender_name, opponent),
        },
        "columns": shown,
        "graded_by": graded,
        "summary": {
            "players": (body.get("summary") or {}).get("players", len(players)),
            "games": (body.get("summary") or {}).get("games", sum(p["games"] for p in players)),
            "columns": summary_columns,
        },
        "games_considered": {"played": kept_played.get("played"), "kept": kept_played.get("kept")},
        "players": players,
        "today": None if today is None else _today(today),
        "today_missing": None if today is not None else no_today,
        "proxy": body.get("proxy"),
        "limits": limits,
    }
    return data


def _today(today: dict[str, Any]) -> dict[str, Any]:
    game = today.get("game") or {}
    status = game.get("status") or {}
    return {
        "game": f"{(game.get('away') or {}).get('tricode')} @ {(game.get('home') or {}).get('tricode')}",
        "state": status.get("state"),
        "tip": tip_text(status),
        "fit_count": today.get("fit_count"),
    }


def _limits(
    season: str | None,
    published_read: bool,
    opponent: str | None,
    considered: dict[str, Any],
    players: list[dict[str, Any]],
) -> list[str]:
    limits = []
    played = considered.get("played")
    # The published season is read only once it has games league-wide (else the default falls back),
    # so this opponent's zero is thin too.
    previous = f"the {_season_shift(season, -1)} season is available with `season`."
    thin = published_read and (played or 0) < THIN_SEASON_GAMES
    if thin and played:
        limits.append(f"{opponent} has played {_count(played, 'game')} in {season}; {previous}")
    if not played:
        limits.append(
            f"{opponent} has played no Regular Season games in {season} yet, so the Backtest is empty"
            + (f"; {previous}" if thin else ".")
        )
    elif not considered.get("kept"):
        limits.append(f"The Conditions keep none of {opponent}'s {season} games, so the Backtest is empty.")
    elif not players:
        limits.append(
            f"No player who faced {opponent} in {season} fits every Qualifier in the games kept, so the "
            "Backtest is empty."
        )
    limits.append(
        "Players fit on their season Diet shares; players whose Diet is thin are left out, as in the Lab."
    )
    return limits


def _count(n: Any, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _summary_stat(c: dict[str, Any]) -> str:
    if c["mean_difference"] is None:
        return f"{c['column']} has no games to compare with own average"
    share = f" ({c['games_at_or_above']} of games at or above it)" if c["games_at_or_above"] else ""
    return f"{c['column']} {c['mean_difference']} vs own average{share}"


def _lines(d: dict[str, Any]) -> list[str]:
    draft, summary, considered = d["draft"], d["summary"], d["games_considered"]
    season, opponent = d["season"], draft["opponent"]
    rules = "; ".join(f"{q['base']} {q['slice']} {q['rule']}" for q in draft["qualifiers"])
    conditions = "; ".join(draft["conditions"]) or "none"
    lines = [
        f"{season} Backtest of the Draft Target '{draft['title']}' (opponent {opponent}; Qualifiers: {rules}; "
        f"Conditions: {conditions}). Nothing was saved.",
        f"{d['season_basis']}: {_count(summary['players'], 'player')} fit, over {_count(summary['games'], 'game')} against "
        f"{opponent}; "
        f"{opponent} games: played {considered['played']}, kept {considered['kept']} by the Conditions.",
    ]
    if summary["columns"]:
        if any(c["mean_difference"] is not None for c in summary["columns"]):
            stats = "; ".join(_summary_stat(c) for c in summary["columns"])
        else:
            stats = "no games to compare with own averages"
        lines.append(
            f"{season} summary (graded by {d['graded_by']}; columns {', '.join(d['columns'])}): {stats}."
        )
    for p in d["players"]:
        shares = "; ".join(f"{s['slice']} {s['share']} (league {s['league_average']})" for s in p["shares"])
        margins = ", ".join(
            f"{m['column']} {m['mean_difference'] or 'no value'}" for m in p["vs_own_average"]
        )
        lines.append(
            f"  {p['name']} ({p['team']}): {_count(p['games'], 'game')} vs {opponent} in {season}; {shares}; "
            f"vs own {season} average: {margins}."
        )
    today = d["today"]
    if today is None:
        lines.append(f"Today: {d['today_missing']}.")
    else:
        tip = f", {today['tip']}" if today["tip"] else ""
        lines.append(
            f"Today: {opponent} plays in {today['game']} ({today['state']}{tip}); "
            f"{_count(today['fit_count'], 'opposing player')} fitting every Qualifier."
        )
    lines.append(f"Proxy: {d['proxy']}")
    lines.append("Per-game rows are not listed: use query_game_logs for a player's games.")
    return lines + limit_lines(d["limits"])
