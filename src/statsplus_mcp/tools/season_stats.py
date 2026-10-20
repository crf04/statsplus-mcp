"""get_season_stats: a player's regular-season totals and per-game averages for a past season
(crf04/statsplus#277, crf04/statsplus-mcp#133).

The backend stores one table row per player and season (NBA `LeagueDashPlayerStats`, Base totals and Advanced),
apart from the game logs, so a retired player has one too. The name resolves against that season's rows,
not against `/players`. The server relabels only: per-game values are the backend's totals / games
played, and the percentages (shooting and the four advanced ones: TS, REB%, AST%, USG) are its fractions
shown as percentages. A traded player has one combined row
whose team is the last one NBA reports; the rows cannot say who was traded, so the limit is always stated.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from difflib import get_close_matches
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import Candidate, needs_choice_lines, resolve_player
from statsplus_mcp.results import ToolOutput, limit_lines

DESCRIPTION = (
    "Use for how a player did over a whole past regular season, e.g. 'how did Jokić do in 2023-24', 'what did "
    "Brunson average in 2024-25'; for the last two seasons, call it once per season. Season totals and per-game "
    "averages for 2023-24 and 2024-25 from NBA.com's season stats, apart from game logs: per game PTS, REB, AST, "
    "STL, BLK, TOV, MIN and 3PM, shooting percentages (FG, 3P, FT), TS%, rebound %, assist % and usage, games "
    "played, wins and losses, and the team (the last team NBA lists; a traded player's figures combine every "
    "team), plus the season's totals. Players no longer in the league are included. `season` is 'YYYY-YY'. A "
    "season that is not loaded comes back naming the loaded ones. The current season's averages and any "
    "game-by-game question come from query_game_logs, not from here. "
    "Cannot answer: picks, predictions or probabilities; playoffs; career totals; any other advanced stat; "
    "Matchups (use get_matchup) or minutes and rotations (use get_rotation)."
)
READING = (
    "Reading: say the season, then lead with his per-game points, rebounds and assists, then his shooting "
    "percentages, then TS%, rebound %, assist % and usage, games played with his record, and team; say that "
    "the team is the last one NBA lists if the player may have been traded. Report what happened that season, "
    "never what will happen. End by offering one next step. Under 100 words, no extra sections."
)
SEASON = re.compile(r"\d{4}-\d{2}")
CACHE_TTL_SECONDS = 3600.0
# (label, backend key), in the order the text states them.
PER_GAME = (
    ("PTS", "pts"),
    ("REB", "reb"),
    ("AST", "ast"),
    ("STL", "stl"),
    ("BLK", "blk"),
    ("TOV", "tov"),
    ("MIN", "min"),
    ("3PM", "fg3m"),
)
TOTALS = (
    *PER_GAME,
    ("3PA", "fg3a"),
    ("FGM", "fgm"),
    ("FGA", "fga"),
    ("FTM", "ftm"),
    ("FTA", "fta"),
)
SHOOTING = (("FG", "fg"), ("3P", "fg3"), ("FT", "ft"))
ADVANCED = (("TS", "ts_pct"), ("REB%", "reb_pct"), ("AST%", "ast_pct"), ("USG", "usg_pct"))


class SeasonRowsCache:
    """Each loaded season's rows, kept for an hour: a season's rows do not change, so one answer's fetch
    serves every later player, and a reload of a season still reaches the answers within the hour.
    Per process, like the shared cache; only a successful read is stored."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._seasons: dict[str, tuple[float, dict[str, Any]]] = {}

    def get(self, season: str) -> dict[str, Any] | None:
        held = self._seasons.get(season)
        if held is None:
            return None
        if self._clock() >= held[0]:
            del self._seasons[season]
            return None
        return held[1]

    def set(self, season: str, body: dict[str, Any]) -> None:
        self._seasons[season] = (self._clock() + CACHE_TTL_SECONDS, body)


def _error(message: str) -> ToolOutput:
    return ToolOutput({"error": message}, [message], error=True)


def _whole(value: float | None) -> int | None:
    return None if value is None else round(value)


def _number(value: int | None) -> str:
    return "n/a" if value is None else str(value)


