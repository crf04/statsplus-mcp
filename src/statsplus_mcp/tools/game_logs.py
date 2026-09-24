"""query_game_logs: a player's game logs, optionally against opponents in a rank range."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date as Date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_validator

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.resolve import Candidate, needs_choice_lines, resolve_player
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.vocabulary import (
    FILTER_BY_LABEL,
    RANK_SCALE,
    FilterLabel,
    describe_ranks,
    encode_rank_range,
    season_for_date,
)

DESCRIPTION = (
    "A player's game logs for a season, optionally only against opponents ranked in a range on one or more "
    "filters. `vs` is a list of {filter, ranks: [low, high]} on a 1-30 scale where 1 = the opponent allows "
    "the most of that filter's metric (e.g. [1, 8] = the 8 that allow the most, [23, 30] = the 8 that allow "
    "the least); several filters intersect. Filter labels match get_matchup's drivers. Shot zones have no "
    "filter: use the nearest one (Restricted area -> 'Shot type: Less Than 10 ft'). `date` is the Slate date "
    "(YYYY-MM-DD); `last_n` keeps his last N games; `season` is 'YYYY-YY' (default: the date's season, else "
    "the current one); `market` picks the charted stat (default PTS). Returns the filters in words, the "
    "backend's filtered and season averages, and games oldest first. Cannot answer: picks, predictions or "
    "probabilities; opponent ranks as of a past date (ranks are whole-season as of today)."
)

MARKET_COLUMNS = {
    "PTS": "PTS",
    "REB": "REB",
    "AST": "AST",
    "3PM": "FG3M",
    "STL": "STL",
    "BLK": "BLK",
    "TOV": "TOV",
    "PRA": "PRA",
    "PA": "PA",
    "PR": "PR",
    "RA": "RA",
    "STKS": "STKS",
    "FGA": "FGA",
    "FG3A": "FG3A",
}
Market = Literal[
    "PTS", "REB", "AST", "3PM", "STL", "BLK", "TOV", "PRA", "PA", "PR", "RA", "STKS", "FGA", "FG3A"
]
DEFAULT_MARKETS = ("PTS", "REB", "AST")
SEASON_PATTERN = re.compile(r"^\d{4}-\d{2}$")

Rank = Annotated[int, Field(ge=1, le=30)]


class VsFilter(BaseModel):
    """One opponent filter: opponents ranked low..high (1 = allows the most) on `filter`."""

    filter: FilterLabel
    ranks: tuple[Rank, Rank]

    @model_validator(mode="after")
    def _ordered(self) -> VsFilter:
        if self.ranks[0] > self.ranks[1]:
            raise ValueError("ranks must be [low, high] with low <= high")
        return self


async def run(
    api: StatsPlusAPI,
    *,
    player: str,
    vs: list[VsFilter] | None,
    last_n: int | None,
    season: str | None,
    date: str | None,
    market: str,
    send_date_to: bool,
    today: Callable[[], Date],
) -> ToolOutput:
    if season is not None and not SEASON_PATTERN.match(season):
        return ToolOutput({"error": "season"}, [f"season must look like 2025-26, got {season!r}."])
    chart = market if market in MARKET_COLUMNS else "PTS"

    names = await api.players()
    limits: list[str] = []
    if names:
        found = resolve_player(player, [Candidate(n, None, i) for i, n in enumerate(names)])
        if found.player is None:
            if found.reason == "not_found":
                return ToolOutput({"player_not_found": player}, [f'No StatsPlus player matches "{player}".'])
            data = {"needs_choice": found.needs_choice, "reason": found.reason}
            return ToolOutput(data, needs_choice_lines(player, found))
        player_name = found.player.name
    else:
        player_name = player
        limits.append("The player list was empty, so the name was passed to StatsPlus unresolved.")

    season_value = season or (season_for_date(date) if date else None)
    params: list[tuple[str, str]] = [("player_name", player_name)]
    if season_value:
        params.append(("season_filter", season_value))
    if last_n:
        params.append(("game_filter", str(last_n)))
    through = None
    if date and send_date_to:
        params.append(("date_to", date))
        through = date
    filters = []
    for item in vs or []:
        low, high = item.ranks
        params.append(("teams_against[]", FILTER_BY_LABEL[item.filter].token))
        params.append(("rank_filter[]", encode_rank_range(low, high)))
        filters.append(
            {"filter": item.filter, "ranks": [low, high], "words": describe_ranks(item.filter, low, high)}
        )

    body = await api.game_logs(params)
    rows = sorted(body.get("game_logs") or [], key=lambda r: str(r.get("GAME_DATE", "")))
    averages = (body.get("averages") or [None])[0]
    season_averages = (body.get("season_averages") or [None])[0]

    markets = [chart, *(m for m in DEFAULT_MARKETS if m != chart)]
    games = [_game(r, markets, bool(filters)) for r in rows]
    team = _team(rows)
    teams_matched = sorted({g["opp"] for g in games if g["opp"]}) if filters else []

    rankings_as_of = today().isoformat()
    if filters:
        limits.append(
            f"Opponent ranks use the whole season as of {rankings_as_of}, not as of the Slate date; the "
            "backend does not report each game's opponent rank or the matched teams he did not face."
        )
    if date and not send_date_to:
        limits.append(
            f"No cutoff: games after {date} are included, because the StatsPlus date cutoff (date_to) is not "
            "enabled yet."
        )
    if through:
        limits.append(f"Season averages cover his whole season, including games after {through}.")

    summary_parts = [f["words"] for f in filters] or ["all games"]
    if last_n:
        summary_parts.append(f"last {last_n} games")
    data = {
        "player": {"name": player_name, "team": team},
        "applied": {
            "summary": "; ".join(summary_parts),
            "filters": filters,
            "teams_matched": teams_matched,
            "season": season_value or "current season",
            "through": through,
            "through_words": f"through {through} (inclusive)" if through else "no cutoff",
            "last_n": last_n,
            "rankings_as_of": rankings_as_of if filters else None,
        },
        "rank_scale": RANK_SCALE,
        "markets": markets,
        "chart_stat": chart,
        "averages": _averages(averages, markets, len(games)),
        "season_averages": _averages(season_averages, markets, None),
        "games": games,
        "line": {
            "source": "season_average",
            "note": "No posted line is used, so the chart line is his season average.",
        },
        "display": _display(chart, averages, season_averages, games, markets),
        "limits": limits,
    }
    return ToolOutput(data, _lines(data))


def _opponent(matchup: str) -> tuple[str | None, bool]:
    # "DET vs. CHA" (home) or "DET @ CHA" (away)
    parts = matchup.split()
    return (parts[-1] if len(parts) >= 3 else None), " vs" in f" {matchup}"


def _team(rows: list[dict[str, Any]]) -> str | None:
    if not rows:
        return None
    parts = str(rows[-1].get("MATCHUP", "")).split()
    return parts[0] if parts else None


def _game(row: dict[str, Any], markets: list[str], filtered: bool) -> dict[str, Any]:
    opp, home = _opponent(str(row.get("MATCHUP", "")))
    game = {
        "date": str(row.get("GAME_DATE")),
        "opp": opp,
        "home": home,
        "opp_rank": None,
        "wl": row.get("WL"),
        "MIN": row.get("MIN"),
    }
    for market in markets:
        game[market] = row.get(MARKET_COLUMNS[market])
    if not filtered:
        del game["opp_rank"]
    return game


def _averages(row: dict[str, Any] | None, markets: list[str], games: int | None) -> dict[str, Any] | None:
    if not row:
        return None
    out: dict[str, Any] = {} if games is None else {"games": games}
    out["MIN"] = row.get("MIN")
    for market in markets:
        out[market] = row.get(MARKET_COLUMNS[market])
    return out


def _display(
    chart: str,
    averages: dict[str, Any] | None,
    season: dict[str, Any] | None,
    games: list[dict[str, Any]],
    markets: list[str],
) -> dict[str, Any] | None:
    """Display arithmetic the web app also does in the browser (per 36, games over a line).

    Amendment to "never compute" on crf04/statsplus#91: the card shows these,
    so the text states the same values.
    """

    if not averages or not season:
        return None
    column = MARKET_COLUMNS[chart]

    def per36(row: dict[str, Any], market: str) -> float | None:
        minutes, value = row.get("MIN"), row.get(MARKET_COLUMNS[market])
        if not minutes or value is None:
            return None
        return round(value / minutes * 36, 1)

    line = season.get(column)
    recent = list(reversed(games))

    def over(sample: list[dict[str, Any]]) -> str:
        valid = [g for g in sample if g.get(chart) is not None]
        return f"{sum(g[chart] > line for g in valid)}/{len(valid)}"

    return {
        "per36": {m: per36(averages, m) for m in markets},
        "season_per36": {m: per36(season, m) for m in markets},
        "line": line,
        "over_line": over(games) if line is not None else None,
        "over_line_last5": over(recent[:5]) if line is not None else None,
        "over_line_last10": over(recent[:10]) if line is not None else None,
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _lines(d: dict[str, Any]) -> list[str]:
    a = d["applied"]
    lines = [
        f"{d['player']['name']} ({d['player']['team'] or 'team n/a'}) game logs, {a['season']}, "
        f"{a['through_words']}: {a['summary']}. Opponent rank scale: {d['rank_scale']}.",
    ]
    for f in a["filters"]:
        lines.append(f"Filter {f['filter']}: ranks {f['ranks'][0]}-{f['ranks'][1]}, {f['words']}.")
    if a["filters"]:
        lines.append(
            f"Teams matched that he faced: {', '.join(a['teams_matched']) or 'none'}. "
            f"Rankings as of {a['rankings_as_of']}."
        )
    if a["last_n"]:
        lines.append(f"Last {a['last_n']} games only.")
    avg, season, games = d["averages"], d["season_averages"], d["games"]
    stats = ["MIN", *d["markets"]]
    thin = " [thin sample]" if 0 < len(games) < 5 else ""
    if games and avg:
        lines.append(
            f"{avg['games']} games{thin}. Filtered averages (StatsPlus): "
            + "; ".join(f"{k} {_fmt(avg[k])}" for k in stats)
            + "."
        )
    else:
        lines.append("No games match.")
    if season:
        lines.append(
            "Season averages (StatsPlus): " + "; ".join(f"{k} {_fmt(season[k])}" for k in stats) + "."
        )
    disp = d["display"]
    if disp and games:
        lines.append(
            "Per 36 (display arithmetic, as the web app shows): "
            + "; ".join(
                f"{m} {_fmt(disp['per36'][m])} vs season {_fmt(disp['season_per36'][m])}"
                for m in d["markets"]
            )
            + "."
        )
        if disp["line"] is not None:
            lines.append(
                f"Chart stat {d['chart_stat']}; line source {d['line']['source']}: {d['line']['note']} "
                f"Line {_fmt(disp['line'])}; {d['chart_stat']} over it in {disp['over_line']} games, "
                f"last 5 {disp['over_line_last5']}, last 10 {disp['over_line_last10']}."
            )
    else:
        lines.append(f"Chart stat {d['chart_stat']}; line source {d['line']['source']}: {d['line']['note']}")
    if games:
        lines.append("Games, oldest first:")
    for g in games:
        where = "vs" if g["home"] else "@"
        rank = " (opponent rank not reported)" if "opp_rank" in g else ""
        lines.append(
            f"{g['date']} {where} {g['opp']}{rank} {g['wl']}: "
            + ", ".join(f"{k} {_fmt(g[k])}" for k in stats)
        )
    return lines + limit_lines(d["limits"])
