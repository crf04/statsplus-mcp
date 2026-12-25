"""backtest_draft_target: the Backtest of one unsaved Draft Target (crf04/statsplus#103).

The backend backtests the Draft without saving it (`POST /api/user/targets/preview`).
A defender Condition is given by name and resolved against the opponent's season
roster (`GET /api/teams/<tricode>/season-minutes`), the list the Lab's defender
picker reads. With no `season` named, both read CourtAI's default season, the newest it offers
(crf04/statsplus#446), as the Lab does; a default the backend refuses is read again with no season
named, and the answer says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import get_close_matches
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, Field, field_validator

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    Candidate,
    needs_choice_lines,
    resolve_player,
    resolve_team,
    team_list,
    valid_date,
)
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools import backtest_record as record
from statsplus_mcp.tools.targets import position_suffix, qualifier_display, qualifier_text, share_display
from statsplus_mcp.vocabulary import (
    AssistLocationSlice,
    PlayTypeSlice,
    QualifierStatArg,
    ShotTypeSlice,
    ShotZoneSlice,
    StatColumn,
    threshold_text,
    tip_text,
)

DESCRIPTION = (
    "Backtest one Draft Target, without saving it: an opponent plus 1-10 Qualifiers and optional Conditions "
    "(a date range, a defender's minutes, each player's own minutes). A Qualifier is a rule a player must "
    "meet, of one of three kinds, told apart by `base`: a Diet share (`shot_zones`, `play_types`, `shot_types` "
    "or `assist_locations`, a threshold 0-1 on a slice; slice keys and labels are in statsplus://vocabulary), "
    "a Position (`position` with `groups`, a non-empty subset of Guard, Wing and Big, mapped from the "
    "player's NBA.com listed position; at most one per Target), or a season average (`season_average` with a "
    "`stat` column, raw or /36, or a play-by-play stat, raw only (percent 0-100, xEFG% up to 150, feet, "
    "or per game), a comparator and a threshold of 0 to 1000, read from the Backtest season). "
    "Each player fits on his own Diet shares for the Backtest season; where that Diet is thin for a "
    "Qualifier's Base, a 2026-27 Backtest judges it on his 2025-26 shares, and the answer labels each such "
    "share with its season. Returns the season the Backtest covers, "
    "every player who faced the opponent that season and meets every Qualifier (each with his Position; "
    "players NBA.com lists no Position for never fit a Position Qualifier and are counted as a limit), "
    "his games and minutes against it and his mean difference from his own season average in each stat column, "
    "the summary over all those games (the web app's Targets figures), each column labelled with its change "
    "and baseline: raw = per game vs his season per-game average; per-36 = per 36 minutes vs his season per-36 "
    "rate, weighted by minutes; % columns in percentage points, weighted by attempts; hit rate = games above "
    "his own average), how many of the opponent's games the Conditions kept, and how many "
    "opposing players fit on today's Slate. `season` is '2025-26' or '2026-27' (no other season is "
    "available); omitted, the Backtest reads CourtAI's default season, the newest season it offers (2026-27 "
    "once it is offered), as the web app's Target Lab does, and says which season and why. A Backtest of a "
    "season before the default (2025-26 while 2026-27 is the default) is the past season: it uses that "
    "season's shares, games and averages throughout and says nothing about today's players. To tune a Draft, call again with one "
    "thing changed. Per-game "
    "rows are drawn on the card only, never in the text; use query_game_logs for them. Cannot answer: picks, predictions or "
    "probabilities; editing or deleting Targets (update_target, delete_target); sweeping or ranking many Drafts (one Draft per "
    "call). Draft Backtests are limited per minute: run several Drafts one at a time, never in parallel. "
    "This only reads: to keep a Draft, call save_target, and only when the user asks."
)

PBP_SCALES = (
    "A stat column (raw or /36) or a play-by-play season average (raw only, never a column): xEFG% "
    "(shot quality, an expected eFG%) in percent, up to 150; UAST_FG% and AND1% in percent 0-100; 2PT_DIST and "
    "3PT_DIST in feet; SFD, 2PT_SFD, 3PT_SFD, AST_PTS, PUTBACK_PTS, 2ND_CH_PTS, PEN_PTS, SELF_OREB, LIVE_TOV, "
    "DEAD_TOV, BP_TOV, LB_TOV, BP_STL, LB_STL and REC_BLK per game. Labels are in statsplus://vocabulary."
)
Comparator = Literal["at_or_above", "at_or_below"]
Threshold = Annotated[float, Field(ge=0, le=1, description="A Diet share, 0-1 (0.4 = 40%).")]
PositionGroup = Literal["Guard", "Wing", "Big"]


class ShotZoneQualifier(BaseModel):
    base: Literal["shot_zones"]
    slice_key: ShotZoneSlice
    comparator: Comparator
    threshold: Threshold


class PlayTypeQualifier(BaseModel):
    base: Literal["play_types"]
    slice_key: PlayTypeSlice
    comparator: Comparator
    threshold: Threshold


class ShotTypeQualifier(BaseModel):
    base: Literal["shot_types"]
    slice_key: ShotTypeSlice
    comparator: Comparator
    threshold: Threshold


class AssistLocationQualifier(BaseModel):
    base: Literal["assist_locations"]
    slice_key: AssistLocationSlice
    comparator: Comparator
    threshold: Threshold


class PositionQualifier(BaseModel):
    """A rule on the player's Position: he fits when his group is one of `groups`."""

    base: Literal["position"]
    groups: Annotated[
        list[PositionGroup],
        Field(min_length=1, max_length=3, description="Guard, Wing and/or Big, each at most once."),
    ]

    @field_validator("groups")
    @classmethod
    def _distinct(cls, groups: list[str]) -> list[str]:
        if len(set(groups)) != len(groups):
            raise ValueError("groups must not repeat a group")
        return groups