def _per_game(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def _percent(fraction: float | None) -> float | None:
    return None if fraction is None else round(fraction * 100, 1)


async def run(api: StatsPlusAPI, player: str, season: str, rows: SeasonRowsCache) -> ToolOutput:
    season = season.strip()
    if not SEASON.fullmatch(season):
        return _error(f"season must be 'YYYY-YY', e.g. '2023-24', got {season!r}.")
    body = rows.get(season)
    if body is None:
        try:
            body = await api.season_stats(season)
        except APIError as error:
            if error.code != "season_not_loaded":
                raise
            return _not_loaded(season, error.details.get("loaded_seasons"))
        rows.set(season, body)
    players = [p for p in body.get("players") or [] if p.get("player_name")]
    candidates = [Candidate(p["player_name"], p.get("team"), p.get("player_id")) for p in players]
    found = resolve_player(player, candidates)
    if found.player is None and found.needs_choice:
        return ToolOutput(
            {"needs_choice": found.needs_choice, "reason": found.reason},
            needs_choice_lines(player, found),
        )
    if found.player is None:
        return _not_found(player, season, [c.name for c in candidates])
    row = next(p for p in players if p.get("player_id") == found.player.key)
    return _answer(row, season, body.get("season_type") or "Regular Season")


def _not_loaded(season: str, loaded: Any) -> ToolOutput:
    loaded = [s for s in loaded if isinstance(s, str)] if isinstance(loaded, list) else []
    which = f"Loaded seasons: {', '.join(loaded)}." if loaded else "No seasons are loaded."
    limit = (
        f"No player season stats are stored for {season}. {which} "
        "The current season's averages come from query_game_logs."
    )
    return ToolOutput({"season": season, "loaded_seasons": loaded, "limits": [limit]}, limit_lines([limit]))


def _not_found(player: str, season: str, names: list[str]) -> ToolOutput:
    limit = f"Couldn't resolve {player} to a player with {season} regular-season stats."
    data: dict[str, Any] = {"season": season, "player_not_found": player, "limits": [limit]}
    lines = limit_lines([limit])
    if suggestions := get_close_matches(player, names, n=3, cutoff=0.6):
        data["suggestions"] = suggestions
        lines.append(f"Players with close names in {season}: {', '.join(suggestions)}.")
    return ToolOutput(data, lines)


def _answer(row: dict[str, Any], season: str, season_type: str) -> ToolOutput:
    per_game = {label: (row.get("per_game") or {}).get(key) for label, key in PER_GAME}
    totals = {label: _whole((row.get("totals") or {}).get(key)) for label, key in TOTALS}
    shooting = {label: _percent((row.get("pct") or {}).get(key)) for label, key in SHOOTING}
    advanced = (
        {label: _percent(row["advanced"].get(key)) for label, key in ADVANCED}
        if row.get("advanced")
        else None
    )
    name, team = row["player_name"], row.get("team")
    kind = season_type.lower()
    limits = [
        f"{season} {kind} only: season-level stats, with no game logs for the season.",
        f"{team or 'The team'} is the last team NBA lists for him in {season}; if he was traded, the figures "
        "combine every team he played for that season.",
    ]
    if advanced is None:
        limits.append(f"NBA lists no advanced stats for {name} in {season}.")
    data = {
        "player": name,
        "season": season,
        "season_type": season_type,
        "team": team,
        "age": row.get("age"),
        "GP": row.get("gp"),
        "W": row.get("w"),
        "L": row.get("l"),
        "per_game": per_game,
        "shooting_pct": shooting,
        "advanced": advanced,
        "totals": totals,
        "limits": limits,
    }
    lines = [
        f"{name}, {season} {season_type}: team {team}, age {row.get('age')}; "
        f"GP {_number(row.get('gp'))}, W {_number(row.get('w'))}, L {_number(row.get('l'))}.",
        "Per game: " + ", ".join(f"{label} {_per_game(v)}" for label, v in per_game.items()) + ".",
        "Shooting: " + ", ".join(f"{label} {_pct_text(v)}" for label, v in shooting.items()) + ".",
        *(
            ["Advanced: " + ", ".join(f"{label} {_pct_text(v)}" for label, v in advanced.items()) + "."]
            if advanced
            else []
        ),
        "Totals: " + ", ".join(f"{label} {_number(v)}" for label, v in totals.items()) + ".",
    ]
    return ToolOutput(data, lines + limit_lines(limits), reading=READING)


def _pct_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value}%"
