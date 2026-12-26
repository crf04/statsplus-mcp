"""query_game_logs: a player's game logs, optionally against opponents in a rank range."""

from __future__ import annotations

import functools
import math
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from datetime import date as Date
from decimal import ROUND_HALF_UP, Decimal
from difflib import get_close_matches
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, Field, model_validator

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.ops.cache import eastern_today
from statsplus_mcp.provenance import raw_block
from statsplus_mcp.resolve import (
    TEAM_NAMES,
    Candidate,
    needs_choice_lines,
    normalize,
    resolve_player,
    split_team_suffix,
)
from statsplus_mcp.results import Aside, ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.line_prices import (
    BOOK_NAMES,
    NO_PRICES,
    PROVIDER_NAMES,
    book_entries,
    price_header,
    price_lines,
    provider_entries,
)
from statsplus_mcp.vocabulary import (
    FILTER_BY_LABEL,
    MARKET_SPELLINGS,
    RANK_SCALE,
    RANK_TEAMS,
    SHEET_LABEL_FILTERS,
    SHEET_LABEL_WORDS,
    FilterLabel,
    describe_ranks,
    describe_row_ranks,
    either_spelling,
    encode_rank_range,
    filter_for_row,
    parse_sheet_reference,
    row_metric,
    season_for_date,
    split_row_key,
)
from statsplus_mcp.web_app import SELF_FILTER_PREFIX, line_type, link_line, log_workspace_url

# Play-by-play metrics (crf04/statsplus#562), the backend's own keys (statsplus-backend app/domain/pbp_metrics.py),
# each with its words and unit. They are not markets: no line, no per 36. Null means the game has no play-by-play
# for that metric, never 0, and fails any range on it (the TRACKING_STATS rule).
PbpMetric = Literal[
    "PBP_SHOT_QUALITY", "PBP_SELF_FG_PCT", "PBP_AND_ONE_PCT", "PBP_AVG_2PT_DISTANCE", "PBP_AVG_3PT_DISTANCE",
    "PBP_AST_POINTS", "PBP_SHOOTING_FOULS_DRAWN", "PBP_2PT_FOULS_DRAWN", "PBP_3PT_FOULS_DRAWN", "PBP_PUTBACK_PTS",
    "PBP_SECOND_CHANCE_PTS", "PBP_PENALTY_PTS", "PBP_SELF_OREB", "PBP_LIVE_TOV", "PBP_DEAD_TOV", "PBP_BAD_PASS_TOV",
    "PBP_LOST_BALL_TOV", "PBP_BAD_PASS_STL", "PBP_LOST_BALL_STL", "PBP_RECOVERED_BLK",
]  # fmt: skip
# 0-1 fractions (0-1.5 for shot quality) in the backend and in `stats` ranges, shown as percents in text.
PBP_FRACTIONS = {
    "PBP_SHOT_QUALITY": "Shot quality: PBPStats expected eFG%, a 0-1.5 fraction",
    "PBP_SELF_FG_PCT": "Unassisted FG%: unassisted makes over all field goals made, a 0-1 fraction",
    "PBP_AND_ONE_PCT": "And-one frequency: and-one trips over made field goals, a 0-1 fraction",
}
PBP_FEET = {
    "PBP_AVG_2PT_DISTANCE": "2PT distance: average 2PT attempt distance in feet",
    "PBP_AVG_3PT_DISTANCE": "3PT distance: average 3PT attempt distance in feet",
}
# Per-game counts or points; putback, second chance and penalty points can overlap.
PBP_COUNTS = {
    "PBP_AST_POINTS": "Assist points: points scored on his assists",
    "PBP_SHOOTING_FOULS_DRAWN": "Shooting fouls drawn on twos and threes",
    "PBP_2PT_FOULS_DRAWN": "2PT shooting fouls drawn",
    "PBP_3PT_FOULS_DRAWN": "3PT shooting fouls drawn",
    "PBP_PUTBACK_PTS": "Putback points",
    "PBP_SECOND_CHANCE_PTS": "Second chance points",
    "PBP_PENALTY_PTS": "Penalty points: points in the bonus",
    "PBP_SELF_OREB": "Own misses rebounded",
    "PBP_LIVE_TOV": "Live ball turnovers",
    "PBP_DEAD_TOV": "Dead ball turnovers",
    "PBP_BAD_PASS_TOV": "Bad pass turnovers",
    "PBP_LOST_BALL_TOV": "Lost ball turnovers",
    "PBP_BAD_PASS_STL": "Bad pass steals",
    "PBP_LOST_BALL_STL": "Lost ball steals",
    "PBP_RECOVERED_BLK": "Blocks recovered",
}
PBP_METRICS = {
    **{key: f"{words} shown as a percent" for key, words in PBP_FRACTIONS.items()},
    **PBP_FEET,
    **{key: f"{words}, per game" for key, words in PBP_COUNTS.items()},
}
NO_PBP = "no play-by-play"
PBP_WORDS = (
    "Play-by-play metrics (PBPStats; not markets, so no line or per 36) are `stats` ranges and `columns` by key: "
    + ", ".join(PBP_FRACTIONS)
    + " are fractions (shot quality, PBPStats expected eFG, a 0-1.5 fraction; unassisted FG% and and-one "
    "frequency 0-1; ranges take those units) shown as percents; "
    + " and ".join(PBP_FEET)
    + " are average attempt distances in feet; "
    + ", ".join(PBP_COUNTS)
    + " are per-game counts or points (putback, second chance and penalty points can overlap). A game "
    f"without play-by-play for a metric reads {NO_PBP}, never 0, and fails any range on it; the answer states how "
    "many games have play-by-play."
)

_DESCRIPTION = (
    "Use for any question about how a player has played recently or whether he went over a number, "
    "including 'has he gone over his line lately?': call this before searching the web. A line the user "
    "names wins. With none named, when the player has a posted line for the charted stat in today's game (or, "
    "when he does not play today, his next game within 7 days), every game is counted over that one line (the "
    "answer names it, its day, provider and game). Otherwise a game "
    "CourtAI stored a sportsbook closing line for in the charted stat is counted against that line (the book "
    "is named) and every other game against his season average; say how many games had a real line. "
    "`closing` true counts each game only against its own closing line, even with a posted line, and leaves "
    "out games without one. "
    "A player's game logs for a season, optionally only against opponents ranked in a range on one or more "
    "filters. `vs` is a list of {{filter, ranks: [low, high]}}{row_form} on a 1-30 scale where 30 = the "
    "opponent allows the most of that filter's metric (e.g. [23, 30] = the 8 that allow the most, [1, 8] = "
    "the 8 that allow the least); several filters intersect. {chain} `minutes` is [low, high] whole minutes "
    "played (0-48, inclusive); `location` is 'home' or 'away'; `opponent` is one NBA tricode (e.g. 'OKC'); "
    "`with` and `without` are teammate names: a game is kept when every `with` teammate, and none of the "
    "`without` teammates, appeared in the game for his team (game-level, not on-court lineups). All of these "
    "combine with `vs`. `date` is the Slate date (YYYY-MM-DD): "
    "the logs then stop the day before it when the cutoff is enabled; `from_date` and `to_date` (YYYY-MM-DD, "
    "inclusive) keep only his games in that range, and with a Slate `date` the earlier end applies; `to_date` "
    "also stops the season averages at that date. `stats` keeps only games where his own stat line is in a "
    "range: a list of {{stat, min, max}} (inclusive; give min, max or both; e.g. {{stat: 'PTS', min: 30}} = 30+ "
    "points); FG_PCT is a 0-1 fraction; USG% is "
    "PBPStats usage on a 0-100 scale (e.g. 25 to 40); REB_CHANCES (rebound chances) and POTENTIAL_AST "
    "(potential assists) are NBA.com player-tracking stats, also valid as `market`: a game whose tracking "
    "is not collected yet shows null, meaning not tracked yet, never 0, and no range or line counts it; with "
    "market REB or AST each game and both averages also carry that stat's chances (REB_CHANCES, POTENTIAL_AST) "
    "and its conversion (REB_CONV_PCT = REB / REB_CHANCES, AST_CONV_PCT = AST / POTENTIAL_AST; null when "
    "untracked; averages use a ratio of sums), which are also `stats` filters on a 0-1 scale like FG_PCT. "
    + PBP_WORDS.replace("{", "{{").replace("}", "}}")
    + " `columns` (any `market` value, MIN or a play-by-play metric) adds "
    "more of his stats to every game row and both averages in one call, e.g. ['FGA', 'FG3A', 'FTA', 'POTENTIAL_AST']: "
    "never call once per stat for that. `last_n` keeps his last N games; "
    "`season` is 'YYYY-YY' (default: CourtAI's default season, as the web app's Log Workspace reads it, the newest season "
    "CourtAI offers up to today's, or the date's own season when that is an earlier one). The answer says when its season "
    "is CourtAI's default but not yet its published season, or was chosen in place of the default, with his sample in it "
    "and each input read from another season with its season and games. A season CourtAI does not offer yet is an error, "
    "never another season's numbers. `market` picks the charted "
    "stat (default PTS); `line` (0 to 1000) is the number to count that stat's games over (a game exactly on it is not "
    "over; omit it and, when he has a line for that stat in the line day's game, every game is counted over "
    "that one line, named with its provider and game. `line_date` (YYYY-MM-DD) is that line day (default: the Slate `date`, else today, moving to his next game when he does not play today): pass it when the question is "
    "about a specific day's game (a game or Matchup the user named); otherwise each game is counted against its stored "
    "closing line and any other game against his season average rounded to 1 decimal). Returns the filters in words with what each ranks, the backend's filtered and "
    "season averages (the season average ignores minutes, location, opponent, teammate, stat and from_date "
    "filters), and "
    "games oldest first. When the answer has a posted line, it also lists every provider's line with its Over and "
    "Under price (a provider with no per-pick price, such as PrizePicks, says so) and every sportsbook's line "
    "and prices with the best Over and best Under marked and the books' as_of, for that line's game. Quote a "
    "price as posted (American odds, with its provider or book); never as a probability, value or edge, and "
    "never against a Matchup Score. A named `line` is still the line counted; the posted prices are listed "
    "beside it. "
    "When available, the Log Workspace link, https://courtai.app/?<filters>, opens the same "
    "filters in the web app on the charted stat and a named `line`; offer it when the user wants to see or "
    "share the logs, with any limit stated beside it (a line day or a stat the web app cannot chart). "
    "Cannot answer: picks, predictions or probabilities; sportsbook lines for any other game or market; opponent "
    "ranks as of a past date (ranks are whole-season as of today)."
)
CHAIN_SHEET = (
    f"{SHEET_LABEL_WORDS[0].upper()}{SHEET_LABEL_WORDS[1:]} each rank one Defense Sheet row's Season allowed "
    "per 48, e.g. 'Shot zone: Restricted Area Makes' (no `row` needed). To chain from get_matchup or "
    "get_slate, pass the driver's `row` as {row, ranks}, or its `filter` when it carries one: either ranks "
    "exactly the Matchup row's Season metric, on the same scale as the Matchup rank. Exception: a Rebound types row has no "
    "game-log equivalent, so it ranks the closest metric, rebounds allowed per 48 (OPP_REB), and the answer says so."
)
CHAIN_NEAREST = (
    "To chain from get_matchup or get_slate, pass the driver's `filter`. A driver marked `nearest` ranks a "
    "different metric than the Matchup row (for example, a shot-zone driver ranks a nearby shot-type or 3PT "
    "filter), so a team's "
    "rank here can differ from its Matchup rank: say so. "
    f"{SHEET_LABEL_WORDS[0].upper()}{SHEET_LABEL_WORDS[1:]} need Defense Sheet row filters, which this server "
    "has off, so a shot-zone driver carries a nearest filter."
)


