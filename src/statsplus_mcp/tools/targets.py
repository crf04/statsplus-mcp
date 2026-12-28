"""get_targets: the user's Targets, resolved against one Slate, each with its Backtest.

The Backtests are the saved-Target reads the web app's Targets page makes (crf04/statsplus#154): one
`GET /user/targets/backtests` for every Backtest the backend's result cache holds, then
`GET /user/targets/<id>/backtest` for each `uncached` Target, at most four at a time. A Target whose
Backtest fails says so with the backend's message; no other Target is blanked.

With no date's season named, the fits and the Backtests read CourtAI's default season, the newest it offers
up to the Slate date's (crf04/statsplus#446), as the Slate does. A default the backend refuses is read again
with no season named, and the answer says so.

An assistant is shown only the start of a long answer, so with no `opponent` each Target is one line, its note
and its fits (`_short`, crf04/statsplus#621). `opponent` gives that team's Targets in full (Conditions,
opponent ranks, every stat column), and only their Backtests are read. `list_only` answers each one's id,
title and link from the stored Targets alone (`GET /user/targets`), reading no Slate and no Backtest
(crf04/statsplus#619). The card draws every Target in full from `_meta["courtai/targets"]`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.fan_out import all_or_first_failure
from statsplus_mcp.provenance import block_of, merged
from statsplus_mcp.resolve import resolve_team, team_list
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools import backtest_record as record
from statsplus_mcp.tools.matchup_reading import NO_LINE, ROTATION_NO_LINE
from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    PBP_QUALIFIER_LABELS,
    RANK_SCALE,
    STARTED,
    game_state,
    matchup_rank,
    row_metric,
    share_text,
    slice_label,
    threshold_text,
    tip_text,
    vs_league_text,
)
from statsplus_mcp.web_app import WEB_APP

MAX_CONCURRENCY = 4  # the web app's Targets page reads at most four uncached Backtests at a time

_COMPARATOR = {"at_or_above": "≥", "at_or_below": "≤"}
_REASONS = {
    "opponent_idle": "the opponent does not play that date",
    "player_pool_unavailable": "no player pool is stored for the game",
    "game_logs_incomplete": "the game's logs are incomplete",
    "no_game_log_rows": "no game-log rows for the game",
}


_DEFENDER_RULE = {"under": "fewer than", "at_least": "at least"}
DEFENDER_UNNAMED = "a defender (name not available)"
PLAYER_MINUTES_NOT_RESOLVED = "(narrows Backtests only, not these Fits: a future game's minutes are unknown)"


VIEW = "courtai/targets"  # every Target in full, in the result's `_meta`: what the card draws
SHORT_LINES = [
    "A Backtest here is its Target's main stat: the change from each player's own season average, over the "
    "games its Conditions keep.",
    "For a Target's Conditions, opponent ranks, other stats, and each fit's Diet shares and posted markets, call again with its "
    "`opponent`. [no line] marks a fit with no line in CourtAI's books.",
]


async def stored_targets(api: StatsPlusAPI) -> list[dict[str, Any]]:
    """The caller's stored Targets. A reply without a list of Targets is an error, never "no Targets"."""

    body = await api.targets()
    targets = body.get("targets") if isinstance(body, dict) else None
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise APIError(200, "invalid_response", "CourtAI returned a Target list that could not be read.")
    return targets


