"""get_slate: the Slate's games and its top Matchup Score components."""

from __future__ import annotations

import asyncio
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.provenance import block_of, least_fresh, merged, raw_block, read_identity
from statsplus_mcp.resolve import game_label
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools.matchup_reading import (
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
    "List a Slate's games and the top Season points (PTS) Matchup Score components across it; other markets "
    "are not ranked here (use get_matchup). Each Base (Shot types, "
    "Shot zones, Play types, Assist locations, Traditional) is ranked on its own across every player, so a player can appear once per strong Base. Each entry names the market, the Base, the "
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
# The Slate ranks points only for now; every other market is read per player through get_matchup.
SLATE_MARKETS = ("PTS",)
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
                if market not in SLATE_MARKETS:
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
        f"Top {PER_BASE} favourable points (PTS) components per Base; other markets are not ranked on the"
        " Slate (use get_matchup).",
        "Thin components are excluded from the ranking.",
        SHEET_LIMIT if sheet_filters else NEAREST_LIMIT,
    ]
    blocks = [None if isinstance(m, APIError) else block_of(m) for m in matchups]
    generation, game_reads = _matchup_reads(blocks)
    data = {
        "date": slate_date,
        "score_window": "Season",
        "ranking": "component",
        "rank_scale": RANK_SCALE,
        "game_count": len(games),
        "games": [_game(g, r) for g, r in zip(games, game_reads, strict=True)],
        "top": top,
        "excluded_thin": excluded_thin,
        "limits": limits,
    }
    if generation is not None:
        data["matchup_generation"] = generation
    # The Slate's own block is carried as received; the footer renders from it and every game's
    # Matchup block: the Publications the Matchups read and every source.
    reads = [block_of(slate), *blocks]
    return ToolOutput(data, _lines(data), degraded=degraded, provenance=raw_block(slate), as_of=merged(reads))


def _matchup_reads(
    blocks: list[dict[str, Any] | None],
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any] | None]]:
    """The games' Matchup blocks, compacted to fit one result: a full Slate's Matchups each send a
    ~22,000-character block, mostly the same Publication reads (crf04/statsplus#107 round 2). Every
    distinct Publication read (`read_identity`: the Matchups read a second apart report different
    ages for one Publication) is listed once, as its least fresh read exactly as received; each game
    keeps its Matchup's `sources` as received and the positions of its own reads in that list. The
    Matchup's older stream-keyed entries are not carried. None (and no per-game reads) when no
    Matchup sent a block."""

    generation: list[dict[str, Any]] = []
    position: dict[str, int] = {}
    per_game: list[dict[str, Any] | None] = []
    for block in blocks:
        if block is None:
            per_game.append(None)
            continue
        indices = []
        for read in block["generation"]:
            key = read_identity(read)
            if key in position:
                generation[position[key]] = least_fresh(generation[position[key]], read)
            else:
                position[key] = len(generation)
                generation.append(read)
            indices.append(position[key])
        per_game.append({"generation": indices, "sources": block["sources"]})
    if all(reads is None for reads in per_game):
        return None, per_game
    return generation, per_game


def _game(game: dict[str, Any], reads: dict[str, Any] | None) -> dict[str, Any]:
    status = game.get("status") or {}
    out = {"label": game_label(game), "tip": tip_text(status), "state": status.get("state")}
    if game.get("classification"):
        out["classification"] = game["classification"]
    # Its Matchup's reads (_matchup_reads); absent when that Matchup failed or sent no block.
    if reads is not None:
        out["matchup_provenance"] = reads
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
