"""get_matchup: one game's Matchup, or an Unscheduled Matchup, for one player or for a team."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from difflib import get_close_matches
from typing import Any, Literal

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.provenance import EASTERN, raw_block
from statsplus_mcp.resolve import (
    Candidate,
    PlayerMatch,
    game_label,
    needs_choice_lines,
    normalize,
    resolve_game,
    resolve_player,
    resolve_team,
    split_team_suffix,
    team_list,
)
from statsplus_mcp.results import MAX_RESULT_CHARS, Aside, ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.game_logs import _suggestions
from statsplus_mcp.tools.line_prices import (
    book_entries,
    price_header,
    price_lines,
    provider_entries,
)
from statsplus_mcp.tools.matchup_reading import (
    COMBO_MARKETS,
    CORE_BASES,
    InjuryReport,
    active_bases,
    against_text,
    answer_season,
    base_season,
    components_by_base,
    diet_of,
    diet_slices,
    diet_table,
    drivers_for,
    fallback_note,
    full_sheet,
    injury_report,
    injury_status,
    injury_words,
    listed_entries,
    market_sort_key,
    matchup_limits,
    opponent_of,
    opponent_slices,
    own_event_weighting,
    pool_first,
    rotation_words,
    season_score,
    soft_and_tough,
    trailing_of,
    trailing_words,
)
from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    EMPTY_SLATE,
    MARKET_SPELLINGS,
    RANK_SCALE,
    REBOUND_MARKETS,
    allows_words,
    chain_text,
    either_spelling,
    matchup_rank,
    percent_text,
    row_metric,
    score_label,
    slice_label,
    vs_league_text,
)

Market = Literal[
    "PTS", "REB", "AST", "3PM", "PRA", "PA", "PR", "RA", "FGA", "FGM", "FG2A", "FG2M", "FG3A", "FTA", "FTM",
    "STL", "BLK", "STKS", "TOV",
]  # fmt: skip
MarketArg = either_spelling(Market, MARKET_SPELLINGS)

_DESCRIPTION = (
    "Show one game's Matchup on a Slate. Name the game by its teams, e.g. 'DET @ CHA', or pass only a `player` for his team's game, and pass the Slate "
    "`date` (YYYY-MM-DD; omit for today, or the next game day when today has no games, which the answer says). With `player`: per market, the Season Matchup Score (and Last 15, "
    "saying whether it agrees), the component score for each Base (Shot types, Shot zones, Play types, Assist "
    "locations, Traditional, and Rebound types once the backend sends it; null = no component), low-confidence flags, and the 1-2 driving Bases, each with its 1-2 driving slices "
    "(the largest contributions, his Diet share times the opponent's % vs league; for a score of 3% or more "
    "either way the first has the score's sign, and a slice pulling against the score says so): the "
    "opponent's Defense Sheet row (its metric), the opponent's rank on a 1-30 scale where 30 = allows the "
    "most, % vs league, the player's Diet share, the contribution and {chain} It also gives his minutes in his last 10 games, his whole "
    "Diet in each Base (largest share first, with the league-average share) once, and per market the "
    "opponent's rank and % vs league in every slice of that Diet. Without `player`: each team's top scores, the "
    "opponent's 3 softest and 3 toughest slices, and each defense's full Defense Sheet: every slice of every "
    "Base, grouped by Base and most allowed first, with its metric, rank, % vs league and game-log filter. For a "
    "scheduled game both views also give each team's context before it: pace and offensive, defensive and net "
    "rating (Season and Last 10, with their game counts), the last 5 results with margins, and the days of rest "
    "and whether it is a back-to-back. With `opponent` and no `game` or `date` (a `player` or a "
    "`team`): an Unscheduled Matchup, the same reading against that opponent's latest Defense Sheet with no "
    "scheduled game; use it whenever the user names an opponent but no game or date. Scores are labelled on the value; positive = more of the "
    "stat = favourable (for TOV, more turnovers). An ambiguous player returns `needs_choice` instead of data. Cannot answer: picks, predictions "
    "or probabilities; how he actually played (use query_game_logs); lines or prices the backend does not send. A scheduled game's "
    "Matchup carries each player's status on the official NBA injury report (the Slate carries only each game's counts by status): when one is "
    "given, state it in your opening sentence. A player listed Out has no row; the result says so. "
    "Pass `market` with a `player` to get only that market's block (his minutes and Diet stay); omit it for "
    "every market. Without `player`, pass `all_players` true for all the Matchup Scores in the game: the team "
    "view plus every listed player's Season score in every market, combos included, grouped by team, each with "
    "its Last 15 agreement, low-confidence flag and injury status (one call, never one get_matchup per player); "
    "`market` then narrows that grid to one market, and is otherwise ignored by the team view. Without `player`, "
    "pass `all_players_diets` true for every player's Diet in the game instead of the team view (one call, never one "
    "get_matchup per player): per team, each listed player's share and the league-average share in every slice of "
    "every Base, whole percents marked above, below or equal to the league's before rounding, with his last-10 "
    "minutes average and injury status; it has no scores or Defense Sheet, so join it with the team view's softest "
    "and toughest slices. It cannot be combined with `player`, `all_players` or `market`. With `player` "
    "the answer also lists, per market "
    "shown, every provider's posted line with its Over and Under price (a provider with no per-pick price, "
    "such as PrizePicks, says so), then every sportsbook's line and prices with the best Over and best Under "
    "marked and the books' as_of; a Historical or Unscheduled Matchup says it has no posted lines. A scored market "
    "with no line in CourtAI's data says CourtAI has no line for it: CourtAI does not carry every book, so never "
    "say the market is not posted or offered. Quote a "
    "price as posted (American odds, with its provider or book); never as a probability, value or edge, and "
    "never against a Matchup Score."
)
CHAIN_SHEET = (
    "the row reference `row` (sheet:<base>:<row key>), and also a readable `filter` when the row has one "
    "(e.g. a shot-zone row: 'Shot zone: Restricted Area Makes'). Pass either straight to query_game_logs' "
    "`vs` to rank the game logs on exactly the same metric and scale as this Matchup rank. Exception: a Rebound types "
    "driver carries the closest filter (Traditional: Rebounds allowed, OPP_REB) instead of a `row`, because it "
    "has no game-log equivalent."
)
CHAIN_NEAREST = (
    "the game-log filter label to pass to query_game_logs. A filter marked `exact` ranks the same metric; one "
    "marked `nearest` ranks a different metric (reason given), so a team's game-log rank can differ from "
    "its Matchup rank: say so."
)


def description(sheet_filters: bool) -> str:
    return _DESCRIPTION.format(chain=CHAIN_SHEET if sheet_filters else CHAIN_NEAREST)


TOP_SCORES_PER_TEAM = 5
READING_PLAYER = (
    "Reading: answer the asked market (points when none is named): its score, one bullet per Base naming the "
    "drivers listed for it, each with the share, opponent rank, % vs league and contribution the tool gives, "
    "and its words when one is pulling against the score (a Base with no driver listed: one line, its score); "
    "the other markets and slices are reference. End by offering one next step. Under 150 words, no extra "
    "sections."
)
READING_TEAM = (
    "Reading: name each team's top one or two scores and the opponent's softest slice behind them; the rest "
    "is reference. End by offering one next step. Under 150 words, no extra sections."
)


async def run(
    api: StatsPlusAPI,
    game: str | None,
    date: str | None,
    player: str | None,
    *,
    cache: SharedCache,
    opponent: str | None = None,
    team: str | None = None,
    sheet_filters: bool = False,
    market: str | None = None,
    season: str | None = None,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
    all_players: bool = False,
    all_players_diets: bool = False,
    now: Callable[[], float] = time.time,
) -> ToolOutput:
    """With no `season` named, a Slate game reads CourtAI's default season for its day (`defaults`,
    crf04/statsplus#348). An Unscheduled Matchup reads today's default season, as the web app's does."""

    if all_players_diets and (refusal := diets_refusal(player, all_players, market)):
        return ToolOutput({}, [refusal], error=True)
    if game is None and date is None and opponent:
        return await _unscheduled(
            api,
            cache,
            player,
            team,
            opponent,
            sheet_filters,
            market,
            season,
            all_players=all_players,
            all_players_diets=all_players_diets,
            now=datetime.fromtimestamp(now(), tz=UTC),
            defaults=defaults,
        )
    if game is None:
        game = " vs ".join(t for t in (team, opponent) if t)
    his_team = None
    if not game and player:
        found = await _team_of(api, player, season or await defaults.for_date(date))
        if isinstance(found, ToolOutput):
            return found
        game = his_team = found
    if not game:
        message = (
            "Name the game (e.g. 'DET @ CHA', with its `date` for a past Slate), or pass `opponent` with no "
            "`date` for an Unscheduled Matchup."
        )
        return ToolOutput({}, [message], error=True)
    named = season
    default_season = await defaults.for_date(date)
    season = named or default_season
    guess = cache.game_id(date, season, game)
    early = asyncio.create_task(cache.matchup(api, guess, season, date=date)) if guess else None
    if early is not None:
        early.add_done_callback(lambda task: task.cancelled() or task.exception())
    try:
        slate = await cache.slate(api, date, season)
    except BaseException:
        if early is not None:
            early.cancel()
        raise
    slate_date = slate.get("slate_date") or date
    fallback = slate.get("fallback") if date is None else None
    note = fallback_note(fallback, slate_date)
    games = slate.get("games") or []
    match = resolve_game(game, games)
    if match.game is None:
        data = {"game": game, "date": slate_date, "game_candidates": match.candidates}
        if not games:
            lines = [f"No games on the {slate_date} Slate. {EMPTY_SLATE}"]
        elif his_team:
            lines = [
                f"{player}'s team, {his_team}, has no game on the {slate_date} Slate. Games: "
                + ", ".join(match.candidates)
                + "."
            ]
        else:
            lines = [
                f'"{game}" does not name exactly one game on the {slate_date} Slate. Games: '
                + ", ".join(match.candidates)
                + "."
            ]
        if date is None and not his_team:  # the retry needs an opponent the user named
            lines.append(RETRY_UNSCHEDULED)
        if early is not None:
            early.cancel()
        return read_from(slate, ToolOutput(data, [*note, *lines]), default_season)

    game_id = str(match.game["game_id"])
    cache.remember_game_id(date, season, game, game_id)
    if fallback and (moved := await defaults.for_date(slate_date)) != default_season:
        # The next game day is in another season: its game reads that day's default, as the web app does.
        default_season = moved
        if not named:
            season, guess = moved, None
    if early is not None and guess == game_id:
        matchup = await early
    else:
        if early is not None:
            early.cancel()
        matchup = await cache.matchup(api, game_id, season, date=slate_date)
    header = {"label": game_label(match.game), "date": slate_date}
    limits = matchup_limits(matchup, season_note=season_choice.departing(matchup, default_season) is None)
    if player:
        state = (match.game.get("status") or {}).get("state")
        output = _for_player(
            matchup,
            header,
            player,
            limits,
            sheet_filters,
            datetime.fromtimestamp(now(), tz=UTC),
            state,
            market,
        )
    elif all_players_diets:
        output = _for_diets(matchup, {"game": header}, limits)
    else:
        output = _for_game(
            matchup, {"game": header}, limits, sheet_filters, all_players=all_players, market=market
        )
    _add_game_context(output, matchup)
    output.lines[:0] = note
    return read_from(matchup, output, default_season)