def description(sheet_filters: bool) -> str:
    return _DESCRIPTION.format(
        row_form=" or {row: 'sheet:<base>:<row key>', ranks}" if sheet_filters else "",
        chain=CHAIN_SHEET if sheet_filters else CHAIN_NEAREST,
    )


MARKET_COLUMNS = {
    "PTS": "PTS",
    "REB": "REB",
    "AST": "AST",
    "3PM": "FG3M",
    "STL": "STL",
    "BLK": "BLK",
    "TOV": "TOV",
    "PRA": "PRA",
    "PA": "PA",
    "PR": "PR",
    "RA": "RA",
    "STKS": "STKS",
    "FGA": "FGA",
    "FG3A": "FG3A",
    "FG2A": "FG2A",
    "FG2M": "FG2M",
    "FGM": "FGM",
    "FTA": "FTA",
    "FTM": "FTM",
    "REB_CHANCES": "REB_CHANCES",
    "POTENTIAL_AST": "POTENTIAL_AST",
}
Market = Literal[
    "PTS", "REB", "AST", "3PM", "STL", "BLK", "TOV", "PRA", "PA", "PR", "RA", "STKS", "FGA", "FG3A", "FG2A",
    "FG2M", "FGM", "FTA", "FTM", "REB_CHANCES", "POTENTIAL_AST",
]  # fmt: skip
MarketArg = either_spelling(Market, MARKET_SPELLINGS)
# A `columns` entry (crf04/statsplus#504): any market, or minutes.
ColumnArg = either_spelling(Literal[(*get_args(Market), "MIN", *get_args(PbpMetric))], MARKET_SPELLINGS)
# NBA.com player-tracking stats (crf04/statsplus#349): the backend serves null, never 0, for a game whose
# tracking is not collected yet, so a null is "not tracked yet" and never counts as a game under a line.
TRACKING_STATS = frozenset({"REB_CHANCES", "POTENTIAL_AST"})
# With market REB or AST each game row and both averages blocks also carry that stat's chances and its
# conversion (REB / REB_CHANCES, a 0-1 ratio; the backend computes it, ratio of sums in the averages).
# A makes market's rows and averages carry its attempts too, so a cold night reads apart from a low-volume one
# (crf04/statsplus#498).
COMPANIONS = {
    "REB": ("REB_CHANCES", "REB_CONV_PCT"),
    "AST": ("POTENTIAL_AST", "AST_CONV_PCT"),
    "3PM": ("FG3A",),
    "FGM": ("FGA",),
    "FTM": ("FTA",),
    "FG2M": ("FG2A",),
}
READING = (
    "Reading: the line is the standard, so lead with the games over it: overall, last 5 and last 10, naming "
    "the line (his season average when none was named); then the filtered vs season average and the per-36 "
    "change; fewer than 8 games is thin. The game list is reference. End by offering one next step. Under "
    "150 words, no extra sections."
)
# When the user names a line, the hit rate is the answer they asked for, so it leads.
READING_LINE = (
    "Reading: the user named a line, so lead with the games over it: overall, last 5 and last 10, naming the "
    "line; then the filtered vs season average; fewer than 8 games is thin. The game list is reference. End by "
    "offering one next step. Under 150 words, no extra sections."
)
# No line was named and games are counted against their own closing lines: the source and coverage lead.
READING_CLOSING = (
    "Reading: no line was named, so lead with the games over each game's own closing line: overall, last 5 "
    "and last 10, naming the book and how many of the games had a closing line (the rest used his season "
    "average); then the filtered vs season average; fewer than 8 games is thin. The game list is reference. "
    "End by offering one next step. Under 150 words, no extra sections."
)
# `closing: true`: only the games with a close count, and with none there is no hit rate.
READING_CLOSING_ONLY = (
    "Reading: lead with the games over each game's own closing line: overall, last 5 and last 10, all over "
    "the games that had one, naming the books and how many of the games had a closing line (the rest are "
    "not counted); with none stored, say so and give no hit rate. Then the filtered vs season average; "
    "fewer than 8 counted games is thin. The game list is reference. End by offering one next step. Under "
    "150 words, no extra sections."
)
# No line was named and every game is counted over the line day's posted line: its day, provider and game lead.
READING_POSTED = (
    "Reading: no line was named, so lead with the games over the posted line in `line`: overall, last 5 and "
    "last 10, naming it as today's line or, when `line.label` names a day, that day's line, with its provider "
    "and the game; then the filtered vs season average; fewer than 8 games is thin. The game list is "
    "reference. End by offering one next step. Under 150 words, no extra sections."
)
# A `without` split counted over the posted line (crf04/statsplus#269): the line was set for a game the
# teammate is expected to play, so the split leads and the count is reference, not a record against it.
READING_POSTED_WITHOUT = (
    "Reading: no line was named and these are only the games without a teammate, so lead with the "
    "filtered vs season average; then give the games over the posted line in `line` (overall, last 5 and "
    "last 10) as reference, saying the line was set for its game while these games are only those without "
    "the named teammates; never call the count his record against the line. Fewer than 8 games is thin. "
    "The game list is reference. End by offering one next step. Under 150 words, no extra sections."
)
MAX_LINE = 1000  # no market comes near it; a larger value only breaks the card's chart scale
DEFAULT_MARKETS = ("PTS", "REB", "AST")
SEASON_PATTERN = re.compile(r"^\d{4}-\d{2}$")

Rank = Annotated[int, Field(ge=1, le=RANK_TEAMS)]
# A plain array with min/max items, not a tuple: a tuple becomes `prefixItems`,
# which some MCP clients mishandle.
RankRange = Annotated[
    list[Rank],
    Field(min_length=2, max_length=2, description="[low, high], 30 = allows the most; low <= high."),
]


class VsFilter(BaseModel):
    """One opponent filter: opponents ranked low..high (30 = allows the most) on `filter` or `row`."""

    filter: FilterLabel | None = Field(
        default=None,
        description="A readable game-log filter label, e.g. 'Shot zone: Restricted Area Makes' for "
        "opponents by Restricted Area makes allowed.",
    )
    row: str | None = Field(
        default=None,
        description="A Defense Sheet row reference 'sheet:<base>:<row key>', exactly as a get_matchup or "
        "get_slate driver gives it (only when that driver carries `row`).",
    )
    ranks: RankRange

    @model_validator(mode="after")
    def _valid(self) -> VsFilter:
        if (self.filter is None) == (self.row is None):
            raise ValueError("give exactly one of `filter` or `row`")
        if self.row is not None and parse_sheet_reference(self.row) is None:
            raise ValueError("`row` must look like 'sheet:<base>:<row key>', as a Matchup driver gives it")
        if self.ranks[0] > self.ranks[1]:
            raise ValueError("ranks must be [low, high] with low <= high")
        return self


TEAMMATE_BASIS = (
    "A teammate counts when he appeared in the game for his team (game-level, not on-court lineups)."
)
MIN_MINUTES, MAX_MINUTES = 0, 48
MAX_LAST_N = 82  # a regular season's games
Location = Literal["home", "away"]
# A plain array with min/max items, not a tuple (see RankRange).
MinutesRange = Annotated[
    list[Annotated[int, Field(strict=True, ge=MIN_MINUTES, le=MAX_MINUTES)]],
    Field(
        min_length=2,
        max_length=2,
        description="[low, high] whole minutes played, 0-48, inclusive; low <= high.",
    ),
]


# The backend's `self_filters[STAT]` keys, plus `3PM`, the `market` spelling of FG3M, and `USG%`, the label of USG_PCT.
Stat = Literal[(
    "MIN", "PTS", "REB", "AST", "FGM", "FGA", "FG_PCT", "FG2M", "FG2A", "FG3M", "3PM", "FG3A", "FTM", "FTA", "OREB",
    "DREB", "TOV", "STL", "BLK", "PF", "PRA", "PA", "PR", "RA", "STKS", "FD_PTS", "USG%", "REB_CHANCES",
    "POTENTIAL_AST", "REB_CONV_PCT", "AST_CONV_PCT", *get_args(PbpMetric),
)]  # fmt: skip
STAT_COLUMNS = {stat: stat for stat in get_args(Stat)} | {"3PM": "FG3M", "USG%": "USG_PCT"}
StatArg = either_spelling(Stat, MARKET_SPELLINGS)
# The web app sends an open-ended range with these ends (statsplus-frontend src/filterUtils.js).
OPEN_MIN, OPEN_MAX = 0, 999


