"""A Selected Season (crf04/statsplus#330): an answer read from a season the caller chose by name.

Under an explicit selection the backend adds `season_context: {selected_season, published_season}`.
When the two differ, the answer says which season was chosen, that CourtAI's default is still the
Published Season, its own sample, and each trailing input with its own season and games. A season
the backend does not offer is `503 season_unavailable`: said in words, never answered from another
season.
"""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import APIError
from statsplus_mcp.provenance import _stream_groups, chosen_words, raw_block


def context_of(body: dict[str, Any] | None) -> dict[str, str] | None:
    """The body's `season_context` when it names both seasons; None with no explicit selection."""

    raw = (body or {}).get("season_context")
    if not isinstance(raw, dict):
        return None
    selected, published = raw.get("selected_season"), raw.get("published_season")
    if not (isinstance(selected, str) and selected and isinstance(published, str) and published):
        return None
    return {"selected_season": selected, "published_season": published}


def departing(body: dict[str, Any] | None) -> dict[str, str] | None:
    """The body's `season_context` when the selected season is not the default one, else None."""

    context = context_of(body)
    return context if context and context["selected_season"] != context["published_season"] else None


def trailing(body: dict[str, Any], selected: str) -> list[dict[str, str]]:
    """Each input the answer read from a season other than the selected one, as the footer groups it:
    its name, its season and the date its games run through."""

    groups = _stream_groups((raw_block(body) or {}).get("generation") or [], selected)
    return [{"input": g["name"], "season": g["season"], "through": g["date"]} for g in groups if g["season"]]


def for_game_logs(
    body: dict[str, Any], player_games: int | None, matched_games: int
) -> dict[str, Any] | None:
    """A game-log answer's season choice: None unless the selected season departs from the default."""

    context = departing(body)
    if context is None:
        return None
    selected = context["selected_season"]
    games = player_games if isinstance(player_games, int) and not isinstance(player_games, bool) else 0
    inputs = trailing(body, selected)
    words = [
        chosen_words(context),
        f"Sample: {games} {selected} game{'' if games == 1 else 's'} for him, {matched_games} matching the filters.",
        *(
            f"Trailing input: {t['input']}, from the {t['season']} season, games through {t['through']}."
            for t in inputs
        ),
    ]
    return {
        **context,
        "sample": {"season_games": games, "matched_games": matched_games},
        "trailing": inputs,
        "words": words,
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