async def _team_of(api: StatsPlusAPI, player: str, season: str | None) -> str | ToolOutput:
    """The team whose Slate game a call naming only a player means: his "(TEAM)" suffix, else the one his
    rotation in the Slate's `season` (None: the Published Season) names. The rotation's own answer (namesakes,
    an unknown name, no games yet) when it names none."""

    from statsplus_mcp.tools import rotation  # it imports this module

    _, team = split_team_suffix(player)
    if team:
        return team
    read = await rotation.run(api, player, None, 1, season)
    if named := (read.data.get("player") or {}).get("team"):
        return named
    if "needs_choice" not in read.data:
        read.lines.append("To see his Matchup, call again with his `game`, e.g. 'DET @ CHA'.")
    return read


# --- Unscheduled Matchup -------------------------------------------------------

UNSCHEDULED_HEAD = "Unscheduled Matchup (no scheduled game)"
UNSCHEDULED_WORDING = (
    "In your answer, call this an Unscheduled Matchup and say its data is {season}; it is not a game, "
    "a projection or a prediction."
)
RETRY_UNSCHEDULED = (
    "The user named no date, so answer with an Unscheduled Matchup now: call get_matchup again with "
    "`opponent` and `player` (or `team`), and no `game` or `date`. Do not stop to ask first."
)
NOT_APPLICABLE = (
    "Not applicable to an unscheduled matchup (no game): injuries, posted lines, participants and "
    "head-to-head rows."
)


async def _read_unscheduled(
    api: StatsPlusAPI, params: list[tuple[str, str]], season: str | None
) -> dict[str, Any]:
    return await api.unscheduled_matchup([*params, ("season", season)] if season else params)


async def _unscheduled(
    api: StatsPlusAPI,
    cache: SharedCache,
    player: str | None,
    team: str | None,
    opponent: str,
    sheet_filters: bool,
    market: str | None = None,
    season: str | None = None,
    *,
    all_players: bool = False,
    all_players_diets: bool = False,
    now: datetime,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
) -> ToolOutput:
    """A player, or a team's players, against one opponent's latest Defense Sheet, with no Slate game."""

    opp = resolve_team(opponent)
    if opp is None:
        return _team_not_found(opponent)
    closest_to = player_team = subject = None
    names: list[str] = []
    context: dict[str, Any] = {"mode": "unscheduled"}
    extra_limits: list[str] = []
    if player:
        query, player_team = split_team_suffix(player)
        found = _catalog_player(await cache.players(api), query)
        if isinstance(found, ToolOutput):
            return found
        found, names = found
        if normalize(found) != normalize(query):
            # As game logs disclose a fuzzy match: never present it as the name asked for.
            closest_to = query
            extra_limits.append(
                f'"{query}" is not a name in the CourtAI player list; this is the Matchup of the closest '
                f'name, {found}. Do not present it as "{query}"\'s Matchup; ask the user which player they '
                "mean if it matters."
            )
            suggestions = _suggestions(query, names)
            if suggestions:
                context["suggestions"] = suggestions
        # A "Name (TEAM)" suffix narrows the backend's own match between namesakes.
        params = [("player_name", found), *([("player_team", player_team)] if player_team else [])]
        params.append(("opponent", opp))
    elif team:
        subject = resolve_team(team)
        if subject is None:
            return _team_not_found(team)
        params = [("team", subject), ("opponent", opp)]
    else:
        return ToolOutput(
            {}, [f"Name a player or a team to see against {opp} in an Unscheduled Matchup."], error=True
        )

    default_season = await defaults.for_date(None)
    try:
        try:
            matchup = await _read_unscheduled(api, params, season or default_season)
        except APIError as error:
            refused = default_season and (
                season_choice.refuses_default(error, default_season)
                or season_choice.unscheduled_text(error, default_season)
            )
            if season or not refused:
                raise
            published = "CourtAI's published season"
            extra_limits.append(season_choice.fallback_words(default_season, published, error))
            matchup = await _read_unscheduled(api, params, None)
    except APIError as error:
        if season and (refused := season_choice.unscheduled_text(error, season)) is not None:
            return ToolOutput({}, [refused], error=True)
        reason = error.details.get("reason") if error.code == "resource_not_found" else None
        if reason == "team_not_found":
            return _team_not_found(player_team if player and player_team else opponent)
        if player and reason in ("player_not_found", "no_player_diet"):
            return _player_not_scored(player, found, player_team, reason, names)
        candidates = error.details.get("candidates") if error.code == "invalid_input" else None
        if not candidates or not player:
            raise
        # Namesakes the backend could not tell apart: the user picks one by team.
        choices = sorted(
            (
                {"name": c["name"], "team": c["team"]} if c.get("team") else {"name": c["name"]}
                for c in candidates
            ),
            key=lambda c: (c["name"], c.get("team") or ""),
        )
        match = PlayerMatch(None, choices, "identical_names")
        return ToolOutput({"needs_choice": choices, "reason": match.reason}, needs_choice_lines(query, match))
    raw = matchup.get("as_of") or {}
    # The heading's season is the one the answer is for: under a chosen season `as_of.season` stays the
    # Published Season (crf04/statsplus#330), and each input is named against the chosen one.
    answer = answer_season(matchup)
    context["as_of"] = {
        "season": answer,
        **{k: raw.get(k) for k in ("season_defense", "last_15_defense", "player_diets")},
    }
    sections = (matchup.get("experience") or {}).get("sections") or {}
    trailing = trailing_of(matchup)
    # "Completed" describes one season; with an input trailing, the heading names each input's instead.
    if (sections.get("season_defense") or {}).get("context") == "completed_season" and not trailing:
        context["season_reading"] = "completed season"
    if trailing:
        context["trailing"] = trailing_words(trailing)
        diets = next((e["serving_season"] for e in trailing if e["family"] == "player_diets"), None)
        served = {
            "season_defense": (sections.get("season_defense") or {}).get("season"),
            "last_15_defense": (sections.get("last_15_defense") or {}).get("season"),
            "player_diets": diets,
        }
        context["input_seasons"] = {k: v for k, v in served.items() if v and v != answer}
    season_note = season_choice.departing(matchup, default_season) is None
    limits = [*extra_limits, *matchup_limits(matchup, season_note=season_note), NOT_APPLICABLE]
    if not player:
        basis = (matchup.get("experience") or {}).get("participants_basis")
        if basis:
            context["participants_basis"] = _basis_words(basis)
        if all_players_diets:
            output = _for_diets(matchup, context, limits, only=subject)
        else:
            output = _for_game(
                matchup, context, limits, sheet_filters, only=subject, all_players=all_players, market=market
            )
        return read_from(matchup, output, default_season)

    players = matchup.get("players") or []
    row = next((p for p in players if normalize(p["name"]) == normalize(found)), None)
    if row is None and len(players) == 1:
        row = players[0]
    if row is None:
        output = ToolOutput({"player_not_found": found}, [f"CourtAI returned no Matchup row for {found}."])
        return read_from(matchup, output, default_season)
    return read_from(
        matchup,
        _player_output(matchup, row, context, limits, sheet_filters, now, closest_to, only_market=market),
        default_season,
    )


_BASIS_WORDS = {
    ("athlete_catalog", "season_roster_with_player_diet"): (
        "every current-season roster player with a Diet (Athlete Catalog)"
    ),
}


def _basis_words(basis: Any) -> str:
    """How team mode chose its players, in words (`experience.participants_basis`)."""

    if not isinstance(basis, dict):
        return str(basis).replace("_", " ")
    key = (basis.get("source"), basis.get("context"))
    if key in _BASIS_WORDS:
        return _BASIS_WORDS[key]
    return " ".join(str(v).replace("_", " ") for v in key if v) or "not stated"


