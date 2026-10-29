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
from typing import Any

from statsplus_mcp.api import APIError
from statsplus_mcp.provenance import _stream_groups, chosen_words, raw_block
from statsplus_mcp.tools.matchup_reading import TRAILING_FAMILIES, trailing_of

SEASON = re.compile(r"\d{4}-\d{2}")

# Reads CourtAI's default season for one call when it is not the Published Season, else None; a tool
# awaits it only once its inputs are valid, so a refused input never reaches the backend.
DefaultSeason = Callable[[], Awaitable[str | None]]


async def read_published() -> None:
    """The Published Season as the default: the request names no season."""

    return None


def page_default(seasons: Any, ceiling: str) -> str | None:
    """The season a web page reads with no season named, when it is not the Published Season
    (statsplus-frontend `pageDefaultSeason`): the newest season `/games/seasons` offers in `choices` not
    after `ceiling`, if it is newer than the Published Season (`default_season`). None otherwise, and for
    a list the web app's decoder would refuse, so the request names no season, as before."""

    if not isinstance(seasons, dict):
        return None
    choices, published = seasons.get("choices"), seasons.get("default_season")
    if not isinstance(choices, list) or not (published is None or isinstance(published, str)):
        return None
    offered = [choice.get("season") if isinstance(choice, dict) else None for choice in choices]
    if not all(isinstance(season, str) and SEASON.fullmatch(season) for season in offered):
        return None
    newest = max((season for season in offered if season <= ceiling), default=None)
    return newest if newest and (published is None or newest > published) else None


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
        f" CourtAI's published season is {published}; ask again without `season` to read it."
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
