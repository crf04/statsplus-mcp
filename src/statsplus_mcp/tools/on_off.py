"""get_on_off: a team's on/off-floor splits for named players (crf04/statsplus#220, crf04/statsplus-mcp#70).

Names resolve against the team's season roster (`/teams/<tricode>/season-minutes`), the only allowlisted
read that pairs a name with the NBA person id `/api/on_off` takes; ids never reach the result. The server
relabels and sorts only: per-36 rates are the backend's, and no sample threshold is applied, so the agent
states each rate with its minutes. Stale and unavailable splits are data to say next to the numbers.
"""

from __future__ import annotations

from difflib import get_close_matches
from typing import Any

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.resolve import Candidate, needs_choice_lines, resolve_player, resolve_team, team_list
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.backtest import SEASONS

MAX_ON = 5
MAX_OFF = 15
DESCRIPTION = (
    "Use for how teammates produce while players are on or off the floor, e.g. 'how does Harris score when "
    "Cade sits?'. A team's on/off-floor splits from PBPStats for one season: every teammate with minutes while all `on` "
    "players were on the floor together and all `off` players were off it (at least one player in total; "
    f"`on` takes at most {MAX_ON} names, `off` at most {MAX_OFF}, all from `team`). Each teammate comes with "
    "his minutes, possessions, usage, raw totals (PTS, REB, AST, 3PM, FGA) and per-36 rates, so you can apply "
    "your own sample thresholds; the result says when a split is stale (a cached copy served after a failed "
    "refresh) or unavailable. Off-floor minutes are not the same sample as the games a player missed (use "
    "query_game_logs `without` for those). `season` is 'YYYY-YY'; omit it for the default season. "
    "Cannot answer: picks, predictions or probabilities; what will happen without a player; Matchups (use "
    "get_matchup) or the injury report (use get_injuries)."
)
READING = (
    "Reading: state the lineup (team, season, who was on or off the floor), then the asked teammate's rate "
    "for the asked market per 36 with his minutes in that state; the other teammates are reference. Say it "
    "when the split is stale or unavailable. Report what happened in those minutes, never what will happen. "
    "End by offering one next step. Under 120 words, no extra sections."
)
MARKETS = (("pts", "PTS"), ("reb", "REB"), ("ast", "AST"), ("fg3m", "3PM"), ("fga", "FGA"))


def _error(message: str, **data: Any) -> ToolOutput:
    return ToolOutput(data or {"error": message}, [message], error=True)


def _names(names: list[str] | None) -> list[str]:
    return [n.strip() for n in names or [] if n and n.strip()]


async def run(
    api: StatsPlusAPI, *, team: str, on: list[str] | None, off: list[str] | None, season: str | None
) -> ToolOutput:
    tricode = resolve_team(team)
    if tricode is None:
        return _error(
            f'"{team}" names no single NBA team. Pass one of: {", ".join(team_list())}.', team_not_found=team
        )
    on_names, off_names = _names(on), _names(off)
    if not on_names and not off_names:
        return _error("Name at least one player in `on` or `off`.")
    for field, names, cap in (("on", on_names, MAX_ON), ("off", off_names, MAX_OFF)):
        if len(names) > cap:
            return _error(f"`{field}` takes at most {cap} players, got {len(names)}.")

    # The roster endpoint serves only the Backtest seasons; NBA person ids are stable across seasons, so
    # any other season resolves names against the default roster. The split itself keeps the asked season.
    roster = await api.team_season_minutes(tricode, season if season in SEASONS else None)
    roster_season = season or roster.get("season")
    players = roster.get("players") or []
    candidates = [Candidate(p["name"], tricode, p["player_id"]) for p in players]
    ids: dict[str, list[int]] = {"on": [], "off": []}
    shown: dict[str, list[str]] = {"on": [], "off": []}
    for side, names in (("on", on_names), ("off", off_names)):
        for name in names:
            found = resolve_player(name, candidates)
            if found.player is None and found.needs_choice:
                return ToolOutput(
                    {"needs_choice": found.needs_choice, "reason": found.reason},
                    needs_choice_lines(name, found),
                )
            if found.player is None:
                return _not_on_roster(
                    name, tricode, roster.get("season") or roster_season, [p["name"] for p in players]
                )
            ids[side].append(found.player.key)
            shown[side].append(found.player.name)
    if set(ids["on"]) & set(ids["off"]):
        return _error("A player cannot be both on and off the floor.")

    body = await api.on_off(tricode, roster_season, ids["on"], ids["off"])
    return read_from(body, _output(body, tricode, roster_season, shown))


