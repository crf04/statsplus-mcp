"""The as-of footer (crf04/statsplus#107): which data an answer was read from, and how old it is.

The backend returns a `provenance` block (`generation`: one Publication read per stream;
`sources`: the non-Publication dependencies) from every route this server reads. The MCP never
judges freshness itself: a stream's `freshness` and a source's `status` are the backend's labels.
It only names the streams for people, groups them by cutoff date in US Eastern, and states ages
(`age_seconds`, or the time since a source's `retrieved_at`), or for a stale stream its `coverage_gap`
(crf04/statsplus#623) as sent: the last day covered, the answer's teams' missing games, and the cause.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from statsplus_mcp.resolve import TEAM_NAMES
from statsplus_mcp.vocabulary import and_join

EASTERN = ZoneInfo("America/New_York")  # the user's timezone: the Slate date convention

DIET_STREAMS = {
    "synergy_play_types": "play-type Diets",
    "exact_shot_zones": "shot-zone Diets",
    "grouped_shot_types": "shot-type Diets",
    "player_assist_locations": "assist-location Diets",
}
STREAM_NAMES = {"player_game_logs": "game logs", "player_per36": "per-36 rates"}
# Opponent team-window streams, by key prefix (the window, `_season` or `_l15`, follows it).
WINDOW_STREAMS = {
    "traditional_opponent": "team defense",
    "synergy_play_types_opponent": "play-type defense",
    "exact_shot_zones_opponent": "shot-zone defense",
    "grouped_shot_types_opponent": "shot-type defense",
    "assist_locations": "assist-location defense",
}
WINDOW_WORDS = {"season": "Season", "l15": "Last 15"}
SOURCE_NAMES = {"schedule": "schedule", "pool": "player pool", "injuries": "injuries"}
NAME_ORDER = [
    "game logs",
    "per-36 rates",
    "Diets",
    *DIET_STREAMS.values(),
    *WINDOW_STREAMS.values(),
]
UNAVAILABLE_SOURCE = ("missing", "unavailable")
NO_AGE = "age not reported"
# A source read at a known time with no status: the backend gave no verdict (e.g. one player-pool
# provider answered and another did not), so its age is stated and no verdict is invented.
NO_VERDICT = "freshness not reported"
STALE_ADVICE = "State this once, in a closing line of any answer that uses them."
GAP_LEAD = ", through "
REASON_WORDS = {"provider_data_delayed": "NBA.com data delayed"}


def raw_block(body: dict[str, Any] | None) -> dict[str, Any] | None:
    """An /api body's `provenance` object as received but for each read's `coverage_gap` (`_known_gap`),
    for the structured content; None from an older backend that sends no shared block (the Matchup's
    older stream-keyed entries alone are not one)."""

    raw = (body or {}).get("provenance")
    if not isinstance(raw, dict) or ("generation" not in raw and "sources" not in raw):
        return None
    reads = raw.get("generation") or []
    if any("coverage_gap" in read for read in reads):
        raw = {**raw, "generation": [_known_gap(read) for read in reads]}
    return raw


def _tricode(value: Any) -> str:
    if value not in TEAM_NAMES:
        raise ValueError(value)
    return value


def _known_gap(read: dict[str, Any]) -> dict[str, Any]:
    """A read with its `coverage_gap` as the footer states it, without game ids, which stay server-side;
    or without the gap when any of it cannot be read, so the line keeps the age."""

    gap = read.get("coverage_gap")
    rest = {key: value for key, value in read.items() if key != "coverage_gap"}
    try:
        games = gap["missing_games"]
        known = {
            "through": date.fromisoformat(gap["through"]).isoformat(),
            "missing_games": None
            if games is None
            else [
                {
                    "date": date.fromisoformat(game["date"]).isoformat(),
                    "away": _tricode(game["away"]),
                    "home": _tricode(game["home"]),
                }
                for game in games
            ],
            "reason": gap.get("reason") if isinstance(gap.get("reason"), str) else None,
        }
    except (KeyError, TypeError, ValueError):
        return rest
    return {**rest, "coverage_gap": known}


def block_of(body: dict[str, Any] | None) -> dict[str, Any] | None:
    """The shared block the footer renders from: `generation` and `sources` only. The Matchup
    routes keep their older stream-keyed entries in the same object; the footer ignores those."""

    raw = raw_block(body)
    if raw is None:
        return None
    return {"generation": raw.get("generation") or [], "sources": raw.get("sources") or {}}


# The fields of a Publication read that depend on when (or for which answer) it was read, not on the
# Publication: `coverage_gap` names the answer's own teams' missing games.
READ_TIME_FIELDS = ("age_seconds", "freshness", "coverage_gap")


def read_identity(read: dict[str, Any]) -> str:
    """The Publication a read is of: two reads are the same when they differ only in when they were
    read (`age_seconds`, and the `freshness` that follows from it), and an unavailable read is never
    the same as an available one. Fifteen Matchups read a second apart read one Publication once."""

    rest = {key: value for key, value in read.items() if key not in READ_TIME_FIELDS}
    return json.dumps([rest, read.get("freshness") == "unavailable"], sort_keys=True, default=str)


def _read_staleness(read: dict[str, Any]) -> tuple[int, float]:
    age = read.get("age_seconds")
    reported = isinstance(age, (int, float)) and not isinstance(age, bool)
    return {"fresh": 0, "stale": 1}.get(read.get("freshness"), 2), age if reported else float("inf")


def least_fresh(kept: dict[str, Any], read: dict[str, Any]) -> dict[str, Any]:
    """Of two reads of one Publication, the less fresh (stale over fresh, then the older or unreported
    age; `kept` on a tie): an answer never claims fresher data than it used. Its `coverage_gap` says
    only what both reads support, whatever their order: every game either names, or none when either
    names none (null); the cause both give; and no gap when one read has none."""

    chosen, other = (read, kept) if _read_staleness(read) > _read_staleness(kept) else (kept, read)
    gap, other_gap = chosen.get("coverage_gap"), other.get("coverage_gap")
    if gap == other_gap:
        return chosen
    if gap is None or other_gap is None:
        return {key: value for key, value in chosen.items() if key != "coverage_gap"}
    games, others = gap["missing_games"], other_gap["missing_games"]
    if games is not None:
        extra = [game for game in others or [] if game not in games]
        games = None if others is None else sorted([*games, *extra], key=lambda g: (g["date"], g["away"]))
    reason = gap["reason"] if gap["reason"] == other_gap["reason"] else None
    return {**chosen, "coverage_gap": {**gap, "missing_games": games, "reason": reason}}


def naming_no_games(block: dict[str, Any] | None) -> dict[str, Any] | None:
    """A block for an answer about many teams: each `coverage_gap` keeps its last day and cause only."""

    if block is None:
        return None
    return {
        **block,
        "generation": [
            {**read, "coverage_gap": {**read["coverage_gap"], "missing_games": None}}
            if "coverage_gap" in read
            else read
            for read in block["generation"]
        ],
    }


# How fresh a source's status is: a status outside these (the backend's own words) sits between.
SOURCE_RANK = {"fresh": 0, "stale": 2, "missing": 3, "unavailable": 3}


def _less_fresh(source: Any) -> tuple[int, str]:
    """A sort key: higher is less fresh (worse status, then an older or unreported retrieval)."""

    source = source if isinstance(source, dict) else {}
    status = source.get("status")
    # No status but a known retrieval time is no verdict: it sits between, like an unfamiliar status.
    rank = SOURCE_RANK.get(status, 1) if status is not None else (1 if _retrieved_at(source) else 3)
    retrieved = source.get("retrieved_at")
    try:
        at = datetime.fromisoformat(str(retrieved)).timestamp() if retrieved else float("-inf")
    except ValueError:
        at = float("-inf")
    return rank, -at


def merged(blocks: Iterable[dict[str, Any] | None]) -> dict[str, Any] | None:
    """One block for an answer read from several responses (get_slate's Slate and its Matchups):
    every distinct Publication read (`read_identity`), its least fresh read, in `stream_key` order;
    and every source by name, the least fresh read of it winning (worst status, then oldest
    retrieval; the first read on a tie)."""

    present = [b for b in blocks if b is not None]
    if not present:
        return None
    reads: dict[str, dict[str, Any]] = {}
    sources: dict[str, Any] = {}
    for block in present:
        for read in block["generation"]:
            key = read_identity(read)
            reads[key] = least_fresh(reads[key], read) if key in reads else read
        for name, source in block["sources"].items():
            if name not in sources or _less_fresh(source) > _less_fresh(sources[name]):
                sources[name] = source
    generation = sorted(reads.values(), key=lambda r: str(r.get("stream_key")))
    return {"generation": generation, "sources": sources}


def season_of(day: datetime) -> str:
    """The NBA season containing a date, as the backend names it: October starts a new one."""

    start = day.year if day.month >= 10 else day.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def _family(key: str) -> tuple[str, str | None]:
    """A stream's user-facing name and, for an opponent team-window stream, its window."""

    if key in STREAM_NAMES:
        return STREAM_NAMES[key], None
    if key in DIET_STREAMS:
        return DIET_STREAMS[key], None
    prefix, _, window = key.rpartition("_")
    if prefix in WINDOW_STREAMS and window in WINDOW_WORDS:
        return WINDOW_STREAMS[prefix], window
    return key.replace("_", " "), None


def _cutoff_date(value: Any) -> str:
    if not value:
        return "an unreported date"
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if stamp.tzinfo is None:
        return stamp.date().isoformat()
    return stamp.astimezone(EASTERN).date().isoformat()


def _age_words(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return NO_AGE
    days, hours = int(seconds // 86400), int(seconds // 3600)
    if days >= 1:
        return f"{days} day{'s' if days != 1 else ''}"
    if hours >= 1:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return "under 1 hour"


def _day(value: str) -> str:
    """A plain date as the backend sent it, in words ("Dec 22"): never shifted to another time zone."""

    day = date.fromisoformat(value)
    return f"{day:%b} {day.day}"


def _stale_words(read: dict[str, Any]) -> str:
    """What follows a stale stream's name: its `coverage_gap` (", through Dec 22 (missing SAS @ BKN),
    NBA.com data delayed"; every game dated when one team missed more than one), else its age
    (" (3 days old)")."""

    gap = read.get("coverage_gap")
    if gap is None:
        age = _age_words(read.get("age_seconds"))
        return f" ({age if age == NO_AGE else f'{age} old'})"
    words = f"{GAP_LEAD}{_day(gap['through'])}"
    if games := gap["missing_games"]:
        dated = max(Counter(team for g in games for team in (g["away"], g["home"])).values()) > 1
        named = [f"{g['away']} @ {g['home']}" + (f" {_day(g['date'])}" if dated else "") for g in games]
        words += f" (missing {', '.join(named)})"
    if reason := REASON_WORDS.get(gap["reason"]):
        words += f", {reason}"
    return words


def _order(name: str) -> tuple[int, str]:
    base = name.removeprefix("Season ").removeprefix("Last 15 ")
    return (NAME_ORDER.index(base) if base in NAME_ORDER else len(NAME_ORDER), name)


def _stream_groups(generation: list[dict[str, Any]], answer_season: str) -> list[dict[str, Any]]:
    """One group per user-facing name and state (cutoff date, season, freshness, stale words); `season` is set
    only on a stream read from a season other than `answer_season`."""

    streams = []
    for read in generation:
        key = str(read.get("stream_key") or "")
        name, window = _family(key)
        freshness = read.get("freshness")
        state = freshness if freshness in ("fresh", "stale") else "unavailable"
        season = read.get("season")
        streams.append(
            {
                "name": name,
                "window": window,
                "diet": key in DIET_STREAMS,
                "state": state,
                "date": None if state == "unavailable" else _cutoff_date(read.get("coverage_cutoff")),
                "season": season if state != "unavailable" and season and season != answer_season else None,
                "stale": _stale_words(read) if state == "stale" else None,
            }
        )

    def shape(s: dict[str, Any]) -> tuple[Any, ...]:
        return (s["state"], s["date"], s["season"], s["stale"])

    # The four Diet streams read as "Diets" when they share one state, else by Base.
    diets = [s for s in streams if s["diet"]]
    if diets and len({shape(s) for s in diets}) == 1:
        for s in diets:
            s["name"] = "Diets"
    # Two windows of one name in different states are told apart by window ("Last 15 team defense").
    for name in {s["name"] for s in streams if s["window"]}:
        same = [s for s in streams if s["name"] == name]
        if len({shape(s) for s in same}) > 1:
            for s in same:
                if s["window"]:
                    s["name"] = f"{WINDOW_WORDS[s['window']]} {name}"

    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for s in streams:
        groups.setdefault((s["name"], *shape(s)), s)
    return sorted(groups.values(), key=lambda g: _order(g["name"]))


def _retrieved_at(source: dict[str, Any]) -> datetime | None:
    raw = source.get("retrieved_at")
    try:
        at = datetime.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None
    return at if at is not None and at.tzinfo is not None else None


def _retrieved(source: dict[str, Any], now: datetime) -> str:
    at = _retrieved_at(source)
    if at is None:
        return "retrieved at an unreported time"
    return f"retrieved {_age_words((now - at).total_seconds())} ago"


def chosen_words(context: dict[str, str]) -> str | None:
    """The answer's season in words (crf04/statsplus#330): one chosen in place of CourtAI's default, or the
    default when it is not the Published Season (`default_season`, crf04/statsplus#348). None for the
    Published Season read as the default."""

    selected, published = context["selected_season"], context["published_season"]
    default = context.get("default_season", published)
    if selected == default:
        return (
            None
            if selected == published
            else f"Season {selected} is CourtAI's default season; {published} is still its published season."
        )
    still = "still " if default == published else ""
    return f"Season {selected} was chosen; CourtAI's default season is {still}{default}."


def footer_lines(
    block: dict[str, Any] | None, now: datetime, season_context: dict[str, str] | None = None
) -> list[str]:
    """The as-of footer for a provenance block: one line when everything is fresh; a `Stale:` line
    naming each stale group with its age, and an `Unavailable:` line, when needed. None (an older
    backend) or a block that names nothing gives no footer. Under a Selected Season (`season_context`)
    a stream is labelled with its season when it is not the selected one, and a season `chosen_words`
    names opens the footer."""

    return _footer(block, now, season_context)[0]


def brief_footer_lines(
    block: dict[str, Any] | None, now: datetime, season_context: dict[str, str] | None = None
) -> list[str]:
    """The footer in one line for a `brief` answer (crf04/statsplus#501): the oldest date `data_age` names, each
    stream read from a season that is not the answer's, and every stale or unavailable group or source the
    footer names, or that none is. No line when there is no footer."""

    return _footer(block, now, season_context)[2]


def data_age(
    block: dict[str, Any] | None, now: datetime, season_context: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """The cards' one-line footer (crf04/statsplus#155), from the same block as `footer_lines`, never
    from its prose: `as_of`, the oldest Publication cutoff date the footer names (US Eastern, as the
    footer dates it; the oldest source retrieval date when the block names no dated Publication), and
    `state`, `stale` exactly when the footer has a `Stale:` or `Unavailable:` line (the backend's
    labels), else `fresh`. None when there is no footer."""

    return _footer(block, now, season_context)[1]


def _footer(
    block: dict[str, Any] | None, now: datetime, season_context: dict[str, str] | None
) -> tuple[list[str], dict[str, Any] | None, list[str]]:
    if not block:
        return [], None, []
    # The answer's own season. With none selected, the calendar season keeps an omitted-season answer
    # byte for byte as before (crf04/statsplus#330 AC1).
    answer_season = (
        season_context["selected_season"] if season_context else season_of(now.astimezone(EASTERN))
    )
    groups = _stream_groups(block.get("generation") or [], answer_season)
    as_of: dict[tuple[Any, Any], list[str]] = {}
    stale: dict[str, list[str]] = {}
    unavailable: list[str] = []
    for g in groups:
        if g["state"] == "unavailable":
            unavailable.append(g["name"])
            continue
        as_of.setdefault((g["date"], g["season"]), []).append(g["name"])
        if g["state"] == "stale":
            stale.setdefault(g["stale"], []).append(g["name"])
    outside: list[str] = []
    unjudged: list[str] = []
    stale_sources: list[str] = []
    for key, source in (block.get("sources") or {}).items():
        name = SOURCE_NAMES.get(key, str(key).replace("_", " "))
        source = source if isinstance(source, dict) else {}
        status = source.get("status")
        if status is None and _retrieved_at(source):
            unjudged.append(f"{name} {_retrieved(source, now)} ({NO_VERDICT})")
            outside.append(unjudged[-1])
        elif status in UNAVAILABLE_SOURCE or status is None:
            unavailable.append(name)
        elif status == "stale":
            stale_sources.append(f"{name} ({_retrieved(source, now)})")
        elif status == "fresh":
            outside.append(f"{name} {_retrieved(source, now)}")
        else:
            outside.append(f"{name} {status}, {_retrieved(source, now)}")

    sentences = []
    if as_of:
        dated = sorted(as_of.items(), key=lambda item: item[0][0], reverse=True)
        parts = [
            "the " + (f"{season} season's " if season else "") + f"{date} {and_join(names)}"
            for (date, season), names in dated
        ]
        listed = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])}, and {parts[-1]}"
        sentences.append(f"Data as of {listed}.")
    if outside:
        lead = "Sources outside Publications: " if as_of else "Data as of: "
        sentences.append(f"{lead}{', '.join(outside)}.")
    lines = [" ".join(sentences)] if sentences else []
    # A coverage gap's words hold commas, so sources are then told apart by semicolons.
    between = "; " if any(GAP_LEAD in words for words in stale) else ", "
    if stale or stale_sources:
        named = [f"{and_join(names)}{words}" for words, names in stale.items()] + stale_sources
        lines.append(f"Stale: {between.join(named)}. {STALE_ADVICE}")
    if unavailable:
        lines.append(f"Unavailable: {', '.join(unavailable)}.")
    if not lines:
        return [], None, []
    words = chosen_words(season_context) if season_context else None
    if words is not None:
        lines.insert(0, words)
    dates = [date for date, _ in as_of if _iso_date(date)]
    if not dates:
        retrieved = [
            at
            for s in (block.get("sources") or {}).values()
            if isinstance(s, dict) and (at := _retrieved_at(s))
        ]
        dates = [at.astimezone(EASTERN).date().isoformat() for at in retrieved]
    state = "stale" if stale or stale_sources or unavailable else "fresh"
    oldest = min(dates) if dates else None
    other_seasons: dict[str, list[str]] = {}
    for (_, season), names in sorted(as_of.items(), key=lambda item: item[0][0], reverse=True):
        if season:
            other_seasons.setdefault(season, []).extend(names)
    notes = [f"the {season} season's {and_join(names)}" for season, names in other_seasons.items()]
    if stale or stale_sources:
        notes.append(f"stale: {between.join(named)}")
    if unavailable:
        notes.append(f"unavailable: {', '.join(unavailable)}")
    notes += unjudged
    if state == "fresh" and not unjudged:
        notes.append("nothing stale or unavailable")
    brief = f"Data as of {oldest} at the oldest; " if oldest else "Data age: "
    brief = (f"{words} " if words else "") + brief + "; ".join(notes) + "."
    return lines, {"as_of": oldest, "state": state}, [brief]


def _iso_date(value: Any) -> bool:
    try:
        date.fromisoformat(str(value))
    except ValueError:
        return False
    return True
