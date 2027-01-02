"""Reading a backend Matchup document: scores, components and driving slices.

Shared by `get_slate` and `get_matchup` so both describe a component the same
way. Everything here selects, sorts and relabels backend values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from statsplus_mcp.tools.line_prices import quotes_market
from statsplus_mcp.vocabulary import (
    BASE_LABELS,
    BASES,
    DEFENSIVE_COLUMN_KEYS,
    FORCED_PLAY_TYPE_STATS,
    OPTIONAL_BASES,
    SLICE_LABELS,
    and_join,
    chain_filter,
    matchup_rank,
    percent_text,
    row_metric,
    score_label,
    sd_text,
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
    "FGM",
    "FG2A",
    "FG2M",
    "FG3A",
    "FTA",
    "FTM",
    "STL",
    "BLK",
    "STKS",
    "TOV",
)
COMBO_MARKETS = frozenset({"PRA", "PA", "PR", "RA", "STKS"})


def market_sort_key(market: str) -> tuple[int, str]:
    return (MARKET_ORDER.index(market) if market in MARKET_ORDER else len(MARKET_ORDER), market)


CORE_BASES = tuple((key, label) for key, label in BASES if key not in OPTIONAL_BASES)


def active_bases(
    matchup: dict[str, Any] | None, player: dict[str, Any], opponent: dict[str, Any] | None
) -> tuple[tuple[str, str], ...]:
    """The Bases to state: all of `CORE_BASES`, plus each optional Base the backend sent anything for.

    "Sent anything" is a key on the opponent's Defense Sheet (an empty list is the unavailable state),
    on the player's Diet or thin flags, in the league's surface availability, or a score's components or
    missing inputs. A response with none of it reads exactly as it did before the Base existed.
    """

    league = ((matchup or {}).get("league") or {}).get("surface_availability") or {}
    windows = [w for scores in (player.get("scores") or {}).values() for w in (scores or {}).values()]
    out = list(CORE_BASES)
    for key, label in BASES:
        if key not in OPTIONAL_BASES:
            continue
        sent = (
            key in ((opponent or {}).get("defense_sheet") or {})
            or key in (player.get("diet_shares") or {})
            or key in (player.get("diet_thin") or {})
            or key in league
            or any(
                key in ((w or {}).get("components") or {})
                or any(str(m).endswith(f":{key}") for m in (w or {}).get("missing_inputs") or [])
                for w in windows
            )
        )
        if sent:
            out.append((key, label))
    return tuple(out)


def opponent_of(matchup: dict[str, Any], tricode: str) -> dict[str, Any] | None:
    return next((t for t in matchup.get("teams", []) if t.get("tricode") != tricode), None)


def season_window(player: dict[str, Any], market: str) -> dict[str, Any]:
    return ((player.get("scores") or {}).get(market) or {}).get("season") or {}


def season_score(window: dict[str, Any]) -> dict[str, Any] | None:
    """The market's score cell: the Blend, or the single component a one-Base market carries.

    A backend before crf04/statsplus#407 omits `blend` on defensive markets (TOV, STL, BLK, STKS),
    which have one `traditional` component; that component is their score, unchanged, and the
    cell's `no_blend_component` names it. A later backend sends their `blend`, read like any other.
    """

    blend = window.get("blend")
    if blend and blend.get("value") is not None:
        return score_cell(blend)
    components = [
        (base, c) for base, c in (window.get("components") or {}).items() if c and c.get("value") is not None
    ]
    if len(components) == 1 and not window.get("missing_inputs"):
        base, component = components[0]
        cell = score_cell(component)
        cell["no_blend_component"] = BASE_LABELS.get(base, base)
        return cell
    return None


def score_cell(cell: dict[str, Any] | None) -> dict[str, Any] | None:
    if not cell or cell.get("value") is None:
        return None
    value = float(cell["value"])
    return {"value": value, "label": score_label(value), "thin": bool(cell.get("thin"))}


NO_LINE = "no line in CourtAI's books"
ROTATION_NO_LINE = f"{NO_LINE}, listed for recent minutes"
ROTATION_BOOKS_ONLY = (
    "no provider line in CourtAI's books (sportsbook quotes only), listed for recent minutes"
)


def rotation_words(player: dict[str, Any]) -> str | None:
    """What a Rotation Player row (crf04/statsplus#459) says once wherever it is listed: no provider posts him,
    and he is listed for his recent minutes. His sportsbook quotes, which the player view prints, are named so
    the two never contradict. None for every other row."""

    if player.get("player_source") != "rotation":
        return None
    books = player.get("book_lines")
    quoted = isinstance(books, dict) and any(quotes_market(books, market) for market in books)
    return ROTATION_BOOKS_ONLY if quoted else ROTATION_NO_LINE


def pool_first(players: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Player Pool rows, then Rotation Players, each in payload order."""

    return sorted(players, key=lambda p: p.get("player_source") == "rotation")


# The backend's `fallback` on a Slate read without a date: today had no games, so this is another day's.
FALLBACK_NOTES = {
    "next_game_day": "Today has no games; this is the next game day, {date} (fallback: next_game_day). Say so in your answer, naming the date.",
    "previous_game_day": (
        "Today has no games and none is scheduled ahead; this is the last game day, {date} (fallback: previous_game_day). "
        "Say so in your answer, naming the date."
    ),
}


def fallback_note(fallback: str | None, date: str | None) -> list[str]:
    """The line that says a no-date read landed on another day's Slate: empty when it is today's."""

    return [FALLBACK_NOTES[fallback].format(date=date)] if fallback in FALLBACK_NOTES else []


@dataclass
class Driver:
    base: str
    row_key: str  # the Defense Sheet row's `key`, e.g. "PRBallHandler:PTS"
    season: dict[str, Any]
    share: float | None
    diet_thin: bool | None = None  # only the Rebound types Diet carries a thin flag in the tool's output
    share_of: str | None = None  # "3PA"/"2PA" when `share` is his share of those shots (`own_shot_shares`)
    contribution: float | None = None  # share x % vs league; None for Traditional, which has no Diet
    against: str | None = None  # the score ("+8%") it does not pull toward, when the sign rule applies

    @property
    def slice_key(self) -> str:
        return split_row_key(self.row_key)[0]

    def as_dict(self, *, sheet_filters: bool) -> dict[str, Any]:
        thin = {"diet_thin": True} if self.diet_thin else {}
        return {
            "base": BASE_LABELS[self.base],
            "slice": slice_label(self.base, self.slice_key),
            "metric": row_metric(self.base, self.row_key),
            "opponent_rank": matchup_rank(self.season.get("rank")),
            "vs_league": vs_league_text(self.season.get("percent_vs_league_average")),
            "diet_share": share_text(self.share),
            **({"share_of": self.share_of} if self.share_of else {}),
            **({"contribution": vs_league_text(self.contribution)} if self.contribution is not None else {}),
            **({"against_score": self.against} if self.against else {}),
            **thin,
            **chain_filter(self.base, self.row_key, sheet_filters=sheet_filters),
        }


# Markets whose Play types component weights each play type by his own events there (crf04/statsplus#416).
# The backend keeps that split server-side, so no row can be named as the component's driver.
OWN_EVENT_MARKETS = {
    "TOV": "turnovers",
    "FTA": "free-throw trips",
    "FTM": "free-throw trips (Synergy has no play-type free-throw makes)",
}


def own_event_weighting(base: str, market: str) -> str | None:
    if base != "play_types" or market not in OWN_EVENT_MARKETS:
        return None
    return (
        f"the score weights each play type by his own {OWN_EVENT_MARKETS[market]} there, which the backend "
        "does not send; his Diet shares count possessions"
    )


def diet_shares(player: dict[str, Any], base: str) -> dict[str, float]:
    shares = {}
    for fact in (player.get("diet_shares") or {}).get(base) or []:
        season = fact.get("season") or {}
        if season.get("share") is not None:
            shares[fact["key"]] = float(season["share"])
    return shares


# Single-stat shooting markets: the backend weighs each shot type by his own threes (or twos) there
# (crf04/statsplus#436), so the slices read his share of them from the Diet's `shot_values`. The wire
# carries attempts only, so 3PM and FG2M read attempts too (crf04/statsplus#437).
OWN_SHOT_KINDS = {"FG3A": ("3", "3PA"), "3PM": ("3", "3PA"), "FG2A": ("2", "2PA"), "FG2M": ("2", "2PA")}


def own_shot_shares(player: dict[str, Any], base: str, market: str) -> tuple[dict[str, float], str] | None:
    """His share of the market's kind of shot in each shot type, with what it is a share of ("3PA"),
    for FG3A, 3PM, FG2A and FG2M. None for any other market or Base, or when a slice has no
    `shot_values` or he has none of that kind of shot."""

    if base != "shot_types" or market not in OWN_SHOT_KINDS:
        return None
    kind, label = OWN_SHOT_KINDS[market]
    volumes = {}
    for fact in (player.get("diet_shares") or {}).get(base) or []:
        values = ((fact.get("season") or {}).get("shot_values") or {}).get(kind) or {}
        if values.get("volume") is None:
            return None
        volumes[fact["key"]] = float(values["volume"])
    total = sum(volumes.values())
    if total <= 0:
        return None
    return {key: volume / total for key, volume in volumes.items()}, label


def _own_shot_sds(player: dict[str, Any], market: str) -> dict[str, str | None]:
    kind = OWN_SHOT_KINDS[market][0]
    sds = {}
    for fact in (player.get("diet_shares") or {}).get("shot_types") or []:
        sigma = (((fact.get("season") or {}).get("shot_values") or {}).get(kind) or {}).get("sigma_deviation")
        sds[fact["key"]] = sd_text(None if sigma is None else float(sigma))
    return sds


def diet_sds(player: dict[str, Any], base: str) -> dict[str, str | None]:
    """The backend's usage z-score per slice, as `sd_text`; None when the backend sends none."""

    sds = {}
    for fact in (player.get("diet_shares") or {}).get(base) or []:
        sigma = (fact.get("season") or {}).get("sigma_deviation")
        sds[fact["key"]] = sd_text(None if sigma is None else float(sigma))
    return sds


def _market_rows(opponent: dict[str, Any], base: str, market: str) -> list[dict[str, Any]]:
    """The opponent's Defense Sheet rows in a Base that bear on a market and carry a rank and a % vs league."""

    return [
        row
        for row in (opponent.get("defense_sheet") or {}).get(base) or []
        if market in (row.get("markets") or [])
        and (row.get("season") or {}).get("rank") is not None
        and (row.get("season") or {}).get("percent_vs_league_average") is not None
    ]


# The markets whose own stat row is `PTS`: points, and the points part of PA, PR and PRA.
POINTS_MARKETS = frozenset({"PTS", "PA", "PR", "PRA"})
# Each market's own stat row in a slice: a Shot types slice's overall row for FGM and FGA
# (crf04/statsplus#454), as `PTS` is for the points markets.
OWN_ROW_STATS = {**dict.fromkeys(POINTS_MARKETS, "PTS"), "FGM": "FGM", "FGA": "FGA"}


def pick_slice_row(mine: list[dict[str, Any]], market: str) -> dict[str, Any] | None:
    """The one row that reads a slice for a market, among that slice's market-tagged rows.

    The market's own stat row (`OWN_ROW_STATS`: `PTS` for a points market, `FGM`/`FGA` for those)
    when the opponent has it: the web app shows that row, and a shot type's 2P or 3P row says little
    about the whole stat. Otherwise scored rows over `POSS`, then the one furthest from league average
    (crf04/statsplus#315).
    """

    if not mine:
        return None
    own = [r for r in mine if split_row_key(r["key"])[1] == OWN_ROW_STATS.get(market)]
    if own:
        return own[0]
    mine = [r for r in mine if split_row_key(r["key"])[1] != "POSS"] or mine
    # The full Defense Sheet keeps rows with no comparison (a zero league average); one with a
    # comparison reads the slice first.
    mine = [r for r in mine if r["season"]["percent_vs_league_average"] is not None] or mine
    return max(mine, key=lambda r: abs(r["season"]["percent_vs_league_average"] or 0))


def drivers_for(
    player: dict[str, Any], opponent: dict[str, Any], base: str, market: str, score: float | None = None
) -> list[Driver]:
    """The one or two slices of a Base that moved its component most (crf04/statsplus#497).

    A slice's contribution is his Diet share there (his share of 3PA or 2PA for `OWN_SHOT_KINDS`) times
    the opponent's % vs league on `pick_slice_row`'s row for it; the drivers are the largest in size
    (ties: the larger share, then the backend key). For a market `score` of 3% or more either way, the
    first driver is the largest with the score's sign, and every driver not of that sign (zero included) carries
    `against`. Traditional has no Diet: its one row, with no contribution. Empty for a component weighted
    by his own events (`own_event_weighting`), and when no slice of his Diet has an opponent row.
    """

    if own_event_weighting(base, market):
        return []
    rows = _market_rows(opponent, base, market)
    scored_rows = [r for r in rows if split_row_key(r["key"])[1] != "POSS"] or rows
    if not scored_rows:
        return []
    if base == "traditional":
        row = pick_slice_row(scored_rows, market)
        return [Driver(base, row["key"], row["season"], None)]
    own = own_shot_shares(player, base, market)
    if own is not None:
        # A shot type where he takes none of the market's shots weighs nothing in the score.
        shares, share_of = {k: v for k, v in own[0].items() if v > 0}, own[1]
    else:
        shares, share_of = diet_shares(player, base), None
    thin = (player.get("diet_thin") or {}).get(base) if base == "rebound_types" else None
    eligible = {split_row_key(r["key"])[0] for r in scored_rows}
    ranked = []
    for key, share in shares.items():
        row = _slice_row(rows, key, market) if key in eligible else None
        if row:
            pull = share * float(row["season"]["percent_vs_league_average"])
            ranked.append(Driver(base, row["key"], row["season"], share, thin, share_of, pull))
    ranked.sort(key=lambda d: (-abs(d.contribution), -d.share, d.slice_key))
    sign = 0 if score is None or round(abs(score) * 100) < 3 else (1 if score > 0 else -1)
    first = next((d for d in ranked if d.contribution * sign > 0), None)
    if first:
        ranked = [first, *(d for d in ranked if d is not first)]
    drivers = ranked[:2]
    for d in drivers:
        if sign and d.contribution * sign <= 0:
            d.against = percent_text(score)
    return drivers


def against_text(d: dict[str, Any]) -> str:
    """The clause a driver dict carries when it does not pull toward the score (`drivers_for`)."""

    if not d.get("against_score"):
        return ""
    if d["contribution"] == "0%":
        return f", not pulling toward the {d['against_score']} score"
    return f", pulling against the {d['against_score']} score"


def diet_order(player: dict[str, Any], base: str) -> list[str]:
    """The keys of the player's Diet in a Base, largest share first (ties keep the backend's order)."""

    shares = diet_shares(player, base)
    return sorted(shares, key=lambda key: -shares[key])


@dataclass(frozen=True)
class DietSlice:
    label: str
    share: float
    league: float | None
    sigma: float | None


@dataclass(frozen=True)
class DietBase:
    key: str
    label: str
    thin: bool
    slices: list[DietSlice]


def diet_bases(player: dict[str, Any], bases: tuple[tuple[str, str], ...]) -> list[DietBase]:
    """His Diet in each of `bases` that has one, as the backend sends it: Bases in `bases` order (Traditional
    has no Diet), slices in `diet_order` with their `slice_label`, a null share left out.

    Two slices of one Base that read as the same label raise: a reader matching slices by label would
    otherwise take one for the other.
    """

    out = []
    for base, label in bases:
        if base == "traditional":
            continue
        seasons = {f["key"]: f.get("season") or {} for f in (player.get("diet_shares") or {}).get(base) or []}
        shares = diet_shares(player, base)
        slices = []
        for key in diet_order(player, base):
            name = slice_label(base, key)
            if any(s.label == name for s in slices):
                raise ValueError(f"Two {label} Diet slices read as {name!r}.")
            league, sigma = seasons[key].get("league_average_share"), seasons[key].get("sigma_deviation")
            slices.append(
                DietSlice(
                    name,
                    shares[key],
                    None if league is None else float(league),
                    None if sigma is None else float(sigma),
                )
            )
        if slices:
            thin = bool((player.get("diet_thin") or {}).get(base))
            out.append(DietBase(base, label, thin, slices))
    return out


def diet_of(player: dict[str, Any], bases: tuple[tuple[str, str], ...] = CORE_BASES) -> list[dict[str, Any]]:
    """His whole Diet in every Base that has one, each slice with his share and the league-average share.

    Bases follow `BASES`; slices run largest share first, the order `diet_slices` uses for the same
    Base, so a market's per-slice reads line up with these.
    """

    diet = []
    for b in diet_bases(player, bases):
        slices = [
            {
                "slice": s.label,
                "share": share_text(s.share),
                "league_share": share_text(s.league),
                "sd": sd_text(s.sigma),
            }
            for s in b.slices
        ]
        entry: dict[str, Any] = {"base": b.label, "slices": slices}
        if b.key == "rebound_types" and b.thin:
            entry["thin"] = True
        diet.append(entry)
    return diet


def diet_table(player: dict[str, Any], bases: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
    """His Diet keyed by slice label for the every-player Diet view: his share and the league-average share
    as whole percents, and `vs_league` from the unrounded values ("12%" vs "12%" still reads above or
    below), absent with no league share. Every Base the backend flags thin carries `thin`."""

    table = []
    for b in diet_bases(player, bases):
        slices: dict[str, dict[str, Any]] = {}
        for s in b.slices:
            entry: dict[str, Any] = {"share": share_text(s.share), "league_share": share_text(s.league)}
            if s.league is not None:
                entry["vs_league"] = (
                    "above" if s.share > s.league else "below" if s.share < s.league else "equal"
                )
            slices[s.label] = entry
        base: dict[str, Any] = {"base": b.label, "slices": slices}
        if b.thin:
            base["thin"] = True
        table.append(base)
    return table


def _slice_row(rows: list[dict[str, Any]], key: str, market: str) -> dict[str, Any] | None:
    mine = [r for r in rows if split_row_key(r["key"])[0] == key]
    return pick_slice_row(mine, market)


def opponent_slices(opponent: dict[str, Any] | None, base: str, market: str) -> list[dict[str, Any]]:
    """The opponent's own rank and % vs league per slice of a Base, in `SLICE_LABELS` order, for a player
    with no Diet there. Same row rule as `diet_slices`; a slice with no usable row is left out."""

    rows = _market_rows(opponent, base, market) if opponent else []
    out = []
    for key in SLICE_LABELS.get(base, {}):
        row = _slice_row(rows, key, market)
        if row:
            out.append(
                {
                    "slice": slice_label(base, key),
                    "opponent_rank": matchup_rank(row["season"]["rank"]),
                    "vs_league": vs_league_text(row["season"]["percent_vs_league_average"]),
                }
            )
    return out


def diet_slices(
    player: dict[str, Any], opponent: dict[str, Any] | None, base: str, market: str
) -> list[dict[str, Any]]:
    """Every slice of the player's Diet in a Base, largest share first, against the opponent's row for it.

    The per-slice opponent row follows `drivers_for`'s rule applied to one slice: among the opponent's
    rows for that slice that bear on the market, `pick_slice_row`'s choice: the market's own stat
    row, else scored rows over `POSS`, then the one furthest from league average. A slice with no such row (or no opponent) has no rank and no % vs league.
    """

    rows = _market_rows(opponent, base, market) if opponent else []
    own = own_shot_shares(player, base, market)
    if own is not None:
        # His share of the market's kind of shot, largest first; the SD is the backend's for that kind.
        shares, share_of = own
        sds = _own_shot_sds(player, market)
        order = sorted(shares, key=lambda key: -shares[key])
    else:
        shares, share_of = diet_shares(player, base), None
        sds = diet_sds(player, base)
        order = diet_order(player, base)
    of = {"share_of": share_of} if share_of else {}
    slices = []
    for key in order:
        row = _slice_row(rows, key, market)
        slices.append(
            {
                "slice": slice_label(base, key),
                "share": share_text(shares[key]),
                **of,
                "sd": sds[key],
                "opponent_rank": matchup_rank(row["season"]["rank"]) if row else None,
                "vs_league": vs_league_text(row["season"]["percent_vs_league_average"]) if row else None,
            }
        )
    return slices


def components_by_base(
    window: dict[str, Any], bases: tuple[tuple[str, str], ...] = CORE_BASES
) -> dict[str, dict[str, Any] | None]:
    raw = window.get("components") or {}
    out: dict[str, dict[str, Any] | None] = {}
    for key, label in bases:
        if key in OPTIONAL_BASES and key not in raw:
            continue  # an optional Base is a component only where the backend scores it
        cell = raw.get(key)
        out[label] = (
            {"value": float(cell["value"]), "thin": bool(cell.get("thin"))}
            if cell and cell.get("value") is not None
            else None
        )
    return out


def _slice_reads(team: dict[str, Any], *, comparable: bool = True) -> list[dict[str, Any]]:
    """One read per (Base, slice) of a defence's Season Defense Sheet, most allowed vs league first.

    Each slice is read by `pick_slice_row`'s row for points: the slice's points row when the
    defence has one, else scored rows over `POSS`, then the row furthest from league average, so
    a low-volume FT-trips or 2PT row never stands for a slice (crf04/statsplus#461). Rows with no
    rank, possessions rows and forced-stat columns (turnovers, steals, blocks) are left out:
    allowing the most of those is not the soft end. So are rows with no % vs league (the backend
    sends none when the league average is zero), unless `comparable` is False: the full sheet keeps
    them, after every slice with a comparison.
    """

    by_slice: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for base, _ in BASES:
        for row in (team.get("defense_sheet") or {}).get(base) or []:
            season = row.get("season") or {}
            slice_key, stat_key = split_row_key(row["key"])
            if season.get("rank") is None:
                continue
            if comparable and season.get("percent_vs_league_average") is None:
                continue
            if slice_key in DEFENSIVE_COLUMN_KEYS or stat_key == "POSS" or stat_key in FORCED_PLAY_TYPE_STATS:
                continue
            by_slice.setdefault((base, slice_key), []).append(row)
    reads = [
        {"row": pick_slice_row(rows, "PTS"), "base": base, "slice": slice_key}
        for (base, slice_key), rows in by_slice.items()
    ]

    def order(e: dict[str, Any]) -> tuple[bool, float, str, str]:
        percent = e["row"]["season"]["percent_vs_league_average"]
        return (percent is None, -(percent or 0), e["base"], e["slice"])

    return sorted(reads, key=order)


def _describe(read: dict[str, Any], *, sheet_filters: bool) -> dict[str, Any]:
    row, base, slice_key = read["row"], read["base"], read["slice"]
    return {
        "base": BASE_LABELS[base],
        "slice": slice_label(base, slice_key),
        "metric": row_metric(base, row["key"]),
        "opponent_rank": matchup_rank(row["season"]["rank"]),
        "vs_league": vs_league_text(row["season"]["percent_vs_league_average"]),
        **chain_filter(base, row["key"], sheet_filters=sheet_filters),
    }


def soft_and_tough(
    team: dict[str, Any], count: int = 3, *, sheet_filters: bool = False
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A defence's slices that allow the most / the least vs league (Season window).

    One entry per (Base, slice), read as `_slice_reads` reads it. The two lists never share a
    slice: with fewer than `2 * count` slices, the softer half (the middle one included) is
    softest and the rest toughest.
    """

    ordered = _slice_reads(team)
    tough_count = min(count, len(ordered) // 2)
    soft_count = min(count, len(ordered) - tough_count)
    softest = [_describe(e, sheet_filters=sheet_filters) for e in ordered[:soft_count]]
    toughest = [
        _describe(e, sheet_filters=sheet_filters) for e in reversed(ordered[len(ordered) - tough_count :])
    ]
    return softest, toughest


def full_sheet(team: dict[str, Any], *, sheet_filters: bool = False) -> list[dict[str, Any]]:
    """Every slice of a defence's Season Defense Sheet, grouped by Base (crf04/statsplus#462).

    Bases follow `BASES`, each one the payload carries (an empty Base lists no slices); within a
    Base, slices run from most allowed to least allowed vs league, then any slice whose row has no
    comparison (`vs_league` null). Each slice is read as the softest and toughest are
    (`_slice_reads`), so the entry is the same one minus its Base.
    """

    sheet = team.get("defense_sheet") or {}
    reads = _slice_reads(team, comparable=False)
    out = []
    for base, label in BASES:
        if base not in sheet:
            continue
        slices = []
        for read in reads:
            if read["base"] == base:
                entry = _describe(read, sheet_filters=sheet_filters)
                del entry["base"]
                slices.append(entry)
        out.append({"base": label, "slices": slices})
    return out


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
    # The backend's word for no stored report under two hours old (statsplus-backend `_stored_result`).
    "fetch_failed": "no report from the last two hours; get_injuries lists the latest stored one",
}


# --- Serving Seasons (crf04/statsplus#304) ---------------------------------------------------------

# Each family a Matchup's `trailing` can name, in the backend's order, with its words.
TRAILING_FAMILIES: dict[str, str] = {
    "player_diets": "Diets",
    "team_defense": "team defense",
    "synergy": "play types",
}
# The family serving each Base's Diet (Traditional has none) and its opponent rows (backend
# `serving_season.READINESS_RULES`).
DIET_FAMILY = {
    "shot_types": "player_diets",
    "shot_zones": "player_diets",
    "assist_locations": "player_diets",
    "rebound_types": "player_diets",
    "play_types": "synergy",
}
DEFENSE_FAMILY = {"play_types": "synergy"}  # every other Base: team_defense


def trailing_of(matchup: dict[str, Any]) -> list[dict[str, str]]:
    """The families the Matchup serves from an earlier season; [] from a backend that predates the list."""

    return [
        e
        for e in matchup.get("trailing") or []
        if isinstance(e, dict)
        and e.get("family") in TRAILING_FAMILIES
        and e.get("serving_season")
        and e.get("rule")
    ]


def answer_season(matchup: dict[str, Any]) -> str | None:
    """The season a Matchup or Slate answers for, the one its trailing inputs are named against: the
    Selected Season under an explicit choice (crf04/statsplus#330), where `as_of.season` stays the
    Published Season, else `as_of.season`."""

    selected = (matchup.get("season_context") or {}).get("selected_season")
    return selected or (matchup.get("as_of") or {}).get("season")


def merge_trailing(lists: list[list[dict[str, str]]]) -> list[dict[str, str]]:
    """One list from several Matchups': each family's first entry, in the backend's order."""

    first: dict[str, dict[str, str]] = {}
    for entries in lists:
        for e in entries:
            first.setdefault(e["family"], e)
    return [first[family] for family in TRAILING_FAMILIES if family in first]


def trailing_note(trailing: list[dict[str, str]], published: str | None) -> str | None:
    """The web app's Slate note (statsplus-frontend `servingSeason.trailingNote`), families sharing a
    season and a rule named together, then the season of every other input: "Scores use 2025-26 Diets
    and team defense until every team has played 10 games; every other input is 2026-27." None when
    nothing trails."""

    groups: dict[tuple[str, str], list[str]] = {}
    for e in trailing:
        groups.setdefault((e["serving_season"], e["rule"]), []).append(TRAILING_FAMILIES[e["family"]])
    if not groups:
        return None
    clauses = [f"{season} {and_join(words)} until {rule}" for (season, rule), words in groups.items()]
    rest = f"; every other input is {published}" if published else ""
    return f"Scores use {', and '.join(clauses)}{rest}."


def trailing_words(trailing: list[dict[str, str]]) -> str:
    """ "2025-26 Diets and team defense": each trailing family with its season, no rules."""

    groups: dict[str, list[str]] = {}
    for e in trailing:
        groups.setdefault(e["serving_season"], []).append(TRAILING_FAMILIES[e["family"]])
    return and_join([f"{season} {and_join(words)}" for season, words in groups.items()])


def base_season(matchup: dict[str, Any], trailing: list[dict[str, str]], base: str) -> str | None:
    """Which season each side of a Base is served from, in words, while either side trails: "2025-26
    season" when his Diet and the opponent's rows share it, else "2025-26 Diet, 2026-27 defense". A side
    on the answer's own season (`answer_season`) is named only when the Matchup (crf04/statsplus-backend#552) or the Base window
    names that season; otherwise only the trailing side is. The opponent's season is the Base's own Season window `season`
    when the backend sends one, else its family's. None when nothing trails, so today's payloads read as
    before."""

    if not trailing:
        return None
    answer = answer_season(matchup)
    serving = {e["family"]: e["serving_season"] for e in trailing}
    diet = serving.get(DIET_FAMILY.get(base, ""))
    window = (((matchup.get("league") or {}).get("surface_availability") or {}).get(base) or {}).get(
        "season"
    ) or {}
    if window.get("season"):
        # Without the answer's season, a window season is earlier exactly when a trailing family serves it.
        earlier = window["season"] != answer if answer else window["season"] in serving.values()
        defense = window["season"] if earlier else None
        # A window on the answer's season names that season even from a backend that sends no `as_of`.
        answer = answer or (None if earlier else window["season"])
    else:
        defense = serving.get(DEFENSE_FAMILY.get(base, "team_defense"))
    if base not in DIET_FAMILY:
        return f"{defense} defense" if defense else None
    if not diet and not defense:
        return None
    if diet == defense:
        return f"{diet} season"
    sides = [("Diet", diet or answer), ("defense", defense or answer)]
    return ", ".join(f"{season} {side}" for side, season in sides if season)


def matchup_limits(matchup: dict[str, Any], *, season_note: bool = True) -> list[str]:
    """Honest limits drawn from the Matchup's own `experience` declaration, led by its trailing note
    unless `season_note` is off (get_slate states one note for all its Matchups; a chosen season states
    each trailing input in its `season_choice` instead)."""

    experience = matchup.get("experience") or {}
    sections = experience.get("sections") or {}
    limits = []
    trailing = trailing_of(matchup)
    note = trailing_note(trailing, answer_season(matchup))
    if note and season_note:
        limits.append(note)
    if experience.get("mode") == "historical":
        limits.append("Past game: no posted lines; players are those who appeared in the game.")
    for key, words in _SECTION_WORDS.items():
        section = sections.get(key) or {}
        status = section.get("status")
        if status and status != "available":
            reason = section.get("unavailable_reason")
            limits.append(f"{words} unavailable ({_REASON_WORDS.get(reason, reason or status)}).")
        elif key == "season_defense" and section.get("context") == "completed_season":
            if experience.get("mode") == "unscheduled":
                if trailing:
                    continue  # the note above names each input's season; no single season to call completed
                # No game date, so nothing is after it: the completed season is simply the latest data.
                season = answer_season(matchup) or "latest"
                limits.append(f"Defense and Diets are the completed {season} season, the latest data.")
            else:
                limits.append(
                    "Season defense is the completed season, so it includes games played after this date "
                    "(hindsight)."
                )
    return limits


# --- the NBA's official injury report (crf04/statsplus#219) ---------------------------------------


@dataclass
class InjuryReport:
    """A usable injury block (`fresh` or `stale`) read from a Matchup, entries grouped by team tricode."""

    stale: bool
    pregame: bool
    historical: bool
    teams: dict[str, list[dict[str, Any]]]


def injury_report(matchup: dict[str, Any]) -> InjuryReport | None:
    """The report the Matchup carries, or None when it has none to state (unavailable, disabled, absent)."""

    block = matchup.get("injuries") or {}
    if block.get("status") not in ("fresh", "stale"):
        return None
    experience = matchup.get("experience") or {}
    historical = experience.get("mode") == "historical"
    context = ((experience.get("sections") or {}).get("injuries") or {}).get("context")
    return InjuryReport(
        stale=block["status"] == "stale",
        pregame=historical or context == "pregame",
        historical=historical,
        teams={t.get("tricode"): t.get("entries") or [] for t in block.get("teams") or []},
    )


def injury_status(entry: dict[str, Any]) -> str | None:
    return entry.get("canonical_status") or entry.get("raw_status")


REPORT_NAME = re.compile(r"Injury-Report_(\d{4}-\d{2}-\d{2})_(\d{2})(?:_(\d{2}))?([AP]M)\.pdf$")


def report_time(entries: list[dict[str, Any]]) -> str | None:
    """When the NBA published the report, read from its file name: a Matchup's entries carry no other time."""

    for entry in entries:
        if name := REPORT_NAME.search(entry.get("source_url") or ""):
            day, hour, minute, half = name.groups()
            moment = datetime.strptime(f"{day} {hour}:{minute or '00'} {half}", "%Y-%m-%d %I:%M %p")
            return moment.strftime("%Y-%m-%d %H:%M ET")
    return None


def listed_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries that are an injury listing: a row the report prints as `Available` is not."""

    return [e for e in entries if injury_status(e) and injury_status(e) != "Available"]


def injury_words(status: str, reason: str | None) -> str:
    return f"{status} ({reason})" if reason else status
