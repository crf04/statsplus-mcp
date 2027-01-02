"""Text/structured parity: every value in structuredContent must appear in the text.

A number is only found in its labelled context. A bare "30 anywhere in the text"
check is satisfied by the "1-30" scale text, so it could never catch a missing
rank; instead each numeric key names the words that must sit next to its value.

Containment alone cannot tell entries apart either: one driver's "nearest filter"
wording satisfies a check for every driver. So each entry of a list (a driver, a
slice, a game, a filter) must state all its own values, including those of its
nested objects, on one line of the text, in list order and within its parent
entry's lines.
"""

from __future__ import annotations

import re
from typing import Any

from statsplus_mcp.tools.game_logs import PBP_FRACTIONS, pbp_percent
from statsplus_mcp.tools.rotation import TEAM_RATES
from statsplus_mcp.vocabulary import percent_text

# Where an integer stands in the text, by the key that holds it. `{v}` is the value.
# A key not listed needs its own name right before the value ("PTS 31", "MIN 38").
INT_CONTEXT: dict[str, tuple[str, ...]] = {
    "opponent_rank": (r"\branks? {v}(?![\d.\-–])",),
    "opp_rank": (r"\bopp rank {v}(?![\d.\-–])",),
    "rank_in_base": (r"\(#{v} in ",),
    "id": (r"\bID {v}: ",),
    "game_count": (r"\b{v} games\b",),
    "games": (r"(?<![\d.]){v} (?:team )?games?\b",),
    "periods": (r"(?<![\d.]){v} periods\b",),
    "min_score": (r"\+{v}% or more, or -{v}% or less",),
    "excluded_thin": (r"\({v} low-confidence\b",),
    "live_count": (r"\b{v} live\b",),
    "players": (r"(?<![\d.]){v} players?\b",),
    "games_played": (r"\bover {v} games?\b",),
    "prior_games_played": (
        r"; [\d.]+ over {v} in \d{{4}}-\d{{2}}\b",
        r"\bover {v} games? in \d{{4}}-\d{{2}}\b",
    ),
    "missing_logs": (r"(?<![\d.]){v} games? played without a game log",),
    "fit_count": (r"(?<![\d.]){v} opposing players?\b",),
    "last_n": (r"\b[Ll]ast {v}\b",),
    "low": (r"(?<![\d.]){v}-\d+ minutes",),
    "high": (r"-{v} minutes",),
    "flagged_spots": (r"(?<![\d.]){v} flagged spots?\b",),
    "beat": (r"\bin {v} of \d+ games\b",),
    "teammates": (r"(?<![\d.]){v} rotation teammates?\b",),
    "scored_rows": (r"(?<![\d.]){v} scored rows\b",),
    "flagged_rows": (r"(?<![\d.]){v} flagged\b",),
    "insufficient_rows": (r"(?<![\d.]){v} insufficient\b",),
    "incomplete_rows": (r"(?<![\d.]){v} without complete on/off evidence\b",),
    "unflagged_rows": (r"(?<![\d.]){v} not flagged\b",),
    "on_floor_minutes": (r"(?<![\d.]){v} on-floor minutes\b",),
    "off_floor_minutes": (r"(?<![\d.]){v} off-floor minutes\b",),
    "spots_left_out": (r"(?<![\d.]){v} flagged spots? left out\b",),
    "players_left_out": (r"(?<![\d.]){v} players? left out\b",),
    "cases_left_out": (r"(?<![\d.]){v} cases? left out\b",),
    "players_without_position": (
        r"(?<![\d.]){v} players? (?:was|were) left out because NBA\.com lists no Position",
    ),
    "player_games": (r"(?<![\d.]){v} player-games\b",),
    "closing_games": (r"(?<![\d.]){v} of the \d+ games had a closing line\b",),
    "games_with_report": (r"(?<![\d.]){v} of \d+ [A-Z]{{3}} games in the range had a stored report\b",),
    "excluded_games": (r"\({v} other [A-Z]{{3}} games? of his\b",),
    "games_without": (r"(?<![\d.]){v} games? without\b",),
    "games_with": (r"(?<![\d.]){v} games? with\b",),
    "starts_without": (r"\bstarted {v} of\b",),
    "starts_with": (r"\bvs {v} of \d+ games? with\b",),
    "games_asked": (r"(?<![\d.]){v} asked games?\b",),
    "games_other": (r"(?<![\d.]){v} other games?\b",),
    "games_mixed": (r"(?<![\d.]){v} mixed games?\b",),
    "starts_asked": (r"\bstarted {v} of\b",),
    "starts_other": (r"\bvs {v} of \d+ other games?\b",),
    "missing_games": (r"(?<![\d.]){v} games? without him (?:have|has) no stored rotation\b",),
    "over": (r"\bOver \+?{v}(?!\d|\.\d)",),
    # get_board's pulled lines, "9.5 -120/+100"
    "over_price": (r"(?<![\d.])\+?{v}/",),
    "under_price": (r"/\+?{v}(?![\d.])",),
    "pulled_left_out": (r"(?<![\d.]){v} more pulled lines\b",),
    "under": (r"\bUnder \+?{v}(?!\d|\.\d)",),
    "posted_by": (r"\bposted by {v} of \d+ sources?\b",),
    "source_count": (r"\bposted by \d+ of {v} sources?\b",),
    "season_average_games": (r"\bgames had a closing line and {v} had none\b",),
    "uncounted_games": (r"\bgames had a closing line and {v} had none, which are not counted\b",),
    "season_games": (r"(?<![\d.]){v} \d{{4}}-\d{{2}} games? for him\b",),
    "matched_games": (r"\b{v} matching the filters\b",),
    "team_games.min": (r"(?<![\d.]){v}(?:–\d+)? games per team\b",),
    "team_games.max": (r"(?:(?<![\d.])|\d–){v} games per team\b",),
    "age_minutes": (r"(?<![\d.]){v} min old\b",),
    "shown": (r"\bShown: {v} of \d+ players\b",),
    "omitted": (r"\bOmitted: {v} players?\b",),
    "disagreements": (r"≠ on {v} of the \d+ shown\b",),
    "left_out": (r"(?<![\d.]){v} players? whose sources post the same line\b",),
    "players_unnamed": (r"(?<![\d.]){v} (?:more )?[A-Z]{{3}} players?\b",),
    "possession_games": (r"(?<![\d.]){v} with possessions\b",),
    # get_rotation's team results in a split (crf04/statsplus#635)
    "wins": (r"\brecord {v}-\d+",),
    "losses": (r"\brecord \d+-{v}\b",),
    "games_missing": (r"\({v} missing from the ledger\)",),
    "points": (r"(?<![\d.]){v}-\d+, margin\b",),
    "opponent_points": (r"\b\d+-{v}, margin\b",),
    "rest_days": (r"(?<![\d.]){v} days? of rest\b",),
    "margin": (r"\bmargin \+?{v}(?!\d)",),
    "team_games": (r"\bof {v} [A-Z]{{3}} games\b",),
    "games_included": (r"\bcovers {v} of\b",),
    "split_games": (r"\bin {v} games?\b",),
    "watching": (r"\bholds {v} of \d+ players\b",),
    "watchlist_limit": (r"\bholds \d+ of {v} players\b",),
    "watchlist_size": (r"(?<![\d.]){v} watched players\b",),
    "games_covered": (r"(?<![\d.]){v} of \d+ games have play-by-play\b",),
    "games_total": (r"\b\d+ of {v} games have play-by-play\b",),
    # get_minutes' track record and a date's score: "25 of 34 flags hit" (crf04/statsplus#574)
    "flag_hits": (r"(?<![\d.]){v} of \d+ flags hit\b",),
    "record.flags": (r"\b\d+ of {v} flags hit\b",),
    "score.flags": (r"\b\d+ of {v} flags hit\b",),
    "book_only_unnamed": (r"(?<![\d.]){v} players? with (?:a )?sportsbook lines? (?:isn't|aren't) shown\b",),
}


