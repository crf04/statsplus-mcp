"""The shared StatsPlus vocabulary: filter labels, Bases, the rank scale and score labels.

Every relabelling the tools do lives here, so the enum Claude sees, the drivers
`get_matchup` reports and the filters `query_game_logs` accepts cannot drift.
Nothing here computes a statistic: it maps names, flips rank direction and
formats backend values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

RANK_TEAMS = 30
RANK_SCALE = "1-30, 1 = allows the most of the metric"


@dataclass(frozen=True)
class OpponentFilter:
    label: str
    token: str  # the backend `teams_against[]` value
    category: str
    verb: str = "allowing"


def _filters() -> tuple[OpponentFilter, ...]:
    traditional = [
        ("Points allowed", "OPP_PTS", "allowing"),
        ("Rebounds allowed", "OPP_REB", "allowing"),
        ("Assists allowed", "OPP_AST", "allowing"),
        ("Steals + blocks", "OPP_STOCKS", "allowing"),
        ("Steals", "OPP_STL", "allowing"),
        ("Blocks", "OPP_BLK", "allowing"),
        ("Free throw attempts allowed", "OPP_FTA", "allowing"),
        ("Turnovers forced", "OPP_TOV", "forcing"),
        ("3s allowed", "OPP_FG3M", "allowing"),
        ("3PT attempts allowed", "OPP_FG3A", "allowing"),
    ]
    shot_types = [
        ("Catch & shoot points", "C&S PTS"),
        ("Catch & shoot 3s", "C&S 3s"),
        ("Catch & shoot 3PA", "C&S 3A"),
        ("Pull-up points", "PU PTS"),
        ("Pull-up 2s", "PU 2s"),
        ("Pull-up 3s", "PU 3s"),
        ("Less Than 10 ft", "Less Than 10 ft"),
    ]
    play_types = [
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
            OpponentFilter(f"Traditional: {name}", token, "Traditional", verb)
            for name, token, verb in traditional
        ),
        *(OpponentFilter(f"Shot type: {name}", token, "Shot type") for name, token in shot_types),
        *(OpponentFilter(f"Play type: {name}", token, "Play type") for name, token in play_types),
        *(OpponentFilter(f"Assist location: {name}", token, "Assist location") for name, token in assists),
    )


OPPONENT_FILTERS: tuple[OpponentFilter, ...] = _filters()
FILTER_BY_LABEL = {f.label: f for f in OPPONENT_FILTERS}
FILTER_BY_TOKEN = {f.token: f for f in OPPONENT_FILTERS}

# The enum Claude picks from. Kept literal so the JSON schema lists every label.
FilterLabel = Literal[
    "Traditional: Points allowed",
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
]

# ---------------------------------------------------------------------------
# Bases
# ---------------------------------------------------------------------------

# Display order matches the web app's Score Matrix (Shot types first, Blend last).
BASES: tuple[tuple[str, str], ...] = (
    ("shot_types", "Shot types"),
    ("shot_zones", "Shot zones"),
    ("play_types", "Play types"),
    ("assist_locations", "Assist locations"),
    ("traditional", "Traditional"),
)
BASE_LABELS = dict(BASES)
BASE_ORDER = [label for _, label in BASES]

SLICE_LABELS: dict[str, dict[str, str]] = {
    "play_types": {
        f.token: f.label.removeprefix("Play type: ") for f in OPPONENT_FILTERS if f.category == "Play type"
    },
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
        "OPP_REB": "Rebounds",
        "OPP_TOV": "Turnovers",
        "OPP_STL": "Steals",
        "OPP_BLK": "Blocks",
    },
}

# Shot zones have no game-log filter yet (crf04/statsplus#78 known gap); these are
# the nearest filters, named so Claude can say so rather than pretend.
SHOT_ZONE_FALLBACKS: dict[str, str] = {
    "Restricted Area": "Shot type: Less Than 10 ft",
    "In The Paint (Non-RA)": "Shot type: Less Than 10 ft",
    "Mid-Range": "Shot type: Pull-up 2s",
    "Corner 3": "Shot type: Catch & shoot 3s",
    "Above the Break 3": "Traditional: 3s allowed",
}

# Stats the backend's defensive columns count *for* the defence, so "allows the
# most" does not read as "softest" for them.
DEFENSIVE_COLUMN_KEYS = frozenset({"OPP_TOV", "OPP_STL", "OPP_BLK"})
POINTS_MARKETS = frozenset({"PTS", "PA", "PR", "PRA"})


def slice_label(base: str, slice_key: str) -> str:
    return SLICE_LABELS.get(base, {}).get(slice_key, slice_key)


@dataclass(frozen=True)
class RowFilter:
    """The game-log filter a Matchup Defense Sheet row maps to."""

    label: str
    exact: bool  # False when the row is a shot zone and `label` is only the nearest filter


def filter_for_row(base: str, slice_key: str, stat_key: str, market: str | None) -> RowFilter | None:
    """Map one Matchup Defense Sheet row (Base, slice, stat) to a game-log filter label."""

    if base == "play_types":
        token = slice_key
    elif base == "assist_locations":
        token = "OPP_AST" if slice_key == "Assists" else slice_key
    elif base == "traditional":
        token = slice_key
    elif base == "shot_types":
        if slice_key == "Less Than 10 ft":
            token = "Less Than 10 ft"
        else:
            prefix = "C&S" if slice_key == "Catch and Shoot" else "PU"
            if market in POINTS_MARKETS:
                token = f"{prefix} PTS"
            elif stat_key == "FG3M":
                token = f"{prefix} 3s"
            elif stat_key == "FG3A":
                token = "C&S 3A" if prefix == "C&S" else "PU 3s"
            elif stat_key in ("FG2M", "FG2A"):
                token = "C&S PTS" if prefix == "C&S" else "PU 2s"
            else:
                token = f"{prefix} PTS"
    elif base == "shot_zones":
        fallback = SHOT_ZONE_FALLBACKS.get(slice_key)
        return RowFilter(fallback, exact=False) if fallback else None
    else:
        return None
    found = FILTER_BY_TOKEN.get(token)
    return RowFilter(found.label, exact=True) if found else None


def split_row_key(key: str) -> tuple[str, str]:
    """`"PRBallHandler:PTS"` -> (`PRBallHandler`, `PTS`); `"OPP_REB"` -> (`OPP_REB`, `OPP_REB`)."""

    slice_key, _, stat_key = key.rpartition(":")
    if not slice_key:
        return key, key
    return slice_key, stat_key


# ---------------------------------------------------------------------------
# Ranks
# ---------------------------------------------------------------------------


def flip_matchup_rank(rank: int | None) -> int | None:
    """Matchup and /teams/stats rank 1 = allows the fewest; the tools speak 1 = allows the most."""

    if rank is None:
        return None
    return RANK_TEAMS + 1 - int(rank)


def encode_rank_range(low: int, high: int) -> str:
    """The backend `rank_filter[]` entry for an inclusive range on the 1-30 scale.

    `[1, N]` -> `N` (the first N), `[31-N, 30]` -> `-N` (the last N), anything
    else -> `low,high`. Rank 1 is the highest value of the filter's metric
    (`GameService._select_rank`), which is the "allows the most" end.
    """

    if not (1 <= low <= high <= RANK_TEAMS):
        raise ValueError(f"ranks must satisfy 1 <= low <= high <= {RANK_TEAMS}, got [{low}, {high}]")
    if low == 1:
        return str(high)
    if high == RANK_TEAMS:
        return f"-{RANK_TEAMS + 1 - low}"
    return f"{low},{high}"


def describe_ranks(label: str, low: int, high: int) -> str:
    """Words for a rank range. Words describe amounts, never quality."""

    flt = FILTER_BY_LABEL.get(label)
    verb = flt.verb if flt else "allowing"
    amount = "force" if verb == "forcing" else "allow"
    span = f"rank {low}" if low == high else f"ranked {low}–{high}"
    if low == 1 and high == RANK_TEAMS:
        where = "every ranked team"
    elif low == 1:
        where = f"the {high} that {amount} the most"
    elif high == RANK_TEAMS:
        where = f"the {RANK_TEAMS + 1 - low} that {amount} the least"
    else:
        where = "between the ends"
    return f"{span} of {RANK_TEAMS} in {verb} {label.split(': ', 1)[-1]} ({where})"


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


def percent_text(fraction: float) -> str:
    """0.09 -> "+9%"; small values keep one decimal so they never read as zero."""

    pct = fraction * 100
    return f"{pct:+.1f}%" if 0 < abs(pct) < 1 else f"{pct:+.0f}%"


def score_label(value: float) -> str:
    """Label a Matchup Score on the value itself. Positive favours the player."""

    tone = "favourable" if value > 0 else "unfavourable" if value < 0 else "neutral"
    return f"{percent_text(value)} vs league ({tone})"


def vs_league_text(percent: float | None) -> str | None:
    """The backend's `percent_vs_league_average` is already in percent units."""

    if percent is None:
        return None
    return f"{percent:+.1f}%" if 0 < abs(percent) < 1 else f"{percent:+.0f}%"