class SeasonAverageQualifier(BaseModel):
    """A rule on the player's season average in one stat column, per game or per 36."""

    base: Literal["season_average"]
    stat: Annotated[QualifierStatArg, Field(description=PBP_SCALES)]
    comparator: Comparator
    threshold: Annotated[
        float,
        Field(
            ge=0, le=1000, allow_inf_nan=False, description="The average, 0 to 1000 (0.3 = 0.3 3PA a game)."
        ),
    ]


DietQualifier = ShotZoneQualifier | PlayTypeQualifier | ShotTypeQualifier | AssistLocationQualifier
AnyQualifier = DietQualifier | PositionQualifier | SeasonAverageQualifier
Qualifier = Annotated[AnyQualifier, Field(discriminator="base")]


class Defender(BaseModel):
    """Keep only the opponent's games in which one of its players played under / at least N minutes."""

    name: str = Field(description="The opponent's player, e.g. 'Chet Holmgren'.")
    comparator: Literal["under", "at_least"] = Field(
        description="`under` keeps games he played fewer than `minutes` (0 when he did not play); "
        "`at_least` keeps games he played `minutes` or more."
    )
    minutes: int = Field(ge=0, le=48)


_STAT_COLUMNS = frozenset(get_args(StatColumn))


def with_per_36(columns: list[str]) -> list[str]:
    """Each requested column beside its raw or /36 twin, raw first, as the Qualifiers' defaults pair
    them (PTS -> PTS, PTS/36): a Backtest always shows both where the catalogue has both."""

    paired: list[str] = []
    for column in columns:
        raw = column.removesuffix("/36")
        for key in (raw, f"{raw}/36"):
            if key in _STAT_COLUMNS and key not in paired:
                paired.append(key)
    return paired


_DEFENDER_WORDS = {"under": "under", "at_least": "at least"}


@dataclass
class DraftBody:
    """The Draft Target as the backend takes it, and what the words around it need."""

    body: dict[str, Any]
    tricode: str
    defender_name: str | None
    roster: dict[str, Any]
    columns: list[str] | None  # with each column's twin, as sent
    graded_by: str | None
    default_season: str | None = None  # the Backtest season CourtAI's default names, as sent


