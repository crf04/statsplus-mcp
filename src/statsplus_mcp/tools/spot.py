"""get_spot (crf04/statsplus#557): one player and market on one Slate date in one call, composed from the reads
behind get_board, get_rotation, get_injuries, get_matchup and query_game_logs.

The reads run concurrently in two waves: his game logs (which name his team and the line), his rotation and
the day's injury report first; then, with his team, the board, his Matchup and his game logs without each
teammate the report lists as Out. Each section names the tool and arguments to drill in with. A section whose
read fails is said to be unavailable and the others still answer. Facts only: nothing here judges the spot.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from statsplus_mcp.api import APIError
from statsplus_mcp.provenance import merged
from statsplus_mcp.results import Aside, ToolOutput
from statsplus_mcp.tools.game_logs import _line_text
from statsplus_mcp.tools.game_logs_players import summary, summary_text
from statsplus_mcp.tools.injuries import _line as injury_line

DESCRIPTION = (
    "Use for how one player looks against his line in one market on a Slate date ('how does X look against "
    "his points line tonight'), instead of chaining get_board, get_rotation, get_injuries, get_matchup and "
    "query_game_logs. One call returns four sections, read concurrently: Lines (every source's posted line "
    "for him in `market` with today's sportsbook movement, from get_board with `moves`); Minutes and role (his "
    "minutes and starts over his team's last 10 games, from get_rotation, and his teammates on the day's "
    "official injury report with their status, from get_injuries); Matchup (the market's Matchup Score and its "
    "drivers, from get_matchup); Game logs at the line (the games over his posted line, or `line` when given, "
    "over the season and his last 10, and the same split without each teammate listed Out that day when it "
    "has at least 3 games, from query_game_logs with `without`). Each section names the tool and arguments to "
    "drill in with; a section whose read fails is marked unavailable and the others still answer. Facts "
    "only: it never says to take a side and never grades the spot. Prices are quoted as posted, never as a "
    "probability, value or edge. Cannot answer: picks, predictions or probabilities; several players or a whole "
    "Slate in one call (get_board scans a market's lines; query_game_logs with `players` compares game logs)."
)
READING = (
    "Reading: lead with his line and the games over it (season and last 10), naming the line's source; then "
    "his minutes and starts, the teammates listed Out and his games without them, then the Matchup Score with "
    "its drivers. Say which section is unavailable, if any. Facts only: never say to take a side, never "
    "grade it. Offer one drill-in from a section's named call. Under 200 words."
)
LAST_N = 10  # his team's last N games for the minutes section
MIN_SPLIT_GAMES = 3  # a `without` split shown with fewer games says nothing


@dataclass(frozen=True)
class Reads:
    """The reads a spot is made of, each the `*_output` function of the tool it names."""

    game_logs: Callable[..., Awaitable[ToolOutput]]  # query_game_logs' arguments beyond player/market/date
    rotation: Callable[[], Awaitable[ToolOutput]]
    injuries: Callable[[], Awaitable[ToolOutput]]
    board: Callable[[str, bool], Awaitable[ToolOutput]]  # (team, moves)
    matchup: Callable[[str], Awaitable[ToolOutput]]  # (team)


Read = ToolOutput | APIError


async def _attempt(read: Callable[[], Awaitable[ToolOutput]]) -> Read:
    try:
        return await read()
    except APIError as error:
        return error


def _call(tool: str, **arguments: Any) -> str:
    """A drill-in call as the agent would make it, e.g. `get_board(market='PTS', team='DET', moves=true)`."""

    def value(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, list):
            return "[" + ", ".join(value(x) for x in v) + "]"
        return repr(v) if isinstance(v, str) else _line_text(v) if isinstance(v, float) else str(v)

    return f"{tool}(" + ", ".join(f"{k}={value(v)}" for k, v in arguments.items() if v is not None) + ")"


def _unavailable(read: Read | None, why: str | None = None) -> str | None:
    """Why a section's read gave nothing to show, or None when it answered."""

    if isinstance(read, APIError):
        return f"CourtAI returned an error ({read.status} {read.code})"
    if read is None:
        return why
    if read.error or read.unavailable == "all":
        return " ".join(read.lines)
    return None


def _text(output: ToolOutput) -> list[str]:
    """A section's lines: the tool's own answer without its framing asides (team context, links)."""

    return [line for line in output.lines if not isinstance(line, Aside)]


