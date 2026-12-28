"""A Selected Season (crf04/statsplus#330) and CourtAI's default season (crf04/statsplus#348).

Under an explicit season the backend adds `season_context: {selected_season, published_season}`. With
no season named, `get_slate`, `get_matchup` and the game-log tools read the season the matching web page
reads (`page_default`), and name it on the request only when it is not the Published Season, so the
backend answers it as a selection. The answer says which season it read: one chosen in place of
CourtAI's default, or the default when it is not the Published Season; then its own sample and each
trailing input with its own season and team games. A season the backend does not offer is
`503 season_unavailable`: said in words, never answered from another season.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal, get_args

from statsplus_mcp.api import APIError
from statsplus_mcp.provenance import _stream_groups, chosen_words, raw_block
from statsplus_mcp.tools.matchup_reading import TRAILING_FAMILIES, trailing_of
from statsplus_mcp.vocabulary import season_for_date

SEASON = re.compile(r"\d{4}-\d{2}")

# The values statsplus-frontend `src/seasonsApi.js` accepts in a `/games/seasons` choice.
_CHOICE_MODES = ("published", "retained", "unpublished")
_FAMILY_STATES = ("serving", "trailing", "unavailable")
_FAMILY_REASONS = ("window_not_ready", "season_not_composed", "readiness_not_met", "upstream_missing")

_UNREAD = object()

# The only seasons a Backtest reads (crf04/statsplus#104).
BacktestSeason = Literal["2025-26", "2026-27"]
BACKTEST_SEASONS = get_args(BacktestSeason)


class DefaultSeasons:
    """CourtAI's default season for one tool call, when it is not the Published Season, else None
    (crf04/statsplus#348). `/games/seasons` is read at most once, so a call's cache key and its answer
    name the same season. A failed read raises its error on every ask that chooses a season, so no answer
    reads another in its place (crf04/statsplus#644); an ask whose season is `chosen` already only words
    the answer, and goes on without. A tool asks only once its inputs are valid, so a refused input never
    reaches the backend."""

    def __init__(self, read: Callable[[], Awaitable[Any]] | None, today: str) -> None:
        self._read = read
        self._today = today
        self._seasons: Any = _UNREAD

    async def for_date(self, date: str | None, chosen: str | None = None) -> str | None:
        """The season a web page about `date` (today when None) reads with none named: the newest offered
        season not after `date`'s (`page_default`). `chosen` is the season the call reads whatever this says."""

        if self._read is None:
            return None
        if self._seasons is _UNREAD:
            try:
                self._seasons = await self._read()
            except APIError as error:
                self._seasons = error
        if isinstance(self._seasons, APIError):
            if chosen:
                return None
            raise self._seasons
        return page_default(self._seasons, season_for_date(date or self._today))

    async def backtest_for_date(self, date: str | None, chosen: str | None = None) -> str | None:
        """The season a Backtest about `date` names: CourtAI's default season, or the Published Season when
        that is the default, so a Backtest never falls to the backend's own default while the fits read
        another season (crf04/statsplus#446). None when it is not a Backtest season or none was read."""

        default = await self.for_date(date, chosen)
        if default is None and _offered(self._seasons) is not None:
            default = self._seasons.get("default_season")
        return default if default in BACKTEST_SEASONS else None


# The Published Season as the default: the request names no season.
PUBLISHED = DefaultSeasons(None, today="")


def page_default(seasons: Any, ceiling: str) -> str | None:
    """The season a web page reads with no season named, when it is not the Published Season
    (statsplus-frontend `pageDefaultSeason`): the newest season `/games/seasons` offers in `choices` not
    after `ceiling`, if it is newer than the Published Season (`default_season`). None otherwise, and for
    a list the web app's decoder would refuse, so the request names no season, as before."""

    offered = _offered(seasons)
    newest = max((season for season in offered or () if season <= ceiling), default=None)
    published = seasons.get("default_season") if offered else None
    return newest if newest and (published is None or newest > published) else None


def _offered(seasons: Any) -> list[str] | None:
    """The seasons a `/games/seasons` list offers in `choices`, decoded as statsplus-frontend
    `src/seasonsApi.js` decodes them: [] from a backend that predates `choices`, None for a list the web
    app refuses, which its pages read as the Published Season."""

    if not (
        isinstance(seasons, dict)
        and isinstance(seasons.get("seasons"), list)
        and all(_is_season(season) for season in seasons["seasons"])
        and (seasons.get("default_season") is None or isinstance(seasons["default_season"], str))
    ):
        return None
    if "choices" not in seasons:
        return []
    choices = seasons["choices"]
    if not (isinstance(choices, list) and all(_is_choice(choice) for choice in choices)):
        return None
    offered = [choice["season"] for choice in choices]
    return offered if len(set(offered)) == len(offered) else None


def _is_choice(choice: Any) -> bool:
    if not (
        isinstance(choice, dict)
        and _is_season(choice.get("season"))
        and choice.get("mode") in _CHOICE_MODES
        and isinstance(choice.get("families"), dict)
        and all(_is_family(family) for family in choice["families"].values())
    ):
        return False
    if "team_games" not in choice:
        return True
    games = choice["team_games"]
    return (
        isinstance(games, dict)
        and _is_count(games.get("min"))
        and _is_count(games.get("max"))
        and games["min"] <= games["max"]
    )


def _is_family(family: Any) -> bool:
    """A family serves no season exactly when it is unavailable."""

    if not (isinstance(family, dict) and family.get("state") in _FAMILY_STATES):
        return False
    if family["state"] == "unavailable":
        served = "served_season" in family and family["served_season"] is None
    else:
        served = _is_season(family.get("served_season"))
    return served and ("reason" not in family or family["reason"] in _FAMILY_REASONS)


def _is_season(value: Any) -> bool:
    return isinstance(value, str) and SEASON.fullmatch(value) is not None


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def context_of(body: dict[str, Any] | None, default_season: str | None = None) -> dict[str, str] | None:
    """The body's `season_context` when it names both seasons, with CourtAI's `default_season` when that
    is not the Published Season; None with no season named on the request."""

    raw = (body or {}).get("season_context")
    if not isinstance(raw, dict):
        return None
    selected, published = raw.get("selected_season"), raw.get("published_season")
    if not (isinstance(selected, str) and selected and isinstance(published, str) and published):
        return None
    context = {"selected_season": selected, "published_season": published}
    if default_season and default_season != published:
        context["default_season"] = default_season
    return context


def departing(body: dict[str, Any] | None, default_season: str | None = None) -> dict[str, str] | None:
    """The body's season context when the answer states its season (`chosen_words`), else None."""

    context = context_of(body, default_season)
    return context if context and chosen_words(context) is not None else None


def trailing(body: dict[str, Any], selected: str) -> list[dict[str, Any]]:
    """Each input the answer read from a season other than the selected one: its name, its season and
    its sample, the backend's `team_games` ({min, max} governed games per team in that season) or None
    when it is not reported. A backend that predates `trailing` names the inputs only through their
    provenance, so none of them has a reported sample; a cutoff date is never a sample."""

    if isinstance(body.get("trailing"), list):
        return [
            {
                "input": TRAILING_FAMILIES[e["family"]],
                "season": e["serving_season"],
                "team_games": _team_games(e),
            }
            for e in trailing_of(body)
        ]
    groups = _stream_groups((raw_block(body) or {}).get("generation") or [], selected)
    return [{"input": g["name"], "season": g["season"], "team_games": None} for g in groups if g["season"]]


def _team_games(entry: dict[str, Any]) -> dict[str, int] | None:
    raw = entry.get("team_games")
    if not isinstance(raw, dict):
        return None
    low, high = raw.get("min"), raw.get("max")
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (low, high)):
        return None
    return {"min": low, "max": high}


def _trailing_words(entry: dict[str, Any]) -> str:
    games = entry["team_games"]
    if games is None:
        sample = "sample not reported"
    elif games["min"] == games["max"]:
        sample = f"{games['min']} games per team"
    else:
        sample = f"{games['min']}–{games['max']} games per team"
    return f"Trailing input: {entry['input']}, {entry['season']} season, {sample}."


def for_selection(body: dict[str, Any] | None, default_season: str | None = None) -> dict[str, Any] | None:
    """Any answer's season choice: None unless it reads a season other than CourtAI's default, or a default
    that is not the Published Season. Its `words` go in the answer's own text, so they survive
    STATSPLUS_HIDE_DATA_AGE dropping the footer."""

    context = departing(body, default_season)
    if context is None:
        return None
    inputs = trailing(body or {}, context["selected_season"])
    return {**context, "trailing": inputs, "words": [chosen_words(context), *map(_trailing_words, inputs)]}


def for_game_logs(
    body: dict[str, Any], player_games: int | None, matched_games: int, default_season: str | None = None
) -> dict[str, Any] | None:
    """A game-log answer's season choice, which also states his own sample."""

    choice = for_selection(body, default_season)
    if choice is None:
        return None
    selected = choice["selected_season"]
    games = player_games if isinstance(player_games, int) and not isinstance(player_games, bool) else 0
    sample = f"Sample: {games} {selected} game{'' if games == 1 else 's'} for him, {matched_games} matching the filters."
    words = choice["words"]
    return {
        **choice,
        "sample": {"season_games": games, "matched_games": matched_games},
        "words": [words[0], sample, *words[1:]],
    }


def unavailable_text(error: APIError) -> str | None:
    """`503 season_unavailable` for a selected season, in words; None for any other refusal."""

    details = error.details or {}
    selected, published = details.get("selected_season"), details.get("published_season")
    if error.code != "season_unavailable" or not selected:
        return None
    default = (
        f" CourtAI's published season is {published}; ask again with `season` '{published}' to read it."
        if published
        else ""
    )
    return (
        f"Season {selected} is not available in CourtAI yet, so there is no {selected} answer, and none from "
        f"another season in its place.{default}"
    )


def unscheduled_text(error: APIError, selected: str) -> str | None:
    """A backend's Unscheduled Matchup that does not take `season` yet refuses it as `400 invalid_input`
    naming it (crf04/statsplus-backend#583 adds it): said in words, never answered from another season.
    None for any other refusal."""

    if error.code != "invalid_input" or "season" not in (error.details or {}).get("parameters", []):
        return None
    return (
        f"CourtAI can't read {selected} for an Unscheduled Matchup yet, so there is no {selected} answer, and "
        "none from another season in its place. Ask again without `season` for CourtAI's default season, or "
        f"name a scheduled game to read it with {selected} evidence."
    )


# The refusals a read on CourtAI's default season falls back from, read again with no season named
# (crf04/statsplus#446): a default the backend cannot serve never breaks the tool.
_REFUSED_DEFAULT = ("season_unavailable", "season_after_game")


def refuses_default(error: APIError, sent: str | None) -> bool:
    """Whether a read that named CourtAI's default season `sent` reads again with none named."""

    return sent is not None and error.code in _REFUSED_DEFAULT


def fallback_words(default: str, read: str, error: APIError) -> str:
    """Why an answer reads `read` in place of CourtAI's default season, in its own text."""

    return (
        f"CourtAI's default season, {default}, could not be read ({error.message.rstrip('.')}), so this reads "
        f"{read} instead."
    )


def after_game_text(error: APIError) -> str | None:
    """`400 season_after_game`, in words: a later season's evidence never scores an earlier season's game,
    and no other season answers in its place. None for any other refusal."""

    details = error.details or {}
    selected, game = details.get("selected_season"), details.get("game_season")
    if error.code != "season_after_game" or not selected or not game:
        return None
    return (
        f"{selected} evidence can't score a {game} game: a game is read with its own season's schedule, "
        f"players, injuries and lines, so CourtAI gives no {selected} answer for it, and none from another "
        "season in its place. Ask again without `season` to read this game."
    )