async def build_draft(
    api: StatsPlusAPI,
    *,
    opponent: str,
    qualifiers: list[AnyQualifier],
    defender: Defender | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    player_minutes: int | None = None,
    columns: list[str] | None = None,
    graded_by: str | None = None,
    season: str | None = None,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
) -> DraftBody | ToolOutput:
    """The one Draft-building path, shared by `backtest_draft_target` (preview) and `save_target`
    (create): validates the inputs, resolves the opponent and the defender, and builds the body the
    backend reads, or returns what to say instead. With no `season`, `defaults` names the season read
    (`save_target` passes none, so its defender is found in the backend's default roster)."""

    for name, value in (("from_date", from_date), ("to_date", to_date)):
        if not valid_date(value):
            return _error(f"{name} must be YYYY-MM-DD, got {value!r}.", name)
    if graded_by is not None and (not columns or graded_by not in columns):
        return _error("graded_by must be one of the `columns` given with it.", "graded_by")
    if sum(isinstance(q, PositionQualifier) for q in qualifiers) > 1:
        return _error("A Target holds at most one Position Qualifier; name every group in it.", "qualifiers")
    tricode = resolve_team(opponent)
    if tricode is None:
        teams = team_list()
        return ToolOutput(
            {"team_not_found": opponent, "valid_teams": teams},
            [f'"{opponent}" does not name one NBA team. Teams: {", ".join(teams)}.'],
        )
    default_season = await defaults.backtest_for_date(None)
    season = season or default_season

    conditions: dict[str, Any] = {"from": from_date, "to": to_date, "player_minutes": player_minutes}
    defender_name = None
    roster: dict[str, Any] = {}
    if defender is not None:
        found = await _defender(api, tricode, defender.name, season)
        if isinstance(found, ToolOutput):
            return found
        player_id, defender_name, roster = found
        conditions["defender"] = {
            "player_id": player_id,
            "comparator": defender.comparator,
            "minutes": defender.minutes,
        }

    draft: dict[str, Any] = {"opponent": tricode, "qualifiers": [q.model_dump() for q in qualifiers]}
    if any(value is not None for value in conditions.values()):
        draft["conditions"] = conditions
    if columns:
        graded_by = graded_by or columns[0]
        columns = with_per_36(columns)
        draft["stat_preferences"] = {"columns": columns, "graded_by": graded_by}
    # The defender was resolved in the roster's selected season, so the Backtest reads that same
    # season even when the default rule chose it; its reason is then the roster's, not "requested".
    pinned = season or roster.get("season")
    if pinned:
        draft["season"] = pinned
    return DraftBody(draft, tricode, defender_name, roster, columns, graded_by, default_season)


async def run(
    api: StatsPlusAPI,
    *,
    opponent: str,
    qualifiers: list[AnyQualifier],
    defender: Defender | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    player_minutes: int | None = None,
    columns: list[str] | None = None,
    graded_by: str | None = None,
    season: str | None = None,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
) -> ToolOutput:
    draft_args: dict[str, Any] = {
        "opponent": opponent,
        "qualifiers": qualifiers,
        "defender": defender,
        "from_date": from_date,
        "to_date": to_date,
        "player_minutes": player_minutes,
        "columns": columns,
        "graded_by": graded_by,
    }
    try:
        return await _run(api, draft_args, season, defaults)
    except APIError as error:
        default_season = None if season else await defaults.backtest_for_date(None)
        if not season_choice.refuses_default(error, default_season):
            raise
        return await _run(api, draft_args, None, season_choice.PUBLISHED, (default_season, error))


async def _run(
    api: StatsPlusAPI,
    draft_args: dict[str, Any],
    season: str | None,
    defaults: season_choice.DefaultSeasons,
    refused: tuple[str, APIError] | None = None,
) -> ToolOutput:
    """One Backtest read; `refused` is CourtAI's default season and why it could not be read, when this
    read names no season in its place."""

    built = await build_draft(api, **draft_args, season=season, defaults=defaults)
    if isinstance(built, ToolOutput):
        return built
    draft, defender_name, roster = built.body, built.defender_name, built.roster
    columns, graded_by = built.columns, built.graded_by
    body = await api.target_preview(draft)
    if not season and built.default_season and body.get("season") == built.default_season:
        body = {**body, "season_reason": "default"}
    elif not season and roster.get("season") == body.get("season") and roster.get("season_reason"):
        body = {**body, "season_reason": roster["season_reason"]}
        body.setdefault("published_season", roster.get("published_season"))
    shown, _ = record.shown_columns(body, columns, graded_by)
    rows = record.record_rows(body, shown)
    default_season = refused[0] if refused else built.default_season
    data = _data(body, defender_name, columns, graded_by, rows, default_season)
    if refused:
        data["season_fallback"] = season_choice.fallback_words(
            refused[0], body.get("season") or "CourtAI's default Backtest season", refused[1]
        )
    output = read_from(body, ToolOutput(data, _lines(data), card=True))
    output.meta = {record.META_KEY: record.card_record(rows, shown)}
    return output


