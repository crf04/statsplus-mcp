"""get_defense_ranks: every team's rank, % vs league and value for each row of one Defense Sheet Base
(crf04/statsplus#473, crf04/statsplus-mcp#243).

The backend's `GET /teams/defense-ranks` ranks the whole league from the same canonical Season rows the
Matchup Defense Sheet reads, so this server only relabels: each row's metric and game-log filter in
`get_matchup`'s words (`row_metric`, `chain_filter`), its teams in the backend's rank order. Nothing is
re-ranked.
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
    "Shot types", "Shot zones", "Play types", "Assist locations", "Traditional", "Rebound types"
]
BASE_KEYS = {label: key for key, label in BASES}
UNIT_WORDS = {"per48": "per 48"}
WINDOW_WORDS = {"season": "Season"}
# Text plus structuredContent stay under the result cap, with room for the heading, footer and left-out list.
BUDGET = MAX_RESULT_CHARS - 20_000

DESCRIPTION = (
    "Use for league-wide defense questions: who allows the most or the fewest of something, which teams are "
    "the top 10 in a Defense Sheet row, or how far one defense is from the league in a category, e.g. 'who "
    "allows the most corner 3s', 'which teams are top 10 in Restricted Area makes allowed', 'rank every team's "
    "PnR ball handler defense'. One call returns all 30 teams for one Base (Shot types, Shot zones, Play types, "
    "Assist locations, Traditional or Rebound types): every row the Defense Sheet publishes for each slice "
    "(e.g. a shot zone's makes and attempts allowed, a play type's possessions and points, Traditional's "
    f"turnovers, steals and blocks), each with its league average and every team's rank ({RANK_SCALE}), "
    "value and % vs league, most allowed first. `metric` narrows the answer to one row, by its stat key as the "
    "Base names it (e.g. 'FGM' in Shot zones, that stat in every slice; 'OPP_FTA' in Traditional; 'PTS' in Play "
    "types) or its row reference (e.g. 'sheet:shot_zones:Restricted Area:FGM'); a bare stat such as 'FTA' is "
    "read as the one row key it names ('OPP_FTA' in Traditional), and a metric the Base has no row for is "
    "answered with the Base's metrics. Each row carries its query_game_logs "
    "filter, so a rank range chains straight into game logs. Season window only. Never call get_matchup once "
    "per team for these. Cannot answer: picks, predictions or probabilities; one player's Matchup (use "
    "get_matchup); how a player did against these teams (use query_game_logs)."
)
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


async def run(
    api: StatsPlusAPI,
    base: str,
    season: str | None,
    metric: str | None,
    *,
    sheet_filters: bool,
    default_season: str | None = None,
) -> ToolOutput:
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
