"""get_injuries: the official NBA injury report as the backend stored it, for one date or one team
(crf04/statsplus#220, crf04/statsplus-mcp#70), or one player's statuses on the stored reports over a date range
(crf04/statsplus#494).

Statuses are the report's own words, never a prediction. Limits (a stale report, an empty day, an
unavailable report) come back as data to be said next to the statuses they qualify.
"""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    Candidate,
    namesake_choice,
    needs_choice_lines,
    resolve_player,
    resolve_team,
    split_team_suffix,
    team_list,
)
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
    "per-player Matchups (use get_matchup) or game logs (use query_game_logs). "
    "With `player` and `from_date` (optional `to_date`, both YYYY-MM-DD, one season), it lists instead each "
    "game where a stored report listed him, oldest first, with the team, status, reason and report time, and how "
    "many of his team's games in the range had a stored report: the stored report is the only record of why he "
    "missed a game, and a game it does not list him for gives no reason."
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


HISTORY_READING = (
    "Reading: give each listed game with its status and reason, then how many of his team's games had a stored "
    "report. A game with no row has no reason on record: never say why he missed it, and never that he was "
    "healthy. Under 150 words."
)
NO_ROW = (
    "A game whose stored report does not list him has no row; the report gives no reason for that game, and it "
    "does not mean he was healthy."
)


async def history(
    api: StatsPlusAPI,
    player: str | None,
    from_date: str | None,
    to_date: str | None,
    date: str | None,
    team: str | None,
) -> ToolOutput:
    """One player's statuses on the stored reports (crf04/statsplus-backend#781). Every parameter given is sent
    as given, so the backend alone decides which combinations it answers; a refusal is said naming its
    parameters. 'Name (TEAM)' picks between namesakes the backend lists, asked again by player id."""

    name = None if player is None else split_team_suffix(player)[0]
    asked = {"player": player, "from_date": from_date, "to_date": to_date, "date": date, "team": team}

    def params(who: str | None) -> list[tuple[str, str]]:
        return [(k, v) for k, v in {**asked, "player": who}.items() if v is not None]

    who = name
    while True:
        try:
            body = await api.injury_history(params(who))
            break
        except APIError as error:
            parameters = error.details.get("parameters") or []
            if error.status != 400 or not parameters:
                raise
            candidates = error.details.get("candidates") if "player" in parameters and who == name else None
            if not candidates:
                return _refused(asked, parameters, error.message)
            found = resolve_player(
                player, [Candidate(c["name"], c.get("team"), c["player_id"]) for c in candidates]
            )
            if found.player is None:
                return _needs_choice(asked, candidates)
            who = str(found.player.key)
    if not isinstance(body.get("statuses"), list):
        limit = (
            "This CourtAI backend does not serve a player's injury report history yet; say so, and do not infer "
            "why he missed a game."
        )
        data = {**_asked(asked), "limits": [limit]}
        return ToolOutput(data, [_not_read(asked), *limit_lines([limit])], unavailable="all")
    return _history_output(body)


def _asked(asked: dict[str, str | None]) -> dict[str, str | None]:
    # `from_date` is always a key: the injury card draws nothing for an answer that carries it.
    return {"player": asked["player"], "from_date": asked["from_date"], "to_date": asked["to_date"]}


def _range(asked: dict[str, str | None]) -> str:
    start, end = asked["from_date"], asked["to_date"]
    if start is not None and end is not None:
        return f"{start} to {end}"
    return f"from {start}" if start is not None else (f"to {end}" if end is not None else "")


def _not_read(asked: dict[str, str | None]) -> str:
    scope = f", {span}" if (span := _range(asked)) else ""
    return f"{asked['player'] or 'The player'}'s stored injury report statuses{scope}: not read."


def _refused(asked: dict[str, str | None], parameters: list[str], message: str) -> ToolOutput:
    quoted = [f"`{p}`" for p in parameters]
    names = quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"
    limit = f"CourtAI refused {names}: {message.rstrip('.')}."
    data = {**_asked(asked), "refused": parameters, "limits": [limit]}
    return ToolOutput(data, [_not_read(asked), *limit_lines([limit])])


def _needs_choice(asked: dict[str, str | None], candidates: list[dict[str, Any]]) -> ToolOutput:
    match = namesake_choice(candidates)
    data = {**_asked(asked), "needs_choice": match.needs_choice}
    span = _range(asked)
    return ToolOutput(
        data, needs_choice_lines(asked["player"] or "", match) + ([f"Range asked: {span}."] if span else [])
    )


def _history_output(body: dict[str, Any]) -> ToolOutput:
    who = body.get("player") or {}
    statuses = [
        {
            "game_date": s.get("game_date"),
            "matchup": s.get("matchup"),
            "team": s.get("team"),
            "status": s.get("status"),
            "reason": s.get("reason") or None,
            "report_time": s.get("report_time"),
        }
        for s in body["statuses"]
    ]
    coverage = [
        {
            "team": c.get("team"),
            "team_games": c.get("team_games"),
            "games_with_report": c.get("games_with_report"),
        }
        for c in body.get("report_coverage") or []
    ]
    limits = ["Statuses are the official NBA report's own words, not a prediction of who plays."]
    limits.append(NO_ROW if statuses else _unlisted(coverage))
    data = {
        "player": {"name": who.get("name"), "team": who.get("team")},
        "season": body.get("season"),
        "from_date": body.get("from_date"),
        "to_date": body.get("to_date"),
        "statuses": statuses,
        "report_coverage": coverage,
        "limits": limits,
    }
    head = (
        f"{who.get('name')}"
        + (f" ({who['team']})" if who.get("team") else "")
        + f" on the stored official NBA injury reports, {data['from_date']} to {data['to_date']} ({data['season']})"
    )
    count = len(statuses)
    lines = [
        f"{head}: listed for {count} game{'' if count == 1 else 's'}, oldest first."
        if statuses
        else f"{head}: not listed on any stored report."
    ]
    lines += [
        f"- {s['game_date']} {s['matchup']} ({s['team']}): {injury_words(s['status'], s['reason'])}; "
        + (f"report time {s['report_time']}." if s["report_time"] else "report time not given.")
        for s in statuses
    ]
    lines += [
        f"{c['games_with_report']} of {c['team_games']} {c['team']} games in the range had a stored report."
        for c in coverage
    ]
    return read_from(body, ToolOutput(data, lines + limit_lines(limits), reading=HISTORY_READING))


def _unlisted(coverage: list[dict[str, Any]]) -> str:
    """Why no row came back: every game had a report and none listed him, no game had one, or some had one."""

    games = sum(c["team_games"] or 0 for c in coverage)
    reported = sum(c["games_with_report"] or 0 for c in coverage)
    if not games:
        teams = " or ".join(c["team"] for c in coverage if c["team"]) or "team"
        return f"No {teams} game in the range is stored, so there is no report to read."
    if not reported:
        return (
            "None of those games has a stored report, so the report cannot say whether he was listed or why he "
            "missed a game; do not read this as healthy."
        )
    if reported == games:
        return (
            "Every one of those games had a stored report and none listed him; the report gives no reason for a "
            "game he missed, and it does not mean he was healthy."
        )
    return (
        f"The {reported} stored report{'' if reported == 1 else 's'} do{'es' if reported == 1 else ''} not list "
        f"him, and the {games - reported} game{'' if games - reported == 1 else 's'} without one say"
        f"{'s' if games - reported == 1 else ''} nothing about him; do not read this as healthy."
    )
