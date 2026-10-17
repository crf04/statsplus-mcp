"""get_rotation: a player's, or a team's, starts, minutes and when he plays, recent vs the season, or
one game's rotation for both teams (crf04/statsplus#233).

`GET /games/rotation` (crf04/statsplus#223) computes every average, count and recent-vs-season change;
this module only trims, relabels (periods read `Q1`..`Q4`, `OT`) and words them. It computes nothing.
Only the game view has a card (`ui://statsplus/rotation.html`); the player and team views are text-only.
"""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    PlayerMatch,
    game_label,
    needs_choice_lines,
    resolve_game,
    resolve_team,
    split_team_suffix,
)
from statsplus_mcp.results import ToolOutput, read_from
from statsplus_mcp.tools.matchup import _team_not_found
from statsplus_mcp.vocabulary import EMPTY_SLATE

DESCRIPTION = (
    "Who starts, how many minutes a player plays and when he plays, and what changed recently, from the "
    "regular-season play-by-play and box scores. Pass `player` (use 'Name (TEAM)' to pick between namesakes) "
    "for his starts, minutes, stints per game and closing games, recent vs season, his minutes by period "
    "(Q1-Q4, OT) and each recent game with starter or bench, minutes and the stints he played; or pass `team` "
    "(e.g. 'DET' or 'Pistons') for each recent game's starters and the players whose minutes changed most, "
    "recent vs season. `last_n` (default 5, 1-20) counts his current team's games that list him on the box score, so a "
    "listed game he missed counts as 0 minutes and games before a trade do not count. `season` is 'YYYY-YY'; omit it for the current season. Started = box-score starter; closed = on "
    "court at the end of the fourth quarter. An ambiguous player returns `needs_choice` instead of data. "
    "Or pass `game` (e.g. 'DET @ CHA') with its `date` (YYYY-MM-DD) for one game's rotation, both teams, away "
    "first: each player's starter flag, minutes, closed flag, minutes by period and every stint with its in and "
    "out period and clock, starters first and then by minutes, with the players who did not play counted and "
    "named (shown as a card where the client supports it). `game` cannot be combined with `player` or `team`, and `last_n` and "
    "`season` are ignored with it; a game with no stored rotation says so. "
    "Cannot answer: picks, predictions or probabilities; lineups or plus-minus (for on/off-floor splits use get_on_off)."
)
READING = (
    "Reading: for a player, give his starts and minutes recent vs season side by side, then when he plays "
    "(minutes by period, closing games) and what the recent games show; for a team, who starts and the "
    "biggest minute changes in the order given. Use only the figures stated; do not compute differences, "
    "averages or percentages. End by offering one next step. Under 120 words, no extra sections."
)
GAME_READING = (
    "Reading: say when each team's starters sat and how its bench was used, from the stints and minutes by "
    "period stated; name only the players that matter to the question. Use only the figures stated; do not "
    "compute differences, averages or percentages. End by offering one next step. Under 120 words, no "
    "extra sections."
)
TEAM_PLAYERS = 10  # the largest minute changes the team view lists (the backend sorts them)
PERIOD_CHART = ("Q1", "Q2", "Q3", "Q4", "OT")


def _clock(point: dict[str, Any]) -> str:
    """`{period: 1, clock: "12:00"}` -> `Q1 12:00`; periods past the fourth are overtimes (`OT`, `2OT`)."""

    period = point["period"]
    label = f"Q{period}" if period <= 4 else ("OT" if period == 5 else f"{period - 4}OT")
    return f"{label} {point['clock']}"


def _stint(stint: dict[str, Any]) -> dict[str, Any]:
    return {"in": _clock(stint["in"]), "out": _clock(stint["out"]), "minutes": stint["minutes"]}


def _periods(by_period: dict[str, Any]) -> str:
    return ", ".join(f"{period} {by_period[period]}" for period in PERIOD_CHART if period in by_period)


def _games(count: int) -> str:
    return f"{count} game" if count == 1 else f"{count} games"


def _summary_line(label: str, summary: dict[str, Any]) -> str:
    line = (
        f"{label}: {_games(summary['games'])}, played {summary['played']}, starts {summary['starts']}, "
        f"closed {summary['closed']}"
    )
    if "stints" in summary:
        line += f"; per game {summary['minutes']} min, {summary['stints']} stints"
    return line


