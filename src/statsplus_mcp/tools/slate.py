"""get_slate: the Slate's games and its most and least favourable players by Season points Matchup Score,
each with his Diet."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.provenance import block_of, least_fresh, merged, raw_block, read_identity
from statsplus_mcp.resolve import game_label
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools.matchup_reading import (
    answer_season,
    diet_slices,
    driver_for,
    fallback_note,
    matchup_limits,
    merge_trailing,
    opponent_of,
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
    score_label,
    tip_text,
)

_DESCRIPTION = (
    "List a Slate's games, its top 10 players by Season points (PTS) Matchup Score (the Blend, favourable "
    "only; positive = more of the stat = favourable, e.g. '+9% vs league (favourable)') and its bottom 10 "
    "(unfavourable only, least favourable first; name players from it only when the user asks about "
    "unfavourable matchups); other markets are not ranked here (use get_matchup). Each "
    "listed player appears once, with his game, home or away, season scoring "
    "(PPG) and, for each Base (Shot types, Shot zones, Play types), its component score, every slice of his "
    "Diet in that Base, largest share first, with the opponent's rank on a 1-30 scale where 30 = allows the "
    "most and its % vs league for that slice's points row, then the Base's top slice with the opponent's "
    "metric and rank, and {chain} A low-confidence score is excluded and counted. `date` is the Slate date "
    "(YYYY-MM-DD, US Eastern); omit it for today, or, when today has no games, the next game day (the answer names the date and says so; the last game day when no next one is scheduled). Each game also carries its injury counts: how many players "
    "the official NBA injury report lists as Out, Doubtful, Questionable, Probable and Available, or that no "
    "report is stored yet (name them with get_injuries). Cannot answer: picks, predictions or probabilities; "
    "posted lines the backend lacks; per-player detail (use get_matchup) or game logs (use query_game_logs)."
)
CHAIN_SHEET = (
    "`row`, the exact reference to pass to query_game_logs' `vs` (same metric and scale), and also a readable "
    "`filter` that ranks the same row when it has one (e.g. 'Shot zone: Restricted Area Makes')."
)
CHAIN_NEAREST = (
    "the game-log filter to pass to query_game_logs, marked `exact` (same metric) or `nearest` (a different "
    "metric, reason given, so the same team can rank differently in the game logs)."
)


def description(sheet_filters: bool) -> str:
    return _DESCRIPTION.format(chain=CHAIN_SHEET if sheet_filters else CHAIN_NEAREST)


READING = (
    "Reading: say which games or teams dominate and name 3-4 players with the one slice behind each, from "
    "the bottom 10 only when the user asked about unfavourable matchups and from the top 10 otherwise; the "
    "per-player lists are reference. End by offering one named player's full Matchup against that opponent "
    "(get_matchup), never how he played that night. Under 150 words, no extra sections."
)
TOP_PLAYERS = 10
BOTTOM_PLAYERS = 10
# The Slate ranks points only for now; every other market is read per player through get_matchup.
MARKET = "PTS"
# The Bases a player's Diet strips cover; Assist locations and Traditional have no PTS component.
STRIP_BASES = tuple((key, label) for key, label in BASES if key in ("shot_types", "shot_zones", "play_types"))
MAX_CONCURRENCY = 6
SHEET_LIMIT = "Each driver's row ranks game logs on exactly the Matchup row's Season metric."
SLICE_MIX_LIMIT = (
    " Exception: where the backend scores a Shot types slice on his own mix of 2s and 3s, that slice "
    "shows its % vs league for that mix, with no opponent rank; a Shot types slice it scored without his "
    "split keeps its opponent rank and % vs league."
)
NEAREST_LIMIT = (
    "Defense Sheet row filters are off: a driver marked nearest filter ranks a different metric in game "
    "logs than the Matchup row (shot zones, some shot types), so the same team can rank "
    "differently there; the reason is given."
)


async def _fetch_matchups(
    api: StatsPlusAPI, games: list[dict[str, Any]], season: str | None
) -> list[dict[str, Any] | APIError]:
    """Every game's Matchup in parallel. A game whose Matchup fails with an /api error becomes that error
    (reported as a limit), unless the backend refused the account (rate_limited, waitlisted), which like
    any other failure cancels the sibling requests and is raised as itself."""

    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def fetch(game: dict[str, Any]) -> dict[str, Any] | APIError:
        async with semaphore:
            try:
                return await api.matchup(str(game["game_id"]), season)
            except APIError as error:
                if error.refuses_the_account:
                    raise
                return error

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(fetch(game)) for game in games]
    except BaseExceptionGroup as failure:
        raise failure.exceptions[0] from None
    return [task.result() for task in tasks]


async def run(
    api: StatsPlusAPI,
    date: str | None,
    *,
    sheet_filters: bool = False,
    season: str | None = None,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
) -> ToolOutput:
    """With no `season` named, the Slate reads CourtAI's default season for its date (`defaults`,
    crf04/statsplus#348)."""

    default_season = await defaults.for_date(date)
    slate = await api.slate(date, follow_next_game_day=True, season=season or default_season)
    slate_date = slate.get("slate_date") or date
    fallback = slate.get("fallback") if date is None else None
    if fallback and (moved := await defaults.for_date(slate_date)) != default_season:
        # The next game day is in another season: read it on that day's default, as the web app does.
        default_season = moved
        if not season:
            slate = await api.slate(slate_date, season=moved)
    season = season or default_season
    games = slate.get("games") or []
    matchups = await _fetch_matchups(api, games, season)

    limits: list[str] = []
    players: list[dict[str, Any]] = []
    excluded_thin = 0
    unavailable: Literal["part"] | None = None
    trailing: list[list[dict[str, str]]] = []
    answer = None
    for game, matchup in zip(games, matchups, strict=True):
        label = game_label(game)
        if isinstance(matchup, APIError):
            limits.append(f"Matchup for {label} unavailable ({matchup.code}).")
            unavailable = "part"
            continue
        trailing.append(trailing_of(matchup))
        answer = answer or answer_season(matchup)
        for limit in matchup_limits(matchup, season_note=False):
            if limit not in limits:
                limits.append(limit)
        home = ((game.get("home_team") or {}).get("tricode")) or None
        for player in matchup.get("players") or []:
            window = season_window(player, MARKET)
            score = season_score(window)
            if score is None:
                continue
            if score["thin"]:
                excluded_thin += 1
                continue
            opponent = opponent_of(matchup, player.get("tricode"))
            players.append(_player(player, opponent, label, home, window, score, sheet_filters=sheet_filters))

    players.sort(key=lambda e: (-e["score"]["value"], e["player"] or ""))
    top = [e for e in players if e["score"]["value"] > 0][:TOP_PLAYERS]
    bottom = sorted(
        (e for e in players if e["score"]["value"] < 0),
        key=lambda e: (e["score"]["value"], e["player"] or ""),
    )[:BOTTOM_PLAYERS]

    if any("injury_counts" in g for g in games):
        limits += _injury_limits(games)
    limits += [
        f"Top {TOP_PLAYERS} players by favourable and bottom {BOTTOM_PLAYERS} by unfavourable Season points "
        "(PTS) Matchup Score; a score of exactly 0 is in neither; other markets are not ranked on the Slate "
        "(use get_matchup).",
        "A low-confidence score is excluded from the ranking.",
        "Each slice's opponent rank and % vs league come from its points row (without one, scored rows over "
        "possessions, then the furthest from league average); a slice with no such row has none."
        + (SLICE_MIX_LIMIT if _his_mix(top + bottom) else ""),
        SHEET_LIMIT if sheet_filters else NEAREST_LIMIT,
    ]
    blocks = [None if isinstance(m, APIError) else block_of(m) for m in matchups]
    generation, game_reads = _matchup_reads(blocks)
    data = {
        "date": slate_date,
        "score_window": "Season",
        "ranking": "player",
        "rank_scale": RANK_SCALE,
        "fallback": fallback,
        "game_count": len(games),
        "games": [_game(g, r) for g, r in zip(games, game_reads, strict=True)],
        "top": top,
        "bottom": bottom,
        "excluded_thin": excluded_thin,
        "limits": limits,
    }
    # One sentence for the whole Slate while any input trails (crf04/statsplus#304, decision 9): the
    # Slate's own list (crf04/statsplus-backend#552), else, from a backend before it, its Matchups'.
    listed = trailing_of(slate) if "trailing" in slate else merge_trailing(trailing)
    # A chosen season states each trailing input with its sample in `season_choice` instead.
    if (choice := season_choice.for_selection(slate, default_season)) is not None:
        data["season_choice"] = choice
    elif note := trailing_note(listed, answer):
        data["season_note"] = note
    if generation is not None:
        data["matchup_generation"] = generation
    # The Slate's own block is carried as received; the footer renders from it and every game's
    # Matchup block: the Publications the Matchups read and every source.
    reads = [block_of(slate), *blocks]
    return ToolOutput(
        data,
        _lines(data),
        unavailable=unavailable,
        provenance=raw_block(slate),
        as_of=merged(reads),
        season_context=season_choice.context_of(slate, default_season),
        reading=READING,
        card=True,
    )