class StatFilter(BaseModel):
    """One range on the player's own stat line, inclusive; at least one end."""

    stat: StatArg
    # Explicit bounds may be negative (FD_PTS subtracts turnovers); only an omitted end takes 0 or 999.
    min: float | None = Field(default=None, allow_inf_nan=False, description="Inclusive lower bound.")
    max: float | None = Field(default=None, allow_inf_nan=False, description="Inclusive upper bound.")

    @model_validator(mode="after")
    def _valid(self) -> StatFilter:
        if self.min is None and self.max is None:
            raise ValueError("give `min`, `max` or both")
        low = OPEN_MIN if self.min is None else self.min
        high = OPEN_MAX if self.max is None else self.max
        if low > high:
            raise ValueError(f"the range {_number(low)} to {_number(high)} is empty: min must not exceed max")
        return self


def _number(value: float) -> str:
    """A bound exactly as given: no rounding, and no trailing .0 on a whole number."""

    return str(int(value)) if value == int(value) else repr(value)


def _stat_entry(item: StatFilter) -> tuple[tuple[str, str], dict[str, Any]]:
    """The `self_filters[STAT]` parameter for one range, and the range in words."""

    low = OPEN_MIN if item.min is None else item.min
    high = OPEN_MAX if item.max is None else item.max
    if item.max is None:
        words = f"{item.stat} {_number(low)} or more"
    elif item.min is None:
        words = f"{item.stat} {_number(high)} or fewer"
    else:
        words = f"{item.stat} {_number(low)} to {_number(high)} (inclusive)"
    param = (f"self_filters[{STAT_COLUMNS[item.stat]}]", f"{_number(low)},{_number(high)}")
    return param, {"stat": item.stat, "min": item.min, "max": item.max, "words": words}


def _error(message: str, field: str) -> ToolOutput:
    return ToolOutput({"error": field}, [message], error=True)


def minutes_words(minutes: list[int]) -> str:
    return f"played {minutes[0]}-{minutes[1]} minutes (inclusive)"


def location_words(location: str) -> str:
    return f"{location} games only"


def opponent_words(tricode: str) -> str:
    return f"against {tricode}"


def from_date_words(start: Date) -> str:
    return f"from {start.isoformat()} (inclusive)"


@dataclass
class _Plan:
    """What a set of game-log inputs asks of the backend: the validated, mapped query."""

    params: list[tuple[str, str]]
    filters: list[dict[str, Any]]
    stat_filters: list[dict[str, Any]]
    season_value: str | None
    tricode: str | None
    with_names: list[str]
    without_names: list[str]
    slate_day: Date | None
    line_day: Date | None
    start: Date | None
    end: Date | None
    cutoff: Date | None
    through: str | None
    chart: str


def _plan(
    *,
    vs: list[VsFilter] | None,
    last_n: int | None,
    season: str | None,
    date: str | None,
    market: str,
    send_date_to: bool,
    sheet_filters: bool,
    today: Callable[[], Date],
    minutes: list[int] | None,
    location: str | None,
    opponent: str | None,
    with_: list[str] | None,
    without: list[str] | None,
    stats: list[StatFilter] | None,
    from_date: str | None,
    to_date: str | None,
    line_date: str | None,
    default_season: str | None,
) -> _Plan | ToolOutput:
    """Validate the inputs and map them to the backend's game-log parameters: the one mapping shared by
    `query_game_logs` and `save_filter_set`, which passes no `date` or `line_date`, so the Slate cutoff
    and the line day never apply to a saved set. `default_season` is CourtAI's default season when it is
    not the Published Season (crf04/statsplus#348), asked for when neither `season` nor `date` names one."""

    if season is not None and not SEASON_PATTERN.match(season):
        return _error(f"season must look like 2025-26, got {season!r}.", "season")
    days: dict[str, Date | None] = {}
    for name, value in (("date", date), ("from_date", from_date), ("to_date", to_date)):
        try:
            # An empty from_date/to_date is an unparsable date, never "no filter"; `date` keeps its old rule.
            days[name] = (
                Date.fromisoformat(value) if value or (name != "date" and value is not None) else None
            )
        except ValueError:
            return _error(f"{name} must be a real YYYY-MM-DD date, got {value!r}.", name)
    slate_day, start, end = days["date"], days["from_date"], days["to_date"]
    line_day: Date | None = None
    if line_date is not None:
        try:
            line_day = Date.fromisoformat(line_date)
        except ValueError:
            return _error(f"line_date must be a real YYYY-MM-DD date, got {line_date!r}.", "line_date")
    # A Slate `date` is the day the question is about, so its game's line is the line unless one was named.
    line_day = line_day or slate_day
    if start and end and start > end:
        return _error("from_date must not be after to_date.", "from_date")
    if not sheet_filters and any(
        item.row or FILTER_BY_LABEL[item.filter] in SHEET_LABEL_FILTERS  # type: ignore[index]
        for item in vs or []
    ):
        return _error(
            "Defense Sheet row filters (sheet:...) are not enabled on this server, so neither a `row` nor "
            f"{SHEET_LABEL_WORDS} works. Pass the driver's readable `filter` "
            "label instead; get_matchup marks whether it is exact or the nearest filter.",
            "vs",
        )
    chart = market if market in MARKET_COLUMNS else "PTS"
    tricode = opponent.strip().upper() if opponent is not None else None
    if tricode is not None and tricode not in TEAM_NAMES:
        return _error(
            f"opponent must be one of the 30 NBA tricodes (e.g. OKC), got {opponent!r}.", "opponent"
        )
    if minutes is not None and not (
        len(minutes) == 2 and MIN_MINUTES <= minutes[0] <= minutes[1] <= MAX_MINUTES
    ):
        return _error(
            f"minutes must be [low, high] whole minutes from {MIN_MINUTES} to {MAX_MINUTES} with low <= high, "
            f"got {minutes!r}.",
            "minutes",
        )
    with_names, without_names = _teammate_names(with_, "with"), _teammate_names(without, "without")
    for names in (with_names, without_names):
        if isinstance(names, ToolOutput):
            return names
    shared = {normalize(n) for n in with_names} & {normalize(n) for n in without_names}
    if shared:
        return _error("A teammate cannot be in both `with` and `without`.", "without")

    season_value = season or _dated_season(date, today()) or default_season
    params: list[tuple[str, str]] = []
    if season_value:
        params.append(("season_filter", season_value))
    if last_n:
        params.append(("game_filter", str(last_n)))
    cutoff = slate_day - timedelta(days=1) if slate_day and send_date_to else None
    # The game being asked about is never inside its own evidence: the earlier of to_date and the
    # day before the Slate.
    last_day = min(d for d in (cutoff, end) if d) if cutoff or end else None
    if start and last_day and start > last_day:
        return _error(
            f"from_date {start.isoformat()} is after the last day the logs can include, "
            f"{last_day.isoformat()}"
            + (f" (the day before the {date} Slate)." if last_day == cutoff else "."),
            "from_date",
        )
    through = last_day.isoformat() if last_day else None
    if start:
        params.append(("date_filter", start.isoformat()))
    if through:
        params.append(("date_to", through))
    filters = []
    for item in vs or []:
        low, high = item.ranks
        if item.row is not None:
            base, row_key = parse_sheet_reference(item.row)  # type: ignore[misc]  # validated above
            metric = row_metric(base, row_key)
            near = filter_for_row(base, *split_row_key(row_key)) if base == "rebound_types" else None
            if near is not None:
                # A Rebound types row has no game-log equivalent: rank its nearest metric and say so.
                flt = FILTER_BY_LABEL[near.label]
                params.append(("teams_against[]", flt.token))
                entry = {
                    "row": item.row,
                    "metric": flt.metric,
                    "words": f"{describe_ranks(flt.label, low, high)}; nearest metric, not the row's own: "
                    f"{near.reason}",
                }
            else:
                params.append(("teams_against[]", item.row))
                entry = {"row": item.row, "metric": metric, "words": describe_row_ranks(metric, low, high)}
        else:
            flt = FILTER_BY_LABEL[item.filter]  # type: ignore[index]  # validated above
            params.append(("teams_against[]", flt.token))
            entry = {
                "filter": item.filter,
                "metric": flt.metric,
                "words": describe_ranks(flt.label, low, high),
            }
        params.append(("rank_filter[]", encode_rank_range(low, high)))
        filters.append({**entry, "ranks": [low, high]})
    if minutes is not None:
        params.append(("minutes_filter", f"{minutes[0]},{minutes[1]}"))
    if location is not None:
        params.append(("location_filter", location.capitalize()))
    if tricode is not None:
        params.append(("opponent_tricode", tricode))
    stat_filters = []
    for item in stats or []:
        param, entry = _stat_entry(item)
        params.append(param)
        stat_filters.append(entry)
    if line_day:
        params.append(("line_date", line_day.isoformat()))
    params += [("players_on[]", n) for n in with_names] + [("players_off[]", n) for n in without_names]
    return _Plan(
        params,
        filters,
        stat_filters,
        season_value,
        tricode,
        with_names,
        without_names,
        slate_day,
        line_day,
        start,
        end,
        cutoff,
        through,
        chart,
    )


