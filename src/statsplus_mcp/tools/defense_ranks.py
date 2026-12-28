"""get_defense_ranks: every team's rank, % vs league and value for each row of one Defense Sheet Base
(crf04/statsplus#473, crf04/statsplus-mcp#243), or every team's figures against each position
(crf04/statsplus#638, crf04/statsplus-mcp#427).

The backend's `GET /teams/defense-ranks` ranks the whole league from the same canonical Season rows the
Matchup Defense Sheet reads, so this server only relabels: each row's metric and game-log filter in
`get_matchup`'s words (`row_metric`, `chain_filter`), its teams in the backend's rank order. Nothing is
re-ranked.

The two position Bases read `GET /teams/position-defense` instead. Their percent is against those players'
own per-minute averages in their other games, not the league, so it is `vs_own_average`, never
`vs_league`, and no game-log filter ranks it, so a position row chains to none.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, read_from
from statsplus_mcp.vocabulary import (
    BASES,
    RANK_SCALE,
    chain_filter,
    chain_text,
    parse_sheet_reference,
    percent_text,
    row_metric,
    slice_label,
)

BaseLabel = Literal[
    "Shot types",
    "Shot zones",
    "Play types",
    "Assist locations",
    "Traditional",
    "Rebound types",
    "Position groups",
    "Five positions",
]
BASE_KEYS = {label: key for key, label in BASES}
POSITION_SPLITS = {"Position groups": "group", "Five positions": "depth"}
# Without `metric`, a position Base answers these stats and names the rest.
MAIN_STATS = ("PTS", "REB", "AST", "3PM", "PRA")
# This server's other spellings of the endpoint's stats (game logs' STKS, the Sheet's FG3M and OPP_ keys).
STAT_SPELLINGS = {"FG3M": "3PM", "FG3A": "3PA", "STKS": "SB"}
UNIT_WORDS = {"per48": "per 48"}
WINDOW_WORDS = {"season": "Season"}
# Text plus structuredContent stay under the result cap, with room for the heading, footer and left-out list.
BUDGET = MAX_RESULT_CHARS - 20_000

READING = (
    "Reading: name the Base and season, then answer only the row the user asked about: the teams at the end "
    "they asked for (most or fewest allowed), each with rank, value and % vs league. End by offering one next step, such as game logs against that "
    "rank range. Under 120 words, no extra sections."
)


def _team(entry: dict[str, Any]) -> dict[str, Any]:
    vs_league = entry.get("vs_league")
    return {
        "team": entry["tricode"],
        "rank": int(entry["rank"]),
        "value": float(entry["value"]),
        "vs_league": None if vs_league is None else percent_text(float(vs_league)),
    }


def _row(base: str, raw: dict[str, Any], sheet_filters: bool) -> dict[str, Any]:
    """One backend row in `get_matchup`'s words: its metric is `row_metric`'s and its filter `chain_filter`'s
    for the same row reference."""

    _, row_key = parse_sheet_reference(raw["row"])
    return {
        "slice": slice_label(base, raw["slice"]) if raw["slice"] else None,
        "metric": row_metric(base, row_key),
        "unit": UNIT_WORDS.get(raw["unit"], raw["unit"]),
        "league_average": None if raw.get("league_average") is None else float(raw["league_average"]),
        **chain_filter(base, row_key, sheet_filters=sheet_filters),
        "reference": raw["row"],
        "teams": [_team(t) for t in raw["teams"]],
    }


def _row_lines(row: dict[str, Any]) -> list[str]:
    named = not row["slice"] or row["slice"] in row["metric"]
    parts = [row["metric"] if named else f"{row['slice']}: {row['metric']}", f"unit {row['unit']}"]
    if row["league_average"] is not None:
        parts.append(f"league average {row['league_average']:g}")
    if "filter_match" in row:
        parts.append(chain_text(row))
    parts.append(f"reference {row['reference']}")
    cells = [
        f"{t['team']} rank {t['rank']} {t['value']:g}" + (f" {t['vs_league']}" if t["vs_league"] else "")
        for t in row["teams"]
    ]
    return ["- " + "; ".join(parts) + ".", "  Rank, value, vs league: " + ", ".join(cells) + "."]


def _size(row: dict[str, Any], lines: list[str]) -> int:
    return sum(len(line) + 1 for line in lines) + len(json.dumps(row))


def _metric_named(metric: str, metrics: list[str]) -> str | None:
    """The one row key of the Base a bare stat names: itself in any case, or Traditional's `OPP_` key for it
    ('FTA' -> 'OPP_FTA'); None when no key, or more than one, matches."""

    wanted = metric.strip().casefold()
    named = [m for m in metrics if m.casefold() in (wanted, f"opp_{wanted}")]
    return named[0] if len(named) == 1 else None


def _metric_choices(base: str, metric: str, metrics: list[str], body: dict[str, Any]) -> ToolOutput:
    """A metric the Base has no row for: the Base's metrics, to call again with one."""

    data = {"base": base, "season": body.get("season"), "metric_not_found": metric, "metrics": metrics}
    example = f" such as {body['rows'][0]['row']}" if body.get("rows") else ""
    lines = [
        f"{base} has no Defense Sheet row for metric '{metric}' ({data['season']} season). Its metrics: "
        f"{', '.join(metrics)}. Call again with one of them (each slice's row of it), a row reference{example}, "
        "or no `metric` for every row."
    ]
    return ToolOutput(data, lines)