def _float_forms(value: float, key: str | None = None) -> set[str]:
    forms = {str(value), f"{value:g}", percent_text(value)}
    if (
        key in PBP_FRACTIONS or key in TEAM_RATES
    ):  # a fraction stated as a percent (crf04/statsplus#562, #635)
        forms.add(pbp_percent(value))
    if value == int(value):
        forms.add(str(int(value)))
    return forms


def _int_found(key: str | None, value: int, text: str) -> bool:
    if key in ("games_played", "prior_games_played") and value == 0:
        # get_injuries: no minutes that season, so no games to state; a line states the other season's, or none
        patterns = ("no regular-season minutes on record", r"\bmin per game over \d+ games? in ")
    elif key in INT_CONTEXT:
        patterns = INT_CONTEXT[key]
    elif key:
        # Its name right before it, or as a JSON key: a tool that hands back another tool's arguments
        # (delete_target's save_target arguments) states them as JSON.
        patterns = (rf"\b{re.escape(key)}:? {{v}}(?!\d|\.\d)", rf'"{re.escape(key)}": {{v}}(?!\d|\.\d)')
    else:
        patterns = (r"(?<![\d.]){v}(?![\d.])",)
    return any(re.search(pattern.format(v=value), text) for pattern in patterns)


def _range_stated(low: int, high: int, text: str) -> bool:
    """A rank range reads "ranks low-high" or, in words, "ranked low–high of 30" ("rank 8 of 30" for one)."""

    if low == high and re.search(rf"(?<![\d.])rank {low} of ", text):
        return True
    return f"ranks {low}-{high}" in text or f"ranked {low}–{high} of " in text


