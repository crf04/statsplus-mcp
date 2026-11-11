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
    "retrieved, whether it is stale (not refreshed for over 45 minutes before tip-off), and the player's "
    "regular-season minutes per game with the games and season they cover, this season's then last season's. "
    "Entries run by team, then by this season's minutes, then last season's, high to low (no minutes last). The "
    "report is "
    "stored from 11:00 ET on game days; an empty list means no report is stored, not that nobody is hurt. "
    "Cannot answer: picks, predictions or probabilities; whether a player will play or how he will perform; "
    "per-player Matchups (use get_matchup) or game logs (use query_game_logs)."
)
READING = (
    "Reading: lead with the Out, Doubtful and Questionable players who average the most minutes, each with his "
    "minutes per game, status, reason and report time; Probable and Available are reference. Say it when the report is stale or unavailable, next to the "
    "statuses. Report the listing only, never whether he will play. End by offering one next step. Under 150 "
    "words, no extra sections."
)
UNAVAILABLE_CODES = frozenset({"provider_unavailable", "query_timeout"})
STALE_RULE = (
    "stale means the game had not started and the stored report was last retrieved more than 45 minutes ago "
    "(one missed 30-minute refresh)"
)


def _minutes(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _entry(row: dict[str, Any], two_seasons: bool) -> dict[str, Any]:
    # The minutes fields come from crf04/statsplus-backend#441; a backend without them reads as null. The prior
    # season's come with crf04/statsplus#488, which also names the default season at the top level.
    entry = {
        "player": row.get("player"),
        "team": row.get("team"),
        "status": row.get("status"),
        "reason": row.get("reason") or None,
        "report_time": row.get("report_time"),
        "retrieved_at": row.get("retrieved_at"),
        "stale": bool(row.get("stale")),
        "average_minutes": _minutes(row.get("average_minutes")),
        "games_played": row.get("games_played"),
        "minutes_season": row.get("minutes_season"),
    }
    if two_seasons:
        entry["prior_average_minutes"] = _minutes(row.get("prior_average_minutes"))
        entry["prior_games_played"] = row.get("prior_games_played")
        entry["prior_minutes_season"] = row.get("prior_minutes_season")
    return entry


def _by_team_then_minutes(injuries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """By team, then this season's minutes, then last season's, each high to low with none last; ties keep the
    backend's order (status, then name)."""

    def key(i: dict[str, Any]) -> tuple[str, bool, float, bool, float]:
        minutes, prior = i["average_minutes"], i.get("prior_average_minutes")
        return (i["team"] or "", minutes is None, -(minutes or 0.0), prior is None, -(prior or 0.0))

    return sorted(injuries, key=key)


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
        return ToolOutput(data, [f"{scope}: unavailable.", *limit_lines([limit])], unavailable="all")

    rows = body.get("injuries") or []
    two_seasons = "minutes_season" in body
    injuries = _by_team_then_minutes([_entry(row, two_seasons) for row in rows])
    games = len({row["game_id"] for row in rows if row.get("game_id")}) or None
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
    report_date = body.get("date") or date
    # The backend names the season it compared against (crf04/statsplus-backend#442); an old backend sends
    # none, and then no entry is called a fallback, though each still states its own season.
    season = body.get("minutes_published_season") or None
    prior = [i for i in injuries if season and i["minutes_season"] and i["minutes_season"] != season]
    if prior and not two_seasons:
        seasons = " and ".join(sorted({i["minutes_season"] for i in prior}, reverse=True))
        limits.append(
            f"{len(prior)} of {len(injuries)} entries' minutes are {seasons} averages, not {season} "
            f"(under 5 games in {season} so far); state the season with those minutes."
        )
    unknown = [i for i in injuries if i["average_minutes"] is None and i.get("prior_average_minutes") is None]
    if unknown:
        limits.append(
            f"No regular-season minutes are on record for {len(unknown)} of {len(injuries)} entries; "
            "do not estimate them."
        )
    data = {
        "date": report_date,
        "team": body.get("team") or tricode,
        "games": games,
        "minutes_published_season": season,
        "injuries": injuries,
        "limits": limits,
    }
    if two_seasons:
        data["minutes_season"] = body["minutes_season"]
    scope = f"{data['date']} official NBA injury report" + (f" for {data['team']}" if data["team"] else "")
    across = f" across {games} game{'' if games == 1 else 's'}" if games else ""
    if two_seasons:
        current = body["minutes_season"]
        before = next((i["prior_minutes_season"] for i in injuries if i["prior_minutes_season"]), None)
        published = (
            f"; minutes are the {current} season's" if current else "; no season's minutes are available"
        )
        if current and before:
            published += f", then the {before} season's"
        if season and season not in (current, before):
            published += f" (the published season is {season})"
    else:
        published = f"; minutes are the {season} season's unless a line says otherwise" if season else ""
    lines = [
        f"{scope}: {len(injuries)} players listed{across}{published}."
        if injuries
        else f"{scope}: no players listed{published}."
    ]
    lines += [_line(i) for i in injuries]
    return read_from(body, ToolOutput(data, lines + limit_lines(limits), reading=READING, card=True))


def _line(i: dict[str, Any]) -> str:
    when = f"report time {i['report_time']}" if i["report_time"] else "report time not given"
    stale = ", stale" if i["stale"] else ""
    seasons = [
        (minutes, played, season)
        for minutes, played, season in (
            (i["average_minutes"], i["games_played"], i["minutes_season"]),
            (i.get("prior_average_minutes"), i.get("prior_games_played"), i.get("prior_minutes_season")),
        )
        if minutes is not None
    ]
    if not seasons:
        minutes = "no regular-season minutes on record"
    else:
        (average, played, season), *rest = seasons
        over = f" over {played} game{'' if played == 1 else 's'}" if played is not None else ""
        minutes = f"{average:.1f} min per game{over}" + (f" in {season}" if season else "")
        minutes += "".join(f"; {average:.1f} over {played} in {season}" for average, played, season in rest)
    return (
        f"{i['player']} ({i['team']}): {injury_words(i['status'], i['reason'])}; {minutes}; {when}, "
        f"retrieved {i['retrieved_at']}{stale}."
    )