def share_text(share: float | None) -> str | None:
    if share is None:
        return None
    return f"{share * 100:.0f}%"


def season_for_date(iso_date: str) -> str:
    """The NBA season a date falls in: 2026-04-10 -> 2025-26 (seasons start in October)."""

    year, month = int(iso_date[:4]), int(iso_date[5:7])
    start = year if month >= 8 else year - 1
    return f"{start}-{(start + 1) % 100:02d}"


# ---------------------------------------------------------------------------
# The statsplus://vocabulary resource
# ---------------------------------------------------------------------------


def vocabulary_markdown() -> str:
    lines = [
        "# StatsPlus vocabulary",
        "",
        "## Glossary",
        "",
        "- **Slate**: every NBA game on one US Eastern date. Every tool takes an optional Slate `date` (YYYY-MM-DD).",
        "- **Matchup**: one game's Defense Sheets, Player Diets and Matchup Scores.",
        "- **Matchup Score**: how a player's scoring profile meets this opponent, as a fraction vs a"
        " league-average matchup: sum over a Base's slices of Diet share x (opponent allowed per 48 /"
        " league average - 1). Positive favours the player. Shown as e.g. `+9% vs league (favourable)`.",
        "- **Base**: one way of slicing offense and defense. The five Bases are Shot types, Shot zones,"
        " Play types, Assist locations and Traditional.",
        "- **Component**: a Matchup Score computed from one Base. **Blend**: the mean of a market's components.",
        "- **Season / Last 15**: the defensive window a score uses. Last 15 is shown only when it disagrees.",
        "- **Diet share**: the share of a player's own volume in one slice of a Base (e.g. 37% of his"
        " possessions are PnR ball handler).",
        "- **Thin**: the evidence behind a number is too slight to lean on. Thin numbers are flagged, never hidden.",
        "- **Target**: a user's saved opponent plus Qualifiers (Diet share thresholds). A player who meets"
        " every Qualifier is a **Fit**.",
        "- **Market**: a stat category such as PTS, REB, AST, 3PM, or a combo such as PRA.",
        "",
        "## Rank scale",
        "",
        f"Every rank the tools send or accept is on one unsigned scale: {RANK_SCALE}.",
        "Words describe amounts (allows the most / the least), never quality: for a stat the defence"
        " forces (turnovers), allowing the most can be the tough end. Matchup ranks from the backend"
        " (1 = allows the fewest) are flipped to 31 - rank before they reach you.",
        "",
        "## Base -> game-log filter labels",
        "",
        "| Base | Matchup slice | Game-log filter label |",
        "| --- | --- | --- |",
    ]
    for base, label in BASES:
        for slice_key, slice_name in SLICE_LABELS[base].items():
            if base == "shot_types":
                mapped = ", ".join(
                    sorted(
                        {
                            filter_for_row(base, slice_key, stat, market).label  # type: ignore[union-attr]
                            for stat, market in (
                                ("FG2M", "PTS"),
                                ("FG3M", "3PM"),
                                ("FG3A", "FG3A"),
                                ("FG2A", "FG2A"),
                            )
                        }
                    )
                )
            else:
                row = filter_for_row(base, slice_key, slice_key, None)
                mapped = row.label if row and row.exact else f"none (nearest: {row.label})" if row else "none"
            lines.append(f"| {label} | {slice_name} | {mapped} |")
    lines += [
        "",
        "Every game-log filter label:",
        "",
        *(f"- {f.label}" for f in OPPONENT_FILTERS),
        "",
        "## Shot-zone fallbacks",
        "",
        "Shot zones cannot filter game logs yet. When a shot zone drives a score, use the nearest filter"
        " and say it is a substitute:",
        "",
        *(f"- {slice_label('shot_zones', zone)} -> {label}" for zone, label in SHOT_ZONE_FALLBACKS.items()),
        "",
        "## What the tools cannot answer",
        "",
        '- Picks, predictions or probabilities ("will he hit the over?"). StatsPlus reports facts; give the'
        " facts and decline the pick.",
        "- Injuries, posted lines or Last 15 defense for past Slates when the backend has none.",
        "- Opponent ranks as of a past date: game-log opponent ranks use the whole season as of today.",
    ]
    return "\n".join(lines) + "\n"
