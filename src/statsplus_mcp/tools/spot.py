"""get_spot (crf04/statsplus#557): one player and market on one Slate date in one call, composed from the reads
behind get_board, get_rotation, get_injuries, get_matchup and query_game_logs, plus CourtAI's minutes read for the
date when one is stored (get_minutes, crf04/statsplus#574).

His game logs, his rotation, the day's injury report and the date's minutes read start at once. The board and
his Matchup start as soon as his team is known (from whichever of his game logs and rotation names it first), and his game logs without each teammate the report lists
as Out start as soon as both the logs and the report have answered, so the call takes its longest chain of
dependent reads, not the sum of rounds. Each section names the tool and arguments to drill in with. A section
whose read fails, whatever the failure, is said to be unavailable and the others still answer. Facts only:
nothing here judges the spot.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from statsplus_mcp.api import APIError
from statsplus_mcp.auth_local import AuthError
from statsplus_mcp.provenance import merged
from statsplus_mcp.remote.token_provider import RemoteAuthError
from statsplus_mcp.resolve import normalize
from statsplus_mcp.results import Aside, ToolOutput
from statsplus_mcp.tools.board import SOURCE_NAMES, Row
from statsplus_mcp.tools.game_logs_players import summary, summary_text
from statsplus_mcp.tools.injuries import injury_line
from statsplus_mcp.tools.kalshi_ladder import LadderRead
from statsplus_mcp.tools.line_prices import line_text
from statsplus_mcp.tools.minutes import PlayerProjection, Slate, projection, projection_lines, read_at

logger = logging.getLogger(__name__)
T = TypeVar("T")

READING = (
    "Reading: this is a preview. If the user asked what you think of the line (do you like the over, should I "
    "take it), a deep dive or prop research, do not answer yet: first make at least two more calls on what "
    "stands out here (a teammate Out, a change in minutes or role, a strong Matchup driver, a line that moved or "
    "differs between sources), such as query_game_logs with that `without`, `vs` or `minutes`, or get_rotation, "
    "get_injury_scenarios or get_on_off. Otherwise it is a quick look: answer in under 200 words, with his line "
    "and its source, the season's games over it, his minutes, the teammates listed Out, and the Matchup Score "
    "with its one main driver; name the total, spread, pace or rest only when one is unusual, and end with the "
    "one drill-in that matters most. Say which section is unavailable, if any. Facts only: never say to take a "
    "side, never grade it."
)
CARD_LINE = (
    "The user sees this answer's card with its numbers, so for a quick look this overrides the Reading line's "
    "length and contents: 1-3 sentences with the takeaway and the one drill-in that matters most, no tables or "
    "lists of the card's numbers. It changes nothing for a judgment, a deep dive or prop research: make the "
    "further calls first."
)
LADDER_READING = (
    "Reading: the user asked for his Kalshi ladder, so answer with that: every line with both prices as posted, "
    "named as Kalshi's, with how long ago it was read, never as a probability, a value or an edge. Kalshi's bet "
    "slip link opens its main line only, so offer none for another rung. The rest of this answer is context; use "
    "it only for what else the user asked. Facts only: never say to take a side."
)
LADDER_CARD_LINE = (
    "The user sees a card of the rest of this answer, but not the Kalshi ladder: list the ladder in full, his main "
    "line included, and repeat none of the card's other numbers."
)
LAST_N = 10  # his team's last N games for the minutes section
LINK_NAMES = {"fanduel": "FanDuel (New York)"}  # its ids are one state's
VIEW = "courtai/spot"  # the card's data, in the result's `_meta` (see `_view`)
CARD_DRIVERS = CARD_MISSING = 3
SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}  # not "v": V.J. Edgecombe
ROTATION_MINUTES = 10  # an Out teammate under this many minutes a game is listed, not drawn
MIN_SPLIT_GAMES = 3  # a `without` split shown with fewer games says nothing


@dataclass(frozen=True)
class Reads:
    """The reads a spot is made of, each the `*_output` function of the tool it names."""

    game_logs: Callable[..., Awaitable[ToolOutput]]  # query_game_logs' arguments beyond player/market/date
    rotation: Callable[[], Awaitable[ToolOutput]]
    injuries: Callable[[], Awaitable[ToolOutput]]
    minutes: Callable[[], Awaitable[Slate | None]]  # the date's minutes read; None when none is stored
    board: Callable[[str, bool], Awaitable[ToolOutput]]  # (team, moves)
    matchup: Callable[[str], Awaitable[ToolOutput]]  # (team)
    ladder: LadderRead | None = None  # the board's read when his Kalshi ladder is asked for


Read = ToolOutput | Exception  # a read's answer, or why it gave none


async def _attempt(read: Callable[[], Awaitable[T]]) -> T | Exception:
    """Any failure of one read (a backend error, an answer this server cannot parse) is that section's alone.
    Cancellation and a sign-in failure are not a section's: they propagate, so the dispatch words them. The log
    names the exception's type only, never its message or chain, which can carry credentials."""

    try:
        return await read()
    except APIError as error:
        return error
    except (AuthError, RemoteAuthError):
        raise
    except Exception as error:
        logger.warning("get_spot: a section's read failed (%s)", type(error).__name__)
        return error