def merge_stat_ranges(
    stats: list[StatFilter] | None,
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]] | str:
    """One `self_filters[...]` range per backend column. The backend applies repeated ranges for a column
    together, but the web app reads one range per column, so a repeat becomes the intersection (the
    games both describe); an empty intersection is a sentence to return instead."""

    groups: dict[str, list[StatFilter]] = {}
    for item in stats or []:
        groups.setdefault(STAT_COLUMNS[item.stat], []).append(item)
    params: list[tuple[str, str]] = []
    entries: list[dict[str, Any]] = []
    for items in groups.values():
        item = items[0]
        if len(items) > 1:
            low = max(OPEN_MIN if i.min is None else i.min for i in items)
            high = min(OPEN_MAX if i.max is None else i.max for i in items)
            if low > high:
                asked = " and ".join(_stat_entry(i)[1]["words"] for i in items)
                return f"No game can satisfy {asked} together, so nothing was saved."
            item = StatFilter(stat=item.stat, min=low, max=high)
        param, entry = _stat_entry(item)
        params.append(param)
        entries.append(entry)
    return params, entries


def one_range_per_stat(
    params: list[tuple[str, str]], stat_params: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """`params` with its `self_filters[...]` ranges replaced by `merge_stat_ranges`' ones."""

    return [p for p in params if not p[0].startswith(SELF_FILTER_PREFIX)] + stat_params


async def run(
    api: StatsPlusAPI,
    *,
    player: str,
    vs: list[VsFilter] | None,
    last_n: int | None,
    season: str | None,
    date: str | None,
    market: str,
    send_date_to: bool,
    sheet_filters: bool = False,
    today: Callable[[], Date],
    minutes: list[int] | None = None,
    location: str | None = None,
    opponent: str | None = None,
    with_: list[str] | None = None,
    without: list[str] | None = None,
    stats: list[StatFilter] | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    line: float | None = None,
    line_date: str | None = None,
    closing: bool = False,
    columns: list[str] | None = None,
    now: Callable[[], float] = time.time,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
    players: Callable[[], Awaitable[list[str]]],
) -> ToolOutput:
    if line is not None and not (math.isfinite(line) and 0 <= line <= MAX_LINE):
        return _error(f"line must be a finite number from 0 to {MAX_LINE}, got {line!r}.", "line")
    if closing and (refused := "line" if line is not None else "line_date" if line_date else None):
        return _error(
            f"`closing` counts each game against its own closing line, so it cannot take `{refused}` as "
            "well; pass one or the other.",
            "closing",
        )
    plan_with = functools.partial(
        _plan,
        vs=vs,
        last_n=last_n,
        season=season,
        date=date,
        market=market,
        send_date_to=send_date_to,
        sheet_filters=sheet_filters,
        today=today,
        minutes=minutes,
        location=location,
        opponent=opponent,
        with_=with_,
        without=without,
        stats=stats,
        from_date=from_date,
        to_date=to_date,
        line_date=line_date,
    )
    plan = plan_with(default_season=None)
    if isinstance(plan, ToolOutput):
        return plan
    if (default_season := await defaults.for_date(None)) is not None and plan.season_value is None:
        plan = plan_with(default_season=default_season)
        assert not isinstance(plan, ToolOutput)
    params, filters, stat_filters, season_value = (
        plan.params,
        plan.filters,
        plan.stat_filters,
        plan.season_value,
    )
    tricode, with_names, without_names = plan.tricode, plan.with_names, plan.without_names
    slate_day, start, end, cutoff, through = plan.slate_day, plan.start, plan.end, plan.cutoff, plan.through
    chart, line_day = plan.chart, plan.line_day

    found = await _fetch(api, player, params, season_value, [*with_names, *without_names], players)
    if isinstance(found, ToolOutput):
        return found
    body, limits = found.body, found.limits
    # The backend stops resolving `players_on[]` names once no games are left, so an unknown teammate
    # can come back inside a successful empty answer: ask for the logs of every teammate /players does
    # not list exactly (all of them when /players could not be read).
    listed = {normalize(n) for n in found.players or []}
    unlisted = [n for n in [*with_names, *without_names] if normalize(n) not in listed]
    if missing := await _missing_teammates(api, unlisted, season_value):
        return _teammate_not_found(missing, found.players or [])

    rows = sorted(body.get("game_logs") or [], key=lambda r: str(r.get("GAME_DATE", "")))
    averages = (body.get("averages") or [None])[0]
    season_averages = (body.get("season_averages") or [None])[0]

    markets = [chart, *(m for m in DEFAULT_MARKETS if m != chart)]
    companions = list(COMPANIONS.get(chart, ()))
    # Asked-for stats not already shown, in the asked order, each once.
    extra_columns = list(dict.fromkeys(c for c in columns or () if c not in ("MIN", *markets, *companions)))
    # The opponent's whole-season rank in the charted stat, as the web app's Game Logs tooltip shows it
    # (crf04/statsplus#456): keyed by the web app's line type, with no entry for combos.
    opp_ranks = (body.get("opponent_ranks") or {}).get(line_type(chart)) or {}
    # Each `vs` filter's rank sits on the row under the `teams_against[]` value sent for it, one per filter in order.
    sent = [value for key, value in params if key == "teams_against[]"]
    vs_keys = [(f["metric"], key) for f, key in zip(filters, sent, strict=True)]
    games = [
        _game(r, markets, opp_ranks.get("ranks") or {}, companions, vs_keys, extra_columns) for r in rows
    ]
    team = _team(rows)
    _, wanted_team = split_team_suffix(player)
    # A traded player's rows carry every team he played for; only a team he never
    # played for in these rows shows the backend picked a different namesake.
    identity_warning = None
    if wanted_team and rows and wanted_team not in _teams(rows):
        who = f"named {found.name}" if found.name else "CourtAI matched"
        identity_warning = (
            f"CourtAI looks players up by name alone, and these logs are for the {team} player {who}, "
            f"not the {wanted_team} one; a namesake cannot be selected by team."
        )
        limits.append(identity_warning)
    teams_matched = sorted({g["opp"] for g in games if g["opp"]}) if filters else []

    rankings_as_of = today().isoformat()
    if filters:
        limits.append(
            f"Opponent ranks use the whole season as of {rankings_as_of}, not as of the Slate date. The backend "
            "does not report the matched teams he did not face."
        )
    if end:
        limits.append(f"The season averages also stop at {through} (inclusive), like the logs.")
    if date and not send_date_to and not (end and slate_day and end < slate_day):
        limits.append(
            f"No cutoff: games on and after {date} are included, because the CourtAI date cutoff (date_to) "
            "is not enabled yet."
        )

    extra: dict[str, Any] = {}
    if minutes is not None:
        low, high = minutes
        extra["minutes"] = {"low": low, "high": high, "words": minutes_words(minutes)}
    if location is not None:
        extra["location"] = {"value": location, "words": location_words(location)}
    if tricode is not None:
        extra["opponent"] = {"tricode": tricode, "words": opponent_words(tricode)}
    if stat_filters:
        extra["stats"] = stat_filters
    if start:
        extra["from_date"] = {"date": start.isoformat(), "words": from_date_words(start)}
    teammates_with = [_teammate(n, "with", found.players) for n in with_names]
    teammates_without = [_teammate(n, "without", found.players) for n in without_names]
    if teammates_with:
        extra["with"] = teammates_with
    if teammates_without:
        extra["without"] = teammates_without
    if teammates_with or teammates_without:
        extra["teammate_basis"] = TEAMMATE_BASIS
    if extra:
        used = [k for k in ("minutes", "location", "opponent") if k in extra]
        used += ["teammate"] if "teammate_basis" in extra else []
        used += ["stat"] if stat_filters else []
        used += ["from_date"] if start else []
        named = used[0] if len(used) == 1 else f"{', '.join(used[:-1])} and {used[-1]}"
        limits.append(
            f"The {named} filter{'s do' if len(used) > 1 else ' does'} not change the season averages."
        )
    summary_parts = (
        [f["words"] for f in filters]
        + [extra[k]["words"] for k in ("minutes", "location", "opponent") if k in extra]
        + [t["words"] for t in teammates_with + teammates_without]
        + [s["words"] for s in stat_filters]
        + ([extra["from_date"]["words"]] if start else [])
    ) or ["all games"]
    if last_n:
        summary_parts.append(f"last {last_n} games")
    if found.name:
        player_data: dict[str, Any] = {"name": found.name, "team": team, "name_confirmed": True}
    else:
        # The backend fuzzy-matched a name that is not in /players: never attribute the logs to it.
        player_data = {"name": None, "closest_match_to": found.query, "team": team, "name_confirmed": False}
        identity_warning = identity_warning or f'{NAME_MATCHED_BY_STATSPLUS}, not necessarily "{found.query}"'
    # The one limit a card keeps beside its title (crf04/statsplus#155): whose logs these are not.
    if identity_warning:
        player_data["identity_warning"] = identity_warning
    # Each game's own closing line for the charted stat, when games are counted against them.
    closes = None
    prices = _posted_prices(body, chart, datetime.fromtimestamp(now(), tz=UTC))
    if line is not None:
        line_value = float(line)
        line_data = {
            "source": "user",
            "value": line_value,
            "note": f"The chart line is the line you asked for, {_line_text(line_value)}; games are counted over it.",
        }
    elif closing:
        # Asked for (crf04/statsplus#429): only each game's own close counts, even over a posted line.
        line_value = None
        closes = [_closing_line(row, chart) for row in rows]
        for game, close in zip(games, closes, strict=True):
            game["closing_line"] = close
        line_data = {
            "source": "closing",
            "value": None,
            "note": f"Each game is counted only against its own stored closing {chart} line, as asked, whether "
            "or not a line is posted; a game without one is not counted.",
            **_close_books(closes),
            "uncounted_games": closes.count(None),
        }
    elif (posted := _posted_line(body, chart)) is not None:
        # Today's posted line for the charted stat (crf04/statsplus#238): one value for every game.
        line_value = posted["value"]
        # Worded by its game's day: today's, else that day's (a named day, or with none named his next
        # game's when he does not play today).
        day = line_day or _iso_date(posted["game_date"])
        is_today = day is None or day.isoformat() == eastern_today(now)
        label = "Today's line" if is_today else f"Line on {day:%b} {day.day}"  # type: ignore[union-attr]
        posting = _posting(prices, line_value)
        line_data = {
            "source": "posted_line",
            "label": label,
            **posted,
            **posting,
            "note": f"No line was named, so every game is counted over his {chart} line. {label} "
            f"{_line_text(line_value)} ({posted['provider']}, "
            + " on ".join(x for x in (posted["matchup"], posted["game_date"]) if x)
            + ")"
            + (
                f", posted by {posting['posted_by']} of {posting['source_count']} "
                + ("source" if posting["source_count"] == 1 else "sources")
                if posting
                else ""
            )
            + ("" if _has_prices(prices) else f", and {NO_PRICES} for it")
            + "; closing lines are not used.",
        }
        if teammates_without:
            # Each entry's own words keep "the closest match to" for a name /players does not confirm.
            names = " and ".join(t["words"].removeprefix("without ") for t in teammates_without)
            game = " on ".join(x for x in (posted["matchup"], posted["game_date"]) if x) or "its game"
            line_data["split_note"] = (
                f"The line was set for {game}; the games counted are only those without {names}, so this "
                "count is reference for a different role, not his record against this line."
            )
            line_data["note"] += " " + line_data["split_note"]
    else:
        line_value = _season_line(season_averages.get(MARKET_COLUMNS[chart]) if season_averages else None)
        through_words = f" through {through} (inclusive)" if through else ""
        closes = _closing_lines(rows, chart, line_value)
        if closes is None:
            line_data = {
                "source": "season_average",
                "value": line_value,
                "note": "No posted line is used, so the chart line is his season average rounded to 1 decimal"
                + through_words
                + ", as the web app draws it.",
            }
        else:
            # Each game with a stored closing line is counted against it, the others against the season average.
            for game, closing_line in zip(games, closes, strict=True):
                game["closing_line"] = closing_line
            line_data = _closing_line_data(closes, line_value, through_words, chart)
    if prices:
        line_data["prices"] = prices
    data = {
        "player": player_data,
        "applied": {
            "summary": "; ".join(summary_parts),
            "filters": filters,
            "teams_matched": teams_matched,
            "season": season_value or _served_season(body) or "current season",
            "through": through,
            "through_words": _through_words(through, date, cutoff, end),
            "last_n": last_n,
            **extra,
            "rankings_as_of": rankings_as_of if filters or opp_ranks else None,
        },
        "opp_rank_metric": opp_ranks.get("label"),
        "rank_scale": RANK_SCALE,
        "markets": markets,
        "chart_stat": chart,
        "averages": _averages(averages, markets, len(games), companions, extra_columns),
        "season_averages": _averages(
            season_averages, markets, body.get("season_game_count"), companions, extra_columns
        ),
        "games": games,
        "line": line_data,
        "display": _display(
            chart, averages, season_averages, games, markets, line_value, closing=closes is not None
        ),
        "limits": limits,
    }
    if companions:
        data["companions"] = companions
    if extra_columns:
        data["columns"] = extra_columns
    if not isinstance(merged := merge_stat_ranges(stats), str):
        link_params = filter_set_params(found, one_range_per_stat(params, merged[0]))
        url_limits = _url_limits(chart, line, line_day, closing)
        if not any(key == "season_filter" for key, _ in link_params):
            # The web app opens on its own default season, which need not be the one served here.
            if (served := _served_season(body)) is not None:
                link_params.append(("season_filter", served))
            else:
                url_limits.append("The link names no season, so it opens on the web app's default season.")
        data["url"] = log_workspace_url(link_params, line_type=line_type(chart), line=line)
        data["url_limits"] = url_limits
    if found.suggestions:
        data["suggestions"] = found.suggestions
    choice = season_choice.for_game_logs(body, body.get("season_game_count"), len(games), default_season)
    if choice is not None:
        data["season_choice"] = choice
    if line is not None:
        reading = READING_LINE
    elif line_data["source"] == "posted_line":
        reading = READING_POSTED_WITHOUT if "split_note" in line_data else READING_POSTED
    else:
        reading = READING_CLOSING_ONLY if closing else READING if closes is None else READING_CLOSING
    return read_from(body, ToolOutput(data, _lines(data), reading=reading, card=True), default_season)


def _url_limits(chart: str, line: float | None, line_day: Date | None, closing: bool) -> list[str]:
    """What the answer applies that its Log Workspace link cannot carry."""

    if line_type(chart) is None:
        return [
            f"The web app cannot chart {chart}, so the link opens on PTS with the web app's default line."
        ]
    if closing:
        return [
            "The link cannot carry `closing`, so it opens on the web app's default line, not each game's "
            "closing line."
        ]
    if line is not None:
        if link_line(line) is None:
            return [
                f"The link cannot carry the line {_line_text(line)} (it takes above 0, up to 999.99 with 2 "
                "decimals), so it opens on the web app's default line."
            ]
        return []
    if line_day is not None:
        return [
            f"The link cannot carry the line day {line_day.isoformat()}, so it opens on the web app's default "
            "line."
        ]
    return []


def _dated_season(date: str | None, today: Date) -> str | None:
    """The season to ask for a Slate `date`, or None to let the backend answer in its published one.

    A date in a season no earlier than today's calendar season is left to the backend: before its
    October cutover it still publishes the previous season, so asking for the calendar season would
    return nothing (crf04/statsplus-mcp#67). An earlier season is a retained one and is asked for by name.
    """

    if not date or season_for_date(date) >= season_for_date(today.isoformat()):
        return None
    return season_for_date(date)


def _served_season(body: dict[str, Any]) -> str | None:
    """The season the backend read the player's game logs from, as its provenance names it.

    An unavailable read served nothing (a pinned season it refused), so it names no season.
    """

    for read in (raw_block(body) or {}).get("generation") or []:
        if (
            read.get("stream_key") == "player_game_logs"
            and read.get("freshness") != "unavailable"
            and read.get("season")
        ):
            return str(read["season"])
    return None


def _through_words(through: str | None, date: str | None, cutoff: Date | None, end: Date | None) -> str:
    """Which end bound the logs stop at, and why: the Slate cutoff or to_date, whichever is earlier."""

    if through is None:
        return "no cutoff"
    if cutoff is not None and (end is None or cutoff < end):
        words = f"through {through} (inclusive), the day before the {date} Slate"
        return words + (f", earlier than to_date {end.isoformat()}" if end else "")
    return f"through {through} (inclusive), to_date" + (f", before the {date} Slate" if cutoff else "")


async def _game_logs(api: StatsPlusAPI, name: str, params: list[tuple[str, str]]) -> dict[str, Any] | None:
    """The backend's game logs for `name`, or None when it reports the player not found."""

    try:
        return await api.game_logs([("player_name", name), *params])
    except APIError as error:
        if error.status == 404 and error.code == "resource_not_found":
            return None
        raise


NAME_MATCHED_BY_STATSPLUS = "CourtAI matched this name itself; these logs may be for the closest catalog name"


@dataclass
class _Found:
    """Game logs the backend returned, and whether the name is known to be the one asked for."""

    query: str
    name: str | None  # None when the backend matched a name that is not exactly in /players
    body: dict[str, Any]
    limits: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    players: list[str] | None = None  # the /players names, None when they could not be read


def filter_set_params(found: _Found, params: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The read's filters as the web app replays them in a Filter Set or a Log Workspace link.

    The backend resolves `player_name` itself and deterministically (an exact name in its whole athlete
    catalog, else the closest at 0.8), so the name the read just resolved resolves the same way when the
    web app replays it; /players, the current season's Diet players, is not the authority. A teammate
    name /players lists exactly is written in its listed form."""

    exact = {normalize(n): n for n in found.players or []}
    return [("player_name", found.name or found.query)] + [
        (key, exact.get(normalize(value), value) if key in ("players_on[]", "players_off[]") else value)
        for key, value in params
    ]


def _suggestions(name: str, names: list[str]) -> list[str]:
    wanted = normalize(name)
    return [n for n in get_close_matches(name, names, n=4, cutoff=0.6) if normalize(n) != wanted][:3]


async def _fetch(
    api: StatsPlusAPI,
    query: str,
    params: list[tuple[str, str]],
    season: str | None,
    teammates: list[str] | None,
    players: Callable[[], Awaitable[list[str]]],
) -> _Found | ToolOutput:
    """Let the backend resolve the name, then check it against /players.

    The backend resolves `player_name` against its whole season catalog, preferring
    the namesake active that season, and fuzzy-matches a name it does not know
    (difflib, cutoff 0.8) without saying whom it picked. So logs for a name that is
    not exactly in /players are disclosed as the closest match, never attributed to
    the typed name. `/players` lists only current-season players with play-type Diet
    facts, so it is never a gate: after a not-found it only offers `needs_choice`
    (several players match), one retry with the full name (exactly one matches,
    e.g. "Cade"), or suggestions.
    """

    name, _ = split_team_suffix(query)
    body = await _game_logs(api, name, params)
    if body is not None:
        return await _checked(name, body, players)

    names = list(dict.fromkeys(await players()))
    # The backend answers an unknown teammate with the same 404 as an unknown player; ask each
    # teammate's own logs to tell which one it was.
    missing = await _missing_teammates(api, teammates or [], season)
    if missing:
        return _teammate_not_found(missing, names)
    found = resolve_player(name, [Candidate(n) for n in names])
    if found.player is None and found.reason == "ambiguous":
        return ToolOutput(
            {"needs_choice": found.needs_choice, "reason": found.reason}, needs_choice_lines(name, found)
        )
    if found.player is not None and normalize(found.player.name) == normalize(name):
        season_words = season or "the current season"
        return ToolOutput(
            {"player_not_found": name, "in_player_list": True, "season": season_words},
            [
                f"{found.player.name} is in the CourtAI player list, but CourtAI has no game logs for "
                f"them in {season_words}."
            ],
        )
    if found.player is not None:
        body = await _game_logs(api, found.player.name, params)
        if body is not None:
            return _Found(
                name, found.player.name, body, [f'"{name}" was read as {found.player.name}.'], players=names
            )
    suggestions = _suggestions(name, names)
    data: dict[str, Any] = {"player_not_found": name}
    line = f'CourtAI has no game logs for a player named "{name}".'
    if suggestions:
        data["suggestions"] = suggestions
        line += f" Did you mean: {', '.join(suggestions)}?"
    return ToolOutput(data, [line])


async def _checked(name: str, body: dict[str, Any], players: Callable[[], Awaitable[list[str]]]) -> _Found:
    """Logs for `name`, confirmed only when `name` is exactly a /players name."""

    try:
        names = list(dict.fromkeys(await players()))
    except APIError as error:
        if error.refuses_the_account:
            raise
        return _Found(
            name,
            None,
            body,
            [f'{NAME_MATCHED_BY_STATSPLUS}. The CourtAI player list could not be read to check "{name}".'],
        )
    exact = next((n for n in names if normalize(n) == normalize(name)), None)
    if exact is not None:
        return _Found(name, exact, body, players=names)
    return _Found(
        name,
        None,
        body,
        [f'{NAME_MATCHED_BY_STATSPLUS}. "{name}" is not a name in the CourtAI player list.'],
        _suggestions(name, names),
        players=names,
    )


def _teammate_names(names: list[str] | None, field: str) -> list[str] | ToolOutput:
    """The teammate names to send, trimmed; an empty name is a field error."""

    cleaned = [n.strip() for n in names or []]
    if any(not n for n in cleaned):
        return _error(f"`{field}` names must not be empty.", field)
    return list(dict.fromkeys(cleaned))


def teammate_line(t: dict[str, Any]) -> str:
    """One teammate filter in words, with the disclosure when his name is not exactly a /players name
    (shared by `query_game_logs` and `save_filter_set`)."""

    line = f"Teammate filter: {t['words']}."
    if not t["name_confirmed"]:
        line += (
            f' {NAME_MATCHED_BY_STATSPLUS}, not necessarily "{t["closest_match_to"]}"; do not present'
            " it as that player."
            if t["checked"]
            else f' The CourtAI player list could not be read to check "{t["closest_match_to"]}".'
        )
        if t.get("suggestions"):
            line += f" Close names in the CourtAI player list: {', '.join(t['suggestions'])}."
    return line


def _teammate(asked: str, field: str, players: list[str] | None) -> dict[str, Any]:
    """One teammate filter entry: confirmed only when `asked` is exactly a /players name."""

    exact = next((n for n in players or [] if normalize(n) == normalize(asked)), None)
    if exact is not None:
        return {"name": exact, "name_confirmed": True, "words": f"{field} {exact}"}
    entry: dict[str, Any] = {
        "name": None,
        "closest_match_to": asked,
        "name_confirmed": False,
        "words": f'{field} the closest match to "{asked}"',
        "checked": players is not None,
    }
    if players and (close := _suggestions(asked, players)):
        entry["suggestions"] = close
    return entry


async def _missing_teammates(api: StatsPlusAPI, teammates: list[str], season: str | None) -> list[str]:
    """The teammates the backend has no game logs for, found by asking for each one's own logs."""

    own = [("season_filter", season)] if season else []
    return [n for n in teammates if await _game_logs(api, n, own) is None]


def _teammate_not_found(missing: list[str], players: list[str]) -> ToolOutput:
    suggestions = {n: s for n in missing if (s := _suggestions(n, players))}
    data: dict[str, Any] = {"teammate_not_found": missing}
    lines = []
    for n in missing:
        line = f'CourtAI has no game logs for a teammate named "{n}".'
        if n in suggestions:
            line += f" Did you mean: {', '.join(suggestions[n])}?"
        lines.append(line)
    if suggestions:
        data["suggestions"] = suggestions
    return ToolOutput(data, lines)


def _opponent(matchup: str) -> tuple[str | None, bool]:
    # "DET vs. CHA" (home) or "DET @ CHA" (away)
    parts = matchup.split()
    return (parts[-1] if len(parts) >= 3 else None), " vs" in f" {matchup}"


def _row_team(row: dict[str, Any]) -> str | None:
    parts = str(row.get("MATCHUP", "")).split()
    return parts[0] if parts else None


def _team(rows: list[dict[str, Any]]) -> str | None:
    """His team in his latest game."""

    return _row_team(rows[-1]) if rows else None


def _teams(rows: list[dict[str, Any]]) -> set[str]:
    """Every team he played for in these rows (several after a trade)."""

    return {team for row in rows if (team := _row_team(row))}


def _game(
    row: dict[str, Any],
    markets: list[str],
    opp_ranks: dict[str, int],
    companions: list[str] | None = None,
    vs_keys: list[tuple[str, str]] | None = None,
    columns: list[str] | None = None,
) -> dict[str, Any]:
    opp, home = _opponent(str(row.get("MATCHUP", "")))
    game = {
        "date": str(row.get("GAME_DATE")),
        "opp": opp,
        "home": home,
        "opp_rank": opp_ranks.get(opp),
        "MIN": row.get("MIN"),
    }
    for market in markets:
        game[market] = row.get(MARKET_COLUMNS[market])
    for stat in companions or ():
        game[stat] = row.get(stat)
    for stat in columns or ():
        game[stat] = row.get(MARKET_COLUMNS.get(stat, stat))
    if vs_keys and isinstance(ranks := row.get("teams_against_ranks"), dict):
        game["vs_ranks"] = [{"metric": metric, "rank": ranks.get(key)} for metric, key in vs_keys]
    return game


def _averages(
    row: dict[str, Any] | None,
    markets: list[str],
    games: int | None,
    companions: list[str] | None = None,
    columns: list[str] | None = None,
) -> dict[str, Any] | None:
    if not row:
        return None
    out: dict[str, Any] = {} if games is None else {"games": games}
    out["MIN"] = row.get("MIN")
    for market in markets:
        out[market] = row.get(MARKET_COLUMNS[market])
    for stat in companions or ():
        out[stat] = row.get(stat)
    for stat in columns or ():
        out[stat] = row.get(MARKET_COLUMNS.get(stat, stat))
    if coverage := _pbp_coverage(row, columns or ()):
        out["pbp_coverage"] = coverage
    return out


def _pbp_coverage(row: dict[str, Any], columns: Any) -> list[dict[str, Any]] | None:
    """How many of the summary's games have play-by-play for each asked metric, from the backend's
    `PBP_COVERAGE`, one entry per distinct count in the asked order; None when none is asked or reported."""

    coverage, asked = row.get("PBP_COVERAGE"), [c for c in columns if c in PBP_METRICS]
    total = coverage.get("TOTAL") if isinstance(coverage, dict) else None
    if not asked or not isinstance(total, int):
        return None
    groups: dict[int, list[str]] = {}
    for metric in asked:
        if isinstance(covered := coverage.get(metric), int):  # type: ignore[union-attr]
            groups.setdefault(covered, []).append(metric)
    return [{"metrics": m, "games_covered": k, "games_total": total} for k, m in groups.items()] or None


def _change_pct(current: float | None, previous: float | None) -> float | None:
    """MetricsDashboardRow's getChange: 0 -> 0/0 = 0%, N -> 0 = undefined (None)."""

    if current is None or previous is None:
        return None
    if previous == 0:
        return 0.0 if current == 0 else None
    return round((current - previous) / previous * 100, 1)


def _direction(current: float | None, previous: float | None) -> str | None:
    """PerformanceAverages' getStatColor/getComparisonIcon: ratio > 1.05 up, < 0.95 down, else flat."""

    if current is None or previous is None:
        return None
    if previous == 0:
        return "flat" if current == 0 else "up"
    ratio = current / previous
    return "up" if ratio > 1.05 else "down" if ratio < 0.95 else "flat"


def _display(
    chart: str,
    averages: dict[str, Any] | None,
    season: dict[str, Any] | None,
    games: list[dict[str, Any]],
    markets: list[str],
    line: float | None,
    closing: bool = False,
) -> dict[str, Any] | None:
    """Display arithmetic the web app also does in the browser (per 36, games over a line).

    `line` is the one line every game is counted against. With `closing` (crf04/statsplus#216) a game with a
    `closing_line` is counted against that instead, `line` is the season average the others use, and
    `display.line` is null: there is no single line.

    Amendment to "never compute" on crf04/statsplus#91: the card shows these,
    matching the web app's own formulas (MetricsDashboardRow, PerformanceAverages)
    exactly, so the text can state the same values the card does. The web app
    computes `getChange`/`getComparisonIcon` from the unrounded per-36 value
    (ChartComponent's getPer36Value, PerformanceAverages' calculatePer36) and
    only rounds for display; `per36_change_pct` and `others[*].direction` here
    do the same — computed from the unrounded per-36 values, not from the
    1-dp values returned in `per36`/`season_per36`.
    """

    if line is None and not closing and not (averages and season):
        return None
    if not games:
        # Nothing to compute per game or per 36: only the line and its 0/0 counts, so text and structure agree.
        # Counted only against closing lines, no game had one: no hit rate.
        empty = None if closing and line is None else "0/0"
        return {
            "per36": {},
            "season_per36": {},
            "line": line,
            "over_line": empty,
            "over_line_last5": empty,
            "over_line_last10": empty,
            "raw_change_pct": None,
            "per36_change_pct": None,
            "over_line_pct": None,
            "others": {},
        }
    averages, season = averages or {}, season or {}
    column = MARKET_COLUMNS[chart]

    def per36(row: dict[str, Any], market: str) -> float | None:
        minutes, value = row.get("MIN"), row.get(MARKET_COLUMNS[market])
        if not minutes or value is None:
            return None
        return value / minutes * 36

    raw, season_raw = averages.get(column), season.get(column)
    per36_raw_map = {m: per36(averages, m) for m in markets}
    season_per36_raw_map = {m: per36(season, m) for m in markets}
    per36_map = {m: (v if v is None else round(v, 1)) for m, v in per36_raw_map.items()}
    season_per36_map = {m: (v if v is None else round(v, 1)) for m, v in season_per36_raw_map.items()}

    def line_of(game: dict[str, Any]) -> float | None:
        found = game.get("closing_line") if closing else None
        return found["value"] if found else line

    # A game with no line to count against (`closing: true` and no close of its own) is not counted.
    lined = [g for g in games if line_of(g) is not None]
    recent = list(reversed(lined))

    def over(sample: list[dict[str, Any]]) -> str:
        # ChartComponent's overLineCount/numericOrZero: a missing stat counts as 0 (so it is
        # "under"), and every game counts in the denominator, not just games with the stat.
        if chart in TRACKING_STATS:  # null = not tracked yet: not a game under the line
            sample = [g for g in sample if g.get(chart) is not None]
        count = sum((g.get(chart) if g.get(chart) is not None else 0) > line_of(g) for g in sample)
        return f"{count}/{len(sample)}"

    counted = bool(lined)
    over_line = over(lined) if counted else None

    def over_pct(ratio: str | None) -> float | None:
        if ratio is None:
            return None
        num, den = (int(x) for x in ratio.split("/"))
        return round(num / den * 100, 1) if den else None

    others = {
        m: {
            "current": per36_map[m],
            "season": season_per36_map[m],
            "direction": _direction(per36_raw_map[m], season_per36_raw_map[m]),
        }
        for m in markets
        if m != chart
    }
    others["MIN"] = {
        "current": averages.get("MIN"),
        "season": season.get("MIN"),
        # PerformanceAverages excludes MIN from its compared stats (allStats filters out 'MIN'),
        # so the web app never assigns MIN a direction; MIN's value is still shown, unranked.
        "direction": None,
    }

    return {
        "per36": per36_map,
        "season_per36": season_per36_map,
        "line": None if closing else line,
        "over_line": over_line,
        "over_line_last5": over(recent[:5]) if counted else None,
        "over_line_last10": over(recent[:10]) if counted else None,
        "raw_change_pct": _change_pct(raw, season_raw),
        "per36_change_pct": _change_pct(per36_raw_map.get(chart), season_per36_raw_map.get(chart)),
        "over_line_pct": over_pct(over_line),
        "others": others,
    }


def _season_line(season_average: float | None) -> float | None:
    """The web app's default line: `formatNumber(avg, 1)`, i.e. JS `toFixed(1)`.

    toFixed rounds the exact binary value and takes the larger candidate on a tie;
    Python's round() takes the even one (round(0.25, 1) == 0.2), so round half up.
    """

    if season_average is None:
        return None
    return float(Decimal(season_average).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _closing_line(row: dict[str, Any], chart: str) -> dict[str, Any] | None:
    """The row's closing line for `chart`, `closing_lines[chart]` (crf04/statsplus#429; a row without that key
    has only the points `closing_line`, crf04/statsplus#216), as `{value, book}` with the book's display
    name, or None when it is null, absent or not a usable line (a number in the range a line can take, and a
    book)."""

    by_market = row.get("closing_lines")
    if isinstance(by_market, dict):
        found = by_market.get(chart)
    else:
        found = row.get("closing_line") if chart == "PTS" else None
    if not isinstance(found, dict):
        return None
    value, book = found.get("value"), found.get("book")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not (math.isfinite(value) and 0 <= value <= MAX_LINE) or not isinstance(book, str) or not book:
        return None
    return {"value": float(value), "book": BOOK_NAMES.get(book, book)}


def _iso_date(value: str | None) -> Date | None:
    """`value` as a date when it is a YYYY-MM-DD string, else None."""

    try:
        return Date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _posted_line(body: dict[str, Any], chart: str) -> dict[str, Any] | None:
    """Today's posted line for `chart` (crf04/statsplus#238) from the body's `posted_line`, as `{value,
    provider, game_date, matchup}` with the provider's display name; None when the key is null, absent or
    has no usable line for that stat. The backend has already chosen the line and its provider."""

    found = body.get("posted_line")
    lines = found.get("lines") if isinstance(found, dict) else None
    entry = lines.get(chart) if isinstance(lines, dict) else None
    if not isinstance(entry, dict):
        return None
    value, provider = entry.get("value"), entry.get("provider")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not (math.isfinite(value) and 0 <= value <= MAX_LINE) or not isinstance(provider, str) or not provider:
        return None
    game_date, matchup = found.get("game_date"), found.get("matchup")
    return {
        "value": float(value),
        "provider": PROVIDER_NAMES.get(provider, BOOK_NAMES.get(provider, provider)),
        "game_date": game_date if isinstance(game_date, str) else None,
        "matchup": matchup if isinstance(matchup, str) and matchup else None,
    }


def _posted_prices(body: dict[str, Any], chart: str, now: datetime) -> dict[str, Any] | None:
    """Every provider's line and price and every sportsbook's for `chart` in the posted line's game
    (crf04/statsplus#265), with that game's teams and date; None when the body has no `posted_line`. The
    line used for counting does not matter: a named line leaves these as posted."""

    found = body.get("posted_line")
    if not isinstance(found, dict):
        return None
    game_date, matchup = found.get("game_date"), found.get("matchup")
    books = book_entries(found.get("book_lines"), chart, now)
    return {
        "matchup": matchup if isinstance(matchup, str) and matchup else None,
        "game_date": game_date if isinstance(game_date, str) else None,
        "providers": provider_entries(found.get("provider_lines"), found.get("line_prices"), chart),
        "books": books["books"] if books else [],
        "books_as_of": books["as_of"] if books else None,
        "books_closing": books["closing"] if books else None,
    }


def _posting(prices: dict[str, Any] | None, value: float) -> dict[str, int]:
    """How many of the posted line's game's providers and sportsbooks post `value`, of how many post a line
    for the stat, as `{posted_by, source_count}`; empty when none posts one."""

    sources = [*prices["providers"], *prices["books"]] if prices else []
    if not sources:
        return {}
    return {"posted_by": sum(s["line"] == value for s in sources), "source_count": len(sources)}


def _has_prices(prices: dict[str, Any]) -> bool:
    """Whether any provider states a per-pick price or any sportsbook has a line: a provider's line alone
    is not a price."""

    return bool(
        prices["books"] or any(p["over"] is not None or p["under"] is not None for p in prices["providers"])
    )


def _price_lines(d: dict[str, Any]) -> list[str]:
    """The posted line's game's provider and sportsbook prices, after the sentence that states the line."""

    line = d["line"]
    prices = line.get("prices")
    if not prices:
        return []
    game = " on ".join(x for x in (prices["matchup"], prices["game_date"]) if x)
    # The posted line's own sentence states an absence; with another counting line, this line does.
    absent = (
        []
        if line["source"] == "posted_line" or _has_prices(prices)
        else [f"The {d['chart_stat']} posted line{f' for {game}' if game else ''}: {NO_PRICES} for it."]
    )
    if not (prices["providers"] or prices["books"]):
        return absent
    books = (
        {"as_of": prices["books_as_of"], "closing": prices["books_closing"], "books": prices["books"]}
        if prices["books"]
        else None
    )
    subject = (
        f"{d['chart_stat']} posted prices for {game}, American odds as posted"
        if game
        else (f"{d['chart_stat']} posted prices, American odds as posted")
    )
    return [
        *absent,
        price_header(subject, prices["providers"], books),
        *price_lines(prices["providers"], books),
    ]


def _closing_lines(
    rows: list[dict[str, Any]], chart: str, fallback: float | None
) -> list[dict[str, Any] | None] | None:
    """Each game's closing line, in row order, when no line was named and games are to be counted against
    them (crf04/statsplus#180's priority); None otherwise.

    Every game must have a line to count against, its own or the season-average `fallback`, so with no
    season average a game without a closing line keeps the whole answer on today's (no line, no hit rate)
    rather than counting some games and not others.
    """

    found = [_closing_line(row, chart) for row in rows]
    if not any(found) or (fallback is None and not all(found)):
        return None
    return found


def _close_books(closes: list[dict[str, Any] | None]) -> dict[str, Any]:
    """How many games had a closing line and from which books, most games first."""

    games_by_book = Counter(found["book"] for found in closes if found)
    return {
        "closing_games": games_by_book.total(),
        "books": sorted(games_by_book, key=lambda book: (-games_by_book[book], book.lower())),
    }


def _closing_line_data(
    closing: list[dict[str, Any] | None], fallback: float | None, through: str, chart: str
) -> dict[str, Any]:
    """The `line` object when games are counted against their closing lines: no single `value`, how many
    games used one and from which books (most games first), and how many used the season average."""

    fell_back = closing.count(None)
    return {
        "source": "closing",
        "value": None,
        "note": f"No line was named, so each game with a stored closing {'points' if chart == 'PTS' else chart} "
        "line is counted against its own line and each game without one against his season average rounded "
        "to 1 decimal" + through + ", as the web app draws it.",
        **_close_books(closing),
        "season_average_games": fell_back,
        "season_average_value": fallback if fell_back else None,
    }


def _line_text(value: float) -> str:
    """The line exactly as counted: `:g` would print 26.999999 as 27, a different threshold."""

    return repr(float(value)).removesuffix(".0")


def _closing_sentence(d: dict[str, Any]) -> str:
    """The hit rate against each game's own closing line: the book and how many games had a real line."""

    stat, line, disp = d["chart_stat"], d["line"], d["display"]
    books, had = line["books"], line["closing_games"]
    lead = f"Chart stat {stat}; line source {line['source']}: {line['note']} "
    if "uncounted_games" in line:  # `closing: true`: a game without a close is not counted
        none = line["uncounted_games"]
        coverage = (
            f"{had} of the {had + none} games had a closing line and {none} had none, which are not counted"
        )
        if not had:
            return f"{lead}No closing {stat} line is stored for these games: {coverage}, so there is no hit rate."
        after = ""
    else:
        none = line["season_average_games"]
        coverage = f"{had} of the {had + none} games had a closing line and {none} had none"
        after = (
            f", counted against his {_line_text(line['season_average_value'])} season average" if none else ""
        )
    return (
        f"{lead}{stat} over his {_words(books)} closing line{'s' if len(books) > 1 else ''} in {disp['over_line']} "
        f"games ({_fmt(disp['over_line_pct'])}%), last 5 {disp['over_line_last5']}, "
        f"last 10 {disp['over_line_last10']}; {coverage}{after} "
        f"(strictly greater: a game exactly on its line is not over; "
        f"a game with no reported {stat} counts as under its line and still counts as a game, "
        f"matching the web app)."
    )


def _untracked_words(chart_stat: str) -> str:
    if chart_stat in TRACKING_STATS:
        return (
            f"a game with no tracked {chart_stat} (null, not tracked yet) is excluded: it is neither over "
            f"nor under the line and is not in the count"
        )
    return f"a game with no reported {chart_stat} counts as under the line and still counts as a game, matching the web app"


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value:g}" if isinstance(value, float) else str(value)


def pbp_percent(fraction: float) -> str:
    """A play-by-play fraction as a percent to 1 decimal: 0.5535 -> "55.4%", 0.5 -> "50%"."""

    return f"{round(fraction * 100, 1):g}%"


def cell(stat: str, value: Any) -> str:
    """One stat's value in words: a play-by-play metric in its unit, and a null as no play-by-play."""

    if stat not in PBP_METRICS:
        return _fmt(value)
    if value is None:
        return NO_PBP
    if stat in PBP_FRACTIONS:
        return pbp_percent(value)
    return f"{_fmt(value)} ft" if stat in PBP_FEET else _fmt(value)


def _words(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def coverage_lines(entries: list[dict[str, Any]] | None, lead: str) -> list[str]:
    """Each `pbp_coverage` entry as "K of N games have play-by-play for ...", after `lead`."""

    return [
        f"{lead}{e['games_covered']} of {e['games_total']} games have play-by-play for {_words(e['metrics'])}."
        for e in entries or ()
    ]


class _WorkspaceLink(Aside):
    """The game-log link and its limits, kept together when moved above the rows."""


def with_chart_link(output: ToolOutput) -> ToolOutput:
    """Give Gemini the workspace link and suggest a native chart for game-by-game questions."""
    data = output.data
    if not data.get("games") or "url" not in data:
        return output
    link = f"[Open interactive chart in CourtAI]({data['url']})"
    lead = [Aside(" ".join([f"Include this link just below the takeaway: {link}", *data["url_limits"]]))]
    if "identity_warning" not in data["player"] and len(data["games"]) > 1:
        lead.append(
            Aside(
                "For game-by-game trends or consistency, draw one interactive bar chart inline in this "
                "reply using Gemini's own tools unless the user wants a different format. Plot the requested "
                "stat for the relevant split using only the returned game rows in date order. Label the "
                "season average if available and leave missing values as gaps. No external requests or "
                "publishing. If inline charts are unavailable, keep the text and CourtAI link."
            )
        )
    return replace(
        output, lines=[*lead, *(line for line in output.lines if not isinstance(line, _WorkspaceLink))]
    )


def _lines(d: dict[str, Any]) -> list[str]:
    a, p = d["applied"], d["player"]
    team = p["team"] or "team n/a"
    if p["name"]:
        head = f"{p['name']} ({team}) game logs"
    else:
        head = f'Game logs for the closest match to "{p["closest_match_to"]}" ({team})'
    lines = [
        f"{head}, {a['season']}, {a['through_words']}: {a['summary']}. Opponent rank scale: {d['rank_scale']}.",
        *(d["season_choice"]["words"] if "season_choice" in d else []),
    ]
    if not p["name"]:
        lines.append(
            f'{NAME_MATCHED_BY_STATSPLUS}, not necessarily "{p["closest_match_to"]}"; CourtAI does not say '
            f'whom it picked. Do not present these as "{p["closest_match_to"]}"\'s logs; ask the user which '
            "player they mean if it matters."
        )
        if d.get("suggestions"):
            lines.append(f"Close names in the CourtAI player list: {', '.join(d['suggestions'])}.")
    for f in a["filters"]:
        name = f"row {f['row']}" if "row" in f else f["filter"]
        lines.append(f"Filter {name} (ranks {f['metric']}): {f['words']}.")
    if a["filters"]:
        lines.append(
            f"Teams matched that he faced: {', '.join(a['teams_matched']) or 'none'}. "
            f"Rankings as of {a['rankings_as_of']}."
        )
    if d["opp_rank_metric"]:
        lines.append(
            f"Opp rank: each game's opponent's whole-season rank in {d['opp_rank_metric']} as of "
            f"{a['rankings_as_of']}, 1-30 (30 = allows the most), for the charted stat {d['chart_stat']} only"
            + ("; it is not the filter's rank." if a["filters"] else ".")
        )
    if any("vs_ranks" in g for g in d["games"]):
        lines.append(
            f"Filter rank: each game's opponent's whole-season rank on each vs filter's row as of "
            f"{a['rankings_as_of']}, 1-30 (30 = allows the most), the number the filter's range was compared "
            "with; it ranks by position with ties broken by team code, so a tied team's filter rank can differ "
            "from its opp rank."
        )
    for key, label in (("minutes", "Minutes"), ("location", "Location"), ("opponent", "Opponent")):
        if key in a:
            lines.append(f"{label} filter: {a[key]['words']}.")
    for s in a.get("stats", []):
        fails = "; a game without play-by-play for it fails the range" if s["stat"] in PBP_METRICS else ""
        lines.append(f"Stat filter (his own line): {s['words']}{fails}.")
    if "from_date" in a:
        lines.append(f"Date filter: {a['from_date']['words']}.")
    for key in ("with", "without"):
        lines += [teammate_line(t) for t in a.get(key, [])]
    if "teammate_basis" in a:
        lines.append(a["teammate_basis"])
    if a["last_n"]:
        lines.append(f"Last {a['last_n']} games only.")
    avg, season, games = d["averages"], d["season_averages"], d["games"]
    stats = ["MIN", *d["markets"], *d.get("companions", []), *d.get("columns", [])]
    thin = " [thin sample]" if 0 < len(games) < 5 else ""
    if pbp := [k for k in stats if k in PBP_METRICS]:
        lines.append(
            f"Play-by-play columns (PBPStats; a game without play-by-play for a metric reads {NO_PBP}, never 0): "
            + "; ".join(f"{k} = {PBP_METRICS[k]}" for k in pbp)
            + "."
        )
    if games and avg:
        lines.append(
            f"{avg['games']} games{thin}. Filtered averages (CourtAI): "
            + "; ".join(f"{k} {cell(k, avg[k])}" for k in stats)
            + "."
        )
        lines += coverage_lines(avg.get("pbp_coverage"), "Play-by-play coverage, filtered games: ")
    else:
        lines.append("No games match.")
    if season:
        lines.append(
            f"Season averages (CourtAI, {season['games']} games): "
            + "; ".join(f"{k} {cell(k, season[k])}" for k in stats)
            + "."
        )
        lines += coverage_lines(season.get("pbp_coverage"), "Play-by-play coverage, season games: ")
    disp = d["display"]
    if disp and games:
        lines.append(
            "Per 36 (display arithmetic, as the web app shows): "
            + "; ".join(
                f"{m} {_fmt(disp['per36'][m])} vs season {_fmt(disp['season_per36'][m])}"
                for m in d["markets"]
            )
            + "."
        )
        lines.append(
            f"{d['chart_stat']} raw change vs season: {_fmt(disp['raw_change_pct'])}%; "
            f"per 36 change vs season: {_fmt(disp['per36_change_pct'])}%."
        )
        lines.append(
            "Other stats vs season (display arithmetic; per 36 except MIN; direction of the ratio): "
            + "; ".join(
                f"{k} {_fmt(v['current'])} vs {_fmt(v['season'])} ({v['direction'] or 'n/a'})"
                for k, v in disp["others"].items()
            )
            + "."
        )
    if disp and d["line"]["source"] == "closing":
        lines.append(_closing_sentence(d))
    elif disp and disp["line"] is not None:
        chart_stat, source = d["chart_stat"], d["line"]["source"]
        lines.append(
            f"Chart stat {chart_stat}; line source {source}: {d['line']['note']} "
            f"{chart_stat} over the line {_line_text(disp['line'])} ({source}) in {disp['over_line']} games "
            f"({_fmt(disp['over_line_pct'])}%), last 5 {disp['over_line_last5']}, "
            f"last 10 {disp['over_line_last10']} (strictly greater: a game exactly on the line is not over; "
            f"{_untracked_words(chart_stat)})."
        )
    elif not (disp and games):
        lines.append(f"Chart stat {d['chart_stat']}; line source {d['line']['source']}: {d['line']['note']}")
    lines += _price_lines(d)
    if games:
        lines.append("Games, oldest first:")
    for g in games:
        where = "vs" if g["home"] else "@"
        ranks = [f"opp rank {g['opp_rank']}"] if g["opp_rank"] is not None else []
        ranks += [f"{r['metric']} rank {_fmt(r['rank'])}" for r in g.get("vs_ranks", [])]
        rank = f" ({'; '.join(ranks)})" if ranks else ""
        game = f"{g['date']} {where} {g['opp']}{rank}: " + ", ".join(f"{k} {cell(k, g[k])}" for k in stats)
        if g.get("closing_line"):
            game += f", closing line {_line_text(g['closing_line']['value'])} ({g['closing_line']['book']})"
        elif "uncounted_games" in d["line"]:
            game += ", no closing line (not counted)"
        lines.append(game)
    if "url" in d:
        lines.append(
            _WorkspaceLink(
                " ".join(
                    [
                        f"Log Workspace link (share it to open these game logs in the CourtAI web app): {d['url']}",
                        *d["url_limits"],
                    ]
                )
            )
        )
    return lines + limit_lines(d["limits"])