def _scalar_found(path: str, value: Any, text: str) -> bool:
    # A key too generic to place on its own ("min") is placed by its parent's name too.
    key = path if path in INT_CONTEXT else path.rpartition(".")[2]
    if isinstance(value, list):  # a rank range
        return _range_stated(value[0], value[1], text)
    if isinstance(value, int):
        return _int_found(key, value, text)
    if isinstance(value, float):
        return any(form in text for form in _float_forms(value, key))
    return value in text


def _entry_values(entry: dict[str, Any]) -> dict[str, Any]:
    """An entry's own values: its scalars, rank ranges and nested objects, not its nested lists."""

    values: dict[str, Any] = {}
    for key, value in entry.items():
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, dict):
            values.update({f"{key}.{k}": v for k, v in _entry_values(value).items()})
        elif isinstance(value, list):
            if key == "ranks" and len(value) == 2 and all(isinstance(v, int) for v in value):
                values[key] = value
        elif isinstance(value, (str, int, float)):
            values[key] = value
    return values


def _entry_line(values: dict[str, Any], lines: list[str], lo: int, hi: int) -> int | None:
    """The first line in [lo, hi) that states every one of an entry's values."""

    return next(
        (n for n in range(lo, hi) if all(_scalar_found(k, v, lines[n]) for k, v in values.items())), None
    )


def _anchor(data: list[Any], index: int, lines: list[str], path: str, cursor: int, hi: int) -> int | None:
    """The line an entry sits on: the first from `cursor` that states its own values.

    An entry that holds nested lists sits on the last such line that still has them stated below
    it, before the next entry's line. That skips earlier lines that merely name the entry (the
    opening "Bases in order: Shot types, ..." for a Base) for the line that lists it with its
    slices. When no candidate line has its nested entries stated, the first one is returned, and
    the nested entries are reported missing.
    """

    value = data[index]
    values = _entry_values(value)
    first = _entry_line(values, lines, cursor, hi)
    nested = [v for v in value.values() if isinstance(v, list)]
    if first is None or not nested:
        return first
    following = _entry_values(data[index + 1]) if index + 1 < len(data) else {}
    chosen = None
    at: int | None = first
    while at is not None:
        later = _entry_line(following, lines, at + 1, hi) if following else None
        end = hi if later is None else later
        if all(not _entries_missing(items, lines, path, at, end) for items in nested):
            chosen = at
        at = _entry_line(values, lines, at + 1, hi)
    return first if chosen is None else chosen


