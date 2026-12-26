"""get_on_off: a team's on/off-floor splits for named players (crf04/statsplus#220, crf04/statsplus-mcp#70).

Names resolve against the team's season roster (`/teams/<tricode>/season-minutes`), the only allowlisted
read that pairs a name with the NBA person id `/api/on_off` takes; ids never reach the result. The server
relabels and sorts only: per-36 rates are the backend's, and no sample threshold is applied, so the agent
states each rate with its minutes. Stale and unavailable splits are data to say next to the numbers.

Each answer names the source it carries (crf04/statsplus#410): `statsplus`, StatsPlus's own play-by-play
for 2025-26 onward once a season is backfilled, never stale, and listing any `games_missing`; or
`pbpstats`, whose words are kept as they were. A StatsPlus split never prints `cached_at` unless it is stale:
there it is the write time of the split's newest game, not a cache (crf04/statsplus-mcp#251). From a backend
that reports its game coverage it states that coverage instead.

Each call also reads the team's full season to compare with (crf04/statsplus#229, crf04/statsplus#460):
`/on_off` with no players, every minute each teammate played for the team that season, whatever the
lineup, the asked lineup's own minutes included. Each teammate carries his full-season minutes, usage and
per-36 rates, matched by id here; the card shows the change between them (display arithmetic), the server
never computes it. Raw totals are not passed on: a total only restates minutes x rate.

The backend spaces its PBPStats calls one slot apart and refuses a read that finds the slot taken, with the
same `unavailable` answer an outage gets. Two uncached reads sent together therefore lose one side, so a
side that comes back unavailable while the other may still answer fresh is read once more one slot after
its refusal, alongside the other read and inside the time the two reads already had. That answer counts
only when the other side ends fresh. In a genuine one-sided outage that costs one extra read.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from difflib import get_close_matches
from typing import Any, Literal

from statsplus_mcp import season_choice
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
# What every teammate is compared with (crf04/statsplus#460): his whole season with the team.
FULL_SEASON = "each player's full season"
DESCRIPTION = (
    "Use for how teammates produce while players are on or off the floor, e.g. 'how does Harris score when "
    "Cade sits?'. A team's on/off-floor splits for one season (StatsPlus play-by-play or PBPStats; the result names its source): every teammate with minutes "
    "while all `on` players were on the floor together and all `off` players were off it (at least one player "
    f"in total; `on` takes at most {MAX_ON} names, `off` at most {MAX_OFF}, all from `team`), each compared with "
    "his full season: every minute he played for `team` that season, whatever the lineup (the asked minutes "
    "included). Each teammate comes with his minutes, possessions, usage and per-36 rates (PTS, REB, "
    "AST, 3PM, FGA, 3PA, TOV, FTA, and 2PA, FGM, FG2M and FTM when the split reports them) in the asked state, and his full-season minutes, usage and per-36 rates, so you can "
    "apply your own sample thresholds; the result says when a split is stale (a cached copy served after a "
    "failed refresh) or unavailable, and a StatsPlus split instead says which games it covers ('covers 9 of 10 "
    "SAC games through 2026-11-08' counts the team's finished regular-season games with stored play-by-play, "
    "the newest one's date; '1 game behind' names each finished game not yet stored) and when the asked "
    "lineup last occurred. Off-floor minutes are not the same sample as the games a player missed "
    "(use query_game_logs `without` for those). `season` is 'YYYY-YY'; omit it for CourtAI's default season, the one query_game_logs reads. "
    "Cannot answer: picks, predictions or probabilities; what will happen without a player; Matchups (use "
    "get_matchup) or the injury report (use get_injuries)."
)
READING = (
    "Reading: state the lineup (team, season, who was on or off the floor), then the asked teammate's rate "
    "for the asked market per 36 with his minutes in that state, beside his full-season rate and minutes; "
    "the other teammates are reference. Say it when either split is stale or unavailable. Report what "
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
# Two-point attempts and the makes come only from a split served from lineup segments (crf04/statsplus#500);
# a side without one shows nothing for it rather than n/a, and none is derived here (2PA from FGA and 3PA,
# FG2M from FGM and 3PM). The backend sends the makes only once every game in the split has them stored.
REPORTED_MARKETS = (("fg2a", "2PA"), ("fgm", "FGM"), ("fg2m", "FG2M"), ("ftm", "FTM"))
MAKES = ("FGM", "FG2M", "FTM")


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
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
    now: Callable[[], float] = time.monotonic,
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
    # Named even when it is the Published Season: the roster read's own default is not CourtAI's.
    season = season or await defaults.for_date(None) or await defaults.backtest_for_date(None)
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

    def read_asked() -> Awaitable[dict[str, Any]]:
        return api.on_off(tricode, roster_season, ids["on"], ids["off"])

    def read_comparison() -> Awaitable[dict[str, Any]]:
        # No players: the team's full season (crf04/statsplus#460).
        return api.on_off(tricode, roster_season)

    body, other = await _read_both(
        (read_asked(), _compare(read_comparison)),
        (read_asked, read_comparison),
        now() + api.settings.timeout_seconds,
        now,
        sleep,
    )
    return read_from(body, _output(body, tricode, roster_season, shown, other))


async def _compare(read: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any] | None:
    """The full-season response: never a tool failure (crf04/statsplus#229 AC3), so any backend error, an
    account refusal or a backend that still refuses the empty request included, leaves the asked state's
    answer standing as None."""

    try:
        return await read()
    except APIError:
        return None


async def _read_both(
    first: tuple[Awaitable[dict[str, Any]], Awaitable[dict[str, Any] | None]],
    reads: tuple[Callable[[], Awaitable[dict[str, Any]]], Callable[[], Awaitable[dict[str, Any]]]],
    deadline: float,
    now: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
) -> list[Any]:
    """The asked and comparison answers, read at once. A side that comes back unavailable while the other
    is still out or fresh may be the busy slot's refusal, so it is read once more one slot later, alongside
    the other read; that answer replaces the refusal only when the other side ends fresh. The asked split's
    error is raised as soon as it arrives, so a stalled comparison is cancelled rather than waited for."""

    tasks = [asyncio.create_task(read) for read in first]
    again: dict[int, asyncio.Task[dict[str, Any]]] = {}
    try:
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for side, task in enumerate(tasks):
                sibling = tasks[1 - side]
                if (
                    task in done
                    and _unavailable(task.result())
                    and (not sibling.done() or _fresh(sibling.result()))
                ):
                    again[side] = asyncio.create_task(
                        _read_again(reads[side], task.result(), deadline, now, sleep)
                    )
        answers = [task.result() for task in tasks]
        for side, retry in again.items():
            if _fresh(answers[1 - side]):
                answers[side] = await retry
        return answers
    finally:
        for task in (*tasks, *again.values()):
            task.cancel()
        await asyncio.gather(*tasks, *again.values(), return_exceptions=True)


def _unavailable(body: dict[str, Any] | None) -> bool:
    return body is not None and body.get("status") == "unavailable"


def _fresh(body: dict[str, Any] | None) -> bool:
    """Whether this read answered fresh: neither unavailable nor a stale copy (only a PBPStats read is
    ever either). Both unavailable, or a stale sibling, is an outage rather than a busy slot."""

    return body is not None and body.get("status") != "unavailable" and not body.get("stale")


async def _read_again(
    read: Callable[[], Awaitable[dict[str, Any]]],
    body: dict[str, Any],
    deadline: float,
    now: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    """`read` once more after the slot frees, or `body` when that would not finish before `deadline`."""

    if now() + SLOT_SECONDS >= deadline:
        return body
    await sleep(SLOT_SECONDS)
    try:
        return await asyncio.wait_for(read(), deadline - now())
    except (APIError, TimeoutError):
        return body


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
    rates = {label: per36.get(key) for key, label in MARKETS}
    rates.update({label: per36[key] for key, label in REPORTED_MARKETS if key in per36})
    return rates


def _makes(rates: list[dict[str, Any]]) -> bool:
    return any(label in per36 for per36 in rates for label in MAKES)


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


def missing_game(game: Any, sep: str = ", ") -> str:
    """'DET @ HOU, 2025-11-08', or 'a game' when the entry lacks its matchup or date."""
    if isinstance(game, dict) and game.get("matchup") and game.get("game_date"):
        return f"{game['matchup']}{sep}{game['game_date']}"
    return "a game"


def _ours(body: dict[str, Any] | None) -> bool:
    return (body or {}).get("source") == "statsplus"


def _missing(body: dict[str, Any] | None) -> list[str]:
    # Named by teams and date: the entry's game_id stays server-side (AGENTS.md).
    return [missing_game(g) for g in (body or {}).get("games_missing") or []]


def _games(games: list[str]) -> str:
    return "1 game is" if len(games) == 1 else f"{len(games)} games are"


def _plural(n: Any) -> str:
    return f"{n} game" if n == 1 else f"{n} games"


COVERAGE = ("team_games", "games_included", "games_through")


def _covered(body: dict[str, Any] | None) -> bool:
    """Whether the backend reports this StatsPlus split's game coverage (crf04/statsplus-backend#764)."""
    return _ours(body) and isinstance((body or {}).get("team_games"), int)


def _coverage(body: dict[str, Any], tricode: str) -> str:
    """'covers 9 of 10 SAC games through 2026-11-08, 1 game behind: OKC @ DAL 2026-10-28'."""
    through = f" through {body['games_through']}" if body.get("games_through") else ""
    text = f"covers {body.get('games_included')} of {body['team_games']} {tricode} games{through}"
    if behind := [missing_game(g, " ") for g in body.get("games_missing") or []]:
        text += f", {_plural(len(behind))} behind: {'; '.join(behind)}"
    return text


def _last_occurred(body: dict[str, Any]) -> str:
    if last := body.get("last_split_game_date"):
        return f"this lineup last occurred {last}, in {_plural(body.get('split_games'))}"
    return f"this lineup occurred in {_plural(body.get('split_games'))}"


def _cached_at(body: dict[str, Any]) -> Any:
    """A StatsPlus split's `cached_at` is the write time of its newest game, not a cache: kept only when stale."""
    return None if _ours(body) and not body.get("stale") else body.get("cached_at")


def _cached_text(d: dict[str, Any]) -> str:
    if d.get("coverage"):
        return f", {d['coverage']}"
    return f", cached {d['cached_at']}" if d.get("cached_at") else ""


def _minutes_word(ours: bool) -> str:
    return "StatsPlus" if ours else "PBPStats'"


def _usage_word(ours: bool) -> str:
    return "StatsPlus" if ours else "PBPStats"


def _output(
    body: dict[str, Any],
    tricode: str,
    season: str,
    shown: dict[str, list[str]],
    other: dict[str, Any] | None,
) -> ToolOutput:
    status = body.get("status") or "ok"
    stale = bool(body.get("stale"))
    by_id = {p.get("player_id"): p for p in (other or {}).get("players") or []}
    players = [_player(p, by_id.get(p.get("player_id"))) for p in body.get("players") or []]
    ours = _ours(body)
    games_missing = _missing(body)
    # Across a coverage transition the two reads can come from different sources (crf04/statsplus#410), so
    # minutes and usage are then qualified per side; a PBPStats pair keeps its words and fields.
    sourced = other is not None and (ours or _ours(other))
    split = (
        status != "unavailable"
        and other is not None
        and (other.get("status") or "ok") != "unavailable"
        and ours != _ours(other)
    )
    if split:
        limits = [
            f"Per-36 rates are the backend's totals * 36 / minutes from {_minutes_word(ours)} whole-number "
            f"minutes in the asked state and {_minutes_word(_ours(other))} whole-number minutes in the "
            f"comparison with {FULL_SEASON}; no minimum-minutes threshold is applied, so state each rate with its "
            "minutes.",
            f"Usage is {_usage_word(ours)} usage in the asked state and {_usage_word(_ours(other))} usage in "
            f"the comparison with {FULL_SEASON} (StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the "
            "team's on-floor plays); they are different measures, so give each side's usage with its source.",
        ]
    else:
        limits = [
            f"Per-36 rates are the backend's totals * 36 / minutes from {_minutes_word(ours)} whole-number "
            "minutes; no minimum-minutes threshold is applied, so state each rate with its minutes."
        ]
        if ours:
            limits.append(
                "Usage is StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor plays."
            )
    if games_missing:
        limits.append(
            f"{_games(games_missing)} missing from these splits (no StatsPlus play-by-play): "
            f"{'; '.join(games_missing)}. Say so next to the numbers."
        )
    if status == "unavailable" and ours:
        limits.append("On/off splits are unavailable; say so and do not estimate them.")
    elif status == "unavailable":
        limits.append(
            "On/off splits are unavailable (PBPStats could not be reached and no cached copy exists); say so "
            "and do not estimate them."
        )
    else:
        if stale and ours:
            limits.append(
                f"Stale: this is the copy cached at {body.get('cached_at')}; state that date next to these "
                "numbers."
            )
        elif stale:
            limits.append(
                f"Stale: PBPStats could not be refreshed, so this is the copy cached at {body.get('cached_at')}; "
                "state that date next to these numbers."
            )
        if not players:
            limits.append("No teammate has minutes in this lineup state.")
    against: dict[str, Any] = {"status": "unavailable"}
    if other is not None:
        against = {
            "status": other.get("status") or "ok",
            "cached_at": _cached_at(other),
            "stale": bool(other.get("stale")),
        }
        if _covered(other):
            against.update({key: other.get(key) for key in COVERAGE})
            against["coverage"] = _coverage(other, tricode)
        if sourced:
            against["source"] = other.get("source")
            if cmp_missing := _missing(other):
                against["games_missing"] = cmp_missing
    if against["status"] == "unavailable":
        limits.append(
            f"The comparison with {FULL_SEASON} is unavailable; give the asked state's numbers alone."
        )
    elif against.get("stale"):
        limits.append(
            f"Stale: the comparison with {FULL_SEASON} is the copy cached at {against['cached_at']}; state that "
            "date next to its numbers."
        )
    # The same team-season usually misses the same games on both sides; a game both miss is stated once.
    if alone := [g for g in against.get("games_missing") or [] if g not in games_missing]:
        limits.append(
            f"{_games(alone)} missing from the comparison with {FULL_SEASON} (no StatsPlus "
            f"play-by-play): {'; '.join(alone)}. Say so next to its numbers."
        )
    # Only printed rows count: a comparison player with no asked-state row never reaches the answer.
    compared_rates = (
        [p["compare"]["per36"] for p in players if p["compare"]] if against["status"] == "ok" else []
    )
    asked_makes = _makes([p["per36"] for p in players])
    if status != "unavailable" and compared_rates and asked_makes != _makes(compared_rates):
        asked, compared = "the asked state", f"the comparison with {FULL_SEASON}"
        has, lacks = (asked, compared) if asked_makes else (compared, asked)
        limits.append(
            f"FGM, FG2M and FTM appear only for a split in which every game has its makes stored; {has} has them "
            f"and {lacks} does not, so state them for {has} alone and compare them with nothing."
        )
    data: dict[str, Any] = {
        "team": tricode,
        "team_name": TEAM_NAMES.get(tricode, tricode),
        "season": body.get("season") or season,
        "on": shown["on"],
        "off": shown["off"],
        "status": status,
        "source": body.get("source"),
        "cached_at": _cached_at(body),
        "stale": stale,
        "compare": against,
        "players": players,
        "limits": limits,
    }
    if _covered(body):
        data.update({key: body.get(key) for key in (*COVERAGE, "split_games", "last_split_game_date")})
        data["coverage"] = f"{_coverage(body, tricode)}; {_last_occurred(body)}"
    if games_missing:
        data["games_missing"] = games_missing
    unavailable: Literal["part", "all"] | None = None
    if status == "unavailable":
        unavailable = "all"
    elif against["status"] == "unavailable":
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
        cached = _cached_text(d)
        stale = ", stale" if d["stale"] else ""
        lines = [
            f"{head} (status {d['status']}, source {d['source']}{cached}{stale}){_against(d['compare'])}: "
            f"{_count(d['players'])}."
        ]
        lines += [_player_line(p, d["compare"]) for p in d["players"]]
    return lines + limit_lines(d["limits"])


def _against(c: dict[str, Any]) -> str:
    source = f", source {c['source']}" if c.get("source") else ""
    cached = _cached_text(c)
    stale = ", stale" if c.get("stale") else ""
    return f", compared with {FULL_SEASON} (status {c['status']}{source}{cached}{stale})"


def _count(players: list[dict[str, Any]]) -> str:
    return f"{len(players)} players with minutes" if players else "no player with minutes"


def _per36(values: dict[str, Any]) -> str:
    return ", ".join(f"{label} {_num(value)}" for label, value in values.items())


def _num(value: Any) -> str:
    return "n/a" if value is None else f"{value:g}"


def _usage(value: Any) -> str:
    return "" if value is None else f", usage {_num(value)}%"


def _player_line(p: dict[str, Any], against: dict[str, Any]) -> str:
    line = (
        f"{p['name']}: minutes {p['minutes']}, possessions {p['possessions']}{_usage(p['usage'])}; "
        f"per 36 {_per36(p['per36'])}"
    )
    if against["status"] != "ok":
        return f"{line}."
    c = p["compare"]
    if c is None:
        return f"{line} | full season: no minutes."
    return f"{line} | full season: minutes {c['minutes']}{_usage(c['usage'])}; per 36 {_per36(c['per36'])}."