async def run(
    api: StatsPlusAPI,
    player: str | None,
    team: str | None,
    last_n: int | None,
    season: str | None,
    *,
    game: str | None = None,
    date: str | None = None,
) -> ToolOutput:
    if game:
        if player or team:
            return ToolOutput(
                {},
                ["`game` cannot be combined with `player` or `team`: pass `game` and `date` alone."],
                error=True,
            )
        if not date:
            return ToolOutput(
                {}, ["`game` needs its `date` (YYYY-MM-DD): the Slate it is played on."], error=True
            )
        return await _game(api, game, date)
    if date:
        return ToolOutput(
            {},
            ["`date` goes with `game` (one game's rotation); it is not used with `player` or `team`."],
            error=True,
        )
    params: list[tuple[str, str]] = []
    if player:
        name, player_team = split_team_suffix(player)
        params.append(("player_name", name))
        if player_team:
            params.append(("player_team", player_team))
        subject = player
    elif team:
        tricode = resolve_team(team)
        if tricode is None:
            return _team_not_found(team)
        params.append(("team", tricode))
        subject = tricode
    else:
        return ToolOutput({}, ["Name a player or a team to read a rotation for."], error=True)
    if last_n is not None:
        params.append(("last_n", str(last_n)))
    if season:
        params.append(("season", season))

    try:
        body = await api.rotation(params)
    except APIError as error:
        if error.status == 404 and error.details.get("reason") != "no_rotation_data":
            what = "player" if player else "team"
            return ToolOutput(
                {"not_found": subject},
                [f"CourtAI has no {what} {subject} with rotation data; check the name or use 'Name (TEAM)'."],
            )
        if error.status == 404:
            when = f"the {season} season" if season else "the current season"
            return ToolOutput(
                {"no_rotation_data": subject, "season": season},
                [
                    f"CourtAI has no rotation data for {subject} in {when}. Rotation data covers "
                    "regular-season games only."
                ],
            )
        candidates = error.details.get("candidates") if error.status == 400 else None
        if not candidates or not player:
            raise
        # Namesakes the backend could not tell apart: the user picks one by team.
        choices = sorted(
            (
                {"name": c["name"], "team": c["team"]} if c.get("team") else {"name": c["name"]}
                for c in candidates
            ),
            key=lambda c: (c["name"], c.get("team") or ""),
        )
        match = PlayerMatch(None, choices, "identical_names")
        return ToolOutput(
            {"needs_choice": choices, "reason": match.reason}, needs_choice_lines(player, match)
        )

    output = _player_output(body) if "player" in body else _team_output(body)
    output.reading = READING
    return read_from(body, output)


def _player_output(body: dict[str, Any]) -> ToolOutput:
    games = [
        {
            "game_date": g["game_date"],
            "matchup": g["matchup"],
            "started": g["started"],
            "minutes": g["minutes"],
            "closed": g["closed"],
            "minutes_by_period": g["minutes_by_period"],
            "stints": [_stint(s) for s in g["stints"]],
        }
        for g in body["games"]
    ]
    data = {
        "season": body["season"],
        "last_n": body["last_n"],
        "player": body["player"],
        "recent": body["recent"],
        "season_summary": body["season_summary"],
        "games": games,
    }
    who = body["player"]
    recent, whole = body["recent"], body["season_summary"]
    lines = [
        f"{who['name']} ({who['team']}), {body['season']} regular season rotation.",
        f"Recent is up to his current team's last {body['last_n']} games that list him on the box score "
        "(games before a trade do not count; a listed game he missed counts as 0 minutes). Season is all "
        "his stored games. Started = box-score starter; closed = on court at the end of the fourth quarter.",
        _summary_line(f"Recent (up to last {body['last_n']} games)", recent)
        + f"; minutes by period {_periods(recent['minutes_by_period'])}.",
        _summary_line(f"Season ({body['season']})", whole)
        + f"; minutes by period {_periods(whole['minutes_by_period'])}.",
        "Recent games, newest first:",
    ]
    for game in games:
        if game["minutes"] == 0 and not game["stints"]:
            lines.append(f"- {game['game_date']} {game['matchup']}: did not play ({game['minutes']} min)")
            continue
        role = "started" if game["started"] else "bench"
        line = (
            f"- {game['game_date']} {game['matchup']}: {role}, {game['minutes']} min"
            f"{', closed' if game['closed'] else ''}; by period {_periods(game['minutes_by_period'])}"
        )
        lines.append(line)
        if game["stints"]:
            lines.append(
                "  Stints: "
                + "; ".join(f"{s['in']} to {s['out']} ({s['minutes']} min)" for s in game["stints"])
            )
    return ToolOutput(data, lines)