def season_unavailable_cause(error: APIError) -> str:
    """Why a `503 season_unavailable` has no answer, for any tool: its `details` name the season and
    the stream. It points to no other season, because what omitting `season` reads differs by tool
    (crf04/statsplus-mcp#203); a Backtest adds its own pointer (`season_unavailable_text`).
    """

    details = error.details
    season, stream = details.get("season"), details.get("stream")
    if not (season and stream):
        return error.message
    return f"CourtAI cannot read the {season} {stream} data."


def published_season_pointer(season: str | None) -> str | None:
    """A tool that reads CourtAI's published season when `season` is omitted (on/off splits, a saved
    Target's defender roster) points another offered season there. The published season has no earlier
    one."""

    if season != PUBLISHED_SEASON and season in SEASONS:
        return f"CourtAI's published season, {PUBLISHED_SEASON}, is available by omitting `season`."
    return None


def earlier_season_pointer(season: str | None) -> str | None:
    """A Backtest season with an earlier one points to it by name: omitting `season` reads CourtAI's
    default, which may be this very season. The first Backtest season has no earlier one."""

    if season in SEASONS[1:]:
        earlier = SEASONS[SEASONS.index(season) - 1]
        return f"its {earlier} Backtest is available with `season` '{earlier}'."
    return None


def season_unavailable_text(error: APIError) -> str:
    """`503 season_unavailable` for a Backtest: unavailable is not empty (crf04/statsplus#104)."""

    cause = season_unavailable_cause(error)
    if pointer := earlier_season_pointer(error.details.get("season")):
        cause += f" {pointer[0].upper()}{pointer[1:]}"
    return (
        f"That season's data is unavailable, so there is no Backtest to report: {cause} "
        "This is not a finding that nobody fits."
    )


def _error(message: str, field: str) -> ToolOutput:
    return ToolOutput({"error": field}, [message], error=True)


async def _defender(
    api: StatsPlusAPI, tricode: str, name: str, requested: str | None
) -> tuple[int, str, dict[str, Any]] | ToolOutput:
    """The defender's canonical id and name on the opponent's roster, with the roster, or what to say instead.

    The roster takes the Backtest's season rule (crf04/statsplus#104): the requested season, else
    CourtAI's default season, else the backend's default roster season.
    """

    roster = await api.team_season_minutes(tricode, requested)
    season = roster.get("season") or "this season"
    players = roster.get("players") or []
    found = resolve_player(name, [Candidate(p["name"], tricode, p["player_id"]) for p in players])
    if found.player is not None:
        return found.player.key, found.player.name, roster
    if found.needs_choice:
        return ToolOutput(
            {"needs_choice": found.needs_choice, "reason": found.reason}, needs_choice_lines(name, found)
        )
    suggestions = get_close_matches(name, [p["name"] for p in players], n=3, cutoff=0.6)
    limit = (
        f"{name} has no Regular Season game logs for {tricode} in {season}, so a defender Condition on him "
        "cannot be applied; nothing was backtested."
    )
    data: dict[str, Any] = {"season": season, "defender_not_found": name, "limits": [limit]}
    lines = limit_lines([limit])
    if suggestions:
        data["suggestions"] = suggestions
        lines.append(f"{tricode} players with close names in {season}: {', '.join(suggestions)}.")
    return ToolOutput(data, lines)


# ---------------------------------------------------------------------------
# Data and text
# ---------------------------------------------------------------------------


