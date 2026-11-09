"""get_defense_ranks: every team's rank, % vs league and value for each row of one Defense Sheet Base
(crf04/statsplus#473, crf04/statsplus-mcp#243).

The backend's `GET /teams/defense-ranks` ranks the whole league from the same canonical Season rows the
Matchup Defense Sheet reads, so this server only relabels: each row's metric and game-log filter in
`get_matchup`'s words (`row_metric`, `chain_filter`), its teams in the backend's rank order. Nothing is
re-ranked, and a team with no rate for a row is absent from it, never zero.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, read_from
from statsplus_mcp.vocabulary import (
    BASES,
    RANK_SCALE,
    RANK_TEAMS,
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
UNIT_WORDS = {"per48": "per 48", "pct": "percentage", "per_possession": "per possession"}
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
    "value and % vs league, most allowed first. A team with no rate for a row is left out of that row, never "
    "zero. `metric` narrows the answer to one row, by its stat key (e.g. 'FGM', that stat in every slice) or "
    "its row reference (e.g. 'sheet:shot_zones:Restricted Area:FGM'). Each row carries its query_game_logs "
    "filter, so a rank range chains straight into game logs. Season window only. Never call get_matchup once "
    "per team for these. Cannot answer: picks, predictions or probabilities; one player's Matchup (use "
    "get_matchup); how a player did against these teams (use query_game_logs)."
)
READING = (
    "Reading: name the Base and season, then answer only the row the user asked about: the teams at the end "
    "they asked for (most or fewest allowed), each with rank, value and % vs league. Say a team with no rate "
    "was left out, never that it allowed zero. End by offering one next step, such as game logs against that "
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
    """One backend row in `get_matchup`'s words: a per-48 row's metric is `row_metric`'s, any other unit keeps
    the backend's label, and the filter is `chain_filter`'s for the same row reference."""

    parsed = parse_sheet_reference(str(raw.get("row") or ""))
    row_key = parsed[1] if parsed and parsed[0] == base else None
    per48 = raw.get("unit") == "per48"
    metric = row_metric(base, row_key) if row_key and per48 else raw.get("label") or raw.get("row")
    teams = [_team(t) for t in raw.get("teams") or []]
    out: dict[str, Any] = {
        "slice": slice_label(base, raw["slice"]) if raw.get("slice") else None,
        "metric": metric,
        "unit": UNIT_WORDS.get(raw.get("unit"), raw.get("unit")),
        "league_average": None if raw.get("league_average") is None else float(raw["league_average"]),
        **(
            chain_filter(base, row_key, sheet_filters=sheet_filters, ranked=None if per48 else metric)
            if row_key
            else {}
        ),
        "reference": raw.get("row"),
    }
    if len(teams) < RANK_TEAMS:
        out["no_rate_teams"] = RANK_TEAMS - len(teams)
    out["teams"] = teams
    return out


def _row_lines(row: dict[str, Any]) -> list[str]:
    named = not row["slice"] or row["slice"] in row["metric"]
    parts = [row["metric"] if named else f"{row['slice']}: {row['metric']}", f"unit {row['unit']}"]
    if row["league_average"] is not None:
        parts.append(f"league average {row['league_average']:g}")
    if "filter_match" in row:
        parts.append(chain_text(row))
    parts.append(f"reference {row['reference']}")
    if "no_rate_teams" in row:
        count = row["no_rate_teams"]
        parts.append(f"{count} team{'s' if count > 1 else ''} with no rate for this row left out (not zero)")
    cells = [
        f"{t['team']} rank {t['rank']} {t['value']:g}" + (f" {t['vs_league']}" if t["vs_league"] else "")
        for t in row["teams"]
    ]
    return ["- " + "; ".join(parts) + ".", "  Rank, value, vs league: " + ", ".join(cells) + "."]


def _size(row: dict[str, Any], lines: list[str]) -> int:
    return sum(len(line) + 1 for line in lines) + len(json.dumps(row))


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
    body = await api.defense_ranks(key, season or default_season, metric)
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