async def run(
    api: StatsPlusAPI,
    date: str | None,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
    *,
    opponent: str | None = None,
    list_only: bool = False,
    now: Callable[[], float] = time.time,
) -> ToolOutput:
    tricode = None
    if opponent is not None and (tricode := resolve_team(opponent)) is None:
        teams = team_list()
        return ToolOutput(
            {"team_not_found": opponent, "valid_teams": teams},
            [f'"{opponent}" does not name one NBA team. Teams: {", ".join(teams)}.'],
        )
    if list_only:
        return _listed(await stored_targets(api), tricode)
    default_season = await defaults.for_date(date)
    backtest_season = await defaults.backtest_for_date(date)
    fallbacks = []
    try:
        body = await api.targets_resolve(date, default_season)
    except APIError as error:
        if not season_choice.refuses_default(error, default_season):
            raise
        body = await api.targets_resolve(date)
        backtest_season = None
        fallbacks.append(season_choice.fallback_words(default_season, "CourtAI's published season", error))
    items = body.get("targets") or []
    if tricode is not None:
        items = [item for item in items if (item.get("target") or {}).get("opponent") == tricode]
    rosters = await _defender_rosters(api, items)
    try:
        backtests = await _backtests(api, items, backtest_season)
    except APIError as error:
        if not season_choice.refuses_default(error, backtest_season):
            raise
        backtests = await _backtests(api, items, None)
        fallbacks.append(
            season_choice.fallback_words(backtest_season, "the season named with the Backtests", error)
        )
        backtest_season = None
    targets, records = [], []
    at = datetime.fromtimestamp(now(), tz=UTC)
    for item in items:
        target = _target(item, rosters, at)
        target["backtest"], rows_record = _backtest(
            backtests.get((item.get("target") or {}).get("id")), backtest_season
        )
        targets.append(target)
        records.append(rows_record)
    limits = ["Fits use each player's Season Diet share; low-confidence players are flagged, never removed."]
    if tricode is not None and any(DEFENDER_UNNAMED in c for t in targets for c in t["conditions"]):
        limits.append("A defender Condition's player could not be named from the opponent's roster.")
    if any("summary" in t["backtest"] for t in targets):
        limits.append(f"Backtest {record.HIT_RATE}.")
    data = {
        "date": body.get("slate_date") or date,
        **({} if tricode is None else {"rank_scale": RANK_SCALE, "opponent": tricode}),
        "live_count": sum(t["status"] == "live" for t in targets),
        **({"targets": targets} if tricode is not None else _short(targets)),
        "limits": limits,
    }
    if (choice := season_choice.for_selection(body, default_season)) is not None:
        data["season_choice"] = choice
    if fallbacks:
        data["season_fallback"] = fallbacks
    output = read_from(
        body, ToolOutput(data, (_short_lines if tricode is None else _lines)(data), card=True), default_season
    )
    # The footer covers every read the answer used: Resolve and each Backtest it read (one stale
    # Backtest stream must not hide behind a fresh Resolve), merged as get_slate merges its Matchups.
    output.as_of = merged([block_of(body), *(block_of(b) for b in backtests.values() if isinstance(b, dict))])
    # One failed Backtest is a transient backend problem, not the answer: never worth keeping.
    if any("unavailable" in t["backtest"] for t in targets):
        output.unavailable = "part"
    output.meta = {VIEW: targets}
    if any(r is not None for r in records):
        output.meta[record.META_KEY] = records
    return output


def _listed(stored: list[dict[str, Any]], tricode: str | None) -> ToolOutput:
    """Each Target's id, title and link, newest first. A title opens with its opponent."""

    saved = [
        {"id": t.get("id"), "title": t.get("title"), "url": target_url(t.get("id"))}
        for t in stored
        if tricode is None or t.get("opponent") == tricode
    ]
    against = "" if tricode is None else f" against {tricode}"
    lines = [f"Saved Targets{against}: {len(saved)}."]
    lines += [f"ID {t['id']}: {t['title']} ({t['url']})" for t in saved]
    return ToolOutput({**({} if tricode is None else {"opponent": tricode}), "saved_targets": saved}, lines)


async def _backtests(
    api: StatsPlusAPI, items: list[dict[str, Any]], season: str | None
) -> dict[int, dict[str, Any] | str]:
    """Each Target's Backtest body by Target id in `season`, or the backend's message for why it is
    unavailable.

    The batch read serves what the backend's result cache holds; an `uncached` Target, one the batch
    does not list, or every Target when the batch itself fails (a backend from before the route answers
    404) is read through the single-Target route, at most `MAX_CONCURRENCY` at a time. A refused
    `season` is raised, so the caller reads every Backtest again with none named.
    """

    ids = [i for item in items if isinstance(i := (item.get("target") or {}).get("id"), int)]
    if not ids:
        return {}
    try:
        listed = {e.get("target_id"): e for e in (await api.target_backtests(season)).get("backtests") or []}
    except APIError as error:
        if error.refuses_the_account or season_choice.refuses_default(error, season):
            raise
        listed = {}
    found: dict[int, dict[str, Any] | str] = {}
    for target_id in ids:
        entry = listed.get(target_id) or {}
        if entry.get("status") == "ok" and isinstance(entry.get("backtest"), dict):
            found[target_id] = entry["backtest"]
        elif entry.get("status") == "error":
            found[target_id] = str(
                (entry.get("error") or {}).get("message") or "CourtAI could not backtest it."
            )
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def single(target_id: int) -> None:
        async with semaphore:
            try:
                found[target_id] = await api.target_backtest(target_id, season)
            except APIError as error:
                if error.refuses_the_account or season_choice.refuses_default(error, season):
                    raise
                found[target_id] = (
                    error.message or f"CourtAI returned an error ({error.status} {error.code})."
                )

    await all_or_first_failure(single(target_id) for target_id in ids if target_id not in found)
    return found