def _condition_words(
    conditions: dict[str, Any] | None, defender_name: str | None, opponent: str
) -> list[str]:
    conditions = conditions or {}
    words = []
    start, end = conditions.get("from"), conditions.get("to")
    if start and end:
        words.append(f"{opponent} games from {start} to {end}")
    elif start:
        words.append(f"{opponent} games from {start}")
    elif end:
        words.append(f"{opponent} games through {end}")
    defender = conditions.get("defender")
    if defender:
        minutes = defender.get("minutes")
        words.append(
            f"{opponent} games where {defender_name or 'the defender'} played "
            f"{_DEFENDER_WORDS.get(defender.get('comparator'), defender.get('comparator'))} {minutes} minutes"
        )
    if conditions.get("player_minutes") is not None:
        words.append(f"only appearances of more than {conditions['player_minutes']} minutes")
    return words


# The only seasons a Backtest reads (crf04/statsplus#104), and CourtAI's published season, which on/off
# splits and a saved Target's defender roster read when none is requested. A Backtest with none requested
# reads CourtAI's default season instead (crf04/statsplus#446).
Season = season_choice.BacktestSeason
SEASONS = season_choice.BACKTEST_SEASONS
PUBLISHED_SEASON = "2025-26"

# Fewer opponent games than this in 2026-27 is a thin season: the limit line says the 2025-26 Backtest
# can be read instead. A thin 2025-26 has no other season to point to.
THIN_SEASON_GAMES = 10


# Per `season_reason`: how the season opens the sentence holding the numbers, and why `today` is null.
# The backend nulls `today` for an idle opponent and for any read but the published season's. Once the
# published season is known, the season's place against the newest of it and the default names the cause
# instead: a past season, the next season, or the published season, whose only cause is an idle opponent.
_NO_TODAY = (
    "CourtAI sent no fit count ({opponent} may have no game on the current Slate, or this Backtest read "
    "retained data, which says nothing about today's players)"
)
# `published` and `fallback_no_games` are the reasons a backend from before the fixed season pair
# still sends; they keep their words.
_SEASON_WORDS: dict[str | None, tuple[str, str]] = {
    "default": ("{season} default season record", _NO_TODAY),
    "fallback_no_games": (
        "{season} record, because {next_season} has no games yet",
        "no fit count, because a {season} Backtest says nothing about today's players",
    ),
    "published": ("{season} record (the published season)", _NO_TODAY),
    "requested": ("{season} record, as requested", _NO_TODAY),
}
_NEXT_NO_TODAY = (
    "CourtAI sent no fit count ({opponent} may have no game on the current Slate, or CourtAI does not count "
    "today's fits for a {season} Backtest yet)"
)
_IDLE_NO_TODAY = "CourtAI sent no fit count ({opponent} may have no game on the current Slate)"


def _season_words(
    season: str | None,
    reason: str | None,
    published: str | None,
    opponent: str | None,
    default: str | None = None,
) -> tuple[str, str]:
    """(the season and why, opening the sentence that states the numbers; why there is no fit count)."""

    basis, no_today = _SEASON_WORDS.get(reason, ("{season} record", _NO_TODAY))
    newest = max(filter(None, (published, default, season)), default=None)
    label = season
    if season and season < newest:
        label = f"{season} (the past season)"
        no_today = _SEASON_WORDS["fallback_no_games"][1]  # a past season, whatever chose it
    elif season and published:
        no_today = _NEXT_NO_TODAY if season > published else _IDLE_NO_TODAY
    values = {"season": season, "next_season": published or "the next season", "opponent": opponent}
    return basis.format(**{**values, "season": label}), no_today.format(**values)


