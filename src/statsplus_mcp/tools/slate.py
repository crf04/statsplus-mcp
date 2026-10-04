"""get_slate: the Slate's games and its top Matchup Score components."""

from __future__ import annotations

import asyncio
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.provenance import block_of, merged, raw_block
from statsplus_mcp.resolve import game_label
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools.matchup_reading import (
    COMBO_MARKETS,
    driver_for,
    matchup_limits,
    opponent_of,
    season_window,
)
from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    BASES,
    EMPTY_SLATE,
    RANK_SCALE,
    chain_text,
    score_label,
    tip_text,
)

_DESCRIPTION = (
    "List a Slate's games and the top Season Matchup Score components across it. Each Base (Shot types, "
    "Shot zones, Play types, Assist locations, Traditional) is ranked on its own across every player and "
    "market, so a player can appear once per strong Base. Each entry names the market, the Base, the "
    "component score (positive = more of the stat = favourable, e.g. '+9% vs league (favourable)'), the Base's top slice "
    "for that player, the opponent's Defense Sheet row (its metric) and rank on a 1-30 scale where 1 = "
    "allows the most, and {chain} Thin components are excluded and counted. `date` is the Slate date "
    "(YYYY-MM-DD, US Eastern); omit it for today. Cannot answer: picks, predictions or probabilities; "
    "injuries or posted lines the backend lacks; per-player detail (use get_matchup) or game logs (use "
    "query_game_logs)."
)
CHAIN_SHEET = "`row`, the exact reference to pass to query_game_logs' `vs` (same metric and scale)."
CHAIN_NEAREST = (
    "the game-log filter to pass to query_game_logs, marked `exact` (same metric) or `nearest` (a different "
    "metric, reason given, so the same team can rank differently in the game logs)."
)


def description(sheet_filters: bool) -> str:
    return _DESCRIPTION.format(chain=CHAIN_SHEET if sheet_filters else CHAIN_NEAREST)


PER_BASE = 3
MAX_CONCURRENCY = 6
SHEET_LIMIT = "Each driver's row ranks game logs on exactly the Matchup row's Season metric."
NEAREST_LIMIT = (
    "Defense Sheet row filters are off: a driver marked nearest filter ranks a different metric in game "
    "logs than the Matchup row (play types, shot zones, some shot types), so the same team can rank "
    "differently there; the reason is given."
)


async def _fetch_matchups(api: StatsPlusAPI, games: list[dict[str, Any]]) -> list[dict[str, Any] | APIError]:
    """Every game's Matchup in parallel. A game whose Matchup fails with an /api error becomes that error
    (reported as a limit); any other failure cancels the sibling requests and is raised as itself."""

    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def fetch(game: dict[str, Any]) -> dict[str, Any] | APIError:
        async with semaphore:
            try:
                return await api.matchup(str(game["game_id"]))
            except APIError as error:
                return error

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(fetch(game)) for game in games]
    except BaseExceptionGroup as failure:
        raise failure.exceptions[0] from None
    return [task.result() for task in tasks]


async def run(api: StatsPlusAPI, date: str | None, *, sheet_filters: bool = False) -> ToolOutput:
    slate = await api.slate(date)
    slate_date = slate.get("slate_date") or date
    games = slate.get("games") or []
    matchups = await _fetch_matchups(api, games)

    limits: list[str] = []
    per_base: dict[str, list[dict[str, Any]]] = {label: [] for _, label in BASES}
    excluded_thin = 0
    degraded = False
    for game, matchup in zip(games, matchups, strict=True):
        label = game_label(game)
        if isinstance(matchup, APIError):
            limits.append(f"Matchup for {label} unavailable ({matchup.code}).")
            degraded = True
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
                    driver_data = driver.as_dict(sheet_filters=sheet_filters) if driver else None
                    per_base[BASE_LABELS[base]].append(
                        {
                            "player": player.get("name"),
                            "team": player.get("tricode"),
                            "game": label,
                            "market": market,
                            "base": BASE_LABELS[base],
                            "component": {"value": value, "label": score_label(value)},
                            "driver": _driver(driver_data),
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
        SHEET_LIMIT if sheet_filters else NEAREST_LIMIT,
    ]
    data = {
        "date": slate_date,
        "score_window": "Season",
        "ranking": "component",
        "rank_scale": RANK_SCALE,
        "game_count": len(games),
        "games": [_game(g, m) for g, m in zip(games, matchups, strict=True)],
        "top": top,
        "excluded_thin": excluded_thin,
        "limits": limits,
    }
    # The Slate's own block is carried as received, and each game's Matchup block on its game; the
    # footer renders from all of them: the Publications the Matchups read and every source.
    reads = [block_of(slate), *(block_of(m) for m in matchups if not isinstance(m, APIError))]
    return ToolOutput(data, _lines(data), degraded=degraded, provenance=raw_block(slate), as_of=merged(reads))


def _game(game: dict[str, Any], matchup: dict[str, Any] | APIError) -> dict[str, Any]:
    status = game.get("status") or {}
    out = {"label": game_label(game), "tip": tip_text(status), "state": status.get("state")}
    if game.get("classification"):
        out["classification"] = game["classification"]
    # The game's Matchup `provenance` exactly as received; absent when it failed or sent none.
    provenance = None if isinstance(matchup, APIError) else raw_block(matchup)
    if provenance is not None:
        out["provenance"] = provenance
    return out


def _driver(full: dict[str, Any] | None) -> dict[str, Any] | None:
    if full is None:
        return None
    keep = ("slice", "metric", "opponent_rank", "row", "filter", "filter_match", "nearest_reason")
    return {key: full[key] for key in keep if key in full}


def _lines(d: dict[str, Any]) -> list[str]:
    games = ", ".join(
        f"{g['label']}{' ' + g['tip'] if g['tip'] else ''} ({g['state']}{', ' + g['classification'] if g.get('classification') else ''})"
        for g in d["games"]
    )
    lines = [
        f"{d['date']} Slate: {d['game_count']} games"
        + (f" ({games})." if d["games"] else f". {EMPTY_SLATE}"),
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
            line += (
                f"; top slice {drv['slice']}, opponent ranks {drv['opponent_rank']} in {drv['metric']}; "
                f"{chain_text(drv)}"
            )
        lines.append(line + ".")
    return lines + limit_lines(d["limits"])