def _call(tool: str, **arguments: Any) -> str:
    """A drill-in call as the agent would make it, e.g. `get_board(market='PTS', team='DET', moves=true)`."""

    def value(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, list):
            return "[" + ", ".join(value(x) for x in v) + "]"
        return repr(v) if isinstance(v, str) else line_text(v) if isinstance(v, float) else str(v)

    return f"{tool}(" + ", ".join(f"{k}={value(v)}" for k, v in arguments.items() if v is not None) + ")"


def _unavailable(read: Read | None, why: str | None = None) -> str | None:
    """Why a section's read gave nothing to show, or None when it answered."""

    if isinstance(read, APIError):
        return f"CourtAI returned an error ({read.status} {read.code})"
    if isinstance(read, Exception):
        return "CourtAI's answer could not be read"
    if read is None:
        return why
    if read.error or read.unavailable == "all":
        return " ".join(read.lines)
    return None


def _text(output: ToolOutput) -> list[str]:
    """A section's lines: the tool's own answer without its framing asides (links)."""

    return [line for line in output.lines if not isinstance(line, Aside)]


def _team(read: Read | None) -> str | None:
    """The team an answered game-log or rotation read names for him."""

    if not isinstance(read, ToolOutput) or read.error:
        return None
    return (read.data.get("player") or {}).get("team")


def _refused(logs: Read) -> bool:
    """A needs_choice, a name CourtAI does not know, or an argument the logs refuse: the spot stops there."""

    return isinstance(logs, ToolOutput) and (
        logs.error or ("games" not in logs.data and not logs.data.get("in_player_list"))
    )


def _unconfirmed(logs: Read) -> ToolOutput | None:
    """The answer to a name the game logs only matched to their closest player: who that is is not known, and
    every other section would find its own player by the typed name, so no spot is built (crf04/statsplus#648)."""

    if not isinstance(logs, ToolOutput) or "games" not in logs.data or logs.data["player"]["name"]:
        return None
    typed, close = logs.data["player"]["closest_match_to"], logs.data.get("suggestions")
    ask = (
        f"Close names: {', '.join(close)}. Ask again with one of them" if close else "Check it and ask again"
    )
    data = {"player_not_found": typed} | ({"suggestions": close} if close else {})
    return ToolOutput(
        data, [f'CourtAI could not confirm which player "{typed}" is, so there is no spot. {ask}.']
    )


