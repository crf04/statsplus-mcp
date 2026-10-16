"""get_injuries: the official NBA injury report as the backend stored it, for one date or one team
(crf04/statsplus#220, crf04/statsplus-mcp#70).

Statuses are the report's own words, never a prediction. Limits (a stale report, an empty day, an
unavailable report) come back as data to be said next to the statuses they qualify.
"""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import resolve_team, team_list
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.matchup_reading import injury_words

DESCRIPTION = (
    "List the official NBA injury report as stored for one Slate date (YYYY-MM-DD, US Eastern; omit for today), "
    "optionally for one `team` (e.g. 'DET' or 'Pistons'): each listed player's team, status (Out, Doubtful, "
    "Questionable, Probable or Available), reason, the report's own time, when the stored report was last "
    "retrieved, and whether it is stale (not refreshed for over 45 minutes before tip-off). The report is "
    "stored from 11:00 ET on game days; an empty list means no report is stored, not that nobody is hurt. "
    "Cannot answer: picks, predictions or probabilities; whether a player will play or how he will perform; "
    "per-player Matchups (use get_matchup) or game logs (use query_game_logs)."
)
READING = (
    "Reading: lead with the Out, Doubtful and Questionable players, each with his status, reason and report "
    "time; Probable and Available are reference. Say it when the report is stale or unavailable, next to the "
    "statuses. Report the listing only, never whether he will play. End by offering one next step. Under 150 "
    "words, no extra sections."
)
UNAVAILABLE_CODES = frozenset({"provider_unavailable", "query_timeout"})
STALE_RULE = (
    "stale means the game had not started and the stored report was last retrieved more than 45 minutes ago "
    "(one missed 30-minute refresh)"
)


def _entry(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "player": row.get("player"),
        "team": row.get("team"),
        "status": row.get("status"),
        "reason": row.get("reason") or None,
        "report_time": row.get("report_time"),
        "retrieved_at": row.get("retrieved_at"),
        "stale": bool(row.get("stale")),
    }


async def run(api: StatsPlusAPI, date: str, team: str | None) -> ToolOutput:
    tricode = None
    if team:
        tricode = resolve_team(team)
        if tricode is None:
            return ToolOutput(
                {"team_not_found": team},
                [f'"{team}" names no single NBA team. Pass one of: {", ".join(team_list())}.'],
                error=True,
            )
    try:
        body = await api.injuries(date, tricode)
    except APIError as error:
        if error.code not in UNAVAILABLE_CODES:
            raise
        limit = (
            f"The injury report is unavailable ({error.code}); say so, and do not infer that no one is "
            "injured."
        )
        data = {"date": date, "team": tricode, "injuries": [], "unavailable": error.code, "limits": [limit]}
        scope = f"{date} injury report" + (f" for {tricode}" if tricode else "")
        return ToolOutput(data, [f"{scope}: unavailable.", *limit_lines([limit])], degraded=True)

    injuries = [_entry(row) for row in body.get("injuries") or []]
    stale = [i for i in injuries if i["stale"]]
    limits = ["Statuses are the official NBA report's own words, not a prediction of who plays."]
    if not injuries:
        limits.append(
            f"No injury-report entries returned for {date}"
            + (f" and {tricode}" if tricode else "")
            + " (no games, no report stored yet, or no listed player); that does not mean no one is hurt."
        )
    if stale:
        limits.append(
            f"{len(stale)} of {len(injuries)} entries are stale ({STALE_RULE}); state the retrieved time "
            "with those statuses."
        )
    data = {
        "date": body.get("date") or date,
        "team": body.get("team") or tricode,
        "injuries": injuries,
        "limits": limits,
    }
    scope = f"{data['date']} official NBA injury report" + (f" for {data['team']}" if data["team"] else "")
    lines = [f"{scope}: {len(injuries)} players listed." if injuries else f"{scope}: no players listed."]
    lines += [_line(i) for i in injuries]
    return read_from(body, ToolOutput(data, lines + limit_lines(limits), reading=READING))


def _line(i: dict[str, Any]) -> str:
    when = f"report time {i['report_time']}" if i["report_time"] else "report time not given"
    stale = ", stale" if i["stale"] else ""
    return (
        f"{i['player']} ({i['team']}): {injury_words(i['status'], i['reason'])}; {when}, "
        f"retrieved {i['retrieved_at']}{stale}."
    )