def _not_on_roster(name: str, tricode: str, season: str, roster: list[str]) -> ToolOutput:
    limit = (
        f"Couldn't resolve {name} to a player on {tricode}'s {season} roster (players appear once they've "
        "logged a game); nothing was fetched."
    )
    data: dict[str, Any] = {"season": season, "player_not_found": name, "limits": [limit]}
    lines = limit_lines([limit])
    if suggestions := get_close_matches(name, roster, n=3, cutoff=0.6):
        data["suggestions"] = suggestions
        lines.append(f"{tricode} players with close names in {season}: {', '.join(suggestions)}.")
    return ToolOutput(data, lines)


def _player(row: dict[str, Any]) -> dict[str, Any]:
    totals, per36 = row.get("totals") or {}, row.get("per36") or {}
    return {
        "name": row.get("name"),
        "minutes": row.get("minutes"),
        "possessions": row.get("possessions"),
        "usage": row.get("usage"),
        "totals": {label: totals.get(key) for key, label in MARKETS},
        "per36": {label: per36.get(key) for key, label in MARKETS},
    }


def _output(body: dict[str, Any], tricode: str, season: str, shown: dict[str, list[str]]) -> ToolOutput:
    status = body.get("status") or "ok"
    stale = bool(body.get("stale"))
    players = [_player(p) for p in body.get("players") or []]
    limits = [
        "Per-36 rates are the backend's totals * 36 / minutes from PBPStats' whole-number minutes; no "
        "minimum-minutes threshold is applied, so state each rate with its minutes."
    ]
    if status == "unavailable":
        limits.append(
            "On/off splits are unavailable (PBPStats could not be reached and no cached copy exists); say so "
            "and do not estimate them."
        )
    else:
        if stale:
            limits.append(
                f"Stale: PBPStats could not be refreshed, so this is the copy cached at {body.get('cached_at')}; "
                "state that date next to these numbers."
            )
        if not players:
            limits.append("No teammate has minutes in this lineup state.")
    data: dict[str, Any] = {
        "team": tricode,
        "season": body.get("season") or season,
        "on": shown["on"],
        "off": shown["off"],
        "status": status,
        "source": body.get("source"),
        "cached_at": body.get("cached_at"),
        "stale": stale,
        "players": players,
        "limits": limits,
    }
    return ToolOutput(data, _lines(data), reading=READING)


def _lineup(on: list[str], off: list[str]) -> str:
    parts = []
    if on:
        parts.append(f"{' and '.join(on)} on the floor")
    if off:
        parts.append(f"{' and '.join(off)} off the floor")
    return " and ".join(parts)


def _lines(d: dict[str, Any]) -> list[str]:
    head = f"{d['team']} {d['season']} with {_lineup(d['on'], d['off'])}"
    if d["status"] == "unavailable":
        lines = [f"{head}: unavailable."]
    else:
        cached = f", cached {d['cached_at']}" if d["cached_at"] else ""
        stale = ", stale" if d["stale"] else ""
        lines = [
            f"{head} (status {d['status']}, source {d['source']}{cached}{stale}): {_count(d['players'])}."
        ]
        lines += [_player_line(p) for p in d["players"]]
    return lines + limit_lines(d["limits"])


def _count(players: list[dict[str, Any]]) -> str:
    return f"{len(players)} players with minutes" if players else "no player with minutes"


def _rates(values: dict[str, Any]) -> str:
    return ", ".join(f"{label} {_num(values[label])}" for _, label in MARKETS)


def _num(value: Any) -> str:
    return "n/a" if value is None else f"{value:g}"


def _player_line(p: dict[str, Any]) -> str:
    usage = "" if p["usage"] is None else f", usage {_num(p['usage'])}%"
    return (
        f"{p['name']}: minutes {p['minutes']}, possessions {p['possessions']}{usage}; "
        f"totals {_rates(p['totals'])}; per 36 {_rates(p['per36'])}."
    )
