"""get_slate: the Slate's games and its most and least favourable players by one market's Season Matchup
Score (points unless named), each with his Diet; or a scan, every player past a score in several markets."""

from __future__ import annotations

import asyncio
import json
import time
from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.fan_out import all_or_first_failure
from statsplus_mcp.ops.cache import SharedCache, hold_until_tip
from statsplus_mcp.provenance import block_of, least_fresh, merged, raw_block, read_identity
from statsplus_mcp.resolve import game_label
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, limit_lines
from statsplus_mcp.tools.matchup_reading import (
    OWN_ROW_STATS,
    against_text,
    answer_season,
    diet_slices,
    drivers_for,
    fallback_note,
    matchup_limits,
    merge_trailing,
    opponent_of,
    own_event_weighting,
    rotation_words,
    season_score,
    season_window,
    trailing_note,
    trailing_of,
)
from statsplus_mcp.vocabulary import (
    BASES,
    EMPTY_SLATE,
    RANK_SCALE,
    chain_text,
    game_state,
    percent_text,
    score_label,
    tip_text,
)

READING = (
    "Reading: say which games or teams dominate and name 3-4 players with the one driving slice behind each, from "
    "the bottom 10 only when the user asked about unfavourable matchups and from the top 10 otherwise; the "
    "per-player lists are reference. End by offering one named player's full Matchup against that opponent "
    "(get_matchup), never how he played that night. Under 150 words, no extra sections."
)
READING_SCAN = (
    "Reading: the user wants the whole list, so give every row below, grouped by market, however long. End by "
    "offering what drives one named player's score (get_matchup)."
)
TOP_PLAYERS = 10
BOTTOM_PLAYERS = 10
# The market ranked when none is named.
MARKET = "PTS"
# A scan's smallest score either way, in whole percent, when none is named.
MIN_SCORE = 6
MAX_CONCURRENCY = 6
# Room under the result cap kept for the Reading line, the as-of footer and the provenance block.
BUDGET = MAX_RESULT_CHARS - 10_000
SHEET_LIMIT = "Each driver's row ranks game logs on exactly the Matchup row's Season metric."
NEAREST_LIMIT = (
    "Defense Sheet row filters are off: a driver marked nearest filter ranks a different metric in game "
    "logs than the Matchup row (shot zones, some shot types), so the same team can rank "
    "differently there; the reason is given."
)


async def _fetch_matchups(
    api: StatsPlusAPI, cache: SharedCache, games: list[dict[str, Any]], season: str | None, date: str | None
) -> list[dict[str, Any] | APIError]:
    """Every game's Matchup in parallel, read through the shared cache so each market's Slate and
    get_matchup read one payload per game. A game whose Matchup fails with an /api error becomes that error
    (reported as a limit), unless the backend refused the account (rate_limited, waitlisted), which like
    any other failure cancels the sibling requests and is raised as itself."""

    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def fetch(game: dict[str, Any]) -> dict[str, Any] | APIError:
        async with semaphore:
            try:
                return await cache.matchup(api, str(game["game_id"]), season, date=date)
            except APIError as error:
                if error.refuses_the_account:
                    raise
                return error

    return await all_or_first_failure(fetch(game) for game in games)


@dataclass(frozen=True)
class Scan:
    """Every player whose score is at least `min_score` percent either way, in each of `markets`."""

    markets: tuple[str, ...]
    min_score: int


def scan_of(market: str | None, markets: list[str] | None, min_score: int | None) -> Scan | None:
    """The scan a call asks for, or None for one market's top and bottom lists. `market` joins `markets`."""

    if markets is None and min_score is None:
        return None
    named = ([market] if market else []) + (markets or [])
    return Scan(tuple(dict.fromkeys(named)) or (MARKET,), MIN_SCORE if min_score is None else min_score)