POSITION_READING = (
    "Reading: name the Base, stat and season, then answer only the position and teams the user asked about, "
    "each with rank, % vs those players' own averages and allowed a game, beside the same teams in the All "
    "row. End by offering one next step. Under 120 words, no extra sections."
)
POSITION_HEADING = (
    "Percent is against those players' own per-minute averages in their other games, not the league "
    "average the other Bases use; allowed a game is the raw amount. All is every player at every position."
)
POSITION_LIMIT = (
    "Limit: only part of a position's gap from the All row carries over to later games, so read it beside "
    "the All row."
)
UNAVAILABLE_WORDS = {
    "game_logs_unavailable": "the season's game logs cannot be read right now",
    "labels_incomplete": "players without a position label hold more than 10% of the season's minutes",
    "labels_not_collected": "no position labels are collected for this season",
}


def _position_team(entry: dict[str, Any]) -> dict[str, Any]:
    vs_expected, allowed = entry.get("vs_expected"), entry.get("allowed_per_game")
    return {
        "team": entry["tricode"],
        "rank": None if entry.get("rank") is None else int(entry["rank"]),
        "vs_own_average": None if vs_expected is None else percent_text(float(vs_expected)),
        "allowed_per_game": None if allowed is None else round(float(allowed), 1),
        "games": int(entry["games"]),
    }


def _position_lines(row: dict[str, Any]) -> list[str]:
    def cell(t: dict[str, Any]) -> str:
        if t["allowed_per_game"] is None:
            return f"{t['team']} unranked, no games"
        rank = "unranked" if t["rank"] is None else f"rank {t['rank']}"
        own = t["vs_own_average"] or "(no own-average figure)"
        return f"{t['team']} {rank} {own} {t['allowed_per_game']:g} in {t['games']} games"

    cells = [cell(t) for t in row["teams"]]
    return [
        f"- {row['position']} {row['stat']}: rank, vs own average, allowed a game: " + ", ".join(cells) + "."
    ]


def _unavailable_text(base: str, status: str, reason: str | None, season: str | None) -> str:
    """The reason in words; a Five positions label gap points to Position groups, labelled for every season."""

    if base == "Five positions" and reason == "labels_not_collected" and (season or "") < "2026-27":
        why = "five positions start in 2026-27"
    else:
        why = UNAVAILABLE_WORDS.get(reason or "", reason or "no reason given")
    if base == "Five positions" and reason in ("labels_not_collected", "labels_incomplete"):
        why += f"; for {season} use 'Position groups' (Guard, Wing, Big)"
    return f"Unavailable (status {status}, {reason or 'no reason'}): {why}. No team's figures are shown."


