"""query_game_logs with `players` (crf04/statsplus#557, #634): 2-15 entries in one call.

An entry is a name, read with the top-level arguments, or an object with that player's own arguments. `resolve`
turns each into the full arguments of its own single-player call; everything after works on those. Each entry is
read exactly as that call reads it (`read`), so its summary row is the one its own call states: games, the charted
stat's filtered and season averages, and the games over the line it counted, then each asked column's filtered
and season averages with their play-by-play coverage. When entries ask different questions, each row also states
its market and filters. Game rows include the closing lines used for counting. If the result would exceed the
cap, keep the same number of recent games for each entry.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from statsplus_mcp.api import APIError
from statsplus_mcp.auth_local import AuthError
from statsplus_mcp.provenance import merged
from statsplus_mcp.remote.token_provider import RemoteAuthError
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, answer_size, limit_lines
from statsplus_mcp.tools.game_logs import cell, coverage_lines, tracking_legend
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
READING_OWN = (
    "Reading: one row per entry, each its own question (market, line and filters): state each entry's games "
    "over its line (overall, last 5 and last 10), naming the line and its source, then the filtered vs season "
    "averages; fewer than 8 games is thin. An entry listed with a question, as refused or as unavailable gets "
    "no row: say so. The game rows are reference. Facts only. Under 150 words."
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
        source = ", ".join(
            row[key] for key in ("line_source", "line_provider", "line_game_date") if row.get(key)
        )
        over = f"over the line {line_text(row['line'])} ({source})"
    recent = [
        f"last {n} {row[key]}" for n, key in ((5, "over_line_last5"), (10, "over_line_last10")) if key in row
    ]
    return f"{row['games']} games; {averages}; {over} in {', '.join([row['over_line'], *recent])}{closes}."


def resolve(players: Sequence[str | BaseModel], shared: dict[str, Any]) -> list[dict[str, Any]]:
    """Each entry's full single-player arguments: the top-level ones, each replaced by the entry's own. A
    top-level `line` is for the top-level `market`, so an entry in another market without its own line takes
    the usual default."""

    resolved = []
    for entry in players:
        own = (
            {"player": entry}
            if isinstance(entry, str)
            else {k: v for k, v in entry if v is not None}  # field names, so `with` is `with_`
        )
        arguments = {**shared, **own, "player": own["player"].strip()}
        if arguments["market"] != shared["market"] and "line" not in own:
            arguments["line"] = None
        resolved.append(arguments)
    return resolved


def _question(entry: dict[str, Any]) -> str:
    """An entry's arguments other than the player, comparable across entries."""

    return json.dumps(to_jsonable_python({k: v for k, v in entry.items() if k != "player"}), sort_keys=True)


async def run(entries: list[dict[str, Any]], read: Callable[..., Awaitable[ToolOutput]]) -> ToolOutput:
    """`entries` from `resolve`; `read(**entry)` answers one as its own single-player call."""

    entries = list({_question(e) + e["player"]: e for e in entries}.values())  # identical entries once
    own_questions = len({_question(e) for e in entries}) > 1
    gate = asyncio.Semaphore(IN_FLIGHT)

    async def one(entry: dict[str, Any]) -> ToolOutput | Exception:
        """One entry's failure (a backend error, an answer this server cannot parse) is its alone; cancellation
        propagates."""
        if not entry["player"]:
            return ToolOutput({}, ["The entry names no player."], error=True)
        async with gate:
            try:
                return await read(**entry)
            except APIError as error:
                return error
            except (AuthError, RemoteAuthError):
                raise  # a sign-in failure is every entry's: the dispatch words it
            except (
                Exception
            ) as error:  # the log names the type only: a message or chain can carry credentials
                logger.warning("query_game_logs players: one entry's read failed (%s)", type(error).__name__)
                return error

    outputs = await asyncio.gather(*(one(e) for e in entries))
    if all(isinstance(o, APIError) for o in outputs):
        raise outputs[0]  # type: ignore[misc]  # one cause for every entry: the dispatch words it
    refused = [o for o in outputs if isinstance(o, ToolOutput) and o.error]
    if len(refused) == len(outputs):
        return ToolOutput({}, list(dict.fromkeys(line for o in refused for line in o.lines)), error=True)
    answered = [o for o in outputs if isinstance(o, ToolOutput) and "games" in o.data]
    first = answered[0].data if answered else None
    rows_of = [_entry(e, o, own_questions) for e, o in zip(entries, outputs, strict=True)]
    limits = list(dict.fromkeys(limit for o in answered for limit in o.data["limits"]))
    if own_questions:  # a limit of some entries only is stated under each of them
        limits = [limit for limit in limits if all(limit in o.data["limits"] for o in answered)]
        for row, o in zip(rows_of, outputs, strict=True):
            if "rows" in row and (own := [x for x in o.data["limits"] if x not in limits]):
                row["limits"] = own
    data: dict[str, Any] = {
        "season": first["applied"]["season"] if first else None,
        "players": rows_of,
        "limits": limits,
    }
    if not own_questions:  # one question for every player, stated once
        filters = first["applied"]["summary"] if first else None
        data = {"market": first["chart_stat"] if first else None, "filters": filters, **data}
        if first and first["applied"]["through"]:
            data["through"] = first["applied"]["through"]
    rows = max((len(e.get("rows", [])) for e in rows_of), default=0)
    output = _output(data, answered, rows)
    while rows and answer_size(output) > MAX_RESULT_CHARS - FOOTER_ROOM:
        rows = rows * 3 // 4
        output = _output(data, answered, rows)
    return output


