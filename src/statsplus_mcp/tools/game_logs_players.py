"""query_game_logs with `players` (crf04/statsplus#557): the same filters for 2-15 players in one call.

Each player is read exactly as a single-player call reads him (`read`), so his summary row is the one his own
call states: games, the charted stat's filtered and season averages, and the games over the line it counted,
then each asked column's filtered and season averages with their play-by-play coverage.
His game rows follow, newest kept when the answer would pass the result cap, the same number for every player.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from statsplus_mcp.api import APIError
from statsplus_mcp.auth_local import AuthError
from statsplus_mcp.provenance import merged, naming_no_games
from statsplus_mcp.remote.token_provider import RemoteAuthError
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, answer_size, limit_lines
from statsplus_mcp.tools.game_logs import cell, coverage_lines
from statsplus_mcp.tools.line_prices import line_text
from statsplus_mcp.vocabulary import and_join, figure

logger = logging.getLogger(__name__)

MIN_PLAYERS, MAX_PLAYERS = 2, 15
# Per-player reads at the backend at once: one call for 15 players must not arrive as a burst of 15.
IN_FLIGHT = 4
# Room left under the result cap for the as-of footer and the Reading line.
FOOTER_ROOM = 5_000
READING = (
    "Reading: one row per player, every player read with the same filters: compare the games over each "
    "player's line (overall, last 5 and last 10), naming each line and its source, then the filtered vs season "
    "averages; fewer than 8 games is thin. A player listed with a question or as unavailable gets no row: say "
    "so. The game rows are reference. Facts only. Under 150 words."
)


def summary(data: dict[str, Any]) -> dict[str, Any]:
    """One answered game-log call's summary: its games, the charted stat's filtered and season averages, the line
    it counted and the games over it (overall, last 5, last 10)."""

    chart, line, display = data["chart_stat"], data["line"], data["display"] or {}
    # Counted against closing lines: how many games had one, from which books, and what became of the rest.
    keys = ("closing_games", "books", "season_average_games", "season_average_value", "uncounted_games")
    closes = {k: line[k] for k in keys if k in line}
    return {
        "games": len(data["games"]),
        "average": (data["averages"] or {}).get(chart),
        "season_average": (data["season_averages"] or {}).get(chart),
        "line": display.get("line"),
        "line_source": line["source"],
        "over_line": display.get("over_line"),
        "over_line_last5": display.get("over_line_last5"),
        "over_line_last10": display.get("over_line_last10"),
        **closes,
    }


def summary_text(chart: str, row: dict[str, Any]) -> str:
    """`row` (a `summary`, or one without its recent counts) in words, every value on one line."""

    averages = f"{chart} average {figure(row['average'])} (season {figure(row['season_average'])})"
    closes = ""
    if "closing_games" in row:
        had, books = row["closing_games"], f"; books: {and_join(row['books'])}" if row["books"] else ""
        if "uncounted_games" in row:
            none, rest = row["uncounted_games"], ", which are not counted"
        else:
            none, average = row["season_average_games"], row["season_average_value"]
            rest = f", counted against his {line_text(average)} season average" if none else ""
        closes = f"; {had} of the {had + none} games had a closing line and {none} had none{rest}{books}"
    if row["over_line"] is None:
        return f"{row['games']} games; {averages}; no line counted ({row['line_source']}){closes}."
    if row["line"] is None:  # each game against its own closing line, the rest against his season average
        over = f"over each game's closing line ({row['line_source']})"
    else:
        over = f"over the line {line_text(row['line'])} ({row['line_source']})"
    recent = [
        f"last {n} {row[key]}" for n, key in ((5, "over_line_last5"), (10, "over_line_last10")) if key in row
    ]
    return f"{row['games']} games; {averages}; {over} in {', '.join([row['over_line'], *recent])}{closes}."


async def run(players: list[str], read: Callable[[str], Awaitable[ToolOutput]]) -> ToolOutput:
    names = list(dict.fromkeys(name.strip() for name in players if name.strip()))
    if not MIN_PLAYERS <= len(names) <= MAX_PLAYERS:
        message = f"`players` takes {MIN_PLAYERS} to {MAX_PLAYERS} different names, got {len(names)}."
        return ToolOutput({}, [message], error=True)
    gate = asyncio.Semaphore(IN_FLIGHT)

    async def one(name: str) -> ToolOutput | Exception:
        """One player's failure (a backend error, an answer this server cannot parse) is his alone; cancellation
        propagates."""
        async with gate:
            try:
                return await read(name)
            except APIError as error:
                return error
            except (AuthError, RemoteAuthError):
                raise  # a sign-in failure is every player's: the dispatch words it
            except (
                Exception
            ) as error:  # the log names the type only: a message or chain can carry credentials
                logger.warning("query_game_logs players: one player's read failed (%s)", type(error).__name__)
                return error

    outputs = await asyncio.gather(*(one(name) for name in names))
    if all(isinstance(o, APIError) for o in outputs):
        raise outputs[0]  # type: ignore[misc]  # one cause for every player: the dispatch words it
    # An argument the filters refuse is refused for every player alike.
    if refused := next((o for o in outputs if isinstance(o, ToolOutput) and o.error), None):
        return refused
    answered = [o for o in outputs if isinstance(o, ToolOutput) and "games" in o.data]
    first = answered[0].data if answered else None
    entries = [_entry(name, output) for name, output in zip(names, outputs, strict=True)]
    limits = list(dict.fromkeys(limit for o in answered for limit in o.data["limits"]))
    data: dict[str, Any] = {
        "market": first["chart_stat"] if first else None,
        "season": first["applied"]["season"] if first else None,
        "filters": first["applied"]["summary"] if first else None,
        "players": entries,
        "limits": limits,
    }
    rows = max((len(e.get("rows", [])) for e in entries), default=0)
    output = _output(data, answered, rows)
    while rows and answer_size(output) > MAX_RESULT_CHARS - FOOTER_ROOM:
        rows = rows * 3 // 4
        output = _output(data, answered, rows)
    return output


def _entry(asked: str, output: ToolOutput | Exception) -> dict[str, Any]:
    if isinstance(output, Exception) and not isinstance(output, APIError):
        return {"asked": asked, "answer": "unavailable: CourtAI's answer could not be read."}
    if isinstance(output, APIError):
        return {
            "asked": asked,
            "answer": f"unavailable: CourtAI returned an error ({output.status} {output.code}).",
        }
    if (
        "games" not in output.data
    ):  # a needs_choice or a player CourtAI has no logs for, in his own call's words
        entry: dict[str, Any] = {"asked": asked, "answer": " ".join(output.lines)}
        if "needs_choice" in output.data:
            entry["needs_choice"] = True
        return entry
    d = output.data
    player = d["player"]
    entry = {"player": player["name"]} if player["name"] else {"closest_match_to": player["closest_match_to"]}
    entry["team"] = player["team"]
    if "identity_warning" in player:
        entry["identity_warning"] = player["identity_warning"]
    entry |= summary(d)
    columns = d.get("columns", [])
    if columns:  # each asked column's filtered and season averages, with each sample's play-by-play coverage
        for key in ("averages", "season_averages"):
            sample = d[key] or {}
            entry[key] = {k: sample.get(k) for k in columns}
            if coverage := sample.get("pbp_coverage"):
                entry[key]["pbp_coverage"] = coverage
    # The charted stat, any `columns` asked for, then minutes.
    stats = [d["chart_stat"], *columns, "MIN"]
    entry["rows"] = [
        {"date": g["date"], "opp": g["opp"], "home": g["home"], **{k: g[k] for k in stats}}
        for g in d["games"]
    ]
    return entry


def _output(data: dict[str, Any], answered: list[ToolOutput], rows: int) -> ToolOutput:
    shown = {**data, "players": [_trimmed(e, rows) for e in data["players"]]}
    chart = data["market"]
    lines = (
        [f"{chart} game logs for {len(data['players'])} players, {data['season']}: {data['filters']}."]
        if chart
        else [f"Game logs for {len(data['players'])} players: none answered."]
    )
    for entry in shown["players"]:
        lines += _entry_lines(chart, entry)
    output = ToolOutput(shown, lines + limit_lines(data["limits"]), reading=READING if answered else None)
    output.as_of = merged(naming_no_games(o.as_of) for o in answered)
    output.season_context = answered[0].season_context if answered else None
    return output


def _trimmed(entry: dict[str, Any], rows: int) -> dict[str, Any]:
    if "rows" not in entry or len(entry["rows"]) <= rows:
        return entry
    return {**entry, "rows": entry["rows"][len(entry["rows"]) - rows :] if rows else []}


def _entry_lines(chart: str | None, entry: dict[str, Any]) -> list[str]:
    if "answer" in entry:
        return [f'"{entry["asked"]}": {entry["answer"]}']
    assert chart is not None
    who = entry.get("player") or f'the closest match to "{entry["closest_match_to"]}"'
    warning = f" {entry['identity_warning']}." if "identity_warning" in entry else ""
    avg, season = entry.get("averages", {}), entry.get("season_averages", {})
    columns = "; ".join(
        f"{k} {cell(k, avg[k])} (season {cell(k, season[k])})" for k in avg if k != "pbp_coverage"
    )
    asked = f" Asked columns, filtered averages: {columns}." if columns else ""
    lines = [f"{who} ({entry['team'] or 'team n/a'}): {summary_text(chart, entry)}{asked}{warning}"]
    lines += coverage_lines(avg.get("pbp_coverage"), "  Play-by-play coverage, filtered games: ")
    lines += coverage_lines(season.get("pbp_coverage"), "  Play-by-play coverage, season games: ")
    if entry["rows"]:
        kept = len(entry["rows"])
        lines.append(
            "  Games, oldest first:"
            if kept == entry["games"]
            else f"  His last {kept} of {entry['games']} games, oldest first (the rest left out to fit):"
        )
    elif entry["games"]:
        lines.append(f"  His {entry['games']} games are left out to fit; ask for fewer players to see them.")
    for row in entry["rows"]:
        where = "vs" if row["home"] else "@"
        stats = [k for k in row if k not in ("date", "opp", "home")]
        lines.append(
            f"  {row['date']} {where} {row['opp']}: " + ", ".join(f"{k} {cell(k, row[k])}" for k in stats)
        )
    return lines