def _data(
    body: dict[str, Any],
    defender_name: str | None,
    columns: list[str] | None,
    graded_by: str | None,
    rows: list[record.Row],
    default_season: str | None = None,
) -> dict[str, Any]:
    target = body.get("target") or {}
    season = body.get("season")
    opponent = target.get("opponent")
    shown, graded = record.shown_columns(body, columns, graded_by)
    raw_players = body.get("players") or []

    players = []
    for player in raw_players:
        own = [row for row in rows if row.player is player]
        # Each player's own aggregate over his games, the web's per-column figure for one player.
        aggregates = {column: record.aggregate(own, column).difference for column in shown}
        players.append(
            {
                "name": player.get("name"),
                "team": player.get("tricode"),
                **({"position": player["position"]} if "position" in player else {}),
                "games": len(player.get("games") or []),
                "minutes": record.minutes_sample(own),
                "shares": [
                    _share(s, season) for s in player.get("shares") or [] if s.get("slice_key") is not None
                ],
                "vs_own_average": [
                    {
                        "column": c,
                        "change": record.change_of(c),
                        "mean_difference": record.signed(aggregates[c]),
                    }
                    for c in shown
                ],
                "_graded": aggregates.get(graded) if graded else None,
            }
        )
    players.sort(key=lambda p: (p["_graded"] is None, -(p["_graded"] or 0), p["name"] or ""))
    for p in players:
        del p["_graded"]

    kept_played = body.get("games_considered") or {}
    today = body.get("today")
    summary_body = body.get("summary") or {}
    without_position = summary_body.get("players_without_position")
    limits = _limits(
        season, opponent, kept_played, players, without_position, _fallback_season(season, raw_players)
    )
    basis, no_today = _season_words(
        season, body.get("season_reason"), body.get("published_season"), opponent, default_season
    )
    data: dict[str, Any] = {
        "season": season,
        "season_basis": basis,
        "draft": {
            "title": target.get("title"),
            "opponent": opponent,
            "qualifiers": [
                {**qualifier_display(q), "league_share": league_share(q, raw_players, season)}
                for q in target.get("qualifiers") or []
            ],
            "conditions": _condition_words(target.get("conditions"), defender_name, opponent),
        },
        "columns": shown,
        "graded_by": graded,
        "summary": {
            "players": summary_body.get("players", len(players)),
            "games": summary_body.get("games", sum(p["games"] for p in players)),
            **({} if without_position is None else {"players_without_position": without_position}),
            "columns": [record.column_summary(rows, column) for column in shown],
        },
        "games_considered": {"played": kept_played.get("played"), "kept": kept_played.get("kept")},
        "players": players,
        "today": None if today is None else _today(today),
        "today_missing": None if today is not None else no_today,
        "proxy": body.get("proxy"),
        "limits": limits,
    }
    return data


def _share(share: dict[str, Any], season: str | None) -> dict[str, Any]:
    """A player's share, carrying `diet_season` only when it was read from another season's Diet."""

    shown = share_display(share)
    if share.get("diet_season") not in (None, season):
        shown["diet_season"] = share["diet_season"]
    return shown


def _fallback_season(season: str | None, players: list[dict[str, Any]]) -> str | None:
    """The season a thin Diet falls back to (crf04/statsplus#417): the one before the Backtest season,
    once the backend says which season each share came from. None keeps the earlier wording."""

    if season not in SEASONS[1:]:
        return None
    if not any("diet_season" in share for player in players for share in player.get("shares") or []):
        return None
    return SEASONS[SEASONS.index(season) - 1]


def league_share(qualifier: dict[str, Any], players: list[dict[str, Any]], season: str | None) -> str | None:
    """The league average share of a Qualifier's slice, from the first Backtest player carrying it for the
    Backtest season, else from a fallback season's share, named."""

    if "slice_key" not in qualifier:
        return None  # a Position or Average Qualifier has no slice, so no league share
    carried = [
        share
        for player in players
        for share in player.get("shares") or []
        if (share.get("base"), share.get("slice_key")) == (qualifier["base"], qualifier["slice_key"])
        and share.get("league_average_share") is not None
    ]
    for share in carried:
        if share.get("diet_season") in (None, season):
            return threshold_text(share["league_average_share"])
    if carried:
        return f"{threshold_text(carried[0]['league_average_share'])}, {carried[0]['diet_season']} Diet"
    return None


def _today(today: dict[str, Any]) -> dict[str, Any]:
    game = today.get("game") or {}
    status = game.get("status") or {}
    return {
        "game": f"{(game.get('away') or {}).get('tricode')} @ {(game.get('home') or {}).get('tricode')}",
        "state": status.get("state"),
        "tip": tip_text(status),
        "fit_count": today.get("fit_count"),
    }


