"""get_targets: the user's Targets, resolved against one Slate."""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    RANK_SCALE,
    matchup_rank,
    row_metric,
    share_text,
    slice_label,
    threshold_text,
    tip_text,
    vs_league_text,
)

DESCRIPTION = (
    "The signed-in user's own CourtAI Targets (an opponent plus Diet-share Qualifiers) resolved against a "
    "Slate: which Targets' opponents play that date, and which opposing players fit every Qualifier, with "
    "their Diet shares, the league average share and the opponent's rank on each Qualifier's slice (1-30, "
    "30 = allows the most). `date` is the Slate date (YYYY-MM-DD); omit it for today. Cannot answer: picks, "
    "predictions or probabilities; creating or editing Targets (read-only). Each Target also shows its "
    "Conditions and stat preferences; its player-minutes Condition narrows Backtests only, not these Fits."
)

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


async def run(api: StatsPlusAPI, date: str | None) -> ToolOutput:
    body = await api.targets_resolve(date)
    items = body.get("targets") or []
    rosters = await _defender_rosters(api, items)
    targets = [_target(item, rosters) for item in items]
    limits = ["Fits use each player's Season Diet share; low-confidence players are flagged, never removed."]
    if any(DEFENDER_UNNAMED in c for t in targets for c in t["conditions"]):
        limits.append("A defender Condition's player could not be named from the opponent's roster.")
    data = {
        "date": body.get("slate_date") or date,
        "rank_scale": RANK_SCALE,
        "live_count": sum(t["status"] == "live" for t in targets),
        "targets": targets,
        "limits": limits,
    }
    return read_from(body, ToolOutput(data, _lines(data)))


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
        except APIError:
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


def qualifier_display(q: dict[str, Any]) -> dict[str, Any]:
    """A backend Qualifier in words: its Base, slice label and rule ("≥ 40%")."""

    return {
        "base": BASE_LABELS.get(q["base"], q["base"]),
        "slice": slice_label(q["base"], q["slice_key"]),
        "rule": f"{_COMPARATOR.get(q['comparator'], q['comparator'])} {threshold_text(q['threshold'])}",
    }


def share_display(s: dict[str, Any]) -> dict[str, Any]:
    """A player's Diet share on one Qualifier slice, with the league average share."""

    return {
        "slice": slice_label(s["base"], s["slice_key"]),
        "share": share_text(s.get("share")),
        "league_average": share_text(s.get("league_average_share")),
    }


def _team_label(game: dict[str, Any]) -> str:
    return f"{game['away']['tricode']} @ {game['home']['tricode']}"


def _target(item: dict[str, Any], rosters: dict[str, dict[int, str]]) -> dict[str, Any]:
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
    players = [
        {
            "name": p.get("name"),
            "team": p.get("tricode"),
            "thin": bool(p.get("thin")),
            "posted_markets": p.get("posted_markets") or [],
            "shares": [share_display(s) for s in p.get("shares") or []],
        }
        for p in item.get("players") or []
    ]
    return {
        "title": target.get("title"),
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
            "state": (game.get("status") or {}).get("state"),
            "tip": tip_text(game.get("status") or {}),
        },
        "evidence": availability.get("status"),
        "unavailable_reason": _REASONS.get(reason, reason) if reason else None,
        "context": context,
        "fits": players,
    }


def _lines(d: dict[str, Any]) -> list[str]:
    lines = [
        f"{d['date']} Slate: {len(d['targets'])} Targets, {d['live_count']} live. Opponent ranks: {d['rank_scale']}."
    ]
    if not d["targets"]:
        lines.append("The user has no Targets.")
    for t in d["targets"]:
        rules = "; ".join(f"{q['base']} {q['slice']} {q['rule']}" for q in t["qualifiers"])
        head = f"Target '{t['title']}' (opponent {t['opponent']}; Qualifiers: {rules})"
        if t["note"]:
            head += f", note: {t['note']}"
        if t["conditions"]:
            head += f"; Conditions: {'; '.join(t['conditions'])}"
        if prefs := t["stat_preferences"]:
            head += (
                f"; stat preferences: columns {', '.join(prefs['columns'])}, graded_by {prefs['graded_by']}"
            )
        if t["game"] is None:
            lines.append(
                f"{head}: {t['status']}, {t['unavailable_reason'] or 'opponent idle'}; evidence {t['evidence']}."
            )
            continue
        g = t["game"]
        lines.append(
            f"{head}: {t['status']} in {g['label']} ({g['state']}{', ' + g['tip'] if g['tip'] else ''}); opposing team {g['opposing_team']}; "
            f"evidence {t['evidence']}"
            + (f" ({t['unavailable_reason']})" if t["unavailable_reason"] else "")
            + "."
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
            shares = "; ".join(
                f"{s['slice']} {s['share']} (league {s['league_average']})" for s in p["shares"]
            )
            markets = ", ".join(p["posted_markets"]) or "none"
            lines.append(
                f"  Fit: {p['name']} ({p['team']}){' [low confidence]' if p['thin'] else ''}: {shares}; posted markets {markets}."
            )
    return lines + limit_lines(d["limits"])
