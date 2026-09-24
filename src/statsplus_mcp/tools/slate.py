"""get_slate: the Slate's games and its top Matchup Score components."""

from __future__ import annotations

import asyncio
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import game_label
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools.matchup_reading import (
    COMBO_MARKETS,
    driver_for,
    matchup_limits,
    opponent_of,
    season_window,
)
from statsplus_mcp.vocabulary import BASE_LABELS, BASES, RANK_SCALE, score_label

DESCRIPTION = (
    "List a Slate's games and the top Season Matchup Score components across it. Each Base (Shot types, "
    "Shot zones, Play types, Assist locations, Traditional) is ranked on its own across every player and "
    "market, so a player can appear once per strong Base. Each entry names the market, the Base, the "
    "component score (positive favours the player, e.g. '+9% vs league (favourable)'), the Base's top slice "
    "for that player and the opponent's rank on a 1-30 scale where 1 = allows the most. Thin components are "
    "excluded and counted. `date` is the Slate date (YYYY-MM-DD, US Eastern); omit it for today. "
    "Cannot answer: picks, predictions or probabilities; injuries or posted lines the backend lacks; "
    "per-player detail (use get_matchup) or game logs (use query_game_logs)."
)

PER_BASE = 3
MAX_CONCURRENCY = 6


async def run(api: StatsPlusAPI, date: str | None) -> ToolOutput:
    slate = await api.slate(date)
    slate_date = slate.get("slate_date") or date
    games = slate.get("games") or []

    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def fetch(game: dict[str, Any]) -> dict[str, Any] | APIError:
        async with semaphore:
            try:
                return await api.matchup(str(game["game_id"]))
            except APIError as error:
                return error

    matchups = await asyncio.gather(*(fetch(g) for g in games))

    limits: list[str] = []
    per_base: dict[str, list[dict[str, Any]]] = {label: [] for _, label in BASES}
    excluded_thin = 0
    for game, matchup in zip(games, matchups, strict=True):
        label = game_label(game)
        if isinstance(matchup, APIError):
            limits.append(f"Matchup for {label} unavailable ({matchup.code}).")
            continue
        for limit in matchup_limits(matchup):
            if limit not in limits:
                limits.append(limit)
        for player in matchup.get("players") or []:
            opponent = opponent_of(matchup, player.get("tricode"))
            for market in player.get("scores") or {}:
                if market in COMBO_MARKETS:
                    continue
                components = season_window(player, market).get("components") or {}
                for base, cell in components.items():
                    if not cell or cell.get("value") is None or base not in BASE_LABELS:
                        continue
                    if cell.get("thin"):
                        excluded_thin += 1
                        continue
                    value = float(cell["value"])
                    if value <= 0:
                        continue
                    driver = driver_for(player, opponent, base, market) if opponent else None
                    per_base[BASE_LABELS[base]].append(
                        {
                            "player": player.get("name"),
                            "team": player.get("tricode"),
                            "game": label,
                            "market": market,
                            "base": BASE_LABELS[base],
                            "component": {"value": value, "label": score_label(value)},
                            "driver": _driver(driver),
                        }
                    )

    top: list[dict[str, Any]] = []
    for entries in per_base.values():
        entries.sort(key=lambda e: (-e["component"]["value"], e["player"] or "", e["market"]))
        for rank, entry in enumerate(entries[:PER_BASE], 1):
            top.append({**entry, "rank_in_base": rank})
    top.sort(key=lambda e: (-e["component"]["value"], e["base"], e["rank_in_base"]))

    limits += [
        f"Top {PER_BASE} favourable components per Base; combo markets (PRA, PA, PR, RA, STKS) are not ranked"
        " because they are built from the same Bases.",
        "Thin components are excluded from the ranking.",
        "Shot zones can't filter game logs yet; the nearest filter is named instead.",
    ]
    data = {
        "date": slate_date,
        "score_window": "Season",
        "ranking": "component",
        "rank_scale": RANK_SCALE,
        "game_count": len(games),
        "games": [_game(g) for g in games],
        "top": top,
        "excluded_thin": excluded_thin,
        "limits": limits,
    }
    return ToolOutput(data, _lines(data))


def _game(game: dict[str, Any]) -> dict[str, Any]:
    status = game.get("status") or {}
    out = {"label": game_label(game), "tip": status.get("label"), "state": status.get("state")}
    if game.get("classification"):
        out["classification"] = game["classification"]
    return out


def _driver(driver: Any) -> dict[str, Any] | None:
    if driver is None:
        return None
    full = driver.as_dict()
    out = {"slice": full["slice"], "opponent_rank": full["opponent_rank"], "filter": full["filter"]}
    if "shot_zone" in full:
        out["shot_zone"] = full["shot_zone"]
    return out


def _lines(d: dict[str, Any]) -> list[str]:
    games = ", ".join(
        f"{g['label']} {g['tip']} ({g['state']}{', ' + g['classification'] if g.get('classification') else ''})"
        for g in d["games"]
    )
    lines = [
        f"{d['date']} Slate: {d['game_count']} games" + (f" ({games})." if d["games"] else "."),
        f"Ranking: {d['ranking']}. Score window: {d['score_window']}. Opponent ranks: {d['rank_scale']}.",
    ]
    if d["top"]:
        lines.append(
            f"Top {d['score_window']} Matchup Score components, each Base ranked on its own "
            f"({d['excluded_thin']} thin components excluded):"
        )
    else:
        lines.append(
            f"No favourable Matchup Score components ({d['excluded_thin']} thin components excluded)."
        )
    for i, t in enumerate(d["top"], 1):
        line = (
            f"{i}. {t['player']} ({t['team']}, {t['game']}) {t['market']} via {t['base']} "
            f"(#{t['rank_in_base']} in {t['base']}): {t['component']['label']}"
        )
        drv = t["driver"]
        if drv:
            line += f"; top slice {drv['slice']}, opponent ranks {drv['opponent_rank']}"
            if drv.get("shot_zone"):
                line += f"; no shot-zone game-log filter, nearest filter: {drv['filter']}"
            else:
                line += f"; game-log filter: {drv['filter']}"
        lines.append(line + ".")
    return lines + limit_lines(d["limits"])
