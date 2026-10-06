"""get_targets: the user's Targets, resolved against one Slate."""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    RANK_SCALE,
    flip_matchup_rank,
    row_metric,
    share_text,
    slice_label,
    threshold_text,
    tip_text,
    vs_league_text,
)

DESCRIPTION = (
    "The signed-in user's own StatsPlus Targets (an opponent plus Diet-share Qualifiers) resolved against a "
    "Slate: which Targets' opponents play that date, and which opposing players fit every Qualifier, with "
    "their Diet shares, the league average share and the opponent's rank on each Qualifier's slice (1-30, "
    "1 = allows the most). `date` is the Slate date (YYYY-MM-DD); omit it for today. Cannot answer: picks, "
    "predictions or probabilities; creating or editing Targets (read-only)."
)

_COMPARATOR = {"at_or_above": "≥", "at_or_below": "≤"}
_REASONS = {
    "opponent_idle": "the opponent does not play that date",
    "player_pool_unavailable": "no player pool is stored for the game",
    "game_logs_incomplete": "the game's logs are incomplete",
    "no_game_log_rows": "no game-log rows for the game",
}


async def run(api: StatsPlusAPI, date: str | None) -> ToolOutput:
    body = await api.targets_resolve(date)
    targets = [_target(item) for item in body.get("targets") or []]
    data = {
        "date": body.get("slate_date") or date,
        "rank_scale": RANK_SCALE,
        "live_count": sum(t["status"] == "live" for t in targets),
        "targets": targets,
        "limits": ["Fits use each player's Season Diet share; thin players are flagged, never removed."],
    }
    return read_from(body, ToolOutput(data, _lines(data)))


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


def _target(item: dict[str, Any]) -> dict[str, Any]:
    target = item.get("target") or {}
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
                    "opponent_rank": flip_matchup_rank(season.get("rank")),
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
                f"  Fit: {p['name']} ({p['team']}){' [thin]' if p['thin'] else ''}: {shares}; posted markets {markets}."
            )
    return lines + limit_lines(d["limits"])