def _team_output(body: dict[str, Any]) -> ToolOutput:
    games = [
        {"game_date": g["game_date"], "matchup": g["matchup"], "starters": g["starters"]}
        for g in body["games"]
    ]
    players = body["players"][:TEAM_PLAYERS]
    data = {
        "season": body["season"],
        "last_n": body["last_n"],
        "team": body["team"],
        "games": games,
        "players": players,
    }
    lines = [
        f"{body['team']} rotation, {body['season']} regular season, last {body['last_n']} team games "
        "with rotation data.",
        f"Starters are the team's own games: its last {body['last_n']} games with rotation data, newest first:",
        *(f"- {g['game_date']} {g['matchup']}: {', '.join(g['starters'])}" for g in games),
        "Minute changes are per player, each over his own windows (they are not the games above). Players "
        "listed were on the team's box score in at least one of those games. Recent = up to his last "
        f"{body['last_n']} games for {body['team']} that list him, where a DNP or inactive counts as 0 minutes; "
        "season = all his games, every team included. Minutes are per game; started = box-score starter; "
        "closed = on court at the end of the fourth quarter. Largest change first (the order CourtAI gives):",
    ]
    for p in players:
        recent, whole = p["recent"], p["season_summary"]
        lines.append(
            f"- {p['name']}: recent {recent['minutes']} min over {_games(recent['games'])} "
            f"(played {recent['played']}, starts {recent['starts']}, closed {recent['closed']}); "
            f"season {whole['minutes']} min over {_games(whole['games'])} "
            f"(played {whole['played']}, starts {whole['starts']}, closed {whole['closed']}); "
            f"change {p['minutes_change']:+.1f} min"
        )
    if len(body["players"]) > len(players):
        lines.append(
            f"Showing the {len(players)} largest minute changes of {len(body['players'])} players who "
            f"appeared for {body['team']}."
        )
    return ToolOutput(data, lines)


# --- One game ------------------------------------------------------------------


async def _game(api: StatsPlusAPI, query: str, date: str) -> ToolOutput:
    slate = await api.slate(date)
    slate_date = slate.get("slate_date") or date
    games = slate.get("games") or []
    match = resolve_game(query, games)
    if match.game is None:
        data = {"game": query, "date": slate_date, "game_candidates": match.candidates}
        if not games:
            lines = [f'No games on the {slate_date} Slate (asked for "{query}"). {EMPTY_SLATE}']
        else:
            lines = [
                f'"{query}" does not name exactly one game on the {slate_date} Slate. Games: '
                + ", ".join(match.candidates)
                + "."
            ]
        return read_from(slate, ToolOutput(data, lines))

    label = game_label(match.game)
    try:
        body = await api.rotation([("game_id", str(match.game["game_id"]))])
    except APIError as error:
        if error.status != 404 or error.details.get("reason") != "no_rotation_data":
            raise
        return ToolOutput(
            {"no_rotation_data": label, "date": slate_date},
            [
                f"CourtAI has no stored rotation for {label} on {slate_date}: the game may not have been "
                "played yet, may be in progress, or its play-by-play feed was rejected. Do not read this as "
                "nobody playing. Rotation data covers regular-season games only."
            ],
        )
    output = _game_output(body)
    output.reading = GAME_READING
    output.card = True
    return output


def _did_not_play(p: dict[str, Any]) -> bool:
    return p["minutes"] == 0 and not p["stints"]


def _game_output(body: dict[str, Any]) -> ToolOutput:
    info = body["game"]
    teams = []
    for t in body["teams"]:
        # A player with no minutes and no stints is a DNP: named once, in the server's order, never a row.
        played = [
            {
                "name": p["name"],
                "started": p["started"],
                "minutes": p["minutes"],
                "closed": p["closed"],
                "minutes_by_period": p["minutes_by_period"],
                "stints": [_stint(s) for s in p["stints"]],
            }
            for p in t["players"]
            if not _did_not_play(p)
        ]
        dnp = [p["name"] for p in t["players"] if _did_not_play(p)]
        teams.append({"team": t["team"], "players": played, "dnp": dnp})
    data = {
        "game": {
            "label": f"{info['away']} @ {info['home']}",
            "game_date": info["game_date"],
            "season": info["season"],
            "away": info["away"],
            "home": info["home"],
            "periods": info["periods"],
        },
        "teams": teams,
    }
    overtimes = info["periods"] - 4
    extra = "" if overtimes <= 0 else (", 1 overtime" if overtimes == 1 else f", {overtimes} overtimes")
    lines = [
        f"{info['away']} @ {info['home']}, {info['game_date']}, {info['season']} regular season rotation: "
        f"{info['periods']} periods{extra}.",
        "Away team first. Players run in CourtAI's order: starters, then minutes, high to low. Started = "
        "box-score starter; closed = on court at the end of the fourth quarter; a stint is one stretch on "
        "court, from the period and clock he came in to those he went out (the clock counts down).",
    ]
    for team in teams:
        lines.append(f"{team['team']}: {len(team['players'])} played, {len(team['dnp'])} DNP.")
        for p in team["players"]:
            role = "started" if p["started"] else "bench"
            stints = "; ".join(
                f"in {s['in']} \u2192 out {s['out']} ({s['minutes']} min)" for s in p["stints"]
            )
            lines.append(
                f"- {p['name']}: {role}, {p['minutes']} min, "
                f"{'closed' if p['closed'] else 'did not close'}; "
                f"by period {_periods(p['minutes_by_period'])}; stints: {stints}"
            )
        if team["dnp"]:
            lines.append(f"DNP: {', '.join(team['dnp'])}.")
    return ToolOutput(data, lines)
