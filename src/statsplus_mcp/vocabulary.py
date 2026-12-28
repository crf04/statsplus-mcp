"""The shared StatsPlus vocabulary: filter labels, Bases, the rank scale and score labels.

Every relabelling the tools do lives here, so the enum Claude sees, the drivers
`get_matchup` reports and the filters `query_game_logs` accepts cannot drift.
Nothing here computes a statistic: it maps names, flips rank direction and
formats backend values.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator

RANK_TEAMS = 30
RANK_SCALE = "1-30, 30 = allows the most of the metric (1 = allows the fewest)"


@dataclass(frozen=True)
class OpponentFilter:
    label: str
    token: str  # the backend `teams_against[]` value
    category: str
    metric: str  # what the backend ranks, in words (team_filter_rankings.TEAM_FILTER_RANKINGS)
    verb: str = "allowing"


_ASSIST_WORDS = {"Two-pointers": "two-point", "Three-pointers": "three-point"}

# Play type filters rank points allowed per 48 from the play type, the Matchup's play-type points row
# (crf04/statsplus#318). The bare tokens (`Transition`, ...) rank points per possession: never sent.
_PLAY_TYPES = (
    ("Transition", "Transition"),
    ("Isolation", "Isolation"),
    ("PnR ball handler", "PRBallHandler"),
    ("PnR roll man", "PRRollMan"),
    ("Spot up", "Spotup"),
    ("Cut", "Cut"),
    ("Handoff", "Handoff"),
    ("Off screen", "OffScreen"),
    ("Post up", "Postup"),
    ("Putback", "OffRebound"),
    ("Misc", "Misc"),
)


def _filters() -> tuple[OpponentFilter, ...]:
    traditional = [
        ("Points allowed", "OPP_PTS", "allowing", "points allowed per 48"),
        ("Defensive Rating", "DRTG", "allowing", "points allowed per 100 possessions"),
        ("Rebounds allowed", "OPP_REB", "allowing", "rebounds allowed per 48"),
        ("Assists allowed", "OPP_AST", "allowing", "assists allowed per 48 (traditional box score)"),
        ("Steals + blocks", "OPP_STOCKS", "allowing", "steals + blocks per 48"),
        ("Steals", "OPP_STL", "allowing", "steals per 48"),
        ("Blocks", "OPP_BLK", "allowing", "blocks per 48"),
        ("Free throw attempts allowed", "OPP_FTA", "allowing", "free throw attempts allowed per 48"),
        ("Turnovers forced", "OPP_TOV", "forcing", "turnovers forced per 48"),
        ("3s allowed", "OPP_FG3M", "allowing", "3PT makes allowed per 48"),
        ("3PT attempts allowed", "OPP_FG3A", "allowing", "3PT attempts allowed per 48"),
    ]
    shot_types = [
        ("Catch & shoot points", "C&S PTS", "3s and 2s made, as points, allowed per 48"),
        ("Catch & shoot 3s", "C&S 3s", "3PT makes allowed per 48"),
        ("Catch & shoot 3PA", "C&S 3A", "3PT attempts allowed per 48"),
        ("Pull-up points", "PU PTS", "3s and 2s made, as points, allowed per 48"),
        ("Pull-up 2s", "PU 2s", "2PT makes allowed per 48"),
        ("Pull-up 3s", "PU 3s", "3PT makes allowed per 48"),
        ("Less Than 10 ft", "Less Than 10 ft", "2PT makes allowed per 48"),
    ]
    assists = [
        ("Rim", "AtRimAssists"),
        ("Two-pointers", "TwoPtAssists"),
        ("Three-pointers", "ThreePtAssists"),
        ("Arc 3", "Arc3Assists"),
        ("Corner 3", "Corner3Assists"),
        ("Short mid-range", "ShortMidRangeAssists"),
        ("Long mid-range", "LongMidRangeAssists"),
    ]
    return (
        *(
            OpponentFilter(f"Traditional: {name}", token, "Traditional", metric, verb)
            for name, token, verb, metric in traditional
        ),
        *(
            OpponentFilter(f"Shot type: {name}", token, "Shot type", metric)
            for name, token, metric in shot_types
        ),
        *(
            OpponentFilter(
                f"Play type: {name}",
                f"sheet:play_types:{key}:PTS",
                "Play type",
                f"{name} points allowed per 48",
            )
            for name, key in _PLAY_TYPES
        ),
        *(
            OpponentFilter(
                f"Assist location: {name}",
                token,
                "Assist location",
                f"{_ASSIST_WORDS.get(name, name.lower())} assists allowed per 48",
            )
            for name, token in assists
        ),
    )


OPPONENT_FILTERS: tuple[OpponentFilter, ...] = _filters()

# The Defense Sheet rows the web app's Team Filter offers by name (crf04/statsplus#311): each label sends
# its exact `sheet:` reference, so it ranks the row's Season allowed per 48 like a chained `row`. The
# labels after the category are the web app's.
_SHOT_ZONE_FILTERS = (
    ("Restricted Area", "Restricted Area"),
    ("In The Paint (Non-RA)", "Paint (Non-RA)"),
    ("Mid-Range", "Mid-Range"),
    ("Corner 3", "Corner 3"),
    ("Above the Break 3", "Above the Break 3"),
)
_SHOT_TYPE_SHEET_FILTERS = (
    ("Catch and Shoot:FG2M", "Catch & Shoot 2s"),
    ("Catch and Shoot:FG2A", "Catch & Shoot 2PA"),
    ("Pullups:FG2A", "Pull-Up 2PA"),
    ("Pullups:FG3A", "Pull-Up 3PA"),
    ("Less Than 10 ft:FG2A", "Inside 10 ft 2PA"),
)


def _sheet_filters() -> tuple[OpponentFilter, ...]:
    rows = [
        *(
            ("Shot zone", "shot_zones", f"{zone}:{stat}", f"{name} {words}")
            for zone, name in _SHOT_ZONE_FILTERS
            for stat, words in (("FGM", "Makes"), ("FGA", "Attempts"))
        ),
        *(("Shot type", "shot_types", key, name) for key, name in _SHOT_TYPE_SHEET_FILTERS),
    ]
    return tuple(
        OpponentFilter(
            f"{category}: {name}", sheet_reference(base, row_key), category, row_metric(base, row_key)
        )
        for category, base, row_key, name in rows
    )


# The enum Claude picks from. Kept literal so the JSON schema lists every label; the last 15 are the
# Defense Sheet row filters (SHEET_LABEL_FILTERS).
FilterLabel = Literal[
    "Traditional: Points allowed",
    "Traditional: Defensive Rating",
    "Traditional: Rebounds allowed",
    "Traditional: Assists allowed",
    "Traditional: Steals + blocks",
    "Traditional: Steals",
    "Traditional: Blocks",
    "Traditional: Free throw attempts allowed",
    "Traditional: Turnovers forced",
    "Traditional: 3s allowed",
    "Traditional: 3PT attempts allowed",
    "Shot type: Catch & shoot points",
    "Shot type: Catch & shoot 3s",
    "Shot type: Catch & shoot 3PA",
    "Shot type: Pull-up points",
    "Shot type: Pull-up 2s",
    "Shot type: Pull-up 3s",
    "Shot type: Less Than 10 ft",
    "Play type: Transition",
    "Play type: Isolation",
    "Play type: PnR ball handler",
    "Play type: PnR roll man",
    "Play type: Spot up",
    "Play type: Cut",
    "Play type: Handoff",
    "Play type: Off screen",
    "Play type: Post up",
    "Play type: Putback",
    "Play type: Misc",
    "Assist location: Rim",
    "Assist location: Two-pointers",
    "Assist location: Three-pointers",
    "Assist location: Arc 3",
    "Assist location: Corner 3",
    "Assist location: Short mid-range",
    "Assist location: Long mid-range",
    "Shot zone: Restricted Area Makes",
    "Shot zone: Restricted Area Attempts",
    "Shot zone: Paint (Non-RA) Makes",
    "Shot zone: Paint (Non-RA) Attempts",
    "Shot zone: Mid-Range Makes",
    "Shot zone: Mid-Range Attempts",
    "Shot zone: Corner 3 Makes",
    "Shot zone: Corner 3 Attempts",
    "Shot zone: Above the Break 3 Makes",
    "Shot zone: Above the Break 3 Attempts",
    "Shot type: Catch & Shoot 2s",
    "Shot type: Catch & Shoot 2PA",
    "Shot type: Pull-Up 2PA",
    "Shot type: Pull-Up 3PA",
    "Shot type: Inside 10 ft 2PA",
]

# Display order matches the web app's Score Matrix (Shot types first, Blend last).
BASES: tuple[tuple[str, str], ...] = (
    ("shot_types", "Shot types"),
    ("shot_zones", "Shot zones"),
    ("play_types", "Play types"),
    ("assist_locations", "Assist locations"),
    ("traditional", "Traditional"),
    ("rebound_types", "Rebound types"),
)
BASE_LABELS = dict(BASES)
# A Base the backend sends only once its streams ship (crf04/statsplus#234): a Matchup that carries
# none of it is read, and worded, exactly as before (`matchup_reading.active_bases`).
OPTIONAL_BASES = frozenset({"rebound_types"})
REBOUND_MARKETS = frozenset({"REB", "PR", "RA", "PRA"})

SLICE_LABELS: dict[str, dict[str, str]] = {
    "play_types": {key: name for name, key in _PLAY_TYPES},
    "shot_types": {
        "Catch and Shoot": "Catch & shoot",
        "Pullups": "Pull-ups",
        "Less Than 10 ft": "Less Than 10 ft",
    },
    "shot_zones": {
        "Restricted Area": "Restricted area",
        "In The Paint (Non-RA)": "Paint (non-RA)",
        "Mid-Range": "Mid-range",
        "Corner 3": "Corner 3",
        "Above the Break 3": "Above-break 3",
    },
    "assist_locations": {
        "AtRimAssists": "Rim",
        "Arc3Assists": "Arc 3",
        "Corner3Assists": "Corner 3",
        "ShortMidRangeAssists": "Short mid-range",
        "LongMidRangeAssists": "Long mid-range",
        "Assists": "All assists",
    },
    "traditional": {
        "OPP_PTS": "Points",
        "OPP_AST": "Assists",
        "OPP_FGM": "FG made",
        "OPP_FGA": "FG attempts",
        "OPP_FG3M": "3s made",
        "OPP_FG3A": "3PT attempts",
        "OPP_FTM": "FT made",
        "OPP_FTA": "FT attempts",
        "OPP_REB": "Rebounds",
        "OPP_TOV": "Turnovers",
        "OPP_STL": "Steals",
        "OPP_BLK": "Blocks",
    },
    "rebound_types": {
        "DefTwoPtRebounds": "DREB off 2PT misses",
        "DefThreePtRebounds": "DREB off 3PT misses",
        "FTDefRebounds": "DREB off FT misses",
        "OffTwoPtRebounds": "OREB off 2PT misses",
        "OffThreePtRebounds": "OREB off 3PT misses",
        "FTOffRebounds": "OREB off FT misses",
    },
}

# Each Rebound types slice in words, for a driver sentence and a row's metric.
REBOUND_PHRASES: dict[str, str] = {
    "DefTwoPtRebounds": "defensive rebounds off two-point misses",
    "DefThreePtRebounds": "defensive rebounds off three-point misses",
    "FTDefRebounds": "defensive rebounds off free-throw misses",
    "OffTwoPtRebounds": "offensive rebounds off two-point misses",
    "OffThreePtRebounds": "offensive rebounds off three-point misses",
    "FTOffRebounds": "offensive rebounds off free-throw misses",
}

# The slices a Target Qualifier may name, per Base, in publication order: a copy of
# statsplus-backend `PLAYER_DIET_QUALIFIER_SLICES` (`app/domain/player_diet_taxonomy.py`,
# Synergy's `Misc` excluded). The backend's `400 invalid_input` backstops a drifted copy.
ShotZoneSlice = Literal[
    "Restricted Area", "In The Paint (Non-RA)", "Mid-Range", "Corner 3", "Above the Break 3"
]
PlayTypeSlice = Literal[
    "Transition",
    "Isolation",
    "PRBallHandler",
    "PRRollMan",
    "OffRebound",
    "Spotup",
    "Cut",
    "Handoff",
    "OffScreen",
    "Postup",
]
ShotTypeSlice = Literal["Catch and Shoot", "Pullups", "Less Than 10 ft"]
AssistLocationSlice = Literal[
    "Arc3Assists", "Corner3Assists", "AtRimAssists", "ShortMidRangeAssists", "LongMidRangeAssists"
]
QUALIFIER_SLICES: dict[str, tuple[str, ...]] = {
    "shot_zones": get_args(ShotZoneSlice),
    "play_types": get_args(PlayTypeSlice),
    "shot_types": get_args(ShotTypeSlice),
    "assist_locations": get_args(AssistLocationSlice),
}

# A Backtest's stat columns: a copy of the coordination repository's
# docs/contracts/target-stat-catalogue.json, in its order.
StatColumn = Literal[
    "PTS", "REB", "AST", "3PM", "FG2A", "FG2M", "3PA", "FGM", "FGA", "FTM", "FTA", "STL", "BLK", "TOV", "OREB",
    "DREB", "PF", "MIN", "PA", "PR", "RA", "PRA", "SB", "PTS/36", "REB/36", "AST/36", "3PM/36",
    "FG2A/36", "3PA/36", "FGA/36", "FTA/36", "STL/36", "BLK/36", "TOV/36", "PRA/36", "PR/36", "PA/36",
    "FG%", "3P%", "TS%", "PTS/FGA",
]  # fmt: skip

# The three-point stats go by two spellings across CourtAI (crf04/statsplus#498): the Matchup, the board and
# game logs say 3PM and FG3A, the Target catalogue 3PM and 3PA. Every input takes both; each tool answers in its own.
MARKET_SPELLINGS = {"FG3M": "3PM", "3PA": "FG3A"}
CATALOGUE_SPELLINGS = {"FG3M": "3PM", "FG3A": "3PA", "FG3M/36": "3PM/36", "FG3A/36": "3PA/36"}


def either_spelling(codes: Any, spellings: dict[str, str]) -> Any:
    """The Literal `codes` also taking the other spelling of each code it holds, read as its own spelling."""

    own = get_args(codes)
    aliases = {alias: code for alias, code in spellings.items() if code in own and alias not in own}
    return Annotated[Literal[(*own, *aliases)], AfterValidator(lambda code: aliases.get(code, code))]


StatColumnArg = either_spelling(StatColumn, CATALOGUE_SPELLINGS)

# The catalogue's play-by-play season averages (crf04/statsplus#563), in its order, with their labels: Average
# Qualifier stats only, never a stat column, and raw only (no /36).
PBP_QUALIFIER_LABELS = {
    "xEFG%": "Shot quality",
    "UAST_FG%": "Unassisted FG%",
    "AND1%": "And-one frequency",
    "2PT_DIST": "2PT distance",
    "3PT_DIST": "3PT distance",
    "SFD": "Shooting fouls drawn",
    "2PT_SFD": "2PT fouls drawn",
    "3PT_SFD": "3PT fouls drawn",
    "AST_PTS": "Assist points",
    "PUTBACK_PTS": "Putback points",
    "2ND_CH_PTS": "Second chance points",
    "PEN_PTS": "Penalty points",
    "SELF_OREB": "Own misses rebounded",
    "LIVE_TOV": "Live ball turnovers",
    "DEAD_TOV": "Dead ball turnovers",
    "BP_TOV": "Bad pass turnovers",
    "LB_TOV": "Lost ball turnovers",
    "BP_STL": "Bad pass steals",
    "LB_STL": "Lost ball steals",
    "REC_BLK": "Blocks recovered",
}
QualifierStatArg = either_spelling(
    Literal[(*get_args(StatColumn), *PBP_QUALIFIER_LABELS)], CATALOGUE_SPELLINGS
)


# Shot zones have no named-token game-log filter, only Defense Sheet row filters (crf04/statsplus#311).
# Without Defense Sheet row filters these are the nearest filters.
SHOT_ZONE_FALLBACKS: dict[str, str] = {
    "Restricted Area": "Shot type: Less Than 10 ft",
    "In The Paint (Non-RA)": "Shot type: Less Than 10 ft",
    "Mid-Range": "Shot type: Pull-up 2s",
    "Corner 3": "Shot type: Catch & shoot 3s",
    "Above the Break 3": "Traditional: 3s allowed",
}

# Traditional rows with no named-token game-log filter (crf04/statsplus#407): the nearest one, used
# without Defense Sheet row filters.
TRADITIONAL_FALLBACKS: dict[str, str] = {
    "OPP_FGM": "OPP_PTS",
    "OPP_FGA": "OPP_PTS",
    "OPP_FTM": "OPP_FTA",
}

# Play-type rows other than points (crf04/statsplus#416): their per-48 words, and the nearest named-token
# filter, which ranks the same stat over every play type. Turnovers count for the defence, like OPP_TOV.
PLAY_TYPE_STAT_METRICS: dict[str, str] = {"TOV": "turnovers forced per 48", "FTT": "FT trips allowed per 48"}
PLAY_TYPE_FALLBACKS: dict[str, str] = {"TOV": "OPP_TOV", "FTT": "OPP_FTA"}
FORCED_PLAY_TYPE_STATS = frozenset({"TOV"})

# Stats the backend's defensive columns count *for* the defence, so "allows the
# most" does not read as "softest" for them.
DEFENSIVE_COLUMN_KEYS = frozenset({"OPP_TOV", "OPP_STL", "OPP_BLK"})

STAT_WORDS = {
    "PTS": "points",
    "POSS": "possessions",
    "FG2M": "2PT makes",
    "FG2A": "2PT attempts",
    "FG3M": "3PT makes",
    "FG3A": "3PT attempts",
    "FGM": "field goals made",
    "FGA": "field goal attempts",
    "AST": "assists",
    "FTM": "free throws made",
    "FTA": "free throw attempts",
}

# Shot-type Sheet rows -> the readable-label filter token. Only the pairs in
# `_SHOT_TYPE_EXACT` rank the same Season per-48 metric as the Sheet row
# (statsplus-backend `team_filter_rankings.TEAM_FILTER_RANKINGS`).
_SHOT_TYPE_FILTERS: dict[tuple[str, str], str] = {
    ("Catch and Shoot", "FG3M"): "C&S 3s",
    ("Catch and Shoot", "FG3A"): "C&S 3A",
    ("Catch and Shoot", "PTS"): "C&S PTS",
    ("Catch and Shoot", "FG2M"): "C&S PTS",
    ("Catch and Shoot", "FG2A"): "C&S PTS",
    ("Pullups", "PTS"): "PU PTS",
    ("Pullups", "FG2M"): "PU 2s",
    ("Pullups", "FG3M"): "PU 3s",
    ("Pullups", "FG2A"): "PU 2s",
    ("Pullups", "FG3A"): "PU 3s",
}
_SHOT_TYPE_EXACT = frozenset(
    {
        ("Catch and Shoot", "FG3M"),
        ("Catch and Shoot", "FG3A"),
        ("Catch and Shoot", "PTS"),  # 2*FG2M + 3*FG3M per 48, the combined column behind "C&S points"
        ("Pullups", "PTS"),
        ("Pullups", "FG2M"),
        ("Pullups", "FG3M"),
        ("Less Than 10 ft", "FG2M"),
    }
)

SHEET_PREFIX = "sheet:"
SHEET_BASES = tuple(base for base, _ in BASES)


def slice_label(base: str, slice_key: str) -> str:
    return SLICE_LABELS.get(base, {}).get(slice_key, slice_key)


def split_row_key(key: str) -> tuple[str, str]:
    """`"PRBallHandler:PTS"` -> (`PRBallHandler`, `PTS`); `"OPP_REB"` -> (`OPP_REB`, `OPP_REB`)."""

    slice_key, _, stat_key = key.rpartition(":")
    if not slice_key:
        return key, key
    return slice_key, stat_key


def sheet_reference(base: str, row_key: str) -> str:
    """The backend `teams_against[]` Defense Sheet row reference (statsplus-backend#308)."""

    return f"{SHEET_PREFIX}{base}:{row_key}"


def parse_sheet_reference(reference: str) -> tuple[str, str] | None:
    """`"sheet:play_types:PRBallHandler:PTS"` -> (`play_types`, `PRBallHandler:PTS`), else None."""

    if not reference.startswith(SHEET_PREFIX):
        return None
    base, sep, row_key = reference[len(SHEET_PREFIX) :].partition(":")
    if not sep or base not in SHEET_BASES or not row_key.strip():
        return None
    return base, row_key


def row_metric(base: str, row_key: str, *, with_slice: bool = True) -> str:
    """A Defense Sheet row's Season metric in words, e.g. "PnR ball handler points allowed per 48"."""

    slice_key, stat_key = split_row_key(row_key)
    name = slice_label(base, slice_key)
    if base == "rebound_types":
        return f"{REBOUND_PHRASES.get(slice_key, name)} allowed per 48"
    if base == "assist_locations":
        subject = "assists (assist locations)" if slice_key == "Assists" else f"{name.lower()} assists"
        return f"{subject} allowed per 48"
    if base == "traditional" or slice_key == stat_key:
        if slice_key == "OPP_TOV":
            return "turnovers forced per 48"
        if slice_key in DEFENSIVE_COLUMN_KEYS:
            return f"{name.lower()} per 48"
        return f"{STAT_WORDS.get(slice_key.removeprefix('OPP_'), name.lower())} allowed per 48"
    if base == "play_types" and stat_key in PLAY_TYPE_STAT_METRICS:
        return f"{name} {PLAY_TYPE_STAT_METRICS[stat_key]}"
    stat = STAT_WORDS.get(stat_key, stat_key)
    return f"{name} {stat} allowed per 48" if with_slice else f"{stat} allowed per 48"


# The named-token and play-type filters, then the Defense Sheet row filters, which need
# STATSPLUS_SHEET_FILTERS. Play types send `sheet:` tokens too but are never gated: the backend has accepted
# them since crf04/statsplus-backend#308, and gating them would leave only the per-possession bare tokens.
SHEET_LABEL_FILTERS: tuple[OpponentFilter, ...] = _sheet_filters()
FILTER_BY_LABEL = {f.label: f for f in (*OPPONENT_FILTERS, *SHEET_LABEL_FILTERS)}
FILTER_BY_TOKEN = {f.token: f for f in (*OPPONENT_FILTERS, *SHEET_LABEL_FILTERS)}
SHEET_LABEL_WORDS = "the Shot zone labels and Shot type: " + ", ".join(
    f.label.removeprefix("Shot type: ") for f in SHEET_LABEL_FILTERS if f.category == "Shot type"
)


@dataclass(frozen=True)
class RowFilter:
    """The readable-label game-log filter nearest to one Matchup Defense Sheet row."""

    label: str
    exact: bool  # True only when the filter ranks the row's own Season per-48 metric
    reason: str | None = None  # why a nearest filter is not the row's metric


def filter_for_row(base: str, slice_key: str, stat_key: str) -> RowFilter | None:
    """Map one Defense Sheet row (Base, slice, stat) to a readable-label game-log filter.

    `exact` is True only when the filter ranks the same Season allowed-per-48
    metric the Sheet row ranks, so a team's rank matches (up to ties). A play type's
    filter ranks its points row (its turnover and FT-trip rows rank the Traditional total instead),
    `Less Than 10 ft:PTS` has no points filter (the
    named one ranks 2PT makes), and shot zones have no named-token filter: those are nearest filters.
    """

    if base == "play_types" and stat_key in PLAY_TYPE_FALLBACKS:
        token, exact = PLAY_TYPE_FALLBACKS[stat_key], False
    elif base == "play_types":
        token, exact = sheet_reference(base, f"{slice_key}:PTS"), stat_key == "PTS"
    elif base == "assist_locations":
        # "Assists" is the assist-location ledger's total; OPP_AST ranks the
        # traditional box-score publication, a different source.
        token, exact = ("OPP_AST", False) if slice_key == "Assists" else (slice_key, True)
    elif base == "traditional":
        token = TRADITIONAL_FALLBACKS.get(slice_key, slice_key)
        exact = token == slice_key
    elif base == "rebound_types":
        # No game-log equivalent: the six slices sum to OPP_REB, the nearest metric.
        token, exact = "OPP_REB", False
    elif base == "shot_types":
        token = (
            "Less Than 10 ft"
            if slice_key == "Less Than 10 ft"
            else _SHOT_TYPE_FILTERS.get((slice_key, stat_key))
        )
        exact = (slice_key, stat_key) in _SHOT_TYPE_EXACT
    elif base == "shot_zones":
        label = SHOT_ZONE_FALLBACKS.get(slice_key)
        token, exact = (FILTER_BY_LABEL[label].token if label else None), False
    else:
        return None
    found = FILTER_BY_TOKEN.get(token or "")
    if found is None:
        return None
    if exact:
        return RowFilter(found.label, True)
    # A shot type's points row says its slice: "points" alone would read as the 2PT makes the filter ranks.
    with_slice = (
        base in ("shot_zones", "assist_locations")
        or (base == "shot_types" and stat_key == "PTS")
        or (base == "play_types" and stat_key in PLAY_TYPE_FALLBACKS)
    )
    row_key = slice_key if slice_key == stat_key else f"{slice_key}:{stat_key}"
    reason = (
        f"{found.label.split(': ', 1)[-1]} filter ranks {found.metric}; "
        f"the Matchup ranked {row_metric(base, row_key, with_slice=with_slice)}"
    )
    return RowFilter(found.label, False, reason)


def chain_filter(base: str, row_key: str, *, sheet_filters: bool) -> dict[str, Any]:
    """What `query_game_logs` should be given to chain on one Defense Sheet row.

    With Defense Sheet row filters on, the exact `sheet:` reference, plus its readable label when it has
    one; otherwise
    the nearest readable-label filter, marked `exact` or `nearest` with the
    reason in words.
    """

    if sheet_filters and base != "rebound_types":
        row = sheet_reference(base, row_key)
        labelled = FILTER_BY_TOKEN.get(row)
        # A row the web app's Team Filter names (crf04/statsplus#311) also carries that label: both rank it.
        return {"row": row, **({"filter": labelled.label} if labelled else {}), "filter_match": "exact"}
    slice_key, stat_key = split_row_key(row_key)
    found = filter_for_row(base, slice_key, stat_key)
    if found is None:
        return {"filter": None, "filter_match": "none"}
    out: dict[str, Any] = {"filter": found.label, "filter_match": "exact" if found.exact else "nearest"}
    if not found.exact:
        out["nearest_reason"] = found.reason
    return out


def chain_text(chain: dict[str, Any]) -> str:
    """The words for `chain_filter`'s result, stating every field it carries."""

    if "row" in chain and "filter" in chain:
        return f"exact filter: {chain['filter']} or row {chain['row']} (ranks the same Season metric)"
    if "row" in chain:
        return f"exact filter: row {chain['row']} (ranks the same Season metric)"
    if chain.get("filter") is None:
        return "game-log filter: none"
    if chain["filter_match"] == "exact":
        return f"exact filter: {chain['filter']} (ranks the same Season metric)"
    return f"nearest filter: {chain['filter']} ({chain['nearest_reason']})"


def and_join(words: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""

    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def counted(n: int, noun: str) -> str:
    """'1 game', '3 games'."""

    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def figure(value: Any) -> str:
    """A number as the text states it: 27.5, 27 (never 27.0), or n/a."""

    if value is None:
        return "n/a"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def allows_words(rank: int) -> str:
    """A Matchup rank (30 = allows the most) as "allows the most", "allows the 4th-most" (rank 27),
    "allows the fewest" or "allows the 4th-fewest" (rank 4). Words describe amounts, never quality."""

    if rank > RANK_TEAMS // 2:
        place = RANK_TEAMS + 1 - rank
        return "allows the most" if place == 1 else f"allows the {_ordinal(place)}-most"
    return "allows the fewest" if rank == 1 else f"allows the {_ordinal(rank)}-fewest"


def matchup_rank(rank: int | None) -> int | None:
    """A Matchup, /teams/stats or Targets rank, already on the tools' scale (30 = allows the most)."""

    if rank is None:
        return None
    return int(rank)


def encode_rank_range(low: int, high: int) -> str:
    """The backend `rank_filter[]` entry for an inclusive range on the 1-30 scale: positions `31-high,31-low`.

    `GameService._select_rank` slices a highest-value-first ranking, so position 1
    is the "allows the most" end, which the tools call rank 30 (crf04/statsplus#121).
    Counting from that end, rank 30 is always the team that allows the most, even
    when a filter ranks fewer than 30 teams. Always `low,high`, never `-N`, which
    selects different teams then (crf04/statsplus#91 amendment of 2026-09-24).
    """

    if not (1 <= low <= high <= RANK_TEAMS):
        raise ValueError(f"ranks must satisfy 1 <= low <= high <= {RANK_TEAMS}, got [{low}, {high}]")
    return f"{RANK_TEAMS + 1 - high},{RANK_TEAMS + 1 - low}"


def _rank_words(subject: str, amount: str, low: int, high: int) -> str:
    span = f"rank {low}" if low == high else f"ranked {low}–{high}"
    if low == 1 and high == RANK_TEAMS:
        where = "every ranked team"
    elif high == RANK_TEAMS:
        where = f"the {RANK_TEAMS + 1 - low} that {amount} the most"
    elif low == 1:
        where = f"the {high} that {amount} the least"
    else:
        where = "between the ends"
    return f"{span} of {RANK_TEAMS} in {subject} ({where})"


def describe_ranks(label: str, low: int, high: int) -> str:
    """Words for a rank range on a readable-label filter. Words describe amounts, never quality."""

    flt = FILTER_BY_LABEL.get(label)
    verb = flt.verb if flt else "allowing"
    amount = "force" if verb == "forcing" else "allow"
    return _rank_words(f"{verb} {label.split(': ', 1)[-1]}", amount, low, high)


def describe_row_ranks(metric: str, low: int, high: int) -> str:
    """Words for a rank range on a Defense Sheet row, named by its metric."""

    return _rank_words(metric, "force" if "forced" in metric else "allow", low, high)


def _percent(pct: float) -> str:
    """A percent value: "+9%", "+0.4%" below 1 so it never reads as zero, and "0%" when it rounds to 0."""

    if round(pct, 1) == 0:
        return "0%"
    return f"{pct:+.1f}%" if abs(pct) < 0.95 else f"{pct:+.0f}%"


def percent_text(fraction: float) -> str:
    """0.09 -> "+9%"."""

    return _percent(fraction * 100)


def score_label(value: float) -> str:
    """Label a Matchup Score on the value itself. Positive (more of the stat) is favourable; 0% is neutral."""

    text = percent_text(value)
    tone = "neutral" if text == "0%" else "favourable" if value > 0 else "unfavourable"
    return f"{text} vs league ({tone})"


def vs_league_text(percent: float | None) -> str | None:
    """The backend's `percent_vs_league_average` is already in percent units."""

    return None if percent is None else _percent(percent)


EMPTY_SLATE = (
    "In your answer, say there are no games and end by offering an Unscheduled Matchup, for example: "
    '"I can still show how any player or team matches up against any opponent." (get_matchup with '
    "`opponent` and no `date` or `game`; no scheduled game needed). CourtAI has no games on that date "
    "(for example, in the offseason). Do not guess another date. For a specific game, ask the user which "
    "Slate date they mean; past Slates, such as last season's, can be read by date."
)


def share_text(share: float | None) -> str | None:
    """An observed share to the whole percent, halves rounding up like the web app's Math.round."""

    if share is None:
        return None
    return f"{math.floor(share * 100 + 0.5)}%"


def sd_text(sigma: float | None) -> str | None:
    """The backend's usage z-score (his share vs the league's share distribution) to one decimal with
    an explicit sign: relabelled, never computed here."""

    if sigma is None:
        return None
    text = f"{sigma:+.1f}"
    return f"{'+0.0' if text == '-0.0' else text} SD"


def threshold_text(share: float) -> str:
    """A Qualifier threshold as it was typed: 0.4 -> "40%", 0.104 -> "10.4%" (the web app's formatShare)."""

    return f"{share * 100:.1f}".removesuffix(".0") + "%"


# A stored "scheduled" past its tip: CourtAI's catalog refreshes daily, so it cannot say whether the game is on
# or over (crf04/statsplus#646).
STARTED = "started, not known if over"


def tip_at(game: dict[str, Any]) -> datetime | None:
    """A game's scheduled tip, or None when it has none with a zone."""

    try:
        at = datetime.fromisoformat(str(game.get("scheduled_at")))
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def game_state(game: dict[str, Any], now: datetime) -> str | None:
    """A game's state, `STARTED` for a scheduled one whose tip has passed."""

    state = (game.get("status") or {}).get("state")
    tip = tip_at(game)
    return STARTED if state == "scheduled" and tip is not None and tip <= now else state


def tip_text(status: dict[str, Any]) -> str | None:
    """A game's status label, or None when it only repeats the state ("Final" for final)."""

    label = status.get("label")
    return None if label and label.casefold() == str(status.get("state") or "").casefold() else label


def season_for_date(iso_date: str) -> str:
    """The NBA season a date falls in: 2026-04-10 -> 2025-26.

    Rolls over in October, as the backend's `current_nba_season` does
    (statsplus-backend `app/config/settings.py`).
    """

    year, month = int(iso_date[:4]), int(iso_date[5:7])
    start = year if month >= 10 else year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def vocabulary_markdown(sheet_filters: bool = False, hide_data_age: bool = False) -> str:
    lines = [
        "# CourtAI vocabulary",
        "",
        "## Glossary",
        "",
        "- **Slate**: every NBA game on one US Eastern date. Every tool takes an optional Slate `date` (YYYY-MM-DD).",
        "- **Matchup**: one game's Defense Sheets, Player Diets and Matchup Scores.",
        "- **Unscheduled Matchup**: a player, or a team's players, against one opponent's latest Defense"
        " Sheet with no scheduled game (get_matchup with `opponent` and no `date` or `game`). Same scores,"
        " no injuries, lines, participants or head-to-head rows.",
        "- **Matchup Score**: how a player's scoring profile meets this opponent, as a fraction vs a"
        " league-average matchup: sum over a Base's slices of Diet share x (opponent allowed per 48 /"
        " league average - 1). Positive means more of the stat and is labelled favourable; for TOV, favourable"
        " means more turnovers. Shown as e.g. `+9% vs league (favourable)`.",
        "- **Base**: one way of slicing offense and defense. The Bases are Shot types, Shot zones,"
        " Play types, Assist locations and Traditional, plus Rebound types (six rebound slices by the kind of"
        " miss) once the backend sends it.",
        "- **Component**: a Matchup Score computed from one Base. **Blend**: the mean of a market's components.",
        "- **Season / Last 15**: the defensive window a score uses. Last 15 is shown only when it disagrees.",
        "- **Diet share**: the share of a player's own volume in one slice of a Base (e.g. 37% of his"
        " possessions are PnR ball handler).",
        "- **SD**: how far his Diet share in a slice sits above (+) or below (-) the league's share, in standard"
        " deviations of the league's distribution of shares in that slice (a z-score from CourtAI, e.g."
        " +1.6 SD).",
        "- **Low confidence**: a Matchup Score or Fit whose player data in one of its Bases is too slight to rely on (too few"
        " games, too few shots or assists a game, or play types barely tracked). It says the metric does not describe"
        " him well, not that the opponent's sample is small. Flagged, never hidden.",
        "- **Rotation**: who starts and when a player is on court, from the regular-season play-by-play and"
        " box scores (get_rotation). **Recent** is his current team's last N games (games before a trade do not"
        " count); **season** is his whole season. An answer that counts **team games** includes the games he"
        " missed inside his time with each team and averages over the games he played; one that counts plain"
        " games includes only games whose box score lists him, a missed one as 0 minutes. **Started** ="
        " box-score starter;"
        " **closed** = on court at the end of the fourth quarter; a **stint** is one stretch on court, from"
        " the period and clock he came in to those he went out. The **game view** (`game` + `date`) is one game's"
        " rotation for both teams, away first: each player who played with his stints on a whole-game timeline"
        " (Q1-Q4 720 s each, each OT 300 s), starters first and then by minutes, and the players who did not"
        " play (**DNP**) counted and named. **Without** (`without`, one or more players) splits the whole season into games"
        " every named player missed (0 minutes on the team's box score) and games every one played, mixed games and"
        " games before a named player joined left out: a player's starts, minutes (DNPs as 0) and closing games"
        " without vs with, or a team's starters in the games without and its biggest minute changes; fewer than 3"
        " games without is **insufficient**, never a finding.",
        "- **Thin**: a game-log or Backtest sample with too few games to lean on.",
        "- **Target**: a user's saved opponent plus Qualifiers. A player who meets every Qualifier is a **Fit**.",
        "- **Qualifier**: one rule a player must meet to fit a Target: a Diet share against a threshold, a"
        " **Position** (Guard, Wing or Big, mapped from his NBA.com listed position: G is Guard; G-F, F-G and F are"
        " Wing; F-C, C-F and C are Big; any other or empty value is no Position, and such a player never fits a"
        " Position Qualifier) or a season average in one stat (`season_average`, raw or /36, or one of the"
        " play-by-play stats below, raw only).",
        "- **Play-by-play Average Qualifier stats** (never a stat column): "
        + "; ".join(f"`{code}` {label}" for code, label in PBP_QUALIFIER_LABELS.items())
        + ". xEFG% is percent, up to 150; UAST_FG% and AND1% percent 0-100; 2PT_DIST and 3PT_DIST feet; the"
        " rest per game.",
        "- **Market**: a stat category such as PTS, REB, AST, 3PM, or a combo such as PRA. 3PM and FG3M, and FG3A "
        "and 3PA, name the same stats: every tool takes either spelling and answers in its own.",
        "- **Draft Target**: an unsaved Target (opponent, Qualifiers, optional Conditions) whose Backtest"
        " backtest_draft_target reads; the Backtest saves nothing. save_target saves a Draft as a Target, only"
        " when the user asks.",
        "- **Saved Filter Set**: a named set of game-log filters that opens in the web app's Log Workspace."
        " save_filter_set saves one, only when the user asks; it holds no market, line, line date or Slate date.",
        "- **Backtest**: a Target's season against its opponent: every player who faced the opponent that"
        " season and meets every Qualifier, his games against it and his mean"
        " difference from his own season average in each stat column.",
        "- **Conditions**: optional filters on the opponent's games (a date range, a defender's minutes) and on"
        " each player's own minutes in them.",
        *(
            []
            if hide_data_age
            else [
                "- **As of / stale**: every answer ends with the date of the data it was read from (its"
                " Publications' cutoff dates, US Eastern). **Stale** means CourtAI's own freshness rule says that"
                " data is older than it should be; the line gives its date. **Unavailable** means the data is missing,"
                " not old. Schedule, player pool and injuries are not Publications and are stated with their own"
                " retrieval age; **freshness not reported** after that age means CourtAI read the source then but gave"
                " it no fresh or stale verdict (e.g. one player-pool provider answered and another did not)."
            ]
        ),
        "",
        "## Qualifier slices",
        "",
        "A Qualifier names a Base and one of its slices by `base` / `slice_key` (label in brackets):",
        "",
        *(
            f"- `{base}`: " + ", ".join(f"`{key}` ({slice_label(base, key)})" for key in keys)
            for base, keys in QUALIFIER_SLICES.items()
        ),
        "",
        "## Rank scale",
        "",
        f"Every rank the tools send or accept runs {RANK_SCALE}.",
        "Words describe amounts (allows the most / the least), never quality: for a stat the defence"
        " forces (turnovers), allowing the most can be the tough end. Matchup and Target ranks are the"
        " backend's own; game-log ranges are converted to the backend's positions for you.",
        "",
        *_chaining_section(sheet_filters),
        "",
        "Every readable game-log filter label, and what it ranks:",
        "",
        *(f"- {f.label}: {f.metric}" for f in OPPONENT_FILTERS),
        "",
        "Defense Sheet row labels: each ranks its row's Season allowed per 48, like a chained `row`"
        + ("." if sheet_filters else ", and needs Defense Sheet row filters, which are off on this server."),
        "",
        *(f"- {f.label}: {f.metric}" for f in SHEET_LABEL_FILTERS),
        "",
        "## Other game-log filters",
        "",
        "query_game_logs also takes these, alongside `vs`; a game must satisfy all of them:",
        "",
        "- `minutes`: [low, high] whole minutes played, 0-48, inclusive.",
        "- `location`: `home` or `away`.",
        "- `opponent`: one NBA tricode (e.g. OKC), case-insensitive.",
        "- `with` / `without`: teammate names. `with` keeps games where every named teammate appeared in the"
        " game for his team, `without` drops games where any did. This is game-level (he appeared), not"
        " on-court lineups.",
        "",
        "The season average ignores all of these.",
        "",
        "## What the tools cannot answer",
        "",
        '- Picks, predictions or probabilities ("will he hit the over?"). CourtAI reports facts; give the'
        " facts and decline the pick.",
        "- Posted lines or Last 15 defense for past Slates when the backend has none.",
        "- Injuries on the Slate: only a scheduled game's Matchup carries the official NBA injury report.",
        "- Opponent ranks as of a past date: game-log opponent ranks use the whole season as of today.",
        "- Each game's opponent rank: the backend does not report it.",
        "- Editing or deleting Saved Filter Sets: the connector only creates them (save_filter_set, one per call,"
        " only when the user asks); the web app edits and deletes them. A saved Target can be edited or deleted,"
        " one per call and only when the user asks (update_target, delete_target).",
        "- Sweeping and ranking many Draft Targets: a Backtest reads one Draft per call and saves nothing.",
    ]
    return "\n".join(lines) + "\n"


_SAMPLE_ROWS: dict[str, tuple[str, ...]] = {
    "play_types": ("PTS", "TOV", "FTT"),
    "shot_types": ("FG2M", "FG2A", "FG3M", "FG3A", "PTS"),
    "shot_zones": ("FGM", "FGA"),
}


def _chaining_section(sheet_filters: bool) -> list[str]:
    if sheet_filters:
        return [
            "## Chaining a Matchup row into game logs",
            "",
            "Every driver from get_matchup and get_slate carries `row`, the exact Defense Sheet row reference"
            " `sheet:<base>:<row key>`. Pass it to query_game_logs as `vs: [{row, ranks: [low, high]}]`: the"
            " game logs then rank the 30 opponents by that row's Season allowed per 48, the same metric and"
            " the same 1-30 scale as the Matchup rank (ties aside). A driver on a row with a readable label"
            " (shot-zone makes and attempts, play-type points and five shot-type rows) also carries that"
            " `filter`, which ranks the same row: pass either.",
            "",
            "Rebound types rows are the one exception: they have no game-log equivalent, so they always rank the closest metric, rebounds allowed per 48 (Traditional: Rebounds allowed, OPP_REB), and the answer says so.",
        ]
    lines = [
        "## Chaining a Matchup row into game logs",
        "",
        "Defense Sheet row filters are not enabled, so a Matchup row maps to a readable game-log filter."
        " An **exact** filter ranks the row's own Season per-48 metric, so ranks agree (ties aside). A"
        " **nearest filter** ranks a different metric, so the same team can rank differently in the game"
        " logs than in the Matchup: say so, with the reason.",
        "",
        "| Base | Sheet row | Game-log filter | Match |",
        "| --- | --- | --- | --- |",
    ]
    for base, base_label in BASES:
        for slice_key in SLICE_LABELS[base]:
            stats = _SAMPLE_ROWS.get(base, (slice_key,))
            for stat in stats:
                row_key = slice_key if stat == slice_key else f"{slice_key}:{stat}"
                found = filter_for_row(base, slice_key, stat)
                if found is None:
                    continue
                match = "exact" if found.exact else f"nearest: {found.reason}"
                lines.append(f"| {base_label} | {row_metric(base, row_key)} | {found.label} | {match} |")
    lines += [
        "",
        "Shot-zone fallbacks (the Shot zone labels need Defense Sheet row filters):",
        "",
        *(f"- {slice_label('shot_zones', zone)} -> {label}" for zone, label in SHOT_ZONE_FALLBACKS.items()),
    ]
    return lines
