"""get_on_off: a team's on/off-floor splits for named players (crf04/statsplus#220, crf04/statsplus-mcp#70).

Names resolve against the team's season roster (`/teams/<tricode>/season-minutes`), the only allowlisted
read that pairs a name with the NBA person id `/api/on_off` takes; ids never reach the result. The server
relabels and sorts only: per-36 rates are the backend's, and no sample threshold is applied, so the agent
states each rate with its minutes. Stale and unavailable splits are data to say next to the numbers.

Each call also reads the opposite lineup state to compare with (crf04/statsplus#229): the asked `off`
players on the floor instead, or, with only `on` players, those players off it. Each teammate carries his
comparison minutes, usage and per-36 rates, matched by id here; the card shows the change between them
(display arithmetic), the server never computes it. Raw totals are not passed on: a total only restates
minutes x rate.

The backend spaces its PBPStats calls one slot apart and refuses a read that finds the slot taken, with the
same `unavailable` answer an outage gets. Two uncached reads sent together therefore lose one side, so a
side that comes back unavailable while the other was fetched from PBPStats within one slot is read once
more after the slot frees, inside the time the two reads already had.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from difflib import get_close_matches
from typing import Any, Literal

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    TEAM_NAMES,
    Candidate,
    needs_choice_lines,
    resolve_player,
    resolve_team,
    team_list,
)
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.backtest import SEASONS

MAX_ON = 5
MAX_OFF = 15
# The backend's on_off_min_interval_seconds default (ON_OFF_MIN_INTERVAL_SECONDS, statsplus-backend
# app/config/settings.py): how long one PBPStats call holds the slot. The answer does not carry it.
SLOT_SECONDS = 2.0
DESCRIPTION = (
    "Use for how teammates produce while players are on or off the floor, e.g. 'how does Harris score when "
    "Cade sits?'. A team's on/off-floor splits from PBPStats for one season: every teammate with minutes "
    "while all `on` players were on the floor together and all `off` players were off it (at least one player "
    f"in total; `on` takes at most {MAX_ON} names, `off` at most {MAX_OFF}, all from `team`), each compared with "
    "the opposite lineup state: the `off` players on the floor instead (or, with only `on` players, those "
    "players off it). Each teammate comes with his minutes, possessions, usage and per-36 rates (PTS, REB, "
    "AST, 3PM, FGA, 3PA, TOV, FTA) in the asked state, and his minutes, usage and per-36 rates in the comparison, so you can "
    "apply your own sample thresholds; the result says when a split is stale (a cached copy served after a "
    "failed refresh) or unavailable. Off-floor minutes are not the same sample as the games a player missed "
    "(use query_game_logs `without` for those). `season` is 'YYYY-YY'; omit it for the default season. "
    "Cannot answer: picks, predictions or probabilities; what will happen without a player; Matchups (use "
    "get_matchup) or the injury report (use get_injuries)."
)
READING = (
    "Reading: state the lineup (team, season, who was on or off the floor), then the asked teammate's rate "
    "for the asked market per 36 with his minutes in that state, beside his rate and minutes in the comparison "
    "state; the other teammates are reference. Say it when either split is stale or unavailable. Report what "
    "happened in those minutes, never what will happen. End by offering one next step. Under 120 words, no "
    "extra sections."
)
# 3PA, TOV and FTA came with crf04/statsplus#229's follow-up; a copy the backend cached before them lacks
# them, so they read n/a (None), never 0.
MARKETS = (
    ("pts", "PTS"),
    ("reb", "REB"),
    ("ast", "AST"),
    ("fg3m", "3PM"),
    ("fga", "FGA"),
    ("fg3a", "3PA"),
    ("tov", "TOV"),
    ("fta", "FTA"),
)


def _error(message: str, **data: Any) -> ToolOutput:
    return ToolOutput(data or {"error": message}, [message], error=True)


def _names(names: list[str] | None) -> list[str]:
    return [n.strip() for n in names or [] if n and n.strip()]


async def run(
    api: StatsPlusAPI,
    *,
    team: str,
    on: list[str] | None,
    off: list[str] | None,
    season: str | None,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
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
            if found.player.key not in ids[side]:  # the same player named twice counts once
                ids[side].append(found.player.key)
                shown[side].append(found.player.name)
    if set(ids["on"]) & set(ids["off"]):
        return _error("A player cannot be both on and off the floor.")
    lineup, names = _flipped(ids), _flipped(shown)  # None together: too many on the floor

    def read_asked() -> Awaitable[dict[str, Any]]:
        return api.on_off(tricode, roster_season, ids["on"], ids["off"])

    def read_comparison() -> Awaitable[dict[str, Any]]:
        return api.on_off(tricode, roster_season, lineup["on"], lineup["off"])

    # Both reads run at once; the asked split's error is raised as soon as it arrives, as when they ran in
    # turn, so a stalled comparison is cancelled rather than waited for.
    deadline = now() + api.settings.timeout_seconds
    asked = asyncio.create_task(_timed(read_asked(), now))
    comparison = asyncio.create_task(_compare(read_comparison, now) if lineup else _no_comparison())
    try:
        body, body_at = await asked
    except BaseException:
        comparison.cancel()
        await asyncio.wait([comparison])
        raise
    other, other_at = await comparison
    body = await _reread_if_slot_was_busy(read_asked, body, body_at, other, deadline, now, sleep)
    if other is not None:
        other = await _reread_if_slot_was_busy(read_comparison, other, other_at, body, deadline, now, sleep)
    compare = {"names": names, "body": other}
    return read_from(body, _output(body, tricode, roster_season, shown, compare))


async def _timed(read: Awaitable[dict[str, Any]], now: Callable[[], float]) -> tuple[dict[str, Any], float]:
    body = await read
    return body, now()


async def _no_comparison() -> tuple[None, float]:
    return None, 0.0


async def _compare(
    read: Callable[[], Awaitable[dict[str, Any]]], now: Callable[[], float]
) -> tuple[dict[str, Any] | None, float]:
    """The comparison state's response: never a tool failure (crf04/statsplus#229 AC3), so any backend
    error, an account refusal included, leaves the asked state's answer standing as a None body."""

    try:
        return await _timed(read(), now)
    except APIError:
        return None, now()