def _player(
    player: dict[str, Any],
    opponent: dict[str, Any] | None,
    game: str,
    home_tricode: str | None,
    window: dict[str, Any],
    score: dict[str, Any],
    *,
    sheet_filters: bool,
) -> dict[str, Any]:
    """One ranked player: his Season PTS Matchup Score and, per Base, his whole Diet against the opponent."""

    bases = []
    for key, label in STRIP_BASES:
        cell = (window.get("components") or {}).get(key)
        if not cell or cell.get("value") is None:
            continue
        value = float(cell["value"])
        driver = driver_for(player, opponent, key, MARKET) if opponent else None
        driver_data = driver.as_dict(sheet_filters=sheet_filters) if driver else None
        bases.append(
            {
                "base": label,
                "component": {"value": value, "label": score_label(value), "thin": bool(cell.get("thin"))},
                "slices": diet_slices(player, opponent, key, MARKET),
                "driver": _driver(driver_data),
            }
        )
    scoring = player.get("season_scoring")
    return {
        "player": player.get("name"),
        "team": player.get("tricode"),
        "opponent": opponent.get("tricode") if opponent else None,
        "game": game,
        "home": player.get("tricode") == home_tricode,
        "season_scoring": None if scoring is None else round(float(scoring), 1),
        "score": {"value": score["value"], "label": score["label"]},
        "bases": bases,
    }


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