async def run(
    api: StatsPlusAPI,
    date: str | None,
    *,
    cache: SharedCache,
    sheet_filters: bool = False,
    market: str = MARKET,
    scan: Scan | None = None,
    season: str | None = None,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
    now: Callable[[], float] = time.time,
) -> ToolOutput:
    """With no `season` named, the Slate reads CourtAI's default season for its date (`defaults`,
    crf04/statsplus#348). With a `scan`, `market` is not read."""

    default_season = await defaults.for_date(date, season)
    slate = await api.slate(date, follow_next_game_day=True, season=season or default_season)
    slate_date = slate.get("slate_date") or date
    fallback = slate.get("fallback") if date is None else None
    if fallback and (moved := await defaults.for_date(slate_date, season)) != default_season:
        # The next game day is in another season: read it on that day's default, as the web app does.
        default_season = moved
        if not season:
            slate = await api.slate(slate_date, season=moved)
    season = season or default_season
    games = slate.get("games") or []
    matchups = await _fetch_matchups(api, cache, games, season, date)

    limits: list[str] = []
    read: list[tuple[dict[str, Any], dict[str, Any]]] = []
    unavailable: Literal["part"] | None = None
    trailing: list[list[dict[str, str]]] = []
    answer = None
    for game, matchup in zip(games, matchups, strict=True):
        if isinstance(matchup, APIError):
            limits.append(f"Matchup for {game_label(game)} unavailable ({matchup.code}).")
            unavailable = "part"
            continue
        read.append((game, matchup))
        trailing.append(trailing_of(matchup))
        answer = answer or answer_season(matchup)
        for limit in matchup_limits(matchup, season_note=False):
            if limit not in limits:
                limits.append(limit)
    if any("injury_counts" in g for g in games):
        limits += _injury_limits(games)

    blocks = [None if isinstance(m, APIError) else block_of(m) for m in matchups]
    at = datetime.fromtimestamp(now(), tz=UTC)
    hold_until_tip(games, at)
    data: dict[str, Any] = {
        "date": slate_date,
        "score_window": "Season",
        "fallback": fallback,
        "game_count": len(games),
    }
    # One sentence for the whole Slate while any input trails (crf04/statsplus#304, decision 9): the
    # Slate's own list (crf04/statsplus-backend#552), else, from a backend before it, its Matchups'.
    listed = trailing_of(slate) if "trailing" in slate else merge_trailing(trailing)
    # A chosen season states each trailing input with its sample in `season_choice` instead.
    if (choice := season_choice.for_selection(slate, default_season)) is not None:
        data["season_choice"] = choice
    elif note := trailing_note(listed, answer):
        data["season_note"] = note
    if scan:
        data |= {"games": [_game(g, None, at) for g in games], **_scanned(read, scan), "limits": limits}
        data = _fit_scan(data)
        lines = _scan_lines(data)
        data = _without_scores(data)
    else:
        generation, game_reads = _matchup_reads(blocks)
        data |= {
            "games": [_game(g, r, at) for g, r in zip(games, game_reads, strict=True)],
            **_ranked(read, market, limits, sheet_filters=sheet_filters),
        }
        if generation is not None:
            data["matchup_generation"] = generation
        data = _fit(data)
        lines = _lines(data)
    # The Slate's own block is carried as received; the footer renders from it and every game's
    # Matchup block: the Publications the Matchups read and every source.
    return ToolOutput(
        data,
        lines,
        unavailable=unavailable,
        provenance=raw_block(slate),
        as_of=merged([block_of(slate), *blocks]),
        season_context=season_choice.context_of(slate, default_season),
        reading=READING_SCAN if scan else READING,
        card=scan is None,
    )