def _player_not_scored(query: str, name: str, team: str | None, reason: str, names: list[str]) -> ToolOutput:
    """The route found no one to score: say so, never as a neutral matchup, and offer close names."""

    if reason == "no_player_diet":
        line = (
            f"{name} has no current-season Diet in CourtAI, so there is nothing to score against this "
            "opponent (this is not a neutral matchup)."
        )
    elif team:
        line = f"No {name} on {team}'s current-season roster in CourtAI."
    else:
        line = f"CourtAI has no current-season player named {name}."
    data: dict[str, Any] = {"player_not_found": query}
    suggestions = _suggestions(name, names)
    if suggestions:
        data["suggestions"] = suggestions
        line += f" Close names in the CourtAI player list: {', '.join(suggestions)}."
    return ToolOutput(data, [line])


def _team_not_found(query: str) -> ToolOutput:
    teams = team_list()
    return ToolOutput(
        {"team_not_found": query, "valid_teams": teams},
        [f'"{query}" does not name one NBA team. Teams: {", ".join(teams)}.'],
    )


def _catalog_player(catalog: list[str], name: str) -> tuple[str, list[str]] | ToolOutput:
    """The exact `/players` name for `name` (with the list), or what to tell the user instead.

    `/players` lists exactly the current-season players with Diets, the ones an
    Unscheduled Matchup can score. Several matches ask the user to choose; one
    match, or else the closest name at the backend's own difflib cutoff (0.8), is
    used and disclosed when it is not the name asked for.
    """

    names = list(dict.fromkeys(catalog))
    found = resolve_player(name, [Candidate(n) for n in names])
    if found.player is not None:
        return found.player.name, names
    if found.needs_choice:
        return ToolOutput(
            {"needs_choice": found.needs_choice, "reason": found.reason}, needs_choice_lines(name, found)
        )
    closest = get_close_matches(name, names, n=1, cutoff=0.8)
    if closest:
        return closest[0], names
    suggestions = get_close_matches(name, names, n=3, cutoff=0.6)
    data: dict[str, Any] = {"player_not_found": name}
    line = (
        f'"{name}" is not in the CourtAI player list (current-season players with a Diet), so there is '
        "no current-season Diet to score."
    )
    if suggestions:
        data["suggestions"] = suggestions
        line += f" Close names: {', '.join(suggestions)}."
    return ToolOutput(data, [line])


def _as_of_words(as_of: dict[str, Any], seasons: dict[str, str]) -> str:
    """Each input's as-of date, and its season when it is not the Matchup's (a trailing family)."""

    def day(key: str) -> str:
        return (as_of.get(key) or "none") + (f" ({seasons[key]} season)" if key in seasons else "")

    return (
        f"{as_of.get('season') or 'season not reported'} season (Season defense {day('season_defense')}, "
        f"Last 15 defense {day('last_15_defense')}, player Diets {day('player_diets')})"
    )


def _heading(d: dict[str, Any], subject: str) -> str:
    """The first line's opening: which game, or that there is none, and when the data is from."""

    if "game" in d:
        state = f" ({d['game']['state']})" if d["game"].get("state") else ""
        return f"{subject}: {d['game']['label']}, {d['game']['date']} Slate{state}."
    as_of = d["as_of"]
    date = as_of.get("season_defense") or as_of.get("player_diets") or "an unreported date"
    completed = "completed " if d.get("season_reading") == "completed season" else ""
    season = f"the {completed}{as_of.get('season') or 'latest'} season"
    if d.get("trailing"):
        season += f", with {d['trailing']}"
    return (
        f"{UNSCHEDULED_HEAD}, data as of {date}: {subject}, "
        f"{completed}{_as_of_words(as_of, d.get('input_seasons') or {})}. "
        f"{UNSCHEDULED_WORDING.format(season=season)}"
    )


def _for_player(
    matchup: dict[str, Any],
    header: dict[str, Any],
    query: str,
    limits: list[str],
    sheet_filters: bool,
    now: datetime,
    state: str | None = None,
    market: str | None = None,
) -> ToolOutput:
    players = matchup.get("players") or []
    candidates = [Candidate(p["name"], p.get("tricode"), p.get("canonical_id")) for p in players]
    report = injury_report(matchup)
    name, team = split_team_suffix(query)
    on_slate = any(
        normalize(c.name) == normalize(name) and (team is None or (c.team or "").upper() == team)
        for c in candidates
    )
    if not on_slate:
        # An exact Out-report name beats a prefix or fuzzy match, or a choice, among the players with a row.
        out = _player_out(report, query, header)
        if out is not None:
            return out
    found = resolve_player(query, candidates)
    if found.player is None:
        if found.reason == "not_found":
            names = ", ".join(sorted(f"{c.name} ({c.team})" for c in candidates))
            data = {"game": header, "player_not_found": query}
            return ToolOutput(
                data, [f'No player named "{query}" in the {header["label"]} Matchup. Players: {names}.']
            )
        data = {"game": header, "needs_choice": found.needs_choice, "reason": found.reason}
        return ToolOutput(data, needs_choice_lines(query, found))

    row = next(
        p for p in players if p.get("canonical_id") == found.player.key and p["name"] == found.player.name
    )
    # The game's state ("final", "live", ...) is the Slate's own; the card's header shows it.
    game = {**header, "state": state} if state else header
    return _player_output(
        matchup,
        row,
        {"game": game},
        limits,
        sheet_filters,
        now,
        only_market=market,
        injury=_badge(report, row),
    )