async def run(
    player: str, market: str, date: str | None, day: str, line: float | None, reads: Reads
) -> ToolOutput:
    started: list[asyncio.Task[Any]] = []

    def start(read: Callable[[], Coroutine[Any, Any, T]]) -> asyncio.Task[T | Exception]:
        task = asyncio.ensure_future(_attempt(read))
        started.append(task)
        return task

    async def board() -> ToolOutput:
        moved = await reads.board(team, True)  # type: ignore[arg-type]
        if moved.unavailable != "all":
            return moved
        plain = await reads.board(team, False)  # type: ignore[arg-type]
        plain.lines.append(f"Line movement unavailable: {' '.join(moved.lines)}")
        return plain

    try:
        logs_task = start(lambda: reads.game_logs(line=line))
        rotation_task, injuries_task = start(reads.rotation), start(reads.injuries)
        minutes_task = start(reads.minutes)
        # The board and Matchup need his team: take it from whichever of his logs and rotation names it first.
        team: str | None = None
        waiting = {logs_task, rotation_task}
        while team is None and waiting:
            done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                answer = task.result()
                if task is logs_task and _refused(answer):
                    return answer  # type: ignore[return-value]  # nothing else is read for a refused name
                if task is logs_task and isinstance(answer, ToolOutput) and "games" not in answer.data:
                    continue  # logs without games name no team
                team = team or _team(answer)
        board_task = start(board) if team else None
        matchup_task = start(lambda: reads.matchup(team)) if team else None  # type: ignore[arg-type]
        logs = await logs_task
        if _refused(logs):
            return logs  # type: ignore[return-value]
        if unconfirmed := _unconfirmed(logs):
            return unconfirmed
        answered_logs = logs if isinstance(logs, ToolOutput) and "games" in logs.data else None
        name = answered_logs.data["player"]["name"] if answered_logs else None
        injuries = await injuries_task
        out = _out_teammates(injuries, team, name)
        # A split is counted over the line its own call would use: the named `line`, else his posted line.
        split_tasks = [
            start(lambda t=t: reads.game_logs(line=line, without=[t])) for t in (out or []) if answered_logs
        ]
        rotation = await rotation_task
        board_read = await board_task if board_task else None
        matchup_read = await matchup_task if matchup_task else None
        splits: list[Read | None] = [await t for t in split_tasks]
        slate = await minutes_task
        # His logs and rotation both failed, so no team was named and nothing else could be read about him.
        if (
            isinstance(logs, APIError)
            and isinstance(rotation, APIError)
            and _projected(slate, player, None) is None
        ):
            raise logs  # the dispatch words it
    finally:
        for task in started:
            task.cancel()
        await asyncio.gather(*started, return_exceptions=True)  # no read outlives the call
    no_team = "neither his game logs nor his rotation named his team"

    sections: dict[str, Any] = {}
    lines: list[str] = []
    used: list[ToolOutput] = []

    def section(
        key: str, title: str, parts: list[tuple[str, Read | None, list[str]]], why: str = no_team
    ) -> None:
        """One section of (drill-in call, read, its lines) parts; a part whose read failed, or that had no read
        (for `why`), says so instead."""

        reasons = []
        lines.extend(["", f"# {title} (drill in: {'; '.join(drill for drill, _, _ in parts)})"])
        for drill, read, body in parts:
            reason = _unavailable(read, why)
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

    links = _bet_links(board_read, name or player, team)
    # Without his logs, the rotation has his bare name: `player` may be typed as 'Name (TEAM)'.
    listed = name or (isinstance(rotation, ToolOutput) and (rotation.data.get("player") or {}).get("name"))
    ladder, ladder_lines = reads.ladder.of(listed or player, team, market) if reads.ladder else ({}, [])
    section(
        "lines",
        "Lines",
        [
            (
                _call("get_board", date=date, market=market, team=team, moves=True),
                board_read,
                [*text(board_read), *ladder_lines, *_link_lines(links)],
            )
        ],
    )
    if links:
        sections["lines"]["bet_links"] = links
    if ladder and "unavailable" not in sections["lines"]:  # without a board there was no ladder read
        sections["lines"]["kalshi_ladder"] = ladder
    projected = _projected(slate, name or player, team)
    tonight = _tonight(projected, injuries) if projected else None
    minutes_parts = [
        (_call("get_rotation", player=player, last_n=LAST_N), rotation, text(rotation)),
        (
            _call("get_injuries", date=day, team=team),
            injuries if team else None,
            _injury_lines(injuries, team, day) if isinstance(injuries, ToolOutput) else [],
        ),
    ]
    # No minutes read stored for the date, or none for him: the section stays as it was.
    if isinstance(slate, Exception) or projected:
        read: Read = slate  # type: ignore[assignment]
        if projected and tonight:
            entry, told = projection_lines(projected, slate)  # type: ignore[arg-type]
            read = ToolOutput(entry, [*told, *tonight.lines])
        minutes_parts.append((_call("get_minutes", date=day, player=player), read, text(read)))
    section("minutes", "Minutes and role", minutes_parts)
    if projected:
        sections["minutes"]["projection"] = read.data  # type: ignore[union-attr]
    matched = matchup_read.data.get("player") if isinstance(matchup_read, ToolOutput) else None
    opponent = matched.get("opponent") if isinstance(matched, dict) else None
    section(
        "matchup",
        "Matchup",
        [
            (
                _call("get_matchup", game=team, date=date, player=player, market=market),
                matchup_read,
                # With its team context and game line, Asides that `brief` leaves out.
                matchup_read.lines if isinstance(matchup_read, ToolOutput) else [],
            ),
            (
                _call("get_injuries", date=day, team=opponent),
                injuries if opponent else None,
                # An empty report is said once, in the minutes section.
                _injury_lines(injuries, opponent, day)
                if isinstance(injuries, ToolOutput) and injuries.data.get("injuries")
                else [],
            ),
        ],
        why="the Matchup read did not name his opponent" if team else no_team,
    )
    logs_body, logs_data = (
        _logs_section(
            answered_logs,
            market,
            out,
            injuries,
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
        [
            (
                _call("query_game_logs", player=player, market=market, date=date, line=line),
                None if isinstance(logs, ToolOutput) and not answered_logs else logs,
                logs_body,
            )
        ],
        why=" ".join(logs.lines) if isinstance(logs, ToolOutput) else no_team,
    )
    if answered_logs:
        sections["game_logs"] |= logs_data
        used += [s for s in splits if isinstance(s, ToolOutput) and not s.error]

    who = name or player
    data = {"player": who, "team": team, "market": market, "date": day, "sections": sections}
    head = f"{who} ({team or 'team n/a'}), {market}, {day}: four sections, each read for this call."
    output = ToolOutput(data, [head, *lines], reading=LADDER_READING if reads.ladder else READING)
    if answered_logs and answered_logs.data["games"]:  # the card is his games: without them there is none
        output.card, output.card_line = True, LADDER_CARD_LINE if reads.ladder else CARD_LINE
        output.meta = {
            VIEW: _view(
                answered_logs.data, sections, board_read, matchup_read, rotation, injuries, team, opponent
            )
            | {
                "missing": _missing(answered_logs, out or [], splits, injuries, team),
                "projected": list(tonight.cases) if tonight else [],
                "projection_made": read_at(slate) if projected else None,  # type: ignore[arg-type]
            }
        }
    output.as_of = merged(o.as_of for o in used)
    output.season_context = answered_logs.season_context if answered_logs else None
    if any("unavailable" in s for s in sections.values()):
        output.unavailable = "part"
    return output


def _projected(slate: Slate | Exception | None, query: str, team: str | None) -> PlayerProjection | None:
    """His read on the date's minutes read (get_minutes'), or None when there is none to show."""

    if not isinstance(slate, Slate):
        return None
    found = projection(slate, f"{query} ({team})" if team else query)
    return found if isinstance(found, PlayerProjection) else None


def _out_teammates(injuries: Read, team: str | None, name: str | None) -> list[str] | None:
    """His teammates the day's report lists as Out, in the report's order; None when the report was not read."""

    if not team or not isinstance(injuries, ToolOutput) or injuries.error or injuries.unavailable:
        return None
    return [
        i["player"]
        for i in injuries.data.get("injuries", [])
        if i["team"] == team and i["status"] == "Out" and i["player"] and i["player"] != name
    ]


def _injury_lines(injuries: ToolOutput, team: str | None, day: str) -> list[str]:
    if not injuries.data.get("injuries"):
        return _text(
            injuries
        )  # nothing stored for the day: get_injuries' own words say what that does not mean
    entries = [i for i in injuries.data["injuries"] if i["team"] == team]
    if not entries:
        return [f"No {team} player is on the {day} official NBA injury report."]
    return [
        f"{day} official NBA injury report for {team}: {len(entries)} players listed.",
        *map(injury_line, entries),
    ]


def _season_summary(logs: ToolOutput) -> dict[str, Any]:
    """The games over the line without the last 5 and last 10 counts: in a preview, a short window picks the
    story. query_game_logs has them."""

    return {k: v for k, v in summary(logs.data).items() if k not in ("over_line_last5", "over_line_last10")}


def _logs_section(
    logs: ToolOutput,
    market: str,
    out: list[str] | None,
    injuries: Read,
    splits: list[Read | None],
    drill: Callable[[str], str],
) -> tuple[list[str], dict[str, Any]]:
    """His season over the line, then the same without each teammate listed Out (`out`, None when the
    day's report was not read), each split with the call that reads it."""

    d = logs.data
    season = _season_summary(logs)
    body = [f"Line: {d['line']['note']}", f"This season: {summary_text(market, season)}"]
    without: list[dict[str, Any]] = []
    for teammate, split in zip(out or [], splits, strict=True):
        head = f"Without {teammate} (Out today; {drill(teammate)}):"
        if not isinstance(split, ToolOutput) or "games" not in split.data:
            reason = _unavailable(split) or " ".join(split.lines if isinstance(split, ToolOutput) else [])
            without.append({"teammate": teammate, "drill_in": drill(teammate), "unavailable": reason})
            body.append(f"{head} unavailable: {reason}")
            continue
        row = _season_summary(split)
        if row["games"] < MIN_SPLIT_GAMES:
            without.append({"teammate": teammate, "drill_in": drill(teammate), "games": row["games"]})
            body.append(f"{head} {row['games']} games, fewer than {MIN_SPLIT_GAMES}, so no split is shown.")
            continue
        without.append({"teammate": teammate, "drill_in": drill(teammate), **row})
        body.append(f"{head} {summary_text(market, row)}")
    if out is None:
        body.append("Who is Out today is unknown, so there is no without split.")
    elif not out and not injuries.data.get("injuries"):  # type: ignore[union-attr]
        body.append("The day's injury report has no entries, so there is no without split.")
    elif not out:
        body.append("No teammate is listed Out on the day's report, so there is no without split.")
    return body, {"season": season} | ({"without": without} if without else {})


def _view(
    logs: dict[str, Any],
    sections: dict[str, Any],
    board: Read | None,
    matchup: Read | None,
    rotation: Read | None,
    injuries: Read,
    team: str | None,
    opponent: str | None,
) -> dict[str, Any]:
    """The card's data (crf04/statsplus#582), card-only: the text states every fact in it but the game rows,
    which stay out so that an answer does not read a story into his last few. A section that did not answer
    leaves its part None."""

    stat, line = logs["chart_stat"], logs["line"]
    counted = (logs["display"] or {}).get("line")
    # What a game without a closing line of its own is counted against.
    every = line.get("season_average_value") if line["source"] == "closing" else counted
    season = sections["game_logs"]["season"]
    read = matchup.data if isinstance(matchup, ToolOutput) else {}
    scored = next((m for m in read.get("markets") or [] if m["market"] == read.get("asked_market")), None)
    minutes = rotation.data.get("season_summary") if isinstance(rotation, ToolOutput) else None
    listed = (
        None
        if not isinstance(injuries, ToolOutput) or injuries.error or injuries.unavailable
        else [
            {"player": i["player"], "team": i["team"], "status": i["status"]}
            for i in injuries.data.get("injuries", [])
            if i["team"] in (team, opponent)
        ]
    )
    context = {t["team"]: t for t in read.get("game_context") or []}
    game = read.get("game")  # the asked text, not a game, when his team has none on the Slate
    return {
        "stat": stat,
        "opponent": opponent,
        "game": game["label"] if isinstance(game, dict) else None,
        "line": {"value": counted, "source": line["source"]},
        "posted": _quotes(board, logs["player"]["name"], team),
        "season": {k: season[k] for k in ("games", "season_average", "over_line")},
        "minutes": minutes.get("minutes") if minutes else None,
        "games": [
            {
                "date": g["date"],
                "opp": g["opp"],
                "home": g["home"],
                "value": g[stat],
                "MIN": g["MIN"],
                "line": g["closing_line"]["value"] if g.get("closing_line") else every,
            }
            for g in logs["games"]
        ],
        "score": scored["season"] if scored else None,
        "drivers": [
            {k: d[k] for k in ("slice", "diet_share", "vs_league")}
            for d in sorted(scored["drivers"], key=_contribution, reverse=True)[:CARD_DRIVERS]
        ]
        if scored
        else [],
        "teams": [_team_view(context[t]) for t in (team, opponent) if t in context],
        "game_line": g if (g := read.get("game_line")) and g["stored"] else None,
        "report": isinstance(injuries, ToolOutput) and bool(injuries.data.get("injuries")),
        "injuries": listed,
    }


def _missing(
    logs: ToolOutput, out: list[str], splits: list[Read | None], injuries: Read, team: str | None
) -> list[dict[str, Any]]:
    """The Out teammates the card draws under his games, in the report's order (most minutes first): the games
    each missed and what he did in them, with no count over the line under MIN_SPLIT_GAMES. Left to the list of
    who is out: a small role, a read that failed, and a teammate out all season, whose split is his season."""

    listed = injuries.data.get("injuries", []) if isinstance(injuries, ToolOutput) else []
    minutes = {
        i["player"]: i.get("prior_average_minutes") if i["average_minutes"] is None else i["average_minutes"]
        for i in listed
        if i["team"] == team
    }
    drawn: list[dict[str, Any]] = []
    for teammate, split in zip(out, splits, strict=False):  # no splits were read without his own logs
        if not isinstance(split, ToolOutput) or "games" not in split.data:
            continue
        average, missed = minutes.get(teammate), [g["date"] for g in split.data["games"]]
        if (average is not None and average < ROTATION_MINUTES) or len(missed) >= len(logs.data["games"]):
            continue
        row = _season_summary(split) if len(missed) >= MIN_SPLIT_GAMES else {}
        drawn.append(
            {"player": teammate, "missed": missed}
            | {"average": row.get("average"), "over_line": row.get("over_line")}
        )
    return drawn[:CARD_MISSING]


def _same_name(name: str) -> str:
    """A name without its punctuation, spacing or suffix: the minutes read's 'PJ Washington' is the injury
    report's 'P.J. Washington'."""

    return "".join(word for word in normalize(name).split() if word not in SUFFIXES)


@dataclass(frozen=True)
class Tonight:
    """His projected minutes in the cases of the minutes read that the day's injury report still allows."""

    cases: tuple[dict[str, Any], ...]  # {min, lo, hi, without: who sits, of those still in doubt}
    settled: tuple[str, ...]  # the read's questionable teammates the report has since ruled Out

    @property
    def lines(self) -> list[str]:
        """The cases in words once the report has settled one, since the read's own lines still have it open."""

        if not self.settled:
            return []
        said = f"With {' and '.join(self.settled)} Out on the day's injury report, CourtAI's minutes read is"
        return [
            f"{said} {_minutes(c)}{''.join(f' if {name} also sits' for name in c['without'])}."
            for c in self.cases
        ]


def _minutes(case: dict[str, Any]) -> str:
    return f"{case['min']:.1f} min ({case['lo']:.1f}–{case['hi']:.1f})"


def _tonight(found: PlayerProjection, injuries: Read) -> Tonight:
    """A teammate the report lists Out sits and one it lists Available plays. The first case has everyone still
    in doubt playing; then one for each of them sitting alone, when that moves his minutes. The read's own lines
    have the cases where several sit."""

    listed = injuries.data.get("injuries", []) if isinstance(injuries, ToolOutput) else []
    known = {
        _same_name(i["player"]): i["status"] == "Available"
        for i in listed
        if i["team"] == found.team.code and i["player"] and i["status"] in ("Out", "Available")
    }
    cases: list[dict[str, Any]] = []
    for case in found.team.scenarios:
        read = case.read(found.name)
        without = [name for name in case.sitting if _same_name(name) not in known]
        ruled_out = any(known.get(_same_name(name), plays) != plays for name, plays in case.plays)
        if read is None or found.name in case.sitting or ruled_out or len(without) > 1:
            continue
        if without and cases and not cases[0]["without"] and cases[0]["min"] == read.min:
            continue
        cases.append({"min": read.min, "lo": read.lo, "hi": read.hi, "without": without})
    settled = [name for name in found.team.questionable if known.get(_same_name(name)) is False]
    return Tonight(tuple(cases), tuple(settled))


def _row(board: Read | None, name: str, team: str | None) -> Row | None:
    """His row on the board the Lines section shows."""

    rows = board.parts or [] if isinstance(board, ToolOutput) else []
    return next((r for r in rows if r.team == team and normalize(r.name) == normalize(name)), None)


def _bet_links(board: Read | None, name: str, team: str | None) -> list[dict[str, Any]]:
    """His row's bet-slip links with the line each opens (crf04/statsplus#607), both sides or neither."""

    row = _row(board, name, team)
    return [
        {
            "source": LINK_NAMES.get(key, SOURCE_NAMES[key]),
            "line": row.cells[SOURCE_NAMES[key]][0]["line"],
            "over": sides["over"],
            "under": sides["under"],
        }
        for key, sides in ((row.links if row else None) or {}).items()
        if SOURCE_NAMES.get(key) in row.cells  # type: ignore[union-attr]
    ]


def _link_lines(links: list[dict[str, Any]]) -> list[str]:
    if not links:
        return []
    return [
        "Links that open his line in the source's bet slip, for the user to review there. Give them when the user "
        "asks to open or place a line, always the over and the under together, never as a suggestion:",
        *(f"- {x['source']} {line_text(x['line'])}: over {x['over']} | under {x['under']}" for x in links),
    ]


def _quotes(board: Read | None, name: str, team: str | None) -> list[dict[str, Any]]:
    """His row on the board, one entry per source, without a line the backend labels as not that source's line
    for him."""

    row = _row(board, name, team)
    return [
        {"source": source, "stale": bool(e.get("stale"))} | {k: e[k] for k in ("line", "over", "under")}
        for source, entries in (row.cells if row else {}).items()
        for e in entries
        if "label" not in e
    ]


def _contribution(driver: dict[str, Any]) -> float:
    return abs(float((driver.get("contribution") or "0%").rstrip("%")))


def _team_view(t: dict[str, Any]) -> dict[str, Any]:
    ratings = t["season_ratings"]
    return {
        "team": t["team"],
        **{k: ratings[k] for k in ("pace", "off_rating", "def_rating")},
        "rest_days": t["rest"]["rest_days"],
        "back_to_back": t["rest"]["back_to_back"],
        "last_5": [g["result"] for g in reversed(t["last_5"])],  # oldest first, as the card reads
    }