async def run(
    player: str, market: str, date: str | None, day: str, line: float | None, reads: Reads
) -> ToolOutput:
    logs, rotation, injuries = await asyncio.gather(
        _attempt(lambda: reads.game_logs(line=line)), _attempt(reads.rotation), _attempt(reads.injuries)
    )
    if isinstance(logs, ToolOutput) and not logs.error and "games" not in logs.data:
        return logs  # a needs_choice or a name CourtAI has no logs for: ask before reading the rest
    if isinstance(logs, ToolOutput) and logs.error:
        return logs  # an argument the logs refuse is the call's
    if all(isinstance(r, APIError) for r in (logs, rotation, injuries)):
        raise logs  # type: ignore[misc]  # one cause for every read: the dispatch words it
    answered_logs = logs if isinstance(logs, ToolOutput) else None
    name = answered_logs.data["player"]["name"] if answered_logs else None
    team = answered_logs.data["player"]["team"] if answered_logs else None
    out = _out_teammates(injuries, team, name)

    async def board() -> ToolOutput:
        moved = await reads.board(team, True)  # type: ignore[arg-type]
        if moved.unavailable != "all":
            return moved
        plain = await reads.board(team, False)  # type: ignore[arg-type]
        plain.lines.append(f"Line movement unavailable: {' '.join(moved.lines)}")
        return plain

    second: list[Read | None] = [None, None, *([None] * len(out))]
    if team:
        # A split is counted over the line its own call would use: the named `line`, else his posted line.
        second = list(
            await asyncio.gather(
                _attempt(board),
                _attempt(lambda: reads.matchup(team)),
                *(_attempt(lambda t=t: reads.game_logs(line=line, without=[t])) for t in out),
            )
        )
    board_read, matchup_read, splits = second[0], second[1], second[2:]
    no_team = "his team is unknown because his game logs did not answer"

    sections: dict[str, Any] = {}
    lines: list[str] = []
    used: list[ToolOutput] = []

    def section(key: str, title: str, parts: list[tuple[str, Read | None, list[str]]]) -> None:
        """One section of (drill-in call, read, its lines) parts; a part whose read failed says so instead."""

        reasons = []
        lines.extend(["", f"# {title} (drill in: {'; '.join(drill for drill, _, _ in parts)})"])
        for drill, read, body in parts:
            reason = _unavailable(read, no_team)
            if reason:
                reasons.append(f"{drill}: {reason}")
                lines.append(f"Unavailable, {drill}: {reason}.")
                continue
            lines.extend(body)
            if isinstance(read, ToolOutput):
                used.append(read)
        sections[key] = {"drill_in": [drill for drill, _, _ in parts]} | (
            {"unavailable": reasons} if reasons else {}
        )

    def text(read: Read | None) -> list[str]:
        return _text(read) if isinstance(read, ToolOutput) else []

    section(
        "lines",
        "Lines",
        [(_call("get_board", date=date, market=market, team=team, moves=True), board_read, text(board_read))],
    )
    section(
        "minutes",
        "Minutes and role",
        [
            (_call("get_rotation", player=player, last_n=LAST_N), rotation, text(rotation)),
            (
                _call("get_injuries", date=day, team=team),
                injuries if team else None,
                _injury_lines(injuries, team, day) if isinstance(injuries, ToolOutput) else [],
            ),
        ],
    )
    section(
        "matchup",
        "Matchup",
        [
            (
                _call("get_matchup", game=team, date=date, player=player, market=market),
                matchup_read,
                text(matchup_read),
            )
        ],
    )
    logs_body, logs_data = (
        _logs_section(
            answered_logs,
            market,
            out,
            splits,
            lambda t: _call(
                "query_game_logs", player=player, market=market, date=date, line=line, without=[t]
            ),
        )
        if answered_logs
        else ([], {})
    )
    section(
        "game_logs",
        "Game logs at the line",
        [(_call("query_game_logs", player=player, market=market, date=date, line=line), logs, logs_body)],
    )
    if answered_logs:
        sections["game_logs"] |= logs_data
        used += [s for s in splits if isinstance(s, ToolOutput) and not s.error]

    who = name or player
    data = {"player": who, "team": team, "market": market, "date": day, "sections": sections}
    head = f"{who} ({team or 'team n/a'}), {market}, {day}: four sections, each read for this call."
    output = ToolOutput(data, [head, *lines], reading=READING)
    output.as_of = merged(o.as_of for o in used)
    output.season_context = answered_logs.season_context if answered_logs else None
    if any("unavailable" in s for s in sections.values()):
        output.unavailable = "part"
    return output


def _out_teammates(injuries: Read, team: str | None, name: str | None) -> list[str]:
    """His teammates the day's report lists as Out, in the report's order."""

    if not team or not isinstance(injuries, ToolOutput) or injuries.unavailable:
        return []
    return [
        i["player"]
        for i in injuries.data.get("injuries", [])
        if i["team"] == team and i["status"] == "Out" and i["player"] and i["player"] != name
    ]


def _injury_lines(injuries: ToolOutput, team: str | None, day: str) -> list[str]:
    entries = [i for i in injuries.data.get("injuries", []) if i["team"] == team]
    if not entries:
        return [f"No {team} player is on the {day} official NBA injury report."]
    return [
        f"{day} official NBA injury report for {team}: {len(entries)} players listed.",
        *map(injury_line, entries),
    ]


def _logs_section(
    logs: ToolOutput, market: str, out: list[str], splits: list[Read | None], drill: Callable[[str], str]
) -> tuple[list[str], dict[str, Any]]:
    """His season and last 10 over the line, then the same without each teammate listed Out (`out`), each split
    with the call that reads it."""

    d = logs.data
    season = summary(d)
    body = [f"Line: {d['line']['note']}", f"This season: {summary_text(market, season)}"]
    without: list[dict[str, Any]] = []
    for teammate, split in zip(out, splits, strict=True):
        head = f"Without {teammate} (Out today; {drill(teammate)}):"
        if not isinstance(split, ToolOutput) or "games" not in split.data:
            reason = _unavailable(split) or " ".join(split.lines if isinstance(split, ToolOutput) else [])
            without.append({"teammate": teammate, "drill_in": drill(teammate), "unavailable": reason})
            body.append(f"{head} unavailable: {reason}")
            continue
        row = summary(split.data)
        if row["games"] < MIN_SPLIT_GAMES:
            without.append({"teammate": teammate, "drill_in": drill(teammate), "games": row["games"]})
            body.append(f"{head} {row['games']} games, fewer than {MIN_SPLIT_GAMES}, so no split is shown.")
            continue
        without.append({"teammate": teammate, "drill_in": drill(teammate), **row})
        body.append(f"{head} {summary_text(market, row)}")
    if not out:
        body.append("No teammate is listed Out on the day's report, so there is no without split.")
    return body, {"season": season} | ({"without": without} if without else {})