def _badge(report: InjuryReport | None, row: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
    """His report entry as `{status, reason}`, and whether the report is stale; a past game badges no one."""

    ref = row.get("injury_badge_ref")
    if report is None or report.historical or not ref:
        return None
    for entries in report.teams.values():
        for entry in entries:
            if entry.get("entry_id") == ref and injury_status(entry):
                return {"status": injury_status(entry), "reason": entry.get("reason")}, report.stale
    return None


def _player_out(report: InjuryReport | None, query: str, header: dict[str, Any]) -> ToolOutput | None:
    """The asked player has no row because the report lists him Out: say that, not that he does not exist.

    The match is the report's own name against the query, accent- and case-insensitive and exact, so an
    unmatched report row (no canonical player) still answers; a past game removes no one.
    """

    if report is None or report.historical:
        return None
    name, team = split_team_suffix(query)
    hits = [
        (tricode, entry)
        for tricode, entries in report.teams.items()
        for entry in entries
        if entry.get("canonical_status") == "Out"
        and normalize(entry.get("source_player_name") or "") == normalize(name)
        and (team is None or (tricode or "").upper() == team)
    ]
    if len(hits) != 1:
        return None
    tricode, entry = hits[0]
    out = {
        "name": entry["source_player_name"],
        "team": tricode,
        "status": "Out",
        "reason": entry.get("reason"),
    }
    why = f" ({out['reason']})" if out["reason"] else ""
    line = (
        f"{out['name']} ({tricode}) is listed Out on the official NBA injury report{why} for {header['label']} "
        f"({header['date']} Slate), so the Matchup has no row for him."
    )
    if report.stale:
        line += " The report is stale."
    return ToolOutput({"game": header, "player_out": out}, [line])


def _player_output(
    matchup: dict[str, Any],
    row: dict[str, Any],
    context: dict[str, Any],
    limits: list[str],
    sheet_filters: bool,
    now: datetime,
    closest_to: str | None = None,
    only_market: str | None = None,
    injury: tuple[dict[str, Any], bool] | None = None,
) -> ToolOutput:
    opponent = opponent_of(matchup, row.get("tricode"))
    bases = active_bases(matchup, row, opponent)
    trailing = trailing_of(matchup)
    seasons = {key: base_season(matchup, trailing, key) for key, _ in bases}
    markets = []
    # Every market goes to the card, which switches between them; with `only_market` the text states
    # only that one (crf04/statsplus#143), so the answer stays short while the card stays whole.
    scored = {m: s for m, s in (row.get("scores") or {}).items() if not _unscored(s)}
    if only_market and only_market not in scored:
        limits = [*limits, f"{row['name']} has no {only_market} score in this Matchup."]
    for market in sorted(scored, key=market_sort_key):
        scores = scored[market]
        season_window = scores.get("season") or {}
        season = season_score(season_window)
        last15 = season_score(scores.get("last_15") or {})
        # The card shows Last 15 only when it disagrees; the text states it either way (crf04/statsplus#143).
        last15_agrees = None
        if last15 and season and _same_direction(season["value"], last15["value"]):
            last15, last15_agrees = None, last15
        entry: dict[str, Any] = {
            "market": market,
            "season": season,
            "last15": last15,
            "last15_agrees": last15_agrees,
            "components": components_by_base(season_window, bases),
            "drivers": _drivers(row, opponent, market, season_window, season, sheet_filters),
            "bases": _market_bases(row, opponent, market, season_window, bases, seasons),
        }
        weighting = own_event_weighting("play_types", market)
        if weighting and entry["components"].get(BASE_LABELS["play_types"]):
            entry["no_driver"] = {"base": BASE_LABELS["play_types"], "reason": weighting}
        missing = season_window.get("missing_inputs") or []
        if missing:
            entry["missing_inputs"] = [_missing_words(m) for m in missing]
        markets.append(entry)

    player = {
        "name": row["name"],
        "team": row.get("tricode"),
        "opponent": opponent and opponent.get("tricode"),
        "last_10_minutes": [float(m) for m in row.get("last_10_minutes") or [] if m is not None],
    }
    if closest_to:
        player["closest_match_to"] = closest_to
    if words := rotation_words(row):
        player["rotation"] = words
    if injury:
        player["injury"] = injury[0]
    data = {
        **context,
        "player": player,
        "rank_scale": RANK_SCALE,
        "bases": [label for _, label in bases],
        "diet": diet_of(row, bases),
        "markets": markets,
        "limits": [
            *limits,
            SLICE_LIMIT,
            *_no_blend_limit(m["season"] for m in markets if not only_market or m["market"] == only_market),
        ],
    }
    if only_market:
        data["asked_market"] = only_market
    data.update(_posted_lines(row, context, matchup, only_market, markets, now))
    if injury and injury[1]:
        data["injury_report_stale"] = True
    return ToolOutput(data, _player_lines(data), reading=READING_PLAYER, card=True)


def _unscored(scores: dict[str, Any] | None) -> bool:
    """A category the Matchup does not score (FTA, FTM, FGM, FG2M until crf04/statsplus#407; crf04/statsplus#370): the backend still sends
    its Season and Last 15 windows, each with no components, no Blend and no missing inputs. The web app drops
    it from the scores, so its posted lines stand alone. A scored market missing an input keeps its entry."""

    windows = [(scores or {}).get(w) for w in ("season", "last_15")]
    return all(
        isinstance(w, dict)
        and not w.get("components")
        and w.get("blend") is None
        and not w.get("missing_inputs")
        for w in windows
    )


def _posted_lines(
    row: dict[str, Any],
    context: dict[str, Any],
    matchup: dict[str, Any],
    only_market: str | None,
    markets: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """The player's posted provider lines and sportsbook lines with their prices, per market shown
    (crf04/statsplus#265), or why there are none. A row with none of the three fields comes from a backend
    that does not send them, and says nothing. On a scheduled game each scored market with no line in
    CourtAI's data is marked `no_line`: CourtAI does not carry every book, so it never says the market went
    unposted (crf04/statsplus#457)."""

    keys = ("lines", "line_prices", "book_lines")
    if not any(k in row for k in keys):
        return {}
    # Providers and books quote markets the Matchup does not score, so every market with a line is read,
    # not only the scored ones.
    quoted = {
        m for by_market in (row.get("lines") or {}).values() if isinstance(by_market, dict) for m in by_market
    }
    quoted |= set(row.get("book_lines") or {}) if isinstance(row.get("book_lines"), dict) else set()
    lined = {}
    for market in sorted(quoted, key=market_sort_key):
        providers = provider_entries(row.get("lines"), row.get("line_prices"), market)
        books = book_entries(row.get("book_lines"), market, now)
        if providers or books:
            lined[market] = {
                "market": market,
                "books_as_of": books["as_of"] if books else None,
                "books_closing": books["closing"] if books else None,
                "providers": providers,
                "books": books["books"] if books else [],
            }
    posted = [e for m, e in lined.items() if not only_market or m == only_market]
    mode = (
        "unscheduled"
        if context.get("mode") == "unscheduled"
        else (matchup.get("experience") or {}).get("mode")
    )
    if mode not in ("historical", "unscheduled"):
        for m in markets:
            if m["market"] not in lined:
                m["no_line"] = True
    if posted:
        return {"posted_lines": posted}
    if rotation_words(row):
        return {"posted_lines": []}  # his row's own line says he has none
    if mode in ("historical", "unscheduled"):
        why = (
            "a Historical Matchup has no posted lines"
            if mode == "historical"
            else "an Unscheduled Matchup has no posted lines"
        )
        return {"posted_lines": [], "no_posted_lines": f"Posted lines: none; {why}."}
    return {"posted_lines": [], "no_posted_lines": _no_line_text([only_market] if only_market else [])}


def _no_line_text(markets: list[str]) -> str:
    subject = f"his {', '.join(markets)}" if markets else "him"
    return f"Lines: CourtAI has no line for {subject} in this game; CourtAI does not carry every book."


def _posted_line_lines(d: dict[str, Any]) -> list[str]:
    if d.get("no_posted_lines"):
        return [d["no_posted_lines"]]
    lines = []
    for m in d.get("posted_lines", []):
        books = (
            {"as_of": m["books_as_of"], "closing": m["books_closing"], "books": m["books"]}
            if m["books"]
            else None
        )
        subject = f"{m['market']} posted lines, American odds as posted"
        lines.append(price_header(subject, m["providers"], books))
        lines += price_lines(m["providers"], books)
    asked = d.get("asked_market")
    unlined = [m["market"] for m in d["markets"] if m.get("no_line") and (not asked or m["market"] == asked)]
    if lines and unlined:
        lines.append(_no_line_text(unlined))
    return lines


SLICE_LIMIT = (
    "Each slice's opponent rank and % vs league come from its points row for a points market (PTS, PA, "
    "PR, PRA), its FGM or FGA row for those markets, otherwise its row for that market (scored rows over "
    "possessions, then the furthest from league average); a slice with no such row has none."
)
TEAM_SLICE_LIMIT = (
    "Each defense's slices (softest, toughest and its full Defense Sheet) are read by their points row "
    "(without one, scored rows over possessions, then the furthest from league average); turnovers, "
    "steals, blocks and possessions rows are left out."
)
NO_BLEND_LIMIT = (
    "The backend sends no Blend for defensive markets (TOV, STL, BLK, STKS); their score is the "
    "Traditional component alone."
)


def _no_blend_limit(cells: Iterable[dict[str, Any] | None]) -> list[str]:
    return [NO_BLEND_LIMIT] if any(c and c.get("no_blend_component") for c in cells) else []


def _same_direction(a: float, b: float) -> bool:
    return (a > 0) == (b > 0) and (a < 0) == (b < 0)


def _drivers(
    player: dict[str, Any],
    opponent: dict[str, Any] | None,
    market: str,
    window: dict[str, Any],
    season: dict[str, Any] | None,
    sheet_filters: bool,
) -> list[dict[str, Any]]:
    """The 1-2 Bases whose components pull the score its way, strongest first, each with its 1-2 driving
    slices (`drivers_for`)."""

    if opponent is None:
        return []
    cells = [
        (base, float(cell["value"]))
        for base, cell in (window.get("components") or {}).items()
        if cell and cell.get("value") is not None and base in BASE_LABELS
    ]
    if not cells:
        return []
    positive = season["value"] >= 0 if season else max(v for _, v in cells) >= -min(v for _, v in cells)
    cells.sort(key=lambda c: -c[1] if positive else c[1])
    pulls = [c for c in cells if (c[1] > 0) == positive and c[1] != 0]
    chosen = [cells[0]] + [c for c in cells[1:2] if c in pulls]
    if any(own_event_weighting(base, market) for base, _ in cells):
        # That component names no row (`drivers_for`) and may be what pulls: name another only when it pulls too.
        chosen = [c for c in chosen if c in pulls]
    score = season["value"] if season else None
    return [
        found.as_dict(sheet_filters=sheet_filters)
        for base, _ in chosen
        for found in drivers_for(player, opponent, base, market, score)
    ]


def _market_bases(
    player: dict[str, Any],
    opponent: dict[str, Any] | None,
    market: str,
    window: dict[str, Any],
    bases_in_use: tuple[tuple[str, str], ...] = CORE_BASES,
    seasons: dict[str, str | None] | None = None,
) -> list[dict[str, Any]]:
    """For each Base with a component in this market, the opponent's rank and % vs league in every slice
    of his Diet there, in the order `diet` lists them (crf04/statsplus-mcp#28). Traditional has no Diet:
    it carries its one row for the market (metric, rank, % vs league), whether or not it drives the
    score, so the card's rank-pill row never depends on the driver choice. Rebound types is context for
    a rebound market (REB, PR, RA, PRA) whether or not it is a component: it always carries its slices,
    or says in words why it cannot (crf04/statsplus#234)."""

    components = window.get("components") or {}
    bases = []
    for key, label in bases_in_use:
        if key == "rebound_types" and market in REBOUND_MARKETS:
            bases.append(_rebound_base(player, opponent, market, label))
            continue
        cell = components.get(key)
        if not cell or cell.get("value") is None:
            continue
        if key == "traditional":
            found = next(iter(drivers_for(player, opponent, key, market)), None) if opponent else None
            if found:
                bases.append(
                    {
                        "base": label,
                        "slices": [
                            {
                                "slice": slice_label(key, found.slice_key),
                                "metric": row_metric(key, found.row_key),
                                "opponent_rank": matchup_rank(found.season.get("rank")),
                                "vs_league": vs_league_text(found.season.get("percent_vs_league_average")),
                            }
                        ],
                    }
                )
            continue
        read = diet_slices(player, opponent, key, market)
        # A share of his 3PA or 2PA (crf04/statsplus#437) rides each slice, since it is not his Diet share.
        share_of = next((s["share_of"] for s in read if "share_of" in s), None)
        kept = ("slice", "share", "share_of", "opponent_rank", "vs_league") if share_of else SLICE_KEYS
        slices = [{k: s[k] for k in kept if k in s} for s in read]
        weighting = own_event_weighting(key, market)
        if slices:
            bases.append(
                {
                    "base": label,
                    "slices": slices,
                    **({"share_of": share_of} if share_of else {}),
                    **({"weighting": weighting} if weighting else {}),
                }
            )
    # A Base with a side served from an earlier season says which (crf04/statsplus#304); the card shows it.
    keys = {label: key for key, label in bases_in_use}
    for b in bases:
        season = (seasons or {}).get(keys[b["base"]])
        if season:
            b["season"] = season
    return bases


def _rebound_base(
    player: dict[str, Any], opponent: dict[str, Any] | None, market: str, label: str
) -> dict[str, Any]:
    diet = [
        {k: s[k] for k in ("slice", "opponent_rank", "vs_league")}
        for s in diet_slices(player, opponent, "rebound_types", market)
    ]
    rows = opponent_slices(opponent, "rebound_types", market)
    entry: dict[str, Any] = {"base": label, "slices": diet or rows}
    if not rows:
        # Nothing of the opponent's to rank: say so, and say too when his Diet is also missing.
        entry["slices"] = []
        entry["unavailable"] = f"the opponent's {label} rows are unavailable" + (
            "" if diet else f" and his {label} Diet is unavailable"
        )
    elif not diet:
        # The opponent's rows stand on their own; the missing Diet is reported beside them.
        entry["diet_unavailable"] = f"his {label} Diet is unavailable"
    elif (player.get("diet_thin") or {}).get("rebound_types"):
        entry["diet_thin"] = True
    return entry


def _missing_words(item: str) -> str:
    kind, _, base = item.partition(":")
    label = BASE_LABELS.get(base, base)
    if kind == "team_defense":
        return f"opponent defense for {label}"
    if kind == "player_diet":
        return f"player Diet for {label}"
    if kind == "player_season_rate":
        return "player season rate"
    return item


def _cell_text(cell: dict[str, Any] | None) -> str:
    if cell is None:
        return "none"
    text = f"{cell['label']}{' [low confidence]' if cell['thin'] else ''}"
    return f"no Blend; {cell['no_blend_component']} {text}" if cell.get("no_blend_component") else text


def _driver_text(d: dict[str, Any], opponent: str | None) -> str:
    if d["base"] == BASE_LABELS["rebound_types"]:
        return _rebound_driver_text(d, opponent)
    text = f"driven by {d['base']} ({d['slice']}): {opponent} ranks {d['opponent_rank']} in {d['metric']}"
    text += f" ({d['vs_league']} vs league)" if d["vs_league"] else " (% vs league not reported)"
    if d.get("share_of"):
        text += f", {d['diet_share']} of his {d['share_of']}"
    else:
        text += (
            f", {d['diet_share']} of his {d['base']} Diet"
            if d["diet_share"]
            else ", no Diet share for this Base"
        )
    return f"{text}{_contribution_text(d)}; {chain_text(d)}"


def _contribution_text(d: dict[str, Any]) -> str:
    if "contribution" not in d:
        return ""
    return f", contribution {d['contribution']} (share x % vs league){against_text(d)}"


def _rebound_driver_text(d: dict[str, Any], opponent: str | None) -> str:
    """ "driven by Rebound types (DREB off 3PT misses): CHA allows the 4th-most defensive rebounds off
    three-point misses (rank 27 of 30, +9% vs league), 41% of his Rebound types Diet (thin: ...)".
    The rank, the Diet share and any thin flag share the sentence with the number they qualify."""

    phrase = d["metric"].removesuffix(" allowed per 48")
    text = f"driven by {d['base']} ({d['slice']}): {opponent} {allows_words(d['opponent_rank'])} {phrase}"
    text += f" (rank {d['opponent_rank']} of 30"
    text += f", {d['vs_league']} vs league)" if d["vs_league"] else ", % vs league not reported)"
    if d["diet_share"]:
        thin = " (thin: his Diet rests on few rebounds per game)" if d.get("diet_thin") else ""
        text += f", {d['diet_share']} of his {d['base']} Diet{thin}"
    else:
        text += ", no Diet share for this Base"
    return f"{text}{_contribution_text(d)}; {chain_text(d)}"


def _player_lines(d: dict[str, Any]) -> list[str]:
    p = d["player"]
    team = p["team"]
    if p.get("closest_match_to"):
        team += f', the closest match to "{p["closest_match_to"]}" in the CourtAI player list'
    subject = f"{p['name']} ({team}) vs {p['opponent']}"
    lines = [
        f"{_heading(d, subject)} Opponent ranks: {d['rank_scale']}. Bases in order: {', '.join(d['bases'])}.",
    ]
    if d.get("suggestions"):
        lines.append(f"Close names in the CourtAI player list: {', '.join(d['suggestions'])}.")
    if p.get("rotation"):
        lines.append(f"{p['name']}: {p['rotation']}.")
    if p.get("injury"):
        stale = "; the report is stale" if d.get("injury_report_stale") else ""
        lines.append(
            f"Injury report: {injury_words(p['injury']['status'], p['injury']['reason'])}, NBA official report{stale}."
        )
    lines += _minutes_lines(p["last_10_minutes"])
    lines += _diet_lines(d["diet"])
    asked = d.get("asked_market")
    if asked:
        lines.append(f"Asked market: {asked}. The card carries every market; only {asked} is stated here.")
    for m in d["markets"]:
        if asked and m["market"] != asked:
            continue
        line = f"{m['market']}: Season {_cell_text(m['season'])}"
        if m["last15"]:
            line += f"; Last 15 disagrees: {_cell_text(m['last15'])}"
        elif m.get("last15_agrees"):
            line += f"; Last 15 agrees: {_cell_text(m['last15_agrees'])}"
        parts = []
        for base in d["bases"]:
            if base not in m["components"]:
                continue  # an optional Base the backend does not score in this market
            c = m["components"][base]
            parts.append(
                f"{base} {percent_text(c['value'])}{' [low confidence]' if c['thin'] else ''}"
                if c
                else f"{base} none"
            )
        line += f". By Base: {', '.join(parts)}"
        if m.get("missing_inputs"):
            line += f". Missing inputs: {', '.join(m['missing_inputs'])}"
        if m.get("no_driver"):
            line += f". {m['no_driver']['base']} names no driver row: {m['no_driver']['reason']}"
        lines.append(line + ".")
        # One line per driver, so each driver's filter wording and reason stay with that driver.
        lines += [f"  {m['market']} {_driver_text(drv, p['opponent'])}." for drv in m["drivers"]]
        lines += [_market_base_line(m["market"], b, p["opponent"]) for b in m["bases"]]
    return lines + _posted_line_lines(d) + limit_lines(d["limits"])


def minutes_average(minutes: list[float]) -> str | None:
    """His last-10 minutes average to one decimal: the web app's StatStrip arithmetic (and the card's)."""

    total = 0.0
    for value in minutes:  # a plain left-to-right sum, as the card's JavaScript adds them
        total += value
    return f"{total / len(minutes):.1f}" if minutes else None


def _minutes_lines(minutes: list[float]) -> list[str]:
    if not minutes:
        return ["Minutes, last 10 games: none reported."]
    return [
        f"Minutes, last 10 games, oldest first: {', '.join(f'{m:g}' for m in minutes)}; "
        f"average {minutes_average(minutes)}."
    ]


def _diet_lines(diet: list[dict[str, Any]]) -> list[str]:
    """His Diet once, whatever the market: each Base's slices, largest share first, with the league share."""

    if not diet:
        return ["His Diet: none reported."]
    lines = ["His Diet by Base, largest share first (league-average share and usage SD in brackets):"]
    for b in diet:
        thin = " (thin: few rebounds per game)" if b.get("thin") else ""
        slices = [
            f"{s['slice']} {s['share']} (league {s['league_share'] or 'not reported'}"
            f"{', ' + s['sd'] if s['sd'] else ''})"
            for s in b["slices"]
        ]
        lines.append(f"  {b['base']}{thin}: {'; '.join(slices)}.")
    return lines


SLICE_KEYS = ("slice", "opponent_rank", "vs_league")


def _slice_words(s: dict[str, Any]) -> str:
    if s.get("share_of"):
        s = {**s, "slice": f"{s['slice']} {s['share']}"}
    if s["opponent_rank"] is None:
        return f"{s['slice']} no opponent row"
    return f"{s['slice']} ranks {s['opponent_rank']}, {s['vs_league']} vs league"


def _market_base_line(market: str, b: dict[str, Any], opponent: str | None) -> str:
    base = f"{b['base']} ({b['season']})" if b.get("season") else b["base"]
    if b["base"] == "Traditional":
        t = b["slices"][0]
        return (
            f"  {market} {base}, {opponent}: {t['slice']} ranks {t['opponent_rank']}, "
            f"{t['vs_league']} vs league ({t['metric']})."
        )
    if b.get("unavailable"):
        return f"  {market} {base}, {opponent}: unavailable ({b['unavailable']})."
    slices = [_slice_words(s) for s in b["slices"]]
    if b.get("diet_unavailable"):
        return (
            f"  {market} {base}, {opponent} by slice, Defense Sheet order "
            f"({b['diet_unavailable']}): {'; '.join(slices)}."
        )
    diet = (
        "his thin Diet (few rebounds per game)" if b.get("diet_thin") else f"his {b.get('share_of', 'Diet')}"
    )
    if b.get("weighting"):
        diet += f" ({b['weighting']})"
    return f"  {market} {base}, {opponent} by slice of {diet}: {'; '.join(slices)}."


def _for_game(
    matchup: dict[str, Any],
    context: dict[str, Any],
    limits: list[str],
    sheet_filters: bool,
    *,
    only: str | None = None,
    all_players: bool = False,
    market: str | None = None,
) -> ToolOutput:
    grid_market = market  # the top-score loop below reuses the name
    teams = []
    report = injury_report(matchup)
    for team in matchup.get("teams") or []:
        tricode = team.get("tricode")
        if only is not None and tricode != only:
            continue
        opponent = opponent_of(matchup, tricode) or {}
        scores = []
        excluded_thin = 0
        no_line = {}
        for player in matchup.get("players") or []:
            if player.get("tricode") != tricode:
                continue
            if words := rotation_words(player):
                no_line[player["name"]] = words
            for market, windows in (player.get("scores") or {}).items():
                if market in COMBO_MARKETS:
                    continue
                cell = season_score((windows or {}).get("season") or {})
                if cell is None:
                    continue
                if cell["thin"]:
                    excluded_thin += 1
                    continue
                scores.append({"player": player["name"], "market": market, "season": cell})
        scores.sort(key=lambda s: (-s["season"]["value"], s["player"], s["market"]))
        top = scores[:TOP_SCORES_PER_TEAM]
        for s in top:
            # Said once, at his first score.
            if s["player"] in no_line:
                s["rotation"] = no_line.pop(s["player"])
        softest, toughest = soft_and_tough(opponent, sheet_filters=sheet_filters)
        sheet = full_sheet(opponent, sheet_filters=sheet_filters)
        teams.append(
            {
                "team": tricode,
                "opponent": opponent.get("tricode"),
                "top_scores": top,
                "excluded_thin": excluded_thin,
                "opponent_softest": softest,
                "opponent_toughest": toughest,
                "opponent_sheet": sheet,
            }
        )
        if report is not None:
            teams[-1]["injuries"] = _team_injuries(report, tricode)
    cells = (s["season"] for t in teams for s in t["top_scores"])
    data = {
        **context,
        "rank_scale": RANK_SCALE,
        "teams": teams,
        "limits": [*limits, TEAM_SLICE_LIMIT, *_no_blend_limit(cells)],
    }
    if report is not None:
        data["injury_report"] = {"stale": report.stale, "pregame": report.pregame}
    if not all_players:
        return ToolOutput(data, _game_lines(data), reading=READING_TEAM)
    rows = _grid_rows(matchup, [t["team"] for t in teams], report, grid_market)
    if any(c.get("no_blend_component") for _, row in rows for c in row["scores"]):
        data["limits"] = [*limits, TEAM_SLICE_LIMIT, NO_BLEND_LIMIT]
    data["all_players"] = _grid(matchup, data, report, grid_market, rows)
    return ToolOutput(data, _game_lines(data), reading=READING_ALL_PLAYERS)


# --- Every player's scores (crf04/statsplus#471) ---------------------------------

# Room the whole answer may fill before the grid stops adding players: under the result cap, less what the
# as-of footer (in the text and `data_as_of`), the team context and the season words take. The 2026-11-09
# production games came to 97-110k with their grids, a 27k provenance block included.
GRID_BUDGET = MAX_RESULT_CHARS - 20_000
READING_ALL_PLAYERS = (
    "Reading: the user asked for every player's scores: give them per team, players by markets, saying "
    "which cells are low confidence and each player's injury status; the headline scores and slices are "
    "reference. End by offering one next step."
)
GRID_OUT = "Listed Out on the official NBA injury report, so the Matchup has no row for them"
ROTATION_LEFT_OUT_FIRST = (
    " Players with no line in CourtAI's books are left out before any player with a line."
)


def _json_size(value: Any) -> int:
    return len(json.dumps(value)) if value else 0


def _grid_cell(market: str, scores: dict[str, Any]) -> dict[str, Any]:
    """One market's Season score and whether Last 15 agrees, as the player view reads them; like the card, it
    carries the Last 15 score only when it disagrees, which keeps a whole game's grid well under the cap."""

    season = season_score((scores or {}).get("season") or {})
    last15 = season_score((scores or {}).get("last_15") or {})
    cell: dict[str, Any] = {"market": market, "season": season and season["value"]}
    if season and season["thin"]:
        cell["thin"] = True
    if season and season.get("no_blend_component"):
        cell["no_blend_component"] = season["no_blend_component"]
    if season and last15:
        cell["last15_agrees"] = _same_direction(season["value"], last15["value"])
        if not cell["last15_agrees"]:
            cell["last15"] = last15["value"]
            if last15["thin"]:
                cell["last15_thin"] = True
    return cell


def _grid_rows(
    matchup: dict[str, Any], tricodes: list[str], report: InjuryReport | None, market: str | None
) -> list[tuple[str, dict[str, Any]]]:
    """Each team's players, Player Pool first, in payload order, teams in the view's order, with every scored
    market (or `market`)."""

    rows = []
    for tricode in tricodes:
        for player in pool_first(matchup.get("players") or []):
            if player.get("tricode") != tricode:
                continue
            scored = {m: s for m, s in (player.get("scores") or {}).items() if not _unscored(s)}
            markets = [m for m in sorted(scored, key=market_sort_key) if market is None or m == market]
            row: dict[str, Any] = {"player": player["name"]}
            badge = _badge(report, player)
            if badge:
                row["injury"] = badge[0]
            if words := rotation_words(player):
                row["rotation"] = words
            row["scores"] = [_grid_cell(m, scored[m]) for m in markets]
            rows.append((tricode, row))
    return rows


def _grid(
    matchup: dict[str, Any],
    data: dict[str, Any],
    report: InjuryReport | None,
    market: str | None,
    rows: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Whole players while the measured answer, with every player left out named, fits under `GRID_BUDGET`:
    every Player Pool row in team order, then every Rotation Player in team order, so a Rotation Player is left
    out before any player with a line. Only when no shown player leaves room to name them all is each name past
    the room counted per team instead. Never part of a player, and never left out silently."""

    teams = []
    for t in data["teams"]:
        entry: dict[str, Any] = {"team": t["team"], "opponent": t["opponent"], "players": []}
        out = _out_without_row(matchup, report, t["team"])
        if out:
            entry["out"] = out
        teams.append(entry)
    # The answer as to_result counts it: the text, the structured data and the provenance block it carries.
    fixed = _json_size(raw_block(matchup))
    order = sorted(range(len(rows)), key=lambda i: "rotation" in rows[i][1])

    def build(shown: int, named: int | None = None) -> dict[str, Any]:
        """`shown` players whole, then the rest left out: the first `named` of them named (all when None)."""

        grid: dict[str, Any] = {"market": market} if market else {}
        if report is not None:
            grid["injury_badges"] = not report.historical
        by_team = {t["team"]: {**t, "players": []} for t in teams}
        kept = set(order[:shown])
        for i, (tricode, row) in enumerate(rows):
            if i in kept:
                by_team[tricode]["players"].append(row)
        grid["teams"] = list(by_team.values())
        left = [rows[i] for i in order[shown:]]
        grid.update(_omission(left, named))
        if any("rotation" in row for _, row in left):
            grid["rotation_left_out_first"] = True
        return grid

    def fits(grid: dict[str, Any]) -> bool:
        candidate = {**data, "all_players": grid}
        return len("\n".join(_game_lines(candidate))) + _json_size(candidate) + fixed <= GRID_BUDGET

    def most(fitting: Any, high: int) -> int:
        """The largest n in [0, high] with fitting(n), given fitting(0) (each n is measured)."""

        low = 0
        while low < high:
            mid = (low + high + 1) // 2
            if fitting(mid):
                low = mid
            else:
                high = mid - 1
        return low

    if fits(grid := build(len(rows))):
        return grid
    if fits(build(0)):
        return build(most(lambda n: fits(build(n)), len(rows) - 1))
    # Not even every name fits beside the rest of the answer: name as many as fit, and count the rest. With
    # no room for any name, the counts alone stand: the smallest grid there is.
    return build(0, most(lambda n: fits(build(0, n)), len(rows) - 1))


def _omission(left: list[tuple[str, dict[str, Any]]], named: int | None) -> dict[str, Any]:
    """The players left out: the first `named` named in team order (every one when None), the rest counted
    per team."""

    if not left:
        return {}
    cut = len(left) if named is None else named
    omission: dict[str, Any] = {"left_out": [{"player": row["player"], "team": t} for t, row in left[:cut]]}
    unnamed: dict[str, int] = {}
    for tricode, _ in left[cut:]:
        unnamed[tricode] = unnamed.get(tricode, 0) + 1
    if unnamed:
        omission["left_out_unnamed"] = [{"team": team, "players_unnamed": n} for team, n in unnamed.items()]
    return omission


def _team_injuries(report: InjuryReport, tricode: str) -> list[dict[str, Any]]:
    return [
        {"player": e["source_player_name"], "status": injury_status(e), "reason": e.get("reason")}
        for e in listed_entries(report.teams.get(tricode) or [])
    ]


def _out_without_row(
    matchup: dict[str, Any], report: InjuryReport | None, tricode: str
) -> list[dict[str, Any]]:
    """The team's players the report lists Out and the Matchup has no row for, as the player view says of one."""

    if report is None or report.historical:
        return []
    rows = {normalize(p["name"]) for p in matchup.get("players") or [] if p.get("tricode") == tricode}
    return [
        {"player": e["source_player_name"], "reason": e.get("reason")}
        for e in report.teams.get(tricode) or []
        if e.get("canonical_status") == "Out"
        and e.get("source_player_name")
        and normalize(e["source_player_name"]) not in rows
    ]


def _grid_cell_text(c: dict[str, Any]) -> str:
    def cell(value: float, thin: bool, component: str | None = None) -> dict[str, Any]:
        return {"label": score_label(value), "thin": thin, "no_blend_component": component}

    if c["season"] is None:
        return f"{c['market']} no score"
    text = f"{c['market']} {_cell_text(cell(c['season'], c.get('thin', False), c.get('no_blend_component')))}"
    if c.get("last15_agrees"):
        text += "; Last 15 agrees"
    elif "last15" in c:
        text += f"; Last 15 disagrees: {_cell_text(cell(c['last15'], c.get('last15_thin', False)))}"
    return text


def _grid_player_line(row: dict[str, Any], market: str | None) -> str:
    name = _row_name(row)
    if not row["scores"]:
        return f"  - {name}: no {market} score." if market else f"  - {name}: no scored market."
    return f"  - {name}: {' | '.join(_grid_cell_text(c) for c in row['scores'])}."


def _row_name(row: dict[str, Any]) -> str:
    """A grid or Diet row's name, with his injury status and, for a Rotation Player, that he has no line."""

    injury = row.get("injury")
    name = f"{row['player']}, {injury_words(injury['status'], injury['reason'])}" if injury else row["player"]
    return f"{name}, {row['rotation']}" if row.get("rotation") else name


def _badge_words(d: dict[str, Any]) -> str:
    if d.get("injury_badges"):
        return " A player named with no injury status is not listed on the injury report."
    if "injury_badges" in d:
        return (
            " A past game marks no player's injury status here; each team's pregame injury report is listed "
            "above."
        )
    return ""


def _out_lines(t: dict[str, Any]) -> list[str]:
    if not t.get("out"):
        return []
    named = "; ".join(f"{o['player']} ({o['reason']})" if o["reason"] else o["player"] for o in t["out"])
    return [f"  {GRID_OUT}: {named}."]


def _grid_lines(d: dict[str, Any]) -> list[str]:
    grid = d["all_players"]
    market = grid.get("market")
    lines = [
        f"Every player's Season Matchup Score (all_players), {market} only."
        if market
        else "Every player's Season Matchup Score (all_players) in every market he is scored in, combos included."
    ]
    lines[0] += _badge_words(grid)
    for t in grid["teams"]:
        lines.append(
            f"{t['team']} players vs {t['opponent']}, Season Matchup Score per market (Last 15 score given only "
            "when it disagrees; low-confidence cells listed and flagged):"
        )
        lines += _out_lines(t)
        lines += [_grid_player_line(row, market) for row in t["players"]]
        if not t["players"]:
            lines.append("  none.")
    if "left_out" in grid:
        items = [f"{e['player']} ({e['team']})" for e in grid["left_out"]]
        more = "more " if items else ""
        for u in grid.get("left_out_unnamed", []):
            n = u["players_unnamed"]
            items.append(f"{'and ' if items else ''}{n} {more}{u['team']} player{'s' if n != 1 else ''}")
        named = ", ".join(items)
        lines.append(
            f"Left out to keep this answer under its size limit: {named}; call get_matchup with `player` for "
            "each, or with `all_players` and `market` for one market across every player."
            + (ROTATION_LEFT_OUT_FIRST if grid.get("rotation_left_out_first") else "")
        )
    return lines


# --- Every player's Diet (crf04/statsplus#475) ----------------------------------

READING_DIETS = (
    "Reading: the user asked for every player's Diet: for each slice that matters (the team view's Defense "
    "Sheet picks them), name the players whose share is above the league's, with their minutes and injury "
    "status; the other slices are reference. End by offering one next step."
)
DIETS_HEAD = (
    "Every player's Diet (all_players_diets): his share and the league-average share in every slice of every "
    "Base, largest share first, as whole percents, each marked above, below or equal to the league's before "
    "rounding; a Base marked thin rests on a small sample. This view has no Matchup Scores, softest or toughest "
    "slices or Defense Sheet: call get_matchup without `all_players_diets` for those."
)
DIETS_POOL = " Players are the game's Player Pool, the players with a line in CourtAI's books."
DIETS_ROTATION = (
    " Players with a line in CourtAI's books (the game's Player Pool) come first, then players with no line "
    "there, listed for recent minutes and marked so."
)
DIETS_TOO_LARGE = (
    "Every player's Diet in this game is over the answer size limit, so no player is returned (never part "
    "of the list). Call get_matchup with `player` for each player's Diet instead."
)


def diets_refusal(player: str | None, all_players: bool, market: str | None) -> str | None:
    """Why `all_players_diets` cannot run with these arguments, or None. Checked before any read."""

    conflicts = [
        f"`{name}`"
        for name, given in (("player", player), ("all_players", all_players), ("market", market))
        if given
    ]
    if not conflicts:
        return None
    return (
        f"`all_players_diets` cannot be combined with {' or '.join(conflicts)}: it is its own view, every "
        "player's whole Diet in the game. Call it with no `player`, `all_players` or `market`; for one player's "
        "Diet, pass `player` alone, and for every player's scores, `all_players`."
    )


def _for_diets(
    matchup: dict[str, Any], context: dict[str, Any], limits: list[str], *, only: str | None = None
) -> ToolOutput:
    """Every listed player's Diet, grouped by team, Player Pool first, in payload order. Over the budget, the
    Rotation Players that do not fit are left out and named, team order; never part of a player. When the Player
    Pool alone does not fit, an error with no player."""

    report = injury_report(matchup)
    teams = []
    rows: list[tuple[int, dict[str, Any]]] = []
    for team in matchup.get("teams") or []:
        tricode = team.get("tricode")
        if only is not None and tricode != only:
            continue
        opponent = opponent_of(matchup, tricode)
        entry: dict[str, Any] = {"team": tricode, "opponent": (opponent or {}).get("tricode")}
        if report is not None:
            entry["injuries"] = _team_injuries(report, tricode)
        out = _out_without_row(matchup, report, tricode)
        if out:
            entry["out"] = out
        rows += [
            (len(teams), _diet_row(matchup, p, opponent, report))
            for p in pool_first(matchup.get("players") or [])
            if p.get("tricode") == tricode
        ]
        teams.append(entry)
    head: dict[str, Any] = {**context, "teams": teams, "limits": limits}
    if (matchup.get("experience") or {}).get("player_source") == "player_pool":
        head["player_pool"] = True
    if report is not None:
        head["injury_report"] = {"stale": report.stale, "pregame": report.pregame}
        head["injury_badges"] = not report.historical
    fixed = _json_size(raw_block(matchup))
    rows.sort(key=lambda r: "rotation" in r[1])  # every Player Pool row first, then each Rotation Player
    pool = sum("rotation" not in row for _, row in rows)

    def build(shown: int, named: bool = True) -> ToolOutput:
        """Every Player Pool row and the first `shown - pool` Rotation Players, the rest named unless not
        `named`."""

        data = {**head, "teams": [{**t, "players": []} for t in teams]}
        for index, row in rows[:shown]:
            data["teams"][index]["players"].append(row)
        if shown < len(rows) and named:
            data["left_out"] = [
                {"player": row["player"], "team": teams[i]["team"]} for i, row in rows[shown:]
            ]
        return ToolOutput(data, _diets_lines(data), reading=READING_DIETS)

    def fits(output: ToolOutput) -> bool:
        # Measured as `_grid` measures: the text, the structured data and the provenance block it carries.
        return len(output.text) + _json_size(output.data) + fixed <= GRID_BUDGET

    if fits(output := build(len(rows))):
        return output
    if not fits(build(pool, named=False)):
        return ToolOutput({}, [DIETS_TOO_LARGE], error=True)
    # A Player Pool that fits is returned even when naming the players left out passes the budget: the names
    # are a few hundred characters of the headroom the budget keeps under the result cap.
    low, high = pool, len(rows) - 1
    while low < high:
        mid = (low + high + 1) // 2
        if fits(build(mid)):
            low = mid
        else:
            high = mid - 1
    return build(low)


def _diet_row(
    matchup: dict[str, Any],
    player: dict[str, Any],
    opponent: dict[str, Any] | None,
    report: InjuryReport | None,
) -> dict[str, Any]:
    row: dict[str, Any] = {"player": player["name"]}
    badge = _badge(report, player)
    if badge:
        row["injury"] = badge[0]
    if words := rotation_words(player):
        row["rotation"] = words
    minutes = [float(m) for m in player.get("last_10_minutes") or [] if m is not None]
    row["minutes_last_10"] = minutes_average(minutes)
    row["diet"] = diet_table(player, active_bases(matchup, player, opponent))
    return row


def _diet_slice_text(label: str, s: dict[str, Any]) -> str:
    if s["league_share"] is None:
        return f"{label} {s['share']} (league not reported)"
    return f"{label} {s['share']} (league {s['league_share']}, {s['vs_league']})"


def _diets_lines(d: dict[str, Any]) -> list[str]:
    rotation = d.get("left_out") or any("rotation" in row for t in d["teams"] for row in t["players"])
    pool = (DIETS_ROTATION if rotation else DIETS_POOL) if d.get("player_pool") else ""
    lines = [f"{_view_head(d)} {DIETS_HEAD}{pool}{_badge_words(d)}"]
    for t in d["teams"]:
        lines.append(
            f"{t['team']} players vs {t['opponent']}, each with his minutes averaged over his last 10 games and "
            "his Diet by Base:"
        )
        if "injuries" in t:
            lines.append(_injuries_line(d, t))
        lines += _out_lines(t)
        for row in t["players"]:
            minutes = row["minutes_last_10"] or "none reported"
            none = " Diet: none reported." if not row["diet"] else ""
            lines.append(f"  - {_row_name(row)}: last-10 minutes average {minutes}.{none}")
            for b in row["diet"]:
                thin = " (thin)" if b.get("thin") else ""
                slices = "; ".join(_diet_slice_text(label, s) for label, s in b["slices"].items())
                lines.append(f"    {b['base']}{thin}: {slices}.")
        if not t["players"]:
            lines.append("  none.")
    if d.get("left_out"):
        named = ", ".join(f"{e['player']} ({e['team']})" for e in d["left_out"])
        lines.append(
            "Left out to keep this answer under its size limit, players with no line in CourtAI's books: "
            f"{named}; call get_matchup with `player` for each one's Diet."
        )
    return lines + limit_lines(d["limits"])


# --- Team context (crf04/statsplus#466) ----------------------------------------

NO_GAME_CONTEXT = "Team context (pace, ratings, last 5, rest): CourtAI has not stored it for this game yet."


def game_context_of(matchup: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Each team's stored context before the game, relabelled, away team first; `[]` when the backend
    stored none, and `None` from a backend that predates it (no `game_context`)."""

    block = matchup.get("game_context")
    if not isinstance(block, dict):
        return None
    if block.get("status") != "available":
        return []
    teams = []
    for team in block.get("teams") or []:
        rest = team.get("rest") or {}
        ratings = team.get("ratings") or {}
        teams.append(
            {
                "team": team.get("tricode"),
                "home": bool(team.get("is_home")),
                "season": team.get("season"),
                "results_through": team.get("through_game_date"),
                "rest": {
                    "previous_game": rest.get("previous_game_date"),
                    "rest_days": rest.get("rest_days"),
                    "back_to_back": bool(rest.get("back_to_back")),
                },
                "season_ratings": _ratings(ratings.get("season")),
                "last_10_ratings": _ratings(ratings.get("last_10")),
                "last_5": [
                    {
                        "date": game.get("game_date"),
                        "opponent": game.get("opponent_tricode"),
                        "home": bool(game.get("is_home")),
                        "result": game.get("result"),
                        "score": f"{game.get('points')}-{game.get('opponent_points')}",
                        "margin": game.get("margin"),
                    }
                    for game in team.get("last_5") or []
                ],
            }
        )
    return teams


def _ratings(window: dict[str, Any] | None) -> dict[str, Any]:
    window = window or {}
    return {
        "games": window.get("games") or 0,
        "possession_games": window.get("possession_games") or 0,
        "pace": window.get("pace"),
        "off_rating": window.get("offensive_rating"),
        "def_rating": window.get("defensive_rating"),
        "net_rating": window.get("net_rating"),
    }


def _ratings_text(label: str, r: dict[str, Any]) -> str:
    counted = f"{r['games']} games, {r['possession_games']} with possessions"
    if r["pace"] is None:
        return f"{label} ({counted}): no ratings"
    return (
        f"{label} ({counted}): pace {r['pace']:.1f}, offensive rating {r['off_rating']:.1f}, "
        f"defensive rating {r['def_rating']:.1f}, net rating {r['net_rating']:+.1f}"
    )


def _rest_text(rest: dict[str, Any]) -> str:
    if rest["previous_game"] is None:
        return "first game of the season, no rest count"
    days = rest["rest_days"]
    b2b = "a back-to-back" if rest["back_to_back"] else "not a back-to-back"
    return f"{days} {'day' if days == 1 else 'days'} of rest since {rest['previous_game']}, {b2b}"


def _through_text(t: dict[str, Any]) -> str:
    """The results-through date, and the games missing from the context when results stop before the
    previous game the rest is counted from (a stale stored context, crf04/statsplus#487)."""

    through, previous = t["results_through"], t["rest"]["previous_game"]
    text = f"results through {through}" if through else "no results yet"
    if previous is None or (through or "") >= previous:
        return text
    if through and date.fromisoformat(previous) - date.fromisoformat(through) == timedelta(days=1):
        return f"{text} (context is missing 1 game: the previous game on {previous})"
    return f"{text} (context is missing at least 1 game: results stop before the previous game on {previous})"


def game_context_lines(teams: list[dict[str, Any]] | None) -> list[str]:
    """One line per team (its rest and both rating windows), then its last 5 results on the next line."""

    if teams is None:
        return []
    if not teams:
        return [NO_GAME_CONTEXT]
    lines = []
    for t in teams:
        through = _through_text(t)
        side = "home" if t["home"] else "away"
        lines.append(
            f"{t['team']} ({side}) context before this game, {t['season']} season, {through}: "
            f"{_rest_text(t['rest'])}. {_ratings_text('Season', t['season_ratings'])}; "
            f"{_ratings_text('Last 10', t['last_10_ratings'])}."
        )
        if t["last_5"]:
            results = "; ".join(
                f"{g['date']} {'vs' if g['home'] else '@'} {g['opponent']} {g['result']} {g['score']}, "
                f"margin {g['margin']:+d}"
                for g in t["last_5"]
            )
            count = len(t["last_5"])
            lines.append(
                f"  {t['team']} last {count} result{'s' if count != 1 else ''}, newest first: {results}."
            )
    if any(
        t[w]["possession_games"] < t[w]["games"] for t in teams for w in ("season_ratings", "last_10_ratings")
    ):
        lines.append(
            "  Ratings and pace count only the games with stored possessions; a window naming fewer games "
            "with possessions than games leaves the others out."
        )
    return lines


# --- Game line (crf04/statsplus#493) --------------------------------------------


def game_line_of(matchup: dict[str, Any]) -> dict[str, Any] | None:
    """The game's line from ESPN's scoreboard, as posted, favourite first (away first for a pick'em); `None`
    from a backend that predates it (no `game_context.game_line`)."""

    block = matchup.get("game_context")
    line = block.get("game_line") if isinstance(block, dict) else None
    if not isinstance(line, dict):
        return None
    if line.get("status") != "available":
        return {"stored": False, "source": "ESPN"}
    favorite = line.get("favorite_tricode")
    teams = sorted(
        line.get("teams") or [], key=lambda t: (t.get("tricode") != favorite, bool(t.get("is_home")))
    )
    return {
        "stored": True,
        "favorite": favorite,
        "spread": _one_decimal(line.get("spread")),
        "total": _one_decimal(line.get("total")),
        "implied_totals": [
            {"team": t.get("tricode"), "implied_total": _one_decimal(t.get("implied_total"))} for t in teams
        ],
        "provider": line.get("provider"),
        "source": "ESPN",
        "read_at": _eastern_time(line.get("read_at")),
    }


def _one_decimal(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


def _eastern_time(iso: Any) -> str | None:
    try:
        moment = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(EASTERN).strftime("%Y-%m-%d %H:%M ET")


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def game_line_text(line: dict[str, Any]) -> str:
    if not line["stored"]:
        return "Game line: none stored from ESPN for this game."
    spread = _num(line["spread"])
    side = f"{line['favorite']} {spread}" if line["favorite"] else f"pick'em (spread {spread})"
    implied = ", ".join(f"{t['team']} {_num(t['implied_total'])}" for t in line["implied_totals"])
    by = f"{line['provider']} via ESPN" if line["provider"] else "via ESPN"
    read = f"read {line['read_at']}" if line["read_at"] else "read time not reported"
    return f"Game line: {side}, total {_num(line['total'])}; implied {implied}; {by}, {read}."


def _add_game_context(output: ToolOutput, matchup: dict[str, Any]) -> None:
    """Both views carry the game's team context and its line: in the data, and in the text right after the
    heading."""

    teams = game_context_of(matchup)
    if teams is None or output.error or "needs_choice" in output.data or not output.lines:
        return
    if "player" not in output.data and "teams" not in output.data:
        return  # a not-found or Out answer has no Matchup to put context on
    output.data["game_context"] = teams
    lines = game_context_lines(teams)
    if (line := game_line_of(matchup)) is not None:
        output.data["game_line"] = line
        lines.append(game_line_text(line))
    output.lines[1:1] = [Aside(line) for line in lines]


def _slice_text(s: dict[str, Any]) -> str:
    return (
        f"{s['base']} {s['slice']} ({s['metric']}): rank {s['opponent_rank']}, {s['vs_league']} vs league; "
        f"{chain_text(s)}"
    )


SAME_METRIC = " (ranks the same Season metric)"


def _sheet_slice_text(s: dict[str, Any]) -> str:
    # The heading says once what "% vs league", "exact" and "nearest" mean, so each line is the slice's
    # metric (named with the slice unless the metric already names it), rank, % and filter alone.
    name = s["metric"] if s["slice"] in s["metric"] else f"{s['slice']} ({s['metric']})"
    vs = s["vs_league"] or "comparison unavailable"
    chain = chain_text(s).removesuffix(SAME_METRIC)
    for words, short in (("exact filter: ", "exact "), ("nearest filter: ", "nearest ")):
        if chain.startswith(words):
            chain = short + chain.removeprefix(words)
    return f"{name}: rank {s['opponent_rank']}, {vs}; {chain}"


def _view_head(d: dict[str, Any]) -> str:
    """The team view's opening, shared by the Diet view: the game, or the Unscheduled Matchup's teams."""

    if "game" in d:
        return f"{d['game']['label']} Matchup, {d['game']['date']} Slate."
    subject = " and ".join(f"{t['team']} vs {t['opponent']}" for t in d["teams"]) or "no team"
    head = _heading(d, subject)
    if d.get("participants_basis"):
        head += f" Players: {d['participants_basis']}."
    return head


def _injuries_line(d: dict[str, Any], t: dict[str, Any]) -> str:
    label = "pregame injury report" if d["injury_report"]["pregame"] else "injury report"
    stale = ", stale" if d["injury_report"]["stale"] else ""
    listed = (
        "; ".join(
            f"{i['player']} ({i['status']}, {i['reason']})"
            if i["reason"]
            else f"{i['player']} ({i['status']})"
            for i in t["injuries"]
        )
        or "none listed"
    )
    return f"{t['team']} {label}{stale}: {listed}."


def _game_lines(d: dict[str, Any]) -> list[str]:
    lines = [f"{_view_head(d)} Opponent ranks: {d['rank_scale']}."]
    for t in d["teams"]:
        top = (
            "; ".join(
                f"{s['player']}{' (' + s['rotation'] + ')' if s.get('rotation') else ''} {s['market']} "
                f"{_cell_text(s['season'])}"
                for s in t["top_scores"]
            )
            or "none"
        )
        lines.append(
            f"{t['team']} top Season Matchup Scores vs {t['opponent']} ({t['excluded_thin']} low-confidence excluded): {top}."
        )
        if "injuries" in t:
            lines.append(_injuries_line(d, t))
        for kind, words in (("softest", "the most"), ("toughest", "the least")):
            slices = t[f"opponent_{kind}"]
            lines.append(
                f"{t['opponent']} defense, slices it allows {words} vs league ({kind}):"
                + ("" if slices else " none.")
            )
            # One line per slice, so each slice's filter wording and reason stay with that slice.
            lines += [f"  - {_slice_text(s)}." for s in slices]
        lines.append(
            f"{t['opponent']} Defense Sheet, every slice by Base, most allowed vs league first; each line "
            "reads metric: rank, % vs league; game-log filter, exact (ranks the same Season metric) or nearest "
            "(reason given):"
        )
        for b in t["opponent_sheet"]:
            lines.append(f"  {b['base']}:" + ("" if b["slices"] else " none."))
            lines += [f"    - {_sheet_slice_text(s)}." for s in b["slices"]]
    if "all_players" in d:
        lines += _grid_lines(d)
    return lines + limit_lines(d["limits"])