async def _reread_if_slot_was_busy(
    read: Callable[[], Awaitable[dict[str, Any]]],
    body: dict[str, Any],
    answered_at: float,
    sibling: dict[str, Any] | None,
    deadline: float,
    now: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    """`body` read once more when it is unavailable because the sibling read held the PBPStats slot.

    The backend answers a busy slot and an outage alike, so the sibling is the evidence: fetched from
    PBPStats less than a slot before this answer, it could still hold the slot, and PBPStats was up. The
    slot then frees within SLOT_SECONDS of the answer. Without that evidence, or with no time left before
    `deadline`, the unavailable answer stands."""

    if body.get("status") != "unavailable" or not _fetched_since(sibling, answered_at - SLOT_SECONDS):
        return body
    free_at = answered_at + SLOT_SECONDS
    if free_at >= deadline:
        return body
    await sleep(max(free_at - now(), 0.0))
    try:
        return await asyncio.wait_for(read(), deadline - now())
    except (APIError, TimeoutError):
        return body


def _fetched_since(body: dict[str, Any] | None, since: float) -> bool:
    """Whether `body` holds a split the backend stored after `since` (epoch seconds). A stale copy or an
    unavailable answer never does: one is older than a day, the other has no `cached_at`."""

    cached_at = (body or {}).get("cached_at")
    try:
        return cached_at is not None and datetime.fromisoformat(cached_at).timestamp() > since
    except (TypeError, ValueError):
        return False


def _flipped(ids: dict[str, list[Any]]) -> dict[str, list[Any]] | None:
    """The comparison lineup: the `off` players on the floor with the `on` ones, or, with no `off`
    players, the `on` players off it. None when that would put more than MAX_ON players on."""

    if ids["off"]:
        on = [*ids["on"], *ids["off"]]
        return {"on": on, "off": []} if len(on) <= MAX_ON else None
    return {"on": [], "off": list(ids["on"])}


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


def _rates(row: dict[str, Any]) -> dict[str, Any]:
    per36 = row.get("per36") or {}
    return {label: per36.get(key) for key, label in MARKETS}


def _player(row: dict[str, Any], against: dict[str, Any] | None) -> dict[str, Any]:
    player: dict[str, Any] = {
        "name": row.get("name"),
        "minutes": row.get("minutes"),
        "possessions": row.get("possessions"),
        "usage": row.get("usage"),
        "per36": _rates(row),
        "compare": None,
    }
    if against is not None:
        player["compare"] = {
            "minutes": against.get("minutes"),
            "usage": against.get("usage"),
            "per36": _rates(against),
        }
    return player


def _output(
    body: dict[str, Any],
    tricode: str,
    season: str,
    shown: dict[str, list[str]],
    compare: dict[str, Any],
) -> ToolOutput:
    status = body.get("status") or "ok"
    stale = bool(body.get("stale"))
    other = compare["body"]
    by_id = {p.get("player_id"): p for p in (other or {}).get("players") or []}
    players = [_player(p, by_id.get(p.get("player_id"))) for p in body.get("players") or []]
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
    names = compare["names"]
    against: dict[str, Any] | None = None
    if names is not None:
        against = {"on": names["on"], "off": names["off"]}
        if other is not None:
            against.update(
                status=other.get("status") or "ok",
                cached_at=other.get("cached_at"),
                stale=bool(other.get("stale")),
            )
        else:
            against["status"] = "unavailable"
        words = _lineup(names["on"], names["off"])
        if against["status"] == "unavailable":
            limits.append(
                f"The comparison with {words} is unavailable; give the asked state's numbers alone."
            )
        elif against.get("stale"):
            limits.append(
                f"Stale: the comparison with {words} is the copy cached at {against['cached_at']}; state that "
                "date next to its numbers."
            )
    else:
        limits.append(
            f"No comparison: putting every named player on the floor together would be more than {MAX_ON} players."
        )
    data: dict[str, Any] = {
        "team": tricode,
        "team_name": TEAM_NAMES.get(tricode, tricode),
        "season": body.get("season") or season,
        "on": shown["on"],
        "off": shown["off"],
        "status": status,
        "source": body.get("source"),
        "cached_at": body.get("cached_at"),
        "stale": stale,
        "compare": against,
        "players": players,
        "limits": limits,
    }
    unavailable: Literal["part", "all"] | None = None
    if status == "unavailable":
        unavailable = "all"
    elif against is not None and against["status"] == "unavailable":
        unavailable = "part"
    return ToolOutput(data, _lines(data), reading=READING, card=True, unavailable=unavailable)


def _lineup(on: list[str], off: list[str]) -> str:
    parts = []
    if on:
        parts.append(f"{' and '.join(on)} on the floor")
    if off:
        parts.append(f"{' and '.join(off)} off the floor")
    return " and ".join(parts)


def _lines(d: dict[str, Any]) -> list[str]:
    head = f"{d['team_name']} ({d['team']}) {d['season']} with {_lineup(d['on'], d['off'])}"
    if d["status"] == "unavailable":
        lines = [f"{head}: unavailable (source {d['source']}){_against(d['compare'])}."]
    else:
        cached = f", cached {d['cached_at']}" if d["cached_at"] else ""
        stale = ", stale" if d["stale"] else ""
        lines = [
            f"{head} (status {d['status']}, source {d['source']}{cached}{stale}){_against(d['compare'])}: "
            f"{_count(d['players'])}."
        ]
        lines += [_player_line(p, d["compare"]) for p in d["players"]]
    return lines + limit_lines(d["limits"])


def _against(c: dict[str, Any] | None) -> str:
    if c is None:
        return ""
    cached = f", cached {c['cached_at']}" if c.get("cached_at") else ""
    stale = ", stale" if c.get("stale") else ""
    return f", compared with {_lineup(c['on'], c['off'])} (status {c['status']}{cached}{stale})"


def _count(players: list[dict[str, Any]]) -> str:
    return f"{len(players)} players with minutes" if players else "no player with minutes"


def _per36(values: dict[str, Any]) -> str:
    return ", ".join(f"{label} {_num(values[label])}" for _, label in MARKETS)


def _num(value: Any) -> str:
    return "n/a" if value is None else f"{value:g}"


def _usage(value: Any) -> str:
    return "" if value is None else f", usage {_num(value)}%"


def _player_line(p: dict[str, Any], against: dict[str, Any] | None) -> str:
    line = (
        f"{p['name']}: minutes {p['minutes']}, possessions {p['possessions']}{_usage(p['usage'])}; "
        f"per 36 {_per36(p['per36'])}"
    )
    if against is None or against["status"] != "ok":
        return f"{line}."
    words = _lineup(against["on"], against["off"])
    c = p["compare"]
    if c is None:
        return f"{line} | with {words}: no minutes."
    return f"{line} | with {words}: minutes {c['minutes']}{_usage(c['usage'])}; per 36 {_per36(c['per36'])}."