def _game(game: dict[str, Any], reads: dict[str, Any] | None) -> dict[str, Any]:
    status = game.get("status") or {}
    out = {"label": game_label(game), "tip": tip_text(status), "state": status.get("state")}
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


def _his_mix(entries: list[dict[str, Any]]) -> bool:
    return any(s.get("his_mix") for e in entries for b in e["bases"] for s in b["slices"])


def _driver(full: dict[str, Any] | None) -> dict[str, Any] | None:
    if full is None:
        return None
    keep = (
        "slice",
        "metric",
        "opponent_rank",
        "vs_league",
        "diet_share",
        "row",
        "filter",
        "filter_match",
        "nearest_reason",
    )
    return {key: full[key] for key in keep if key in full}


def _lines(d: dict[str, Any]) -> list[str]:
    games = ", ".join(
        f"{g['label']}{' ' + g['tip'] if g['tip'] else ''} ({g['state']}{', ' + g['classification'] if g.get('classification') else ''}{_injury_text(g)})"
        for g in d["games"]
    )
    lines = fallback_note(d["fallback"], d["date"])
    lines += [
        f"{d['date']} Slate: {d['game_count']} games"
        + (f" ({games})." if d["games"] else f". {EMPTY_SLATE}"),
        f"Ranking: {d['ranking']}. Score window: {d['score_window']}. Opponent ranks: {d['rank_scale']}.",
    ]
    if d.get("season_choice"):
        lines += d["season_choice"]["words"]
    elif d.get("season_note"):
        lines.append(d["season_note"])
    if d["top"]:
        lines.append(
            f"Top {len(d['top'])} players by {d['score_window']} points (PTS) Matchup Score, favourable only "
            f"({d['excluded_thin']} low-confidence score(s) excluded). Each Base lists his whole Diet, largest share "
            "first, with the opponent's rank and % vs league for the slice:"
        )
    else:
        lines.append(f"No favourable Matchup Scores ({d['excluded_thin']} low-confidence score(s) excluded).")
    lines += _player_lines(d["top"])
    if d["bottom"]:
        lines.append(
            f"Bottom {len(d['bottom'])} players by {d['score_window']} points (PTS) Matchup Score, unfavourable "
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
        ppg = "" if t["season_scoring"] is None else f", {t['season_scoring']:.1f} PPG"
        lines.append(
            f"{i}. {t['player']} ({t['team']} {'home vs' if t['home'] else 'away at'} {t['opponent']}, "
            f"{t['game']}{ppg}): {t['score']['label']}."
        )
        for b in t["bases"]:
            lines.append(_base_line(b, t["opponent"]))
    return lines


def _base_line(b: dict[str, Any], opponent: str | None) -> str:
    c = b["component"]
    line = f"   {b['base']} {c['label']}{' (low confidence)' if c['thin'] else ''}: "
    slices = [_slice_text(s, opponent) for s in b["slices"]]
    line += "; ".join(slices) if slices else "no Diet reported"
    drv = b["driver"]
    if drv:
        facts = []
        if drv.get("diet_share"):
            facts.append(f"{drv['diet_share']} of his Diet")
        if drv.get("vs_league"):
            facts.append(f"{drv['vs_league']} vs league")
        if drv["opponent_rank"] is None:  # a shot-type slice read from his own mix: no opponent rank
            facts = [f for f in facts if not f.endswith("vs league")]
            facts.append(f"{drv['vs_league']} vs league for {drv['metric']}")
            line += f". Top slice {drv['slice']} ({', '.join(facts)}); {chain_text(drv)}"
        else:
            detail = f" ({', '.join(facts)})" if facts else ""
            line += (
                f". Top slice {drv['slice']}{detail}, opponent ranks {drv['opponent_rank']} in {drv['metric']}; "
                f"{chain_text(drv)}"
            )
    return line + "."


def _slice_text(s: dict[str, Any], opponent: str | None) -> str:
    # His usage SD sits next to his share, before the opponent's numbers, so it is never read as theirs.
    sd = f"{s['sd']}; " if s["sd"] else ""
    if s.get("his_mix"):
        read = (
            "not scored for his mix"
            if s["vs_league"] is None
            else f"{s['vs_league']} vs league for his mix of 2s and 3s"
        )
        return f"{s['slice']} {s['share']} ({sd}{read})"
    if s["opponent_rank"] is None:
        return f"{s['slice']} {s['share']} ({sd}no opponent row)"
    return (
        f"{s['slice']} {s['share']} ({sd}{opponent} ranks {s['opponent_rank']}, {s['vs_league']} vs league)"
    )
