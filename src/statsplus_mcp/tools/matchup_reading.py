"""Reading a backend Matchup document: scores, components and driving slices.

Shared by `get_slate` and `get_matchup` so both describe a component the same
way. Everything here selects, sorts and relabels backend values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    BASES,
    DEFENSIVE_COLUMN_KEYS,
    RowFilter,
    filter_for_row,
    flip_matchup_rank,
    score_label,
    share_text,
    slice_label,
    split_row_key,
    vs_league_text,
)

MARKET_ORDER = (
    "PTS",
    "REB",
    "AST",
    "3PM",
    "PRA",
    "PA",
    "PR",
    "RA",
    "FGA",
    "FG2A",
    "FG3A",
    "STL",
    "BLK",
    "STKS",
    "TOV",
)
COMBO_MARKETS = frozenset({"PRA", "PA", "PR", "RA", "STKS"})


def market_sort_key(market: str) -> tuple[int, str]:
    return (MARKET_ORDER.index(market) if market in MARKET_ORDER else len(MARKET_ORDER), market)


def team_by_tricode(matchup: dict[str, Any], tricode: str) -> dict[str, Any] | None:
    return next((t for t in matchup.get("teams", []) if t.get("tricode") == tricode), None)


def opponent_of(matchup: dict[str, Any], tricode: str) -> dict[str, Any] | None:
    return next((t for t in matchup.get("teams", []) if t.get("tricode") != tricode), None)


def season_window(player: dict[str, Any], market: str) -> dict[str, Any]:
    return ((player.get("scores") or {}).get(market) or {}).get("season") or {}


def season_score(window: dict[str, Any]) -> dict[str, Any] | None:
    """The market's Season score: the Blend, or the single component a one-Base market carries.

    Defensive markets (TOV, STL, BLK, STKS) omit `blend` because they have one
    `traditional` component; that component *is* their score, unchanged.
    """

    blend = window.get("blend")
    if blend and blend.get("value") is not None:
        return blend
    components = [c for c in (window.get("components") or {}).values() if c and c.get("value") is not None]
    if len(components) == 1 and not window.get("missing_inputs"):
        return components[0]
    return None


def score_cell(cell: dict[str, Any] | None) -> dict[str, Any] | None:
    if not cell or cell.get("value") is None:
        return None
    value = float(cell["value"])
    return {"value": value, "label": score_label(value), "thin": bool(cell.get("thin"))}


@dataclass
class Driver:
    base: str
    slice_key: str
    stat_key: str
    season: dict[str, Any]
    share: float | None
    filter: RowFilter | None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "filter": self.filter.label if self.filter else slice_label(self.base, self.slice_key),
            "base": BASE_LABELS[self.base],
            "slice": slice_label(self.base, self.slice_key),
            "opponent_rank": flip_matchup_rank(self.season.get("rank")),
            "vs_league": vs_league_text(self.season.get("percent_vs_league_average")),
            "diet_share": share_text(self.share),
        }
        if self.filter and not self.filter.exact:
            out["shot_zone"] = slice_label(self.base, self.slice_key)
        return out


def diet_shares(player: dict[str, Any], base: str) -> dict[str, float]:
    shares = {}
    for fact in (player.get("diet_shares") or {}).get(base) or []:
        season = fact.get("season") or {}
        if season.get("share") is not None:
            shares[fact["key"]] = float(season["share"])
    return shares


def driver_for(player: dict[str, Any], opponent: dict[str, Any], base: str, market: str) -> Driver | None:
    """The opponent's Defense Sheet row behind one component.

    The slice is the one holding the largest share of the player's own Diet in
    that Base (Traditional has no Diet, so its single matching row); within a
    slice, the row that bears on the market and sits furthest from league
    average. Pure selection over backend values.
    """

    rows = [
        row
        for row in (opponent.get("defense_sheet") or {}).get(base) or []
        if market in (row.get("markets") or []) and (row.get("season") or {}).get("rank") is not None
    ]
    scored_rows = [r for r in rows if split_row_key(r["key"])[1] != "POSS"]
    rows = scored_rows or rows
    if not rows:
        return None
    share = None
    if base != "traditional":
        shares = diet_shares(player, base)
        by_slice = [r for r in rows if split_row_key(r["key"])[0] in shares]
        if not by_slice:
            return None
        top_slice = max({split_row_key(r["key"])[0] for r in by_slice}, key=lambda s: (shares[s], s))
        rows = [r for r in by_slice if split_row_key(r["key"])[0] == top_slice]
        share = shares[top_slice]
    row = max(rows, key=lambda r: abs(r["season"].get("percent_vs_league_average") or 0))
    slice_key, stat_key = split_row_key(row["key"])
    return Driver(
        base, slice_key, stat_key, row["season"], share, filter_for_row(base, slice_key, stat_key, market)
    )


def components_by_base(window: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    raw = window.get("components") or {}
    out: dict[str, dict[str, Any] | None] = {}
    for key, label in BASES:
        cell = raw.get(key)
        out[label] = (
            {"value": float(cell["value"]), "thin": bool(cell.get("thin"))}
            if cell and cell.get("value") is not None
            else None
        )
    return out


def soft_and_tough(team: dict[str, Any], count: int = 3) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A defence's slices that allow the most / the least vs league (Season window).

    One entry per (Base, slice). Forced-stat columns (turnovers, steals,
    blocks) are left out: allowing the most of those is not the soft end.
    """

    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for base, _ in BASES:
        for row in (team.get("defense_sheet") or {}).get(base) or []:
            season = row.get("season") or {}
            slice_key, stat_key = split_row_key(row["key"])
            if season.get("percent_vs_league_average") is None or season.get("rank") is None:
                continue
            if slice_key in DEFENSIVE_COLUMN_KEYS or stat_key == "POSS":
                continue
            entries.setdefault(
                (base, slice_key), {"row": row, "base": base, "slice": slice_key, "stat": stat_key}
            )
            existing = entries[(base, slice_key)]
            if abs(season["percent_vs_league_average"]) > abs(
                existing["row"]["season"]["percent_vs_league_average"]
            ):
                entries[(base, slice_key)] = {"row": row, "base": base, "slice": slice_key, "stat": stat_key}

    def describe(entry: dict[str, Any]) -> dict[str, Any]:
        row, base, slice_key = entry["row"], entry["base"], entry["slice"]
        flt = filter_for_row(base, slice_key, entry["stat"], None)
        out = {
            "base": BASE_LABELS[base],
            "slice": slice_label(base, slice_key),
            "metric": row.get("label") or row["key"],
            "opponent_rank": flip_matchup_rank(row["season"]["rank"]),
            "vs_league": vs_league_text(row["season"]["percent_vs_league_average"]),
            "filter": flt.label if flt else None,
        }
        if flt and not flt.exact:
            out["shot_zone"] = slice_label(base, slice_key)
        return out

    ordered = sorted(
        entries.values(),
        key=lambda e: (-e["row"]["season"]["percent_vs_league_average"], e["base"], e["slice"]),
    )
    softest = [describe(e) for e in ordered[:count]]
    toughest = [describe(e) for e in reversed(ordered[-count:])] if len(ordered) > count else []
    return softest, toughest