def _limits(
    season: str | None,
    opponent: str | None,
    considered: dict[str, Any],
    players: list[dict[str, Any]],
    without_position: int | None = None,
    fallback_season: str | None = None,
) -> list[str]:
    limits = []
    played = considered.get("played")
    previous = earlier_season_pointer(season)
    thin = previous is not None and (played or 0) < THIN_SEASON_GAMES
    if thin and played:
        limits.append(f"{opponent} has played {_count(played, 'game')} in {season}; {previous}")
    if not played:
        limits.append(
            f"{opponent} has played no Regular Season games in {season} yet, so the Backtest is empty"
            + (f"; {previous}" if thin else ".")
        )
    elif not considered.get("kept"):
        limits.append(f"The Conditions keep none of {opponent}'s {season} games, so the Backtest is empty.")
    elif not players:
        limits.append(
            f"No player who faced {opponent} in {season} fits every Qualifier in the games kept, so the "
            "Backtest is empty."
        )
    if without_position is not None:
        limits.append(f"{no_position_text(without_position)}.")
    if fallback_season:
        limits.append(
            "Players fit on their own Diet shares for the Backtest season; where that Diet is thin, the "
            f"{fallback_season} shares decide, and each such share is labelled."
        )
    else:
        limits.append(
            "Players fit on their season Diet shares; players whose Diet is thin are left out, as in the Lab."
        )
    return limits


def no_position_text(n: int) -> str:
    verb = "was" if n == 1 else "were"
    return f"{_count(n, 'player')} {verb} left out because NBA.com lists no Position for them"


def minutes_text(minutes: dict[str, Any]) -> str:
    season = minutes["season_per_game"]
    own = f"season {season} a game" if season is not None else "season minutes not reported"
    if minutes["total"] is None:
        return f"minutes not reported ({own})"
    return f"{minutes['total']} minutes ({minutes['per_game']} a game; {own})"


def _count(n: Any, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _lines(d: dict[str, Any]) -> list[str]:
    draft, summary, considered = d["draft"], d["summary"], d["games_considered"]
    season, opponent = d["season"], draft["opponent"]
    rules = "; ".join(
        qualifier_text(q) + (f" (league average {q['league_share']})" if q["league_share"] else "")
        for q in draft["qualifiers"]
    )
    conditions = "; ".join(draft["conditions"]) or "none"
    lines = [
        f"{season} Backtest of the Draft Target '{draft['title']}' (opponent {opponent}; Qualifiers: {rules}; "
        f"Conditions: {conditions}). Nothing was saved.",
        *([d["season_fallback"]] if "season_fallback" in d else []),
        f"{d['season_basis']}: {_count(summary['players'], 'player')} fit, over {_count(summary['games'], 'game')} against "
        f"{opponent}"
        + (
            f" ({no_position_text(summary['players_without_position'])})"
            if "players_without_position" in summary
            else ""
        )
        + f"; {opponent} games: played {considered['played']}, kept {considered['kept']} by the Conditions.",
    ]
    if summary["columns"]:
        if any(c[k] is not None for c in summary["columns"] for k in ("mean_difference", "hit_rate")):
            stats = "; ".join(record.summary_text(c) for c in summary["columns"])
        else:
            stats = "no games to compare with own averages"
        lines.append(
            f"{season} summary (graded by {d['graded_by']}; columns {', '.join(d['columns'])}; {record.HIT_RATE}): "
            f"{stats}."
        )
    for p in d["players"]:
        shares = "".join(
            f"{s['slice']} {s['share']} (league {s['league_average']})"
            + (f" ({s['diet_season']} Diet)" if "diet_season" in s else "")
            + "; "
            for s in p["shares"]
        )
        margins = ", ".join(
            f"{m['column']} {m['change']} {m['mean_difference'] or 'no value'}" for m in p["vs_own_average"]
        )
        lines.append(
            f"  {p['name']} ({p['team']}{position_suffix(p)}): {_count(p['games'], 'game')}, "
            f"{minutes_text(p['minutes'])} vs {opponent} in {season}; {shares}"
            f"change vs his own {season} season: {margins}."
        )
    today = d["today"]
    if today is None:
        lines.append(f"Today: {d['today_missing']}.")
    else:
        tip = f", {today['tip']}" if today["tip"] else ""
        lines.append(
            f"Today: {opponent} plays in {today['game']} ({today['state']}{tip}); "
            f"{_count(today['fit_count'], 'opposing player')} fitting every Qualifier."
        )
    lines.append(f"Proxy: {d['proxy']}")
    lines.append(record.RECORD_LINE)
    return lines + limit_lines(d["limits"])