def _entries_missing(data: Any, lines: list[str], path: str, lo: int, hi: int) -> list[str]:
    """Entries whose own values no single line states, in list order, within the parent's lines.

    Entries are found in order (several may share a line), and an entry's nested
    lists are looked for only between its line and the next entry's, so two
    markets' identical drivers cannot vouch for each other.
    """

    missing: list[str] = []
    if isinstance(data, dict):
        for key, value in data.items():
            missing += _entries_missing(value, lines, f"{path}.{key}", lo, hi)
        return missing
    if not isinstance(data, list):
        return missing
    positions: list[int | None] = []
    cursor = lo
    for index, value in enumerate(data):
        values = _entry_values(value) if isinstance(value, dict) else {}
        at = _anchor(data, index, lines, f"{path}[{index}]", cursor, hi) if values else None
        if values and at is None:
            missing.append(f"{path}[{index}]: no line states all of {sorted(values)}")
        if at is not None:
            cursor = at
        positions.append(at)
    for index, value in enumerate(data):
        at = positions[index]
        later = [p for p in positions[index + 1 :] if p is not None]
        # Up to the next entry's line, or this line alone when they share it.
        end = (max(later[0], at + 1) if later else hi) if at is not None else hi
        scope = (lo, hi) if at is None else (at, end)
        missing += _entries_missing(value, lines, f"{path}[{index}]", *scope)
    return missing


# The one exemption: the backend's `provenance` block (crf04/statsplus#107), so a card or Claude can
# tie a stale stream to the facts it feeds and the owner can reproduce the answer from its
# Publications: at the top level, carried unchanged, and for get_slate its games' Matchup reads
# (`matchup_generation`, each entry as received, and each game's `matchup_provenance`: its sources
# and positions in that list). It is reproduction metadata (Publication ids, checksums, fences), not
# a fact of the answer; the facts it holds reach the text through the as-of footer, whose lines
# (`data_as_of`) stay checked like any other value. Its ids name Publications, never a game or a
# player, so "ids stay server-side" still holds.
# `data_age` (crf04/statsplus#155) is the cards' one-line summary of the footer the text already states
# (`data_as_of`, checked): its oldest date and its fresh/stale verdict, never a fact of its own.
# get_board's `no_vig` (crf04/statsplus#490) is in structuredContent on every call and in the text only when the
# caller asks with `no_vig`, so the answer without it stays as it was; tests/test_board.py pins its text.
# Its `moves` (crf04/statsplus#491) is positional cells in the same shape, each beside its row's cell in the text;
# tests/test_board_moves.py pins both.
EXEMPT = {"provenance", "matchup_generation", "data_age", "no_vig", "moves"}
EXEMPT_PER_GAME = {"matchup_provenance"}


def _without_provenance(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    data = {key: value for key, value in data.items() if key not in EXEMPT}
    if isinstance(data.get("games"), list):
        data["games"] = [
            {k: v for k, v in g.items() if k not in EXEMPT_PER_GAME} if isinstance(g, dict) else g
            for g in data["games"]
        ]
    return data


def missing_from_text(data: Any, text: str, path: str = "$") -> list[str]:
    """Paths whose values the text does not state. Booleans and nulls are checked by dedicated tests."""

    if path == "$":
        data = _without_provenance(data)
    lines = text.splitlines()
    missing = _missing_anywhere(data, text, path, None)
    if "\nEvery player below: report time " in text:
        # get_injuries says the times its rows share once, above them: no row's line repeats them.
        shared = {"report_time", "retrieved_at"}
        rows = [{k: v for k, v in row.items() if k not in shared} for row in data["injuries"]]
        data = {**data, "injuries": rows}
    return missing + _entries_missing(data, lines, path, 0, len(lines))


def _missing_anywhere(data: Any, text: str, path: str, key: str | None) -> list[str]:
    """Paths whose values appear nowhere in the text, each number in its labelled context."""

    missing: list[str] = []
    if isinstance(data, dict):
        for child_key, value in data.items():
            placed = f"{key}.{child_key}" if f"{key}.{child_key}" in INT_CONTEXT else child_key
            missing += _missing_anywhere(value, text, f"{path}.{child_key}", placed)
    elif isinstance(data, list):
        if key == "ranks" and len(data) == 2 and all(isinstance(v, int) for v in data):
            if not _range_stated(data[0], data[1], text):
                missing.append(f"{path}={data}")
            return missing
        for index, value in enumerate(data):
            missing += _missing_anywhere(value, text, f"{path}[{index}]", key)
    elif isinstance(data, bool) or data is None:
        pass
    elif isinstance(data, int):
        if not _int_found(key, data, text):
            missing.append(f"{path}={data}")
    elif isinstance(data, float):
        if not any(form in text for form in _float_forms(data, key)):
            missing.append(f"{path}={data}")
    elif isinstance(data, str) and data not in text:
        missing.append(f"{path}={data!r}")
    return missing