_SECTION_WORDS = {
    "last_15_defense": "Last 15 defense",
    "injuries": "Injuries",
    "participants": "Players",
    "season_defense": "Season defense",
}
_REASON_WORDS = {
    "no_point_in_time_snapshot": "no snapshot was taken for this past game",
    "no_pregame_snapshot": "no pregame snapshot was kept",
    "provider_window_unsupported": "the provider has no such window",
    "insufficient_governed_games": "not enough games played yet",
    "game_logs_incomplete": "game logs are incomplete",
    "no_game_log_rows": "no game-log rows",
    "player_pool_unavailable": "no player pool is stored",
    "disabled": "injury collection is disabled",
}


def matchup_limits(matchup: dict[str, Any]) -> list[str]:
    """Honest limits drawn from the Matchup's own `experience` declaration."""

    experience = matchup.get("experience") or {}
    sections = experience.get("sections") or {}
    limits = []
    if experience.get("mode") == "historical":
        limits.append("Past game: no posted lines; players are those who appeared in the game.")
    for key, words in _SECTION_WORDS.items():
        section = sections.get(key) or {}
        status = section.get("status")
        if status and status != "available":
            reason = section.get("unavailable_reason")
            limits.append(f"{words} unavailable ({_REASON_WORDS.get(reason, reason or status)}).")
        elif key == "season_defense" and section.get("context") == "completed_season":
            limits.append(
                "Season defense is the completed season, so it includes games played after this date (hindsight)."
            )
    return limits