def _backtest(
    body: dict[str, Any] | str | None, default_season: str | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """A Target's Backtest summary for the structured content and text, and its card-only record. A
    Backtest read on CourtAI's `default_season` is that default, not a season the user requested."""

    if not isinstance(body, dict):
        return {"unavailable": body or "CourtAI returned no Backtest for this Target."}, None
    columns, graded = record.shown_columns(body)
    rows = record.record_rows(body, columns)
    considered = body.get("games_considered") or {}
    without_position = (body.get("summary") or {}).get("players_without_position")
    summary = {
        "season": body.get("season"),
        "season_reason": "default"
        if default_season and body.get("season") == default_season
        else body.get("season_reason"),
        "games_considered": {"played": considered.get("played"), "kept": considered.get("kept")},
        "proxy": body.get("proxy"),
        "columns": columns,
        "graded_by": graded,
        "player_games": len(rows),
        **({} if without_position is None else {"players_without_position": without_position}),
        "summary": [record.column_summary(rows, column) for column in columns],
    }
    return summary, record.card_record(rows, columns)


async def _defender_rosters(api: StatsPlusAPI, items: list[dict[str, Any]]) -> dict[str, dict[int, str]]:
    """Each defender Condition's opponent roster, player id -> name; empty when it cannot be read."""

    opponents = {
        target.get("opponent")
        for item in items
        if ((target := item.get("target") or {}).get("conditions") or {}).get("defender")
    }
    rosters: dict[str, dict[int, str]] = {}
    for opponent in sorted(o for o in opponents if o):
        try:
            roster = await api.team_season_minutes(opponent)
        except APIError as error:
            if error.refuses_the_account:
                raise
            roster = {}
        rosters[opponent] = {p["player_id"]: p["name"] for p in roster.get("players") or []}
    return rosters


def conditions_display(conditions: dict[str, Any] | None, opponent: str, roster: dict[int, str]) -> list[str]:
    """A Target's Conditions in words; ids never leave the server."""

    c = conditions or {}
    words = []
    if c.get("from") or c.get("to"):
        span = " and ".join(
            part
            for part in (
                f"on or after {c['from']}" if c.get("from") else "",
                f"on or before {c['to']}" if c.get("to") else "",
            )
            if part
        )
        words.append(f"{opponent} games {span}")
    if defender := c.get("defender"):
        name = roster.get(defender.get("player_id")) or DEFENDER_UNNAMED
        rule = _DEFENDER_RULE.get(defender.get("comparator"), defender.get("comparator"))
        words.append(
            f"{opponent} games where {name} played {rule} {defender.get('minutes')} minutes "
            "(a game he missed counts as 0)"
        )
    if c.get("player_minutes") is not None:
        words.append(
            f"a player's games of more than {c['player_minutes']} minutes {PLAYER_MINUTES_NOT_RESOLVED}"
        )
    return words


def preferences_display(preferences: dict[str, Any] | None) -> dict[str, Any] | None:
    if not preferences:
        return None
    return {"columns": list(preferences.get("columns") or []), "graded_by": preferences.get("graded_by")}


POSITION_ORDER = ("Guard", "Wing", "Big")


def number_text(value: Any) -> str:
    """An Average Qualifier threshold as typed: 0.3 -> "0.3", 2.0 -> "2"."""

    text = format(Decimal(repr(float(value))), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def qualifier_display(q: dict[str, Any]) -> dict[str, Any]:
    """A backend Qualifier in words: its Base, slice label and rule ("≥ 40%").

    A Position Qualifier reads `Position` / `Wing/Big`, and an Average Qualifier `Season average` /
    `3PA` / `≥ 0.3` (crf04/statsplus#351): the same three fields, so every consumer
    that prints `base slice rule` reads them without a case of its own.
    """

    if q.get("base") == "position":
        groups = set(q.get("groups") or [])
        names = [g for g in POSITION_ORDER if g in groups] + sorted(groups - set(POSITION_ORDER))
        return {"base": "Position", "slice": "Position", "rule": "/".join(names)}
    if q.get("base") == "season_average":
        sign = _COMPARATOR.get(q["comparator"], q["comparator"])
        return {
            "base": "Season average",
            "slice": f"{PBP_QUALIFIER_LABELS[q['stat']]} ({q['stat']})"
            if q["stat"] in PBP_QUALIFIER_LABELS
            else q["stat"],
            "rule": f"{sign} {number_text(q['threshold'])}",
        }
    return {
        "base": BASE_LABELS.get(q["base"], q["base"]),
        "slice": slice_label(q["base"], q["slice_key"]),
        "rule": f"{_COMPARATOR.get(q['comparator'], q['comparator'])} {threshold_text(q['threshold'])}",
    }


def qualifier_text(q: dict[str, Any]) -> str:
    """One displayed Qualifier as a clause; a Position's base and slice are the same word, said once."""

    if q["base"] == "Position":
        return f"{q['slice']} {q['rule']}"
    return f"{q['base']} {q['slice']} {q['rule']}"


def share_display(s: dict[str, Any]) -> dict[str, Any]:
    """A player's Diet share on one Qualifier slice, with the league average share."""

    return {
        "slice": slice_label(s["base"], s["slice_key"]),
        "share": share_text(s.get("share")),
        "league_average": share_text(s.get("league_average_share")),
    }


def position_suffix(player: dict[str, Any]) -> str:
    """`, Big` after a player's team, or nothing when NBA.com lists no Position for him."""

    return f", {player['position']}" if player.get("position") else ""


def target_url(target_id: int) -> str:
    """A saved Target's page in the web app; its id is how update_target and delete_target name it."""

    return f"{WEB_APP}/targets/{target_id}"


def _team_label(game: dict[str, Any]) -> str:
    return f"{game['away']['tricode']} @ {game['home']['tricode']}"


def _target(item: dict[str, Any], rosters: dict[str, dict[int, str]], now: datetime) -> dict[str, Any]:
    target = item.get("target") or {}
    opponent = target.get("opponent")
    game = item.get("game")
    availability = item.get("availability") or {}
    reason = availability.get("unavailable_reason")
    qualifiers = [qualifier_display(q) for q in target.get("qualifiers") or []]
    context = []
    for entry in item.get("context") or []:
        metrics = []
        for metric in entry.get("metrics") or []:
            season = (metric.get("opponent") or {}).get("season") or {}
            metrics.append(
                {
                    "metric": row_metric(entry["base"], metric["key"]),
                    "opponent_rank": matchup_rank(season.get("rank")),
                    "vs_league": vs_league_text(season.get("percent_vs_league_average")),
                }
            )
        context.append({"slice": slice_label(entry["base"], entry["slice_key"]), "metrics": metrics})
    # Before a game goes final every Player Pool fit has a posted market, so a fit with none is a Rotation
    # Player (crf04/statsplus#459); a final game's fits may be its game-log participants, which have none either.
    unplayed = ((game or {}).get("status") or {}).get("state") != "final"
    players = [
        {
            "name": p.get("name"),
            "team": p.get("tricode"),
            **({"position": p["position"]} if "position" in p else {}),
            "thin": bool(p.get("thin")),
            "posted_markets": p.get("posted_markets") or [],
            **({"rotation": ROTATION_NO_LINE} if unplayed and not p.get("posted_markets") else {}),
            "shares": [share_display(s) for s in p.get("shares") or [] if s.get("slice_key") is not None],
        }
        for p in item.get("players") or []
    ]
    return {
        "title": target.get("title"),
        "url": target_url(target.get("id")),
        "opponent": target.get("opponent"),
        "note": target.get("note"),
        "qualifiers": qualifiers,
        "conditions": conditions_display(target.get("conditions"), opponent, rosters.get(opponent, {})),
        "stat_preferences": preferences_display(target.get("stat_preferences")),
        "status": "idle" if game is None else "live",
        "game": None
        if game is None
        else {
            "label": _team_label(game),
            "opposing_team": (game.get("opposing_team") or {}).get("tricode"),
            "state": game_state(game, now),
            "tip": tip_text(game.get("status") or {}),
        },
        "evidence": availability.get("status"),
        "unavailable_reason": _REASONS.get(reason, reason) if reason else None,
        "context": context,
        "fits": players,
    }


def _short(targets: list[dict[str, Any]]) -> dict[str, Any]:
    """Every Target cut to what answers "which are live, and who fits": those with fits first, then the other
    live ones, then the idle. What the Backtests share is said once; a Target's own season only when they differ."""

    backtests = [t["backtest"] for t in targets if "summary" in t["backtest"]]
    seasons = sorted({b["season"] for b in backtests if b["season"]})
    short = []
    for t in sorted(targets, key=lambda t: (t["game"] is None, not t["fits"])):
        game, b = t["game"], t["backtest"]
        if "summary" in b:
            main = next((c for c in b["summary"] if c["column"] == b["graded_by"]), {})
            shown = ("column", "mean_difference", "relative_difference", "hit_rate")
            b = {
                **({"season": b["season"]} if len(seasons) > 1 else {}),
                **{key: main.get(key) for key in shown},
                "player_games": b["player_games"],
            }
        short.append(
            {
                "title": t["title"],
                "url": t["url"],
                "status": t["status"],
                "game": game
                and {
                    "label": game["label"],
                    "when": f"{game['tip']}, {STARTED}"
                    if game["tip"] and game["state"] == STARTED
                    else game["tip"] or game["state"],
                },
                # Why a live Target's fits may be missing or partial; an idle one's reason is its status.
                "fits_unavailable": None
                if game is None or t["evidence"] == "available"
                else t["unavailable_reason"] or "CourtAI gave no reason",
                "backtest": b,
                "note": t["note"],
                "fits": [_short_fit(p) for p in t["fits"]],
            }
        )
    return {
        "backtest_seasons": seasons,
        "backtest_notes": list(dict.fromkeys(b["proxy"] for b in backtests if b["proxy"])),
        "targets": short,
    }


def _short_lines(d: dict[str, Any]) -> list[str]:
    lines = [f"{d['date']} Slate: {len(d['targets'])} Targets, {d['live_count']} live."]
    if d.get("season_choice"):
        lines += d["season_choice"]["words"]
    lines += d.get("season_fallback", [])
    if not d["targets"]:
        return [*lines, "The user has no Targets.", *limit_lines(d["limits"])]
    lines += SHORT_LINES
    if d["backtest_seasons"]:
        lines.append(
            " ".join([f"Backtest season: {', '.join(d['backtest_seasons'])}.", *d["backtest_notes"]])
        )
    for t in d["targets"]:
        g, unread = t["game"], t["fits_unavailable"]
        where = "idle" if g is None else f"live, {g['label']} ({g['when']})"
        line = f"Target '{t['title']}' ({t['url']}): {where}. {_short_backtest(t['backtest'])}"
        if unread:
            line += f" Fits could not be fully read: {unread}."
        elif g is not None and not t["fits"]:
            line += " Nobody fits."
        lines.append(line + (f" Note: {t['note']}" if t["note"] else ""))
        if t["fits"]:
            lines.append(f"  Fits: {'; '.join(t['fits'])}.")
    return lines + limit_lines(d["limits"])


def _short_fit(p: dict[str, Any]) -> str:
    """One fit in words: his team, and whether he is low confidence or has no posted line."""

    marks = (" [low confidence]" if p["thin"] else "") + ("" if p["posted_markets"] else " [no line]")
    return f"{p['name']} ({p['team']}{position_suffix(p)}){marks}"


def _short_backtest(b: dict[str, Any]) -> str:
    if "unavailable" in b:
        return f"Backtest unavailable: {b['unavailable']}"
    season = f"{b['season']} " if b.get("season") else ""
    if not b["player_games"]:
        return f"{season}Backtest: 0 player-games" + (f" for {b['column']}." if b["column"] else ".")
    change = (
        "no games to compare"
        if b["mean_difference"] is None
        else b["mean_difference"] + (f" ({b['relative_difference']})" if b["relative_difference"] else "")
    )
    hit = f", hit rate {b['hit_rate']}" if b["hit_rate"] else ""
    return f"{season}Backtest {b['column']} {change}{hit}, {b['player_games']} player-games."


def _fit_line(p: dict[str, Any], shares: str) -> str:
    markets = (
        f"posted markets {', '.join(p['posted_markets'])}"
        if p["posted_markets"]
        else p.get("rotation", NO_LINE)
    )
    return (
        f"  Fit: {p['name']} ({p['team']}{position_suffix(p)}){' [low confidence]' if p['thin'] else ''}: "
        f"{shares}{markets}."
    )


def _lines(d: dict[str, Any]) -> list[str]:
    against = f" against {d['opponent']}"
    lines = [
        f"{d['date']} Slate: {len(d['targets'])} Targets{against}, {d['live_count']} live. Opponent ranks: {d['rank_scale']}."
    ]
    if d.get("season_choice"):
        lines += d["season_choice"]["words"]
    lines += d.get("season_fallback", [])
    if not d["targets"]:
        lines.append(f"The user has no Targets{against}.")
    for t in d["targets"]:
        rules = "; ".join(qualifier_text(q) for q in t["qualifiers"])
        head = f"Target '{t['title']}' ({t['url']}; opponent {t['opponent']}; Qualifiers: {rules})"
        if t["note"]:
            head += f", note: {t['note']}"
        if t["conditions"]:
            head += f"; Conditions: {'; '.join(t['conditions'])}"
        if prefs := t["stat_preferences"]:
            head += (
                f"; stat preferences: columns {', '.join(prefs['columns'])}, graded_by {prefs['graded_by']}"
            )
        backtest = _backtest_head(t["backtest"], t["opponent"])
        if t["game"] is None:
            lines.append(
                f"{head}: {t['status']}, {t['unavailable_reason'] or 'opponent idle'}; evidence {t['evidence']}. "
                f"{backtest}"
            )
            lines += _backtest_lines(t["backtest"])
            continue
        g = t["game"]
        lines.append(
            f"{head}: {t['status']} in {g['label']} ({g['state']}{', ' + g['tip'] if g['tip'] else ''}); opposing team {g['opposing_team']}; "
            f"evidence {t['evidence']}"
            + (f" ({t['unavailable_reason']})" if t["unavailable_reason"] else "")
            + f". {backtest}"
        )
        for c in t["context"]:
            for m in c["metrics"]:
                lines.append(
                    f"  {t['opponent']} on {c['slice']} ({m['metric']}): rank {m['opponent_rank']}, "
                    f"{m['vs_league']} vs league."
                )
        if not t["fits"]:
            lines.append("  No player fits every Qualifier.")
        for p in t["fits"]:
            shares = "".join(
                f"{s['slice']} {s['share']} (league {s['league_average']}); " for s in p["shares"]
            )
            lines.append(_fit_line(p, shares))
        lines += _backtest_lines(t["backtest"])
    if any("summary" in t["backtest"] for t in d["targets"]):
        lines.append(record.RECORD_LINE)
    return lines + limit_lines(d["limits"])


def _backtest_head(b: dict[str, Any], opponent: str | None) -> str:
    """A Target's Backtest on its own line: the season, the games behind it and the proxy note."""

    if "unavailable" in b:
        return f"Backtest unavailable: {b['unavailable']}"
    considered = b["games_considered"]
    left_out = b.get("players_without_position")
    left_out_text = (
        ""
        if left_out is None
        else f" ({left_out} {'player was' if left_out == 1 else 'players were'} left out because NBA.com lists no Position for them)"
    )
    return (
        f"{b['season']} Backtest (season reason: {b['season_reason']}): {b['player_games']} player-games{left_out_text}; "
        f"{opponent} games played {considered['played']}, kept {considered['kept']}; graded by {b['graded_by']}; "
        f"proxy: {b['proxy']}"
    )


def _backtest_lines(b: dict[str, Any]) -> list[str]:
    if "unavailable" in b:
        return []
    if not b["player_games"]:
        return ["  Backtest: no player-games, so no difference from own averages."]
    return [f"  Backtest {record.summary_text(c)}." for c in b["summary"]]