def _entry(asked: dict[str, Any], output: ToolOutput | Exception, own_question: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {"asked": asked["player"]}
    if own_question:
        entry["market"] = asked["market"]
    if isinstance(output, Exception) and not isinstance(output, APIError):
        return entry | {"answer": "unavailable: CourtAI's answer could not be read."}
    if isinstance(output, APIError):
        return entry | {"answer": f"unavailable: CourtAI returned an error ({output.status} {output.code})."}
    if output.error:
        return entry | {"answer": "refused: " + " ".join(output.lines)}
    if (
        "games" not in output.data
    ):  # a needs_choice or a player CourtAI has no logs for, in his own call's words
        entry["answer"] = " ".join(output.lines)
        if "needs_choice" in output.data:
            entry["needs_choice"] = True
        return entry
    d = output.data
    player = d["player"]
    entry = {"player": player["name"]} if player["name"] else {"closest_match_to": player["closest_match_to"]}
    entry["team"] = player["team"]
    if own_question:
        applied = d["applied"]
        entry |= {
            "market": d["chart_stat"],
            "through": applied["through_words"],
            "filters": applied["summary"],
        }
    if "identity_warning" in player:
        entry["identity_warning"] = player["identity_warning"]
    entry |= summary(d)
    if entry["line_source"] == "posted_line":
        entry["line_provider"] = d["line"]["provider"]
        entry["line_game_date"] = d["line"]["game_date"]
    # A single-player result omits columns it already displays. These shorter rows need the original request.
    columns = list(dict.fromkeys(k for k in asked.get("columns") or () if k != d["chart_stat"]))
    if columns:  # each asked column's filtered and season averages, with each sample's play-by-play coverage
        for key in ("averages", "season_averages"):
            sample = d[key] or {}
            entry[key] = {k: sample.get(k) for k in columns}
            if coverage := sample.get("pbp_coverage"):
                entry[key]["pbp_coverage"] = coverage
    # The charted stat, any `columns` asked for, then minutes.
    stats = [d["chart_stat"], *columns, "MIN"]
    entry["rows"] = []
    for game in d["games"]:
        row = {k: game[k] for k in ("date", "opp", "home", *stats)}
        if "closing_line" in game:
            row["closing_line"] = game["closing_line"]
        entry["rows"].append(row)
    return entry


def _output(data: dict[str, Any], answered: list[ToolOutput], rows: int) -> ToolOutput:
    shown = {**data, "players": [_trimmed(e, rows) for e in data["players"]]}
    count, own_questions = len(data["players"]), "market" not in data
    chart = data.get("market")
    if not answered:
        lines = [f"Game logs for {count} {'entries' if own_questions else 'players'}: none answered."]
    elif own_questions:
        lines = [
            f"Game logs for {count} entries, {data['season']}, each with its own market, line and filters."
        ]
    else:
        cutoff = f", {answered[0].data['applied']['through_words']}" if data.get("through") else ""
        lines = [f"{chart} game logs for {count} players, {data['season']}{cutoff}: {data['filters']}."]
    lines += tracking_legend(dict.fromkeys(k for e in shown["players"] for k in e.get("averages", {})))
    for entry in shown["players"]:
        lines += _entry_lines(entry.get("market", chart), entry)
    reading = (READING_OWN if own_questions else READING) if answered else None
    output = ToolOutput(shown, lines + limit_lines(data["limits"]), reading=reading)
    output.as_of = merged(o.as_of for o in answered)
    output.season_context = answered[0].season_context if answered else None
    return output


def _trimmed(entry: dict[str, Any], rows: int) -> dict[str, Any]:
    if "rows" not in entry or len(entry["rows"]) <= rows:
        return entry
    return {**entry, "rows": entry["rows"][len(entry["rows"]) - rows :] if rows else []}


def _entry_lines(chart: str | None, entry: dict[str, Any]) -> list[str]:
    if "answer" in entry:
        market = f" ({entry['market']})" if "market" in entry else ""
        return [f'"{entry["asked"]}"{market}: {entry["answer"]}']
    assert chart is not None
    who = entry.get("player") or f'the closest match to "{entry["closest_match_to"]}"'
    warning = f" {entry['identity_warning']}." if "identity_warning" in entry else ""
    avg, season = entry.get("averages", {}), entry.get("season_averages", {})
    columns = "; ".join(
        f"{k} {cell(k, avg[k])} (season {cell(k, season[k])})" for k in avg if k != "pbp_coverage"
    )
    asked = f" Asked columns, filtered averages: {columns}." if columns else ""
    question = f", {chart}, {entry['through']}, {entry['filters']}" if "filters" in entry else ""
    lines = [f"{who} ({entry['team'] or 'team n/a'}){question}: {summary_text(chart, entry)}{asked}{warning}"]
    lines += [f"  {line}" for line in limit_lines(entry.get("limits", []))]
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
        stats = [k for k in row if k not in ("date", "opp", "home", "closing_line")]
        values = [f"{k} {cell(k, row[k])}" for k in stats]
        if close := row.get("closing_line"):
            values.append(f"closing line {line_text(close['value'])} ({close['book']})")
        elif "closing_line" in row:
            reason = "not counted" if "uncounted_games" in entry else "season average"
            values.append(f"no closing line ({reason})")
        lines.append(f"  {row['date']} {where} {row['opp']}: " + ", ".join(values))
    return lines