def _scores(
    read: list[tuple[dict[str, Any], dict[str, Any]]], market: str
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """(game, its Matchup, player, his Season score) for every player scored in the market."""

    for game, matchup in read:
        for player in matchup.get("players") or []:
            if (score := season_score(season_window(player, market))) is not None:
                yield game, matchup, player, score


def _home(game: dict[str, Any], player: dict[str, Any]) -> bool:
    return player.get("tricode") == (((game.get("home_team") or {}).get("tricode")) or None)


def _ranked(
    read: list[tuple[dict[str, Any], dict[str, Any]]], market: str, limits: list[str], *, sheet_filters: bool
) -> dict[str, Any]:
    """One market's most and least favourable players, each with his Diet."""

    players: list[dict[str, Any]] = []
    excluded_thin = 0
    for game, matchup, player, score in _scores(read, market):
        if score["thin"]:
            excluded_thin += 1
            continue
        opponent = opponent_of(matchup, player.get("tricode"))
        window = season_window(player, market)
        players.append(_player(player, opponent, game, market, window, score, sheet_filters=sheet_filters))

    players.sort(key=lambda e: (-e["score"]["value"], e["player"] or ""))
    top = [e for e in players if e["score"]["value"] > 0][:TOP_PLAYERS]
    bottom = sorted(
        (e for e in players if e["score"]["value"] < 0),
        key=lambda e: (e["score"]["value"], e["player"] or ""),
    )[:BOTTOM_PLAYERS]

    own = OWN_ROW_STATS.get(market)
    limits = [
        *limits,
        f"Top {TOP_PLAYERS} players by favourable and bottom {BOTTOM_PLAYERS} by unfavourable Season "
        f"{_market_words(market)} Matchup Score; a score of exactly 0 is in neither; each other market is "
        "ranked by its own get_slate call (`market`).",
        "A low-confidence score is excluded from the ranking.",
        (
            f"Each slice's opponent rank and % vs league come from its {'points' if own == 'PTS' else own} row "
            "(without one, scored rows over possessions, then the furthest from league average); a slice with "
            "no such row has none."
            if own
            else f"Each slice's opponent rank and % vs league come from its {market} rows: scored rows over "
            "possessions, then the furthest from league average; a slice with no such row has none."
        ),
        SHEET_LIMIT if sheet_filters else NEAREST_LIMIT,
    ]
    weighting = own_event_weighting("play_types", market)
    if weighting and any(b["base"] == "Play types" for e in top + bottom for b in e["bases"]):
        limits.append(f"Play types: {weighting}.")
    return {
        "market": market,
        "ranking": "player",
        "rank_scale": RANK_SCALE,
        "top": top,
        "bottom": bottom,
        "excluded_thin": excluded_thin,
        "limits": limits,
    }


def _scanned(read: list[tuple[dict[str, Any], dict[str, Any]]], scan: Scan) -> dict[str, Any]:
    """Every score the scan asks for, highest first within each market. A score is compared as the percent
    every answer shows, so no player shown at the threshold is missing."""

    rows: list[dict[str, Any]] = []
    excluded_thin = 0
    for market in scan.markets:
        found = []
        for game, matchup, player, score in _scores(read, market):
            if abs(float(percent_text(score["value"]).rstrip("%"))) < scan.min_score:
                continue
            if score["thin"]:
                excluded_thin += 1
                continue
            opponent = opponent_of(matchup, player.get("tricode"))
            found.append(
                {
                    "player": player.get("name"),
                    "team": player.get("tricode"),
                    "opponent": opponent.get("tricode") if opponent else None,
                    "home": _home(game, player),
                    "market": market,
                    "score": score["value"],
                }
            )
        rows += sorted(found, key=lambda r: (-r["score"], r["player"] or ""))
    return {
        "markets": list(scan.markets),
        "min_score": scan.min_score,
        "scores": rows,
        # Never claimed when no Matchup answered: `limits` names each one that failed.
        "markets_without": [m for m in scan.markets if read and all(r["market"] != m for r in rows)],
        "excluded_thin": excluded_thin,
    }


def _without_scores(data: dict[str, Any]) -> dict[str, Any]:
    """A scan's structured data: its rows are in the text alone, since no card draws them and as JSON they are
    three times the size."""

    return {key: value for key, value in data.items() if key != "scores"}


def _scan_size(data: dict[str, Any]) -> int:
    return len("\n".join(_scan_lines(data))) + len(json.dumps(_without_scores(data)))


def _fit_scan(data: dict[str, Any]) -> dict[str, Any]:
    """The scan, or, when it would pass the budget, as many of its largest scores either way as fit, with the
    number left out stated as a limit."""

    rows = data["scores"]
    largest = sorted(range(len(rows)), key=lambda i: -abs(rows[i]["score"]))

    def keeping(count: int) -> dict[str, Any]:
        limit = (
            f"To keep the result within its size limit, {len(rows) - count} of {len(rows)} scores are left out, "
            "the smallest either way (name fewer `markets` or a higher `min_score` for all of them)."
        )
        kept = [rows[i] for i in sorted(largest[:count])]
        return {**data, "scores": kept, "limits": [*data["limits"], limit]}

    if _scan_size(data) <= BUDGET:
        return data
    counts = range(len(rows))
    return keeping(bisect_right(counts, BUDGET, key=lambda n: _scan_size(keeping(n))) - 1)


def _player(
    player: dict[str, Any],
    opponent: dict[str, Any] | None,
    game: dict[str, Any],
    market: str,
    window: dict[str, Any],
    score: dict[str, Any],
    *,
    sheet_filters: bool,
) -> dict[str, Any]:
    """One ranked player: his Season Matchup Score in the market and, per Base it has a component in, his
    whole Diet against the opponent."""

    bases = []
    for key, label in BASES:
        cell = (window.get("components") or {}).get(key)
        if not cell or cell.get("value") is None:
            continue
        value = float(cell["value"])
        found = drivers_for(player, opponent, key, market, score["value"]) if opponent else []
        base = {
            "base": label,
            "component": {"value": value, "label": score_label(value), "thin": bool(cell.get("thin"))},
            "slices": diet_slices(player, opponent, key, market),
            "driver": _driver(found[0].as_dict(sheet_filters=sheet_filters)) if found else None,
        }
        # The Slate names one driver per Base; a larger slice pulling the other way is said, not hidden.
        larger = found[1] if len(found) > 1 else None
        if larger and larger.against and abs(larger.contribution) > abs(found[0].contribution):
            d = larger.as_dict(sheet_filters=sheet_filters)
            base["larger_against"] = (
                f"{d['slice']} ({d['diet_share']} of his {d.get('share_of', 'Diet')}, {opponent['tricode']} ranks "
                f"{d['opponent_rank']}, {d['vs_league']} vs league, contribution {d['contribution']}) pulls "
                f"against the {d['against_score']} score"
            )
        bases.append(base)
    entry: dict[str, Any] = {
        "player": player.get("name"),
        "team": player.get("tricode"),
        "opponent": opponent.get("tricode") if opponent else None,
        "game": game_label(game),
        "home": _home(game, player),
    }
    # His season points per game: context for the points market only.
    if market == "PTS":
        scoring = player.get("season_scoring")
        entry["season_scoring"] = None if scoring is None else round(float(scoring), 1)
    if words := rotation_words(player):
        entry["rotation"] = words
    return {**entry, "score": {"value": score["value"], "label": score["label"]}, "bases": bases}


def _size(data: dict[str, Any]) -> int:
    return len("\n".join(_lines(data))) + len(json.dumps(data))


def _fit(data: dict[str, Any]) -> dict[str, Any]:
    """The answer, or, when it would pass the budget, each Base's Diet cut to his largest slices: the most
    per Base that fits, with the number left out stated as a limit. A market with more Bases (PRA's six)
    lists more slices per player than points' three Bases do. When one slice per Base still does not fit
    (the Matchups read many Publications, so their reads fill the result), each list keeps its first
    players instead, the same number from each, with the players left out stated as a limit."""

    if _size(data) <= BUDGET:
        return data
    bases = [b for e in data["top"] + data["bottom"] for b in e["bases"]]
    total = sum(len(b["slices"]) for b in bases)
    trimmed = data
    for keep in range(max((len(b["slices"]) for b in bases), default=0) - 1, 0, -1):
        omitted = total - sum(min(len(b["slices"]), keep) for b in bases)
        trimmed = {
            **data,
            "diet_slices": keep,
            "top": [_keep_slices(e, keep) for e in data["top"]],
            "bottom": [_keep_slices(e, keep) for e in data["bottom"]],
            "limits": [
                *data["limits"],
                f"To keep the result within its size limit, each Base lists only his {keep} largest Diet "
                f"slices; {omitted} of {total} slices are left out (get_matchup lists his whole Diet).",
            ],
        }
        if _size(trimmed) <= BUDGET:
            return trimmed
    listed = trimmed
    for count in range(max(len(data["top"]), len(data["bottom"])) - 1, 0, -1):
        top, bottom = trimmed["top"][:count], trimmed["bottom"][:count]
        listed = {
            **trimmed,
            "top": top,
            "bottom": bottom,
            "limits": [
                *trimmed["limits"],
                f"To keep the result within its size limit, each list names only its first {count} players; "
                f"{len(data['top']) - len(top)} favourable and {len(data['bottom']) - len(bottom)} "
                "unfavourable players are left out (get_matchup lists every player in one game).",
            ],
        }
        if _size(listed) <= BUDGET:
            break
    return listed


def _keep_slices(entry: dict[str, Any], keep: int) -> dict[str, Any]:
    return {**entry, "bases": [{**b, "slices": b["slices"][:keep]} for b in entry["bases"]]}


def _market_words(market: str) -> str:
    return "points (PTS)" if market == "PTS" else market


def _injury_limits(games: list[dict[str, Any]]) -> list[str]:
    unstored = [game_label(g) for g in games if g.get("injury_counts") is None]
    limits = [
        "Injury counts are players listed on the official NBA injury report by status; they say nothing "
        "about who plays (name the players with get_injuries)."
    ]
    if unstored:
        limits.append(
            f"No injury report is stored for {len(unstored)} of {len(games)} games ({', '.join(unstored)}); "
            "that does not mean no one is hurt."
        )
    return limits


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


def _game(game: dict[str, Any], reads: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    out = {
        "label": game_label(game),
        "tip": tip_text(game.get("status") or {}),
        "state": game_state(game, now),
    }
    if game.get("classification"):
        out["classification"] = game["classification"]
    # Its Matchup's reads (_matchup_reads); absent when that Matchup failed or sent no block.
    if reads is not None:
        out["matchup_provenance"] = reads
    # Listed players per status from the stored official report (crf04/statsplus#220): null when no
    # report is stored for the game; absent from a backend that does not send it yet.
    if "injury_counts" in game:
        out["injury_counts"] = game["injury_counts"]
    return out


def _driver(full: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "slice",
        "metric",
        "opponent_rank",
        "vs_league",
        "diet_share",
        "share_of",
        "contribution",
        "against_score",
        "row",
        "filter",
        "filter_match",
        "nearest_reason",
    )
    return {key: full[key] for key in keep if key in full}


def _slate_lines(d: dict[str, Any]) -> list[str]:
    """What every answer opens with: the day's games."""

    games = ", ".join(
        f"{g['label']}{' ' + g['tip'] if g['tip'] else ''} ({g['state']}{', ' + g['classification'] if g.get('classification') else ''}{_injury_text(g)})"
        for g in d["games"]
    )
    return [
        *fallback_note(d["fallback"], d["date"]),
        f"{d['date']} Slate: {d['game_count']} games"
        + (f" ({games})." if d["games"] else f". {EMPTY_SLATE}"),
    ]


def _season_lines(d: dict[str, Any]) -> list[str]:
    if d.get("season_choice"):
        return d["season_choice"]["words"]
    return [d["season_note"]] if d.get("season_note") else []


def _scan_lines(d: dict[str, Any]) -> list[str]:
    lines = [
        *_slate_lines(d),
        *_season_lines(d),
        f"{d['score_window']} Matchup Scores of +{d['min_score']}% or more, or -{d['min_score']}% or less, in "
        f"{', '.join(d['markets'])}, vs league and highest first in each market "
        f"({d['excluded_thin']} low-confidence score(s) excluded):",
    ]
    lines += [
        f"- {r['player']} ({r['team']} {'vs' if r['home'] else '@'} {r['opponent']}): {r['market']} "
        f"{percent_text(r['score'])}"
        for r in d["scores"]
    ]
    if d["markets_without"]:
        lines.append(f"No such score in the Matchups read: {', '.join(d['markets_without'])}.")
    return lines + limit_lines(d["limits"])


def _lines(d: dict[str, Any]) -> list[str]:
    lines = [
        *_slate_lines(d),
        f"Ranking: {d['ranking']}. Score window: {d['score_window']}. Opponent ranks: {d['rank_scale']}.",
        *_season_lines(d),
    ]
    diet = f"his {d['diet_slices']} largest Diet slices" if d.get("diet_slices") else "his whole Diet"
    if d["top"]:
        lines.append(
            f"Top {len(d['top'])} players by {d['score_window']} {_market_words(d['market'])} Matchup Score, favourable only "
            f"({d['excluded_thin']} low-confidence score(s) excluded). Each Base lists {diet}, largest share "
            "first, with the opponent's rank and % vs league for the slice:"
        )
    else:
        lines.append(f"No favourable Matchup Scores ({d['excluded_thin']} low-confidence score(s) excluded).")
    lines += _player_lines(d["top"])
    if d["bottom"]:
        lines.append(
            f"Bottom {len(d['bottom'])} players by {d['score_window']} {_market_words(d['market'])} Matchup Score, unfavourable "
            "only, least favourable first, with the same per-Base Diet:"
        )
    else:
        lines.append("No unfavourable Matchup Scores.")
    lines += _player_lines(d["bottom"])
    return lines + limit_lines(d["limits"])


def _injury_text(game: dict[str, Any]) -> str:
    if "injury_counts" not in game:
        return ""
    counts = game["injury_counts"]
    if counts is None:
        return "; no injury report stored"
    return "; injury report " + ", ".join(f"{status} {n}" for status, n in counts.items())


def _player_lines(entries: list[dict[str, Any]]) -> list[str]:
    lines = []
    for i, t in enumerate(entries, 1):
        ppg = "" if t.get("season_scoring") is None else f", {t['season_scoring']:.1f} PPG"
        rotation = f"; {t['rotation']}" if t.get("rotation") else ""
        lines.append(
            f"{i}. {t['player']} ({t['team']} {'home vs' if t['home'] else 'away at'} {t['opponent']}, "
            f"{t['game']}{ppg}{rotation}): {t['score']['label']}."
        )
        for b in t["bases"]:
            lines.append(_base_line(b, t["opponent"]))
    return lines


def _base_line(b: dict[str, Any], opponent: str | None) -> str:
    c = b["component"]
    line = f"   {b['base']} {c['label']}{' (low confidence)' if c['thin'] else ''}: "
    drv = b["driver"]
    if b["base"] == "Traditional" and drv:
        # Traditional has no Diet: its one row for the market is the whole read.
        return (
            line + f"{drv['slice']}, {opponent} ranks {drv['opponent_rank']} in {drv['metric']} "
            f"({drv['vs_league']} vs league); {chain_text(drv)}."
        )
    slices = [_slice_text(s, opponent) for s in b["slices"]]
    line += "; ".join(slices) if slices else "no Diet reported"
    if drv:
        line += (
            f". Driving slice {drv['slice']}{_driver_facts(drv)}, opponent ranks {drv['opponent_rank']} in "
            f"{drv['metric']}; {chain_text(drv)}"
        )
    if b.get("larger_against"):
        line += f". Larger contribution: {b['larger_against']}"
    return line + "."


def _driver_facts(drv: dict[str, Any]) -> str:
    facts = []
    if drv.get("diet_share"):
        facts.append(f"{drv['diet_share']} of his {drv.get('share_of', 'Diet')}")
    if drv.get("vs_league"):
        facts.append(f"{drv['vs_league']} vs league")
    if drv.get("contribution"):
        facts.append(f"contribution {drv['contribution']}")
    return f" ({', '.join(facts)}{against_text(drv)})" if facts else ""


def _slice_text(s: dict[str, Any], opponent: str | None) -> str:
    # His usage SD sits next to his share, before the opponent's numbers, so it is never read as theirs.
    sd = f"{s['sd']}; " if s["sd"] else ""
    if s.get("share_of"):
        s = {**s, "share": f"{s['share']} of his {s['share_of']}"}
    if s["opponent_rank"] is None:
        return f"{s['slice']} {s['share']} ({sd}no opponent row)"
    return (
        f"{s['slice']} {s['share']} ({sd}{opponent} ranks {s['opponent_rank']}, {s['vs_league']} vs league)"
    )