async def _positions(
    api: StatsPlusAPI, base: str, season: str | None, metric: str | None, default_season: str | None
) -> ToolOutput:
    split = POSITION_SPLITS[base]
    stat = None
    if metric:
        asked = metric.strip().upper().removeprefix("OPP_")
        stat = STAT_SPELLINGS.get(asked, asked)
    try:
        body = await api.position_defense(split, season or default_season, stat)
    except APIError as error:
        if not (stat and error.status == 400 and "stat" in (error.details.get("parameters") or [])):
            raise
        body = await api.position_defense(split, season or default_season, None)
        if body.get("status") != "unavailable":
            stats = list(dict.fromkeys(raw["stat"] for raw in body.get("rows") or []))
            data = {"base": base, "season": body.get("season"), "metric_not_found": metric, "metrics": stats}
            lines = [
                f"{base} has no stat '{metric}' ({data['season']} season). Its stats: {', '.join(stats)}. Call "
                "again with one of them, or no `metric` for the main stats."
            ]
            return read_from(body, ToolOutput(data, lines), default_season)
    read = body.get("season")
    data: dict[str, Any] = {"base": base, "season": read}
    lines = [f"{base} defense ranks, every team: {read} season, every regular-season game."]
    as_of = body.get("as_of")
    if isinstance(as_of, str) and as_of:
        data["as_of"] = as_of
        lines.append(f"Defense data as of {as_of}.")
    if body.get("status") == "unavailable":
        data["status"] = body.get("status")
        data["reason"] = body.get("reason")
        lines.append(_unavailable_text(base, data["status"], data["reason"], read))
        return read_from(body, ToolOutput(data, lines), default_season)
    if stat is not None and stat != metric:
        data["metric"] = {"asked": metric, "read_as": stat}
        lines.append(f"Metric '{metric}' is read as {stat}.")
    data["rank_scale"] = RANK_SCALE
    lines += [
        f"Ranks: {RANK_SCALE}. Ranked on the percent, teams in each row most allowed first.",
        POSITION_HEADING,
    ]
    raws = body.get("rows") or []
    if stat is None:
        others = list(dict.fromkeys(r["stat"] for r in raws if r["stat"] not in MAIN_STATS))
        raws = [r for r in raws if r["stat"] in MAIN_STATS]
        if others:
            data["stats_left_out"] = others
            lines.append(f"Main stats only. Other stats, each read with `metric`: {', '.join(others)}.")
    rows, left_out = [], []
    used = sum(len(line) + 1 for line in lines)
    for raw in raws:
        row = {
            "position": raw["position"],
            "stat": raw["stat"],
            "teams": [_position_team(t) for t in raw["teams"]],
        }
        row_lines = _position_lines(row)
        size = _size(row, row_lines)
        if left_out or used + size > BUDGET:
            left_out.append(f"{row['position']} {row['stat']}")
            continue
        used += size
        rows.append(row)
        lines += row_lines
    data["rows"] = rows
    if left_out:
        data["rows_left_out"] = left_out
        lines.append(
            f"Left out to fit the size cap ({len(left_out)} rows): {', '.join(left_out)}. Read each with "
            "`metric` set to its stat."
        )
    lines.append(POSITION_LIMIT)
    return read_from(body, ToolOutput(data, lines, reading=POSITION_READING), default_season)


async def run(
    api: StatsPlusAPI,
    base: str,
    season: str | None,
    metric: str | None,
    *,
    sheet_filters: bool,
    default_season: str | None = None,
) -> ToolOutput:
    if base in POSITION_SPLITS:
        return await _positions(api, base, season, metric, default_season)
    key = BASE_KEYS[base]
    read_as = None
    try:
        body = await api.defense_ranks(key, season or default_season, metric)
    except APIError as error:
        if not (metric and error.status == 400 and "metric" in (error.details.get("parameters") or [])):
            raise
        # The Base's own rows name its metrics: read them all, then keep the one row key the metric names.
        body = await api.defense_ranks(key, season or default_season, None)
        metrics = list(dict.fromkeys(raw["metric"] for raw in body.get("rows") or []))
        read_as = _metric_named(metric, metrics)
        if read_as is not None:
            body = {**body, "rows": [raw for raw in body["rows"] if raw["metric"] == read_as]}
        elif body.get("status") != "unavailable":
            return read_from(body, _metric_choices(base, metric, metrics, body), default_season)
    read = body.get("season")
    window = WINDOW_WORDS.get(body.get("window"), body.get("window"))
    data: dict[str, Any] = {"base": base, "season": read, "window": window}
    lines = [f"{base} defense ranks, every team: {read} season, {window} window."]
    as_of = body.get("as_of")
    if isinstance(as_of, str) and as_of:
        data["as_of"] = as_of
        lines.append(f"Defense data as of {as_of}.")
    if body.get("status") == "unavailable":
        data["status"] = body.get("status")
        data["reason"] = body.get("reason")
        lines.append(
            f"Unavailable (status {data['status']}): {data['reason'] or 'no reason given'}. The league is "
            "ranked only once every team is published, so no team's rank is shown."
        )
        return read_from(body, ToolOutput(data, lines), default_season)
    if read_as is not None:
        data["metric"] = {"asked": metric, "read_as": read_as}
        lines.append(f"Metric '{metric}' is read as the {base} row key {read_as}.")
    data["rank_scale"] = RANK_SCALE
    lines.append(f"Ranks: {RANK_SCALE}. Rows in the Base's order; teams in each row most allowed first.")
    rows, left_out = [], []
    used = sum(len(line) + 1 for line in lines)
    for raw in body.get("rows") or []:
        row = _row(key, raw, sheet_filters)
        row_lines = _row_lines(row)
        size = _size(row, row_lines)
        if left_out or used + size > BUDGET:
            left_out.append(row["reference"])
            continue
        used += size
        rows.append(row)
        lines += row_lines
    data["rows"] = rows
    if left_out:
        data["rows_left_out"] = left_out
        lines.append(
            f"Left out to fit the size cap ({len(left_out)} rows): {', '.join(left_out)}. Read each with "
            "`metric` set to its reference."
        )
    return read_from(body, ToolOutput(data, lines, reading=READING), default_season)
