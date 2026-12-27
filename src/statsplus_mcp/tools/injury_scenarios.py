"""get_injury_scenarios: what the backend's Injury Scenarios say about each teammate's spots, grouped by game
(crf04/statsplus#220, crf04/statsplus-mcp#71).

An Injury Scenario exists for each player the stored report lists as Questionable, Doubtful or Out. Its rows
come from the backend (`/api/injury_scenarios`); this module only relabels them: flagged spots lead, grouped
by game, increases first, and every other row is named with why it was not flagged; one named player or teammate
gets those rows' figures too. A spot is flagged by the backend when the full-game
split and the on/off per-36 split both move at least 10% the same way against the teammate's baseline with the
injured player; the server never computes a shift, a flag or a rate. Limits come back as data and are stated
in the same line as the number they qualify. Game and player ids never reach a result, except the ids that tell
apart two namesakes on one team when `teammate` names them.

On/off source (crf04/statsplus#410): a row whose on/off split StatsPlus's own play-by-play serves, alone or
beside PBPStats, names that source, labels its usage StatsPlus usage and names its missing games by teams and
date. A row with only PBPStats seasons, or without the fields, reads as it did.

Rotation context (crf04/statsplus#239, crf04/statsplus-mcp#102): each flagged spot adds the teammate's starts and
minutes in the games the injured player missed vs played, each scenario names who started in his place (only for
a regular starter) and the bench players whose minutes jump. All of it is the backend's figures, trimmed and
worded; it never changes which spots are flagged.

Seasons (crf04/statsplus#485, crf04/statsplus-mcp#250): a backend that reports each sample per season (`injured`
carries `seasons`) gets an answer in which no figure spans two seasons. Each scenario opens with the injured
player's missed and played games per season; each flagged teammate's rotation, context and pair window are stated
once, then one line per flagged market: its flag season's sample, then the other season's as context. Those
numbers are in the text only (`_public`), as get_board's tables are, so one game's answer fits the result cap.
A backend without the fields reads as it did.

A whole Slate (crf04/statsplus#628) has to be short enough for Claude Code to show, which saves a longer answer
to a file: a teammate's markets that share one sample share one line, a report time and limits every player of a
game shares are stated once with the game, and rows that are not flagged are counts only. A night whose spots
still do not fit gives its declines, then its increases too, by their two shifts alone, then puts a teammate's
increases and declines on one line, never fewer spots.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    Candidate,
    game_label,
    namesake_choice,
    needs_choice_lines,
    resolve_game,
    resolve_player,
    split_team_suffix,
)
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.on_off import games_are, missing_game
from statsplus_mcp.vocabulary import counted, percent_text

READING = (
    "Reading: lead with the flagged spots, grouped by game ('DET @ CHA', date), increases before declines. For each give the teammate, the "
    "market, both shifts with their samples (games, off-floor minutes) and season spans, and 'beat X of N' "
    "against today's line when the result has one; say each limit in the same sentence as the number it "
    "qualifies (a stale report, a missing line, a stale on/off split). Report what happened in past games and "
    "minutes, never what will happen: no 'will go over' language. When a spot or scenario carries rotation "
    "figures (starts, minutes, who started in his place, minutes jumps), give them with their games and "
    "seasons and say every insufficient sample or missing stored rotation in the same sentence; use only "
    "the figures stated and never compute a difference. Summarise unflagged and insufficient rows in "
    "one line per injured player. State the player's status and report time. End by offering one next step. "
    "Under 200 words unless the user asks for more."
)
# Text plus structuredContent must stay under the 150,000-character result cap (results.MAX_RESULT_CHARS);
# whole games are kept in order until the next would pass this budget.
BUDGET = 130_000
# A whole Slate's text, at most. Claude Code showed 50,000 characters of these lines and saved 55,000 to a file
# (2026-12-27); the rest is room for the as-of footer and denser text.
INLINE = 44_000
SCENARIO_STATUSES = ("Out", "Doubtful", "Questionable")
UNAVAILABLE_CODES = frozenset({"provider_unavailable", "query_timeout"})
# A whole Slate is read one game at a time, this many at once: the slate-wide read of a full Slate took the
# backend past the client's 20 s timeout, while one game's read takes a few seconds.
GAMES_AT_ONCE = 5
RULES = [
    "A flag means the full-game split and the on/off per-36 split both moved at least 10% the same way against "
    "the teammate's baseline with the injured player; it reports two past samples, not a forecast.",
    "Off-floor minutes skew toward bench lineups, so read the on/off split beside the full-game split, never "
    "alone. A split under 3 games without him or under 150 off-floor minutes is insufficient and never flagged.",
]
STATSPLUS_RULE = (
    "On/off splits marked StatsPlus come from StatsPlus's own play-by-play. StatsPlus usage is his FGA + "
    "0.44·FTA + TOV as a share of the team's on-floor plays, a different measure from PBPStats usage, so give "
    "usage with its source."
)
SOURCE_NAMES = {"statsplus": "StatsPlus", "pbpstats": "PBPStats"}
ROTATION_RULE = (
    "Rotation figures are context from stored rotations (2025-26 onward, regular season): starts and minutes "
    "per game with a DNP counted as 0, in the games the injured player missed vs played; they never change "
    "which spots are flagged."
)
ROW_LIMIT_WORDS = {
    "no_line": "CourtAI has no line for this market today (it does not carry every book)",
    "insufficient": "insufficient (under 3 games without him or under 150 off-floor minutes, so never flagged)",
    "insufficient_baseline": "insufficient baseline (under 3 games with him or under 150 on-floor minutes, so "
    "never flagged)",
    "stale_report": "the injury report is stale (not refreshed for over 45 minutes before tip-off)",
    "no_baseline": "no baseline with him to compare against",
    "on_off_stale": "the on/off split is a stale cached copy",
    "on_off_unavailable": "the on/off split is unavailable",
    "on_off_not_warmed": "the on/off split is not fetched for a whole Slate or game",
    "on_off_unsliceable": "a player changed teams in a season of the window, so its on/off totals cannot match",
    "on_off_seasons_differ": "the on-floor and off-floor splits cover different seasons",
}
NO_LINE = ROW_LIMIT_WORDS["no_line"]
SHORT_NO_LINE = "no line today"  # on a whole Slate's lines, where a limit says what it means
# A context season's limits, short: the season rule says what each means.
SEASON_LIMIT_WORDS = {"insufficient": "insufficient", "insufficient_baseline": "insufficient baseline"}
SEASON_RULE = (
    "Each sample is one season's. A spot is flagged on the Slate season when the teammate has at least 3 games "
    "without him and 3 with him in it, otherwise on last season, and names that season; the other season's "
    "sample follows as context and is never flagged. A season under 3 games with him or 150 on-floor minutes "
    "has an insufficient baseline and is never flagged."
)
SEASON_ROTATION_RULE = (
    "Rotation figures are context from stored rotations (2025-26 onward, regular season), one season each: "
    "starts in the team's games the injured player missed vs played, and minutes per game the teammate played, "
    "beside how many of those games he played; they never change which spots are flagged."
)
SCENARIO_LIMIT_WORDS = {
    "stale_report": "the injury report is stale (not refreshed for over 45 minutes before tip-off); say its "
    "report time with his status",
    "player_unresolved": "the report's name matched no player in the Athlete Catalog, so there are no rows",
}
# On/off limits that stop the backend from flagging a row (on_off_stale does not).
MIN_WITHOUT_GAMES = 3  # the backend's sample floor for a rotation split, stated beside every insufficient one
FLAG_SEASON_GAMES = 3  # games without and with him the Slate season needs to be a flag season
BLOCKING = frozenset(
    {"on_off_unavailable", "on_off_not_warmed", "on_off_unsliceable", "on_off_seasons_differ", "no_baseline"}
)


def _num(value: Any) -> str:
    return f"{value:g}"


def _words(table: dict[str, str], code: str) -> str:
    return table.get(code, code)


def _on_off_source(row: dict[str, Any]) -> dict[str, Any]:
    """`{"on_off_source": "StatsPlus" | "PBPStats and StatsPlus", "on_off_games_missing": [...]}` when StatsPlus
    serves any season of the row's on/off split, else `{}`: a PBPStats-only row keeps its words and fields."""

    sources = row.get("on_off_sources") or []
    if "statsplus" not in sources:
        return {}
    return {
        "on_off_source": " and ".join(SOURCE_NAMES.get(s, s) for s in sorted(sources)),
        "on_off_games_missing": [missing_game(g) for g in row.get("on_off_games_missing") or []],
    }


def _ours(body: dict[str, Any]) -> bool:
    return any(
        "statsplus" in (row.get("on_off_sources") or [])
        for entry in body.get("scenarios") or []
        for branch in entry.get("branches") or []
        for row in branch["rows"]
    )


def _context(rows: list[dict[str, Any]], teammate: int) -> dict[str, dict[str, Any]]:
    """The teammate's MIN, FGA and USG rows as with-him and without figures; absent values are dropped. USG
    names its source and missing games when StatsPlus serves any of its seasons."""

    context: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("player_id") != teammate or row.get("kind") != "context":
            continue
        baseline, without, off = (
            row.get("baseline") or {},
            row.get("without") or {},
            row.get("off_floor") or {},
        )
        if row["market"] == "USG":
            pair = {"on_floor": baseline.get("usage"), "off_floor": off.get("usage")}
        else:
            pair = {"with_him": baseline.get("avg"), "without": without.get("avg")}
        pair = {key: value for key, value in pair.items() if value is not None}
        if pair and row["market"] == "USG" and (source := _on_off_source(row)):
            pair["source"] = source["on_off_source"]
            if source["on_off_games_missing"]:
                pair["games_missing"] = source["on_off_games_missing"]
        if pair:
            context[row["market"]] = pair
    return context


def _pair_window(row: dict[str, Any], team: str) -> dict[str, Any]:
    """`{"pair_window": {...}}` when the backend left out some of the teammate's games for the team because the
    two were not teammates then (crf04/statsplus#467), else `{}`: a row with none, or without the field, reads
    as it did."""

    window = row.get("pair_window") or {}
    if not window.get("excluded_games"):
        return {}
    return {"pair_window": {"from": window["from"], "team": team, "excluded_games": window["excluded_games"]}}


def _evidence(row: dict[str, Any], team: str) -> dict[str, Any]:
    """One scored row's figures as the backend gave them; a row with no shift (insufficient or incomplete) has
    `shift: None`, and a figure it lacks is None."""

    baseline, without, off = row["baseline"], row["without"], row["off_floor"]
    shift = row.get("shift")
    line = row.get("line")
    return {
        "teammate": row["player"],
        "market": row["market"],
        "with_him": {
            "avg": baseline["avg"],
            "games": baseline["games"],
            "season_span": baseline["season_span"],
            "per36": baseline["per36"],
            "on_floor_minutes": baseline["minutes"],
            "on_floor_season_span": baseline["on_floor_season_span"],
        },
        "without": {"avg": without["avg"], "games": without["games"], "season_span": without["season_span"]},
        "off_floor": {
            "per36": off["per36"],
            "off_floor_minutes": off["minutes"],
            "season_span": off["season_span"],
        },
        "shift": None
        if shift is None
        else {"full_game": shift["full_game"], "on_off_per36": shift["on_off_per36"]},
        "line": None
        if line is None
        else {"value": line["value"], "source": line["source"], "beat": line["beat"], "of": line["of"]},
        **_pair_window(row, team),
        **_on_off_source(row),
        "limits": [_words(ROW_LIMIT_WORDS, code) for code in row.get("limits") or []],
    }


def _rotation_split(rotation: dict[str, Any]) -> dict[str, Any]:
    """The backend's rotation split trimmed to what the text states: games, starts and minutes per side, the
    change, insufficiency, the seasons and (only when there are some) the without games with no stored rotation."""

    split: dict[str, Any] = {
        side: {key: rotation[side][key] for key in ("games", "starts", "minutes")}
        for side in ("without", "with")
    }
    split["minutes_change"] = rotation["minutes_change"]
    split["insufficient"] = rotation["insufficient"]
    split["seasons"] = rotation["seasons"]
    if rotation.get("missing_games"):
        split["missing_games"] = rotation["missing_games"]
    return split


def _teammate_rotation(sits_rows: list[dict[str, Any]], teammate: int) -> dict[str, Any]:
    """`{"rotation": split}` from the teammate's first sits row that carries the field (the split is the
    teammate's, so every row of his repeats it), `{"rotation": None}` when the backend says it has none, and
    `{}` when the backend does not send the field at all."""

    for row in sits_rows:
        if row.get("player_id") == teammate and "rotation" in row:
            rotation = row["rotation"]
            return {"rotation": None if rotation is None else _rotation_split(rotation)}
    return {}


def _spot(row: dict[str, Any], injured: dict[str, Any], sits_rows: list[dict[str, Any]]) -> dict[str, Any]:
    evidence = _evidence(row, injured["team"])
    limits = evidence.pop("limits")
    return {
        **evidence,
        "injured": injured["player"],
        "status": injured["status"],
        **_teammate_rotation(sits_rows, row["player_id"]),
        "context": _context(sits_rows, row["player_id"]),
        "limits": limits,
    }


# Why a scored row is not flagged, in the words that name the rows a size cut leaves without figures.
UNFLAGGED_WORDS = {
    "unflagged_rows": "not flagged (full-game and per-36 did not both move 10% the same way)",
    "insufficient_rows": "insufficient sample",
    "incomplete_rows": "without complete on/off evidence",
}
TALLY_WORDS = {
    "flagged_rows": "flagged",
    "insufficient_rows": "insufficient",
    "incomplete_rows": "without complete on/off evidence",
    "unflagged_rows": "not flagged",
}


def _tally_key(row: dict[str, Any]) -> str:
    """The tally a scored row counts in."""

    verdict = _verdict(row)
    limits = set(verdict.get("limits") or [])
    if verdict["flagged"]:
        return "flagged_rows"
    if {"insufficient", "insufficient_baseline"} & limits:
        return "insufficient_rows"
    return "incomplete_rows" if BLOCKING & limits else "unflagged_rows"


def _tally(scored: list[dict[str, Any]]) -> dict[str, int]:
    keys = [_tally_key(r) for r in scored]
    return {
        "scored_rows": len(scored),
        **{
            key: keys.count(key)
            for key in ("flagged_rows", "insufficient_rows", "incomplete_rows", "unflagged_rows")
        },
    }


def _named_rows(scored: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every row that is not flagged, by why, with no figures: the teammates who share a list of markets once
    with it, so a full game's names fit the budget."""

    named = []
    for key, words in UNFLAGGED_WORDS.items():
        sharing: dict[tuple[str, ...], list[str]] = {}
        for rows in _by_teammate(r for r in scored if _tally_key(r) == key):
            sharing.setdefault(tuple(r["market"] for r in rows), []).append(rows[0]["player"])
        if sharing:
            named.append(
                {
                    "why": words,
                    "rows": [
                        {"teammates": names, "markets": list(markets)} for markets, names in sharing.items()
                    ],
                }
            )
    return named


def _scenario(entry: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The scenario's summary and its flagged spots. A backend that reports each season (its `injured` carries
    `seasons`, crf04/statsplus#485) gets the per-season answer, its flagged spots grouped by teammate inside
    the summary; an older one reads as it did."""

    injured = entry["injured"]
    seasonal = "seasons" in injured
    branches = entry.get("branches") or []
    sits = next((b for b in branches if b["branch"] == "sits"), {"rows": []})["rows"]
    scored = [r for r in sits if r.get("kind") == "scored"]
    spots = [] if seasonal else [_spot(r, injured, sits) for r in scored if r["flagged"]]
    summary = {
        "player": injured["player"],
        "team": injured["team"],
        "status": injured["status"],
        "report_time": injured.get("report_time"),
        "branches": [b["branch"] for b in branches],
        "limits": [_words(SCENARIO_LIMIT_WORDS, code) for code in entry.get("limits") or []],
    }
    if seasonal:
        summary["seasons"] = [
            {"season": s["season"], "missed": s["missed"], "played": s["played"]} for s in injured["seasons"]
        ]
    if branches:
        summary["teammates"] = len({r["player_id"] for r in sits})
        summary["tally"] = _tally(scored)
        summary["named_rows"] = _named_rows(scored)
        if seasonal:
            team = injured["team"]
            flagged = sorted(
                _by_teammate(r for r in scored if _verdict(r)["flagged"]),
                key=lambda rows: (
                    rows[0]["flag_season"] != rows[0]["seasons"][0]["season"],
                    not any(_is_up(r) for r in rows),
                    -_verdict(rows[0])["without"]["games"],
                ),
            )
            summary["flagged_teammates"] = [
                _teammate_spots(sorted(rows, key=lambda r: not _is_up(r)), sits, team) for rows in flagged
            ]
            stated = {rows[0]["player_id"] for rows in flagged}
            summary["other_teammates"] = [
                _teammate_rows(rows, team, facts=rows[0]["player_id"] not in stated)
                for rows in _by_teammate(r for r in scored if not _verdict(r)["flagged"])
            ]
        else:
            summary["other_rows"] = [_evidence(r, injured["team"]) for r in scored if not r["flagged"]]
    summary.update(_season_replacement(entry) if seasonal else _replacement(entry))
    jumps = entry.get("minutes_jumps") or []
    if jumps:
        summary["minutes_jumps"] = [
            {
                "name": j["name"],
                "rotation": _season_splits(j["rotation"]) if seasonal else _rotation_split(j["rotation"]),
            }
            for j in jumps
        ]
    return summary, spots


# -- per-season answers (crf04/statsplus#485) -----------------------------------------------------------------
# The backend's per-season fields replace the pooled ones, which span both seasons: every sample names its one
# season, a flagged spot leads with the season it was flagged on, and a teammate's rotation, context, pair
# window and on/off source are stated once for all his markets.


def _verdict(row: dict[str, Any]) -> dict[str, Any]:
    """Where a scored row's `flagged` and `limits` are read: on a per-season row, its `flag_season` entry (the
    row's own fields keep their pooled meaning for one release and are never read); otherwise the row."""

    if "flag_season" not in row:
        return row
    return next(s for s in row["seasons"] if s["season"] == row["flag_season"])


def _is_up(row: dict[str, Any]) -> bool:
    """Whether a flagged per-season row moved up; its two shifts have one sign, or it would not be flagged."""

    return _verdict(row)["shift"]["full_game"] > 0


def _row_limits(row: dict[str, Any]) -> list[str]:
    """A row's limit codes: a per-season scored row's flag season's, a per-season context row's seasons', or
    the row's own."""

    if "flag_season" in row:
        return _verdict(row)["limits"]
    if "seasons" in row:
        return [code for entry in row["seasons"] for code in entry.get("limits") or []]
    return row.get("limits") or []


def _by_teammate(rows: Any) -> list[list[dict[str, Any]]]:
    teammates: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        teammates.setdefault(row["player_id"], []).append(row)
    return list(teammates.values())


def _season_sample(entry: dict[str, Any], flag_season: bool) -> dict[str, Any]:
    """One season's sample as the backend gave it; the flag season keeps its shift, the other season (context)
    its own limits."""

    baseline, without, off = entry["baseline"], entry["without"], entry["off_floor"]
    sample: dict[str, Any] = {
        "season": entry["season"],
        "without": {"avg": without["avg"], "games": without["games"]},
        "with_him": {
            "avg": baseline["avg"],
            "games": baseline["games"],
            "per36": baseline["per36"],
            "on_floor_minutes": baseline["minutes"],
        },
        "off_floor": {"per36": off["per36"], "off_floor_minutes": off["minutes"]},
    }
    if flag_season and entry["shift"] is not None:
        sample["shift"] = {
            "full_game": entry["shift"]["full_game"],
            "on_off_per36": entry["shift"]["on_off_per36"],
        }
    if entry["line"] is not None:
        sample["line"] = {"beat": entry["line"]["beat"], "of": entry["line"]["of"]}
    if not flag_season:
        sample["limits"] = [
            SEASON_LIMIT_WORDS.get(code) or _words(ROW_LIMIT_WORDS, code) for code in entry["limits"]
        ]
    return sample


def _market(row: dict[str, Any]) -> dict[str, Any]:
    """One scored market: its flag season's sample first, then the other season's as context. Only today's posted
    line (its value and source) is read from the row; every sample, shift, flag and limit is a season's."""

    flag = _verdict(row)
    seasons = sorted(row["seasons"], key=lambda s: s is not flag)
    market: dict[str, Any] = {"market": row["market"], "flag_season": row["flag_season"]}
    if flag["flagged"] and flag is not row["seasons"][0]:
        market["fallback"] = _short_text(row["seasons"][0])
    if flag["line"] is not None:
        market["line"] = {"value": row["line"]["value"], "source": row["line"]["source"]}
    market["seasons"] = [_season_sample(s, s is flag) for s in seasons]
    codes = [*flag["limits"], *([] if flag["line"] is not None else ["no_line"])]
    market["limits"] = [_words(ROW_LIMIT_WORDS, code) for code in codes]
    return market


def _short_text(entry: dict[str, Any]) -> str:
    """Why a flag fell back to last season: the side of the Slate season under 3 games."""

    without, with_him = entry["without"]["games"], entry["baseline"]["games"]
    if with_him >= FLAG_SEASON_GAMES:
        short = f"{counted(without, 'game')} without him"
    elif without >= FLAG_SEASON_GAMES:
        short = f"{counted(with_him, 'game')} with him"
    else:
        short = f"{counted(without, 'game')} without him and {with_him} with him"
    return f"{entry['season']} has only {short}"


def _teammate_rows(rows: list[dict[str, Any]], team: str, *, facts: bool = True) -> dict[str, Any]:
    """One teammate's markets with what is his, not a market's: the pair window and the on/off source, unless
    they are stated with his flagged markets (`facts` false)."""

    first = rows[0]
    return {
        "teammate": first["player"],
        **(_pair_window(first, team) if facts else {}),
        **(_on_off_source(first) if facts else {}),
        "markets": [_market(r) for r in rows],
    }


def _teammate_spots(rows: list[dict[str, Any]], sits: list[dict[str, Any]], team: str) -> dict[str, Any]:
    """A teammate's flagged markets, with his rotation and context per season, stated once."""

    teammate = rows[0]["player_id"]
    group = _teammate_rows(rows, team)
    markets = group.pop("markets")
    mine = [r for r in sits if r.get("player_id") == teammate]
    if rotations := [r["rotation"] for r in mine if "rotation" in r]:
        group["rotation"] = None if rotations[0] is None else _season_splits(rotations[0])
    group["context"] = _season_context(mine)
    # The usage split can miss games the scored on/off split does not; a game both miss is stated once.
    named = group.get("on_off_games_missing") or []
    usage = next((r for r in mine if r.get("market") == "USG"), {})
    if missing := [g for g in _on_off_source(usage).get("on_off_games_missing", []) if g not in named]:
        group["usage_games_missing"] = missing
    group["markets"] = markets
    return group


def _season_context(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A teammate's MIN, FGA and USG with him and without, one entry per season; absent values are dropped."""

    seasons: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("kind") != "context":
            continue
        source = _on_off_source(row).get("on_off_source") if row["market"] == "USG" else None
        for entry in row.get("seasons") or []:
            baseline, without, off = (
                entry.get("baseline") or {},
                entry.get("without") or {},
                entry.get("off_floor") or {},
            )
            if row["market"] == "USG":
                pair = {"on_floor": baseline.get("usage"), "off_floor": off.get("usage")}
            else:
                pair = {"with_him": baseline.get("avg"), "without": without.get("avg")}
            pair = {key: value for key, value in pair.items() if value is not None}
            if pair and source:
                pair["source"] = source
            if pair:
                seasons.setdefault(entry["season"], {"season": entry["season"]})[row["market"]] = pair
    return list(seasons.values())


def _season_splits(rotation: dict[str, Any]) -> list[dict[str, Any]]:
    """The backend's rotation split for each season, trimmed to what the text states: starts, games and games
    played, and minutes per game played, per side; insufficiency; and the without games with no stored
    rotation, only when there are some."""

    splits = []
    for entry in rotation["by_season"]:
        split: dict[str, Any] = {"season": entry["season"]}
        for side in ("without", "with"):
            split[side] = {
                key: entry[side][key] for key in ("games", "played", "starts", "minutes_per_game_played")
            }
        split["insufficient"] = entry["insufficient"]
        if entry.get("missing_games"):
            split["missing_games"] = entry["missing_games"]
        splits.append(split)
    return splits


def _season_replacement(entry: dict[str, Any]) -> dict[str, Any]:
    """`_replacement`, per season: a teammate started in his place in a season in which he started more than
    half of the games he played and the teammate started more of the games without him than of those with him
    (the backend qualifies a replacement on both seasons pooled)."""

    own = entry.get("rotation_starts")
    regular = {s["season"] for s in (own or {}).get("by_season") or [] if s["starts"] * 2 > s["games"]}
    if not regular:
        return {}
    keys = ("season", "starts_without", "games_without", "starts_with", "games_with")
    starters = [
        {
            "name": r["name"],
            "seasons": [
                {key: s[key] for key in keys}
                for s in r["by_season"]
                if s["season"] in regular
                and _rate(s["starts_without"], s["games_without"]) > _rate(s["starts_with"], s["games_with"])
            ],
        }
        for r in entry.get("replacement_starters") or []
    ]
    return {
        "rotation_starts": [
            {"season": s["season"], "starts": s["starts"], "games": s["games"]} for s in own["by_season"]
        ],
        "replacement_starters": [r for r in starters if r["seasons"]],
    }


def _rate(starts: int, games: int) -> float:
    return starts / games if games else 0.0


def _spot_count(summary: dict[str, Any]) -> int:
    return sum(len(t["markets"]) for t in summary.get("flagged_teammates") or [])


def _replacement(entry: dict[str, Any]) -> dict[str, Any]:
    """Who started in the injured player's place, only when he started more than half of the games he played
    (the backend's `rotation_starts` over his with games); otherwise nothing is claimed and nothing is kept."""

    own = entry.get("rotation_starts")
    if not own or own["starts"] * 2 <= own["games"]:
        return {}
    keys = ("name", "starts_without", "games_without", "starts_with", "games_with")
    return {
        "rotation_starts": {"starts": own["starts"], "games": own["games"]},
        "replacement_starters": [
            {key: r[key] for key in keys} for r in entry.get("replacement_starters") or []
        ],
    }


def _label_games(slate: dict[str, Any] | None) -> dict[str, str]:
    return {str(g["game_id"]): game_label(g) for g in (slate or {}).get("games") or []}


def _group(body: dict[str, Any], labels: dict[str, str], date: str) -> list[dict[str, Any]]:
    """The scenarios grouped by game id, then labelled: by the Slate, else by the injured players' teams."""

    games: dict[str, dict[str, Any]] = {}
    teams: dict[str, set[str]] = {}
    for entry in body.get("scenarios") or []:
        injured = entry["injured"]
        key = str(injured["game_id"])
        game = games.setdefault(
            key, {"game": None, "date": date, "flagged_spots": 0, "spots": [], "scenarios": []}
        )
        teams.setdefault(key, set()).add(injured["team"])
        summary, spots = _scenario(entry)
        game["scenarios"].append(summary)
        game["spots"] += spots
        game["flagged_spots"] += len(spots) + _spot_count(summary)
    for key, game in games.items():
        game["game"] = labels.get(key) or f"{' / '.join(sorted(teams[key]))} game"
    # Games with flagged spots lead; the Slate's order (the backend's) holds within each group.
    return sorted(games.values(), key=lambda g: g["flagged_spots"] == 0)


def _unavailable(date: str, error: APIError) -> ToolOutput:
    limit = (
        f"Injury Scenarios are unavailable ({error.code}); say so, and do not infer that no one is injured "
        "or that no teammate's role changes."
    )
    data = {"date": date, "games": [], "unavailable": error.code, "limits": [limit]}
    return ToolOutput(
        data, [f"{date} Injury Scenarios: unavailable.", *limit_lines([limit])], unavailable="all"
    )


async def run(
    api: StatsPlusAPI, date: str, game: str | None, player: str | None, teammate: str | None = None
) -> ToolOutput:
    slate: dict[str, Any] | None = None
    unnamed = False
    game_id = game_name = None
    if game:
        slate = await api.slate(date)
        match = resolve_game(game, slate.get("games") or [])
        if match.game is None:
            return _no_such_game(game, date, slate, match.candidates)
        game_id, game_name = str(match.game["game_id"]), game_label(match.game)
    else:
        try:
            slate = await api.slate(date)
        except APIError:
            unnamed = True
    asked = None
    if player:
        resolved = await _resolve_player(api, date, player)
        if isinstance(resolved, ToolOutput):
            return resolved
        player, asked = resolved
    try:
        if per_game := _slate_games(slate, date) if not (game_id or asked or teammate) else None:
            body = await _per_game(api, date, per_game)
        else:
            body = await _scenarios(api, date, game_id, asked, teammate)
    except APIError as error:
        if error.code not in UNAVAILABLE_CODES:
            raise
        return _unavailable(date, error)
    if isinstance(body, ToolOutput):
        return body

    day = body.get("date") or date
    if teammate:
        # The other team's injured players come back with nothing of his: they are not his scenarios.
        body = {**body, "scenarios": [s for s in body.get("scenarios") or [] if _mentions(s)]}
    groups = _group(body, _label_games(slate), day)
    flagged = sum(g["flagged_spots"] for g in groups)
    scenarios = sum(len(g["scenarios"]) for g in groups)

    seasonal = any("seasons" in entry["injured"] for entry in body.get("scenarios") or [])
    # One named player or teammate gets every row's figures; a game or a Slate leads with what is flagged.
    detail = bool(player or teammate)
    slate_wide = not (detail or game)

    def answer(budget: int, cut: Cut, short: tuple[str, ...]) -> ToolOutput:
        games, omitted, trimmed = _fit(groups, budget, cut, slate_wide, short)
        limits = list(RULES)
        if seasonal:
            limits.append(SEASON_RULE)
        if _ours(body) and not (slate_wide and seasonal):
            limits.append(STATSPLUS_RULE)
        if _has_rotation(body) and not (slate_wide and seasonal):
            limits.append(SEASON_ROTATION_RULE if seasonal else ROTATION_RULE)
        if skipped := body.get("g_league_skipped"):
            limits.append(
                f"{counted(skipped, 'G League or two-way assignment')} on the report "
                f"{'opens' if skipped == 1 else 'open'} no scenario; call again with `player=` to see one."
            )
        if unnamed:
            limits.append("The Slate could not be read, so games are named by the injured players' teams.")
        if cut is not FULL and any(sc.get("named_rows") for g in groups for sc in g["scenarios"]):
            rows = "Rows that are not flagged are left out" if "by_player" in short else cut[1]
            limits.append(f"{rows}; call again with `player=` for their figures.")
        if slate_wide and seasonal:
            limits.append(
                "A whole-Slate answer gives each flagged spot its flag season only; call again with `game=` for "
                "the other season, how many teammates were compared, their rotation, a Questionable or Doubtful "
                "player's plays branch, who started in his place, minutes jumps and which rows are not flagged."
            )
            if short:
                limits.append(
                    f"This Slate has too many flagged spots to show every figure, so {SHORT_WORDS[short]}; call again with `game=` for the averages and the record against today's line."
                )
            if any(NO_LINE in m["limits"] for g in games for _, _, m in _full_spots(g)):
                limits.append(f"'{SHORT_NO_LINE}' means {NO_LINE}.")
        if trimmed:
            limits.append(
                f"{trimmed} is too large to show every player or flagged spot; the ones left out are named in the "
                "answer, so call again with `player=` for them."
            )
        if omitted:
            limits.append(
                f"{len(omitted)} of {len(groups)} games are left out to keep the result within its size limit; "
                "call again with `game=` or `player=` for them."
            )
        present = {
            code
            for entry in body.get("scenarios") or []
            for branch in entry.get("branches") or []
            for row in branch["rows"]
            for code in _row_limits(row)
            if code in BLOCKING or code == "on_off_stale"
        }
        # A whole-Slate or game answer reads cached splits only; asking for one injured
        # player fetches his (crf04/statsplus#267).
        not_fetched = sorted(
            {
                entry["injured"]["player"]
                for entry in body.get("scenarios") or []
                for branch in entry.get("branches") or []
                for row in branch["rows"]
                if "on_off_not_warmed" in _row_limits(row)
            }
        )
        for code in ROW_LIMIT_WORDS:
            if code in present:
                limits.append(
                    f"Some rows: {_words(ROW_LIMIT_WORDS, code)}"
                    + (
                        f"; call again with `player=` for {', '.join(not_fetched)} to fetch it"
                        if code == "on_off_not_warmed"
                        else ""
                    )
                    + "."
                )
        if not groups:
            limits.append(
                f"No Injury Scenario for {day}"
                + (f" and {game_name}" if game_name else "")
                + (f" and {player}" if player else "")
                + (f" and teammate {teammate}" if teammate else "")
                + ": nobody matching is listed Questionable, Doubtful or Out, or no report is stored yet"
                + ". That does not mean no one is hurt."
            )
        data: dict[str, Any] = {
            "date": day,
            "game": game_name,
            "player": player,
            "teammate": teammate,
            "players": scenarios,
            "flagged_spots": flagged,
            "games": [_public(g) for g in games],
            "omitted": omitted,
            "limits": limits,
        }
        if not omitted:
            del data["omitted"]
        data = {key: value for key, value in data.items() if value is not None}
        return read_from(body, ToolOutput(data, _lines(data, games) + limit_lines(limits), reading=READING))

    def fitted(cut: Cut, short: tuple[str, ...] = ()) -> ToolOutput:
        # The fit counts whole games; the notices and limits it adds are counted here, by fitting again with
        # less room until the whole answer is within the budget.
        output = answer(BUDGET, cut, short)
        room = BUDGET
        while (over := _built(output) - BUDGET) > 0 and room > 0:
            room -= over
            output = answer(room, cut, short)
        return output

    if slate_wide and seasonal:
        # A backend that sent some players without seasons has rows the last step has no line for.
        whole = all("seasons" in sc or not sc["branches"] for g in groups for sc in g["scenarios"])
        for short in ((), *(step for step in SHORT_WORDS if whole or "by_player" not in step)):
            output = fitted(SIZE_CUTS[-1], short)
            text = "\n".join([output.reading or "", *output.lines])
            if len(text) <= INLINE and _shown(output) == (flagged, scenarios, len(groups)):
                break
        return output
    # The answer that shows the most; on a tie the first, which names the most rows.
    return max((fitted(cut) for cut in ((FULL,) if detail else ()) + SIZE_CUTS), key=_shown)


def _slate_games(slate: dict[str, Any] | None, date: str) -> list[str]:
    """The game ids a whole-Slate answer reads one by one: the Slate's own games when it is `date`'s; none
    (one slate-wide read) when the Slate could not be read, is another day's or has no games."""

    if not slate or slate.get("slate_date") != date:
        return []
    return [str(g["game_id"]) for g in slate.get("games") or []]


async def _per_game(api: StatsPlusAPI, date: str, game_ids: list[str]) -> dict[str, Any]:
    """The slate-wide body, read per game. The backend lists a Slate's scenarios game by game in tip order
    (then game id), the order `/games/slate` gives its games, and filters `game_id` before anything else, so
    the games' scenarios in Slate order, with their G League skips summed, are the slate-wide answer."""

    gate = asyncio.Semaphore(GAMES_AT_ONCE)

    async def one(game_id: str) -> dict[str, Any]:
        async with gate:
            return await api.injury_scenarios(date, game_id)

    bodies = await asyncio.gather(*(one(game_id) for game_id in game_ids), return_exceptions=True)
    for body in bodies:
        if isinstance(body, BaseException):
            raise body
    merged: dict[str, Any] = {"date": bodies[0].get("date", date)}
    if any("g_league_skipped" in body for body in bodies):
        merged["g_league_skipped"] = sum(body.get("g_league_skipped") or 0 for body in bodies)
    merged["scenarios"] = [
        entry
        for game_id, body in zip(game_ids, bodies, strict=True)
        for entry in body.get("scenarios") or []
        if str(entry["injured"]["game_id"]) == game_id
    ]
    return merged


async def _scenarios(
    api: StatsPlusAPI, date: str, game_id: str | None, asked: str | None, teammate: str | None
) -> dict[str, Any] | ToolOutput:
    """The backend's scenarios, or the answer to give when it refuses `teammate`. A name two roster players
    share comes back with both; 'Name (TEAM)' picks one of them, asked for again by his id."""

    try:
        return await api.injury_scenarios(date, game_id, asked, teammate and split_team_suffix(teammate)[0])
    except APIError as error:
        if not (teammate and error.status == 400 and "teammate" in (error.details.get("parameters") or [])):
            raise
        candidates = error.details.get("candidates")
        if not candidates:
            return _no_such_teammate(date, teammate)
        found = resolve_player(
            teammate, [Candidate(c["name"], c.get("team"), c["player_id"]) for c in candidates]
        )
        if found.player is not None:
            return await api.injury_scenarios(date, game_id, asked, str(found.player.key))
        match = namesake_choice(candidates)
        return ToolOutput(
            {"needs_choice": match.needs_choice, "reason": match.reason}, needs_choice_lines(teammate, match)
        )


def _mentions(entry: dict[str, Any]) -> bool:
    """Whether a scenario the backend narrowed to one teammate says anything of him: his rows, his minutes
    jump, or his start in the injured player's place when that is claimed."""

    seasonal = "seasons" in entry["injured"]
    replacement = (_season_replacement(entry) if seasonal else _replacement(entry)).get(
        "replacement_starters"
    )
    return bool(
        any(b["rows"] for b in entry.get("branches") or []) or entry.get("minutes_jumps") or replacement
    )


def _has_rotation(body: dict[str, Any]) -> bool:
    return any(
        any(key in entry for key in ("rotation_starts", "minutes_jumps"))
        or any("rotation" in row for branch in entry.get("branches") or [] for row in branch["rows"])
        for entry in body.get("scenarios") or []
    )


def _no_such_teammate(date: str, teammate: str) -> ToolOutput:
    limit = (
        f'No player named "{teammate}" is on the team of a player listed Questionable, Doubtful or Out on {date}. '
        "`teammate` takes his full name; call again without it to see every teammate."
    )
    data = {"date": date, "teammate_not_found": teammate, "limits": [limit]}
    return ToolOutput(data, [f"{date} Injury Scenarios: no teammate {teammate}.", *limit_lines([limit])])


def _no_such_game(game: str, date: str, slate: dict[str, Any], candidates: list[str]) -> ToolOutput:
    day = slate.get("slate_date") or date
    data = {"game": game, "date": day, "game_candidates": candidates}
    if not (slate.get("games") or []):
        lines = [f"No games on the {day} Slate; ask the user which date they mean."]
    else:
        lines = [
            f'"{game}" does not name exactly one game on the {day} Slate. Games: '
            + ", ".join(candidates)
            + "."
        ]
    return read_from(slate, ToolOutput(data, lines))


# What an answer shows of its rows that are not flagged, the most first: the reasons whose rows it names (the
# rest are in the tallies), and the limit that says so.
Cut = tuple[tuple[str, ...], str]
SIZE_CUTS: tuple[Cut, ...] = (
    (tuple(UNFLAGGED_WORDS), "Rows that are not flagged are named without figures"),
    (
        ("unflagged_rows",),
        "Rows that are not flagged are named without figures, and rows with an insufficient sample or without "
        "complete on/off evidence are counts only",
    ),
    ((), "Rows that are not flagged are counts only"),
)
# How a whole Slate over INLINE is shortened, the least first, and the words that say so: the flagged spots it
# gives by their two shifts alone, then a teammate's increases and declines on one line too, then the spots under
# the listed player they belong to and one line a team for the players with none.
SHORT_WORDS = {
    ("down",): "its declines give only the two shifts",
    ("up", "down"): "its flagged spots give only the two shifts",
    (
        "up",
        "down",
        "together",
    ): "its flagged spots give only the two shifts, a teammate's increases and declines on one line",
    (
        "up",
        "down",
        "together",
        "by_player",
    ): "its flagged spots give only the two shifts, under the listed player, and the other rows and a "
    "listed player's games in a season none of his spots is flagged on are left out",
}
# Every row with its figures: what one named player or teammate gets while it fits.
FULL: Cut = (tuple(UNFLAGGED_WORDS), "")


def _shown(output: ToolOutput) -> tuple[int, int, int]:
    """How many flagged spots, listed players and games an answer shows."""

    games = output.data["games"]
    return sum(g["flagged_spots"] for g in games), sum(len(g["scenarios"]) for g in games), len(games)


def _view(game: dict[str, Any], cut: Cut, slate: bool, short: tuple[str, ...]) -> dict[str, Any]:
    """The game as returned under `cut`. In a whole-Slate answer (`slate`) a per-season scenario keeps one
    line per flagged spot; its rotation, context and other season are in the `game` answer."""

    named, _ = cut
    dropped = ("named_rows",) if cut is FULL else ("named_rows", "other_rows", "other_teammates")
    words = [] if cut is FULL else [UNFLAGGED_WORDS[key] for key in named]
    scenarios = []
    for sc in game["scenarios"]:
        view = {k: v for k, v in sc.items() if k not in dropped}
        if rows := [group for group in sc.get("named_rows") or [] if group["why"] in words]:
            view["named_rows"] = rows
        if slate and "seasons" in sc:
            view = {k: v for k, v in view.items() if k not in SLATE_DROPS} | {"one_line": True}
        scenarios.append(view)
    shared = _shared_report(scenarios) if all(sc.get("one_line") for sc in scenarios) else {}
    if "by_player" in short:
        # The players with no flagged spot last, a team's together, as they share a line.
        scenarios.sort(key=lambda sc: (True, sc["team"]) if _is_quiet(sc) else (False, ""))
    return {**game, **shared, "scenarios": scenarios, "short": short}


def _shared_report(scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    """The report time and limits every one of a game's players shares, taken off the players."""

    shared: dict[str, Any] = {}
    time = scenarios[0]["report_time"]
    if time and all(sc["report_time"] == time for sc in scenarios):
        shared["report_time"] = time
        for sc in scenarios:
            del sc["report_time"]
    limits = [text for text in scenarios[0]["limits"] if all(text in sc["limits"] for sc in scenarios)]
    if limits:
        shared["limits"] = limits
        for sc in scenarios:
            sc["limits"] = [text for text in sc["limits"] if text not in limits]
    return shared


def _built(output: ToolOutput) -> int:
    """The answer's size as the tool builds it: its Reading line and text, and its structured data."""

    return len("\n".join([output.reading or "", *output.lines])) + len(json.dumps(output.data))


def _size(game: dict[str, Any]) -> int:
    return len("\n".join(_game_lines(game))) + len(json.dumps(_public(game)))


# What a per-season scenario states in its text only.
TEXT_ONLY = (
    "named_rows",
    "other_teammates",
    "rotation_starts",
    "replacement_starters",
    "minutes_jumps",
    "one_line",
)
SLATE_DROPS = ("rotation_starts", "replacement_starters", "minutes_jumps")


def _public(game: dict[str, Any]) -> dict[str, Any]:
    """The game as structured data. A per-season scenario's samples, rotation and context are in its text only,
    as get_board's tables are, so one game fits the result cap: its structured part names each flagged
    teammate's markets and the season each was flagged on. A whole-Slate answer names them in one list, in
    its text's order, or at its shortest under each listed player."""

    public = {**game, "scenarios": [_public_scenario(sc) for sc in game["scenarios"]]}
    if "by_player" in public.pop("short", ()):
        # As the text: under each player his flagged spots, one entry a line, and the seasons his line gives.
        del public["spots"]
        lines = _one_line_groups(game)
        for sc, listed in zip(game["scenarios"], public["scenarios"], strict=True):
            listed.pop("tally", None)
            listed["seasons"] = _spot_seasons(sc)
            if _is_quiet(sc):
                continue
            listed["spots"] = [
                {
                    "teammate": spots[0][1]["teammate"],
                    "markets": [m["market"] for _, _, m in spots],
                    "flag_season": spots[0][2]["flag_season"],
                }
                for spots in lines
                if spots[0][0] is sc
            ]
    elif one_line := _one_line_order(game):
        public["spots"] = [
            {
                "teammate": t["teammate"],
                "injured": sc["player"],
                "market": m["market"],
                "flag_season": m["flag_season"],
            }
            for sc, t, m in one_line
        ]
    return public


def _public_scenario(sc: dict[str, Any]) -> dict[str, Any]:
    if "seasons" not in sc:
        return sc
    public = {k: v for k, v in sc.items() if k not in TEXT_ONLY}
    if sc.get("one_line"):
        public.pop("flagged_teammates", None)
        public.pop("branches")
        public.pop("teammates", None)
        if "tally" in public:
            public["tally"] = _short_tally(public["tally"])
    elif "flagged_teammates" in sc:
        public["flagged_teammates"] = [
            {
                "teammate": t["teammate"],
                "markets": [{"market": m["market"], "flag_season": m["flag_season"]} for m in t["markets"]],
            }
            for t in sc["flagged_teammates"]
        ]
    return public


def _short_tally(tally: dict[str, int]) -> dict[str, int]:
    """The rows and the flagged ones, then only the reasons that have rows."""

    return {k: n for k, n in tally.items() if n or k in ("scored_rows", "flagged_rows")}


def _spot_seasons(sc: dict[str, Any]) -> list[dict[str, Any]]:
    """The listed player's games in the Slate season, and in another when a spot of his is flagged on it."""

    flagged = {m["flag_season"] for t in sc.get("flagged_teammates") or [] for m in t["markets"]}
    return [e for i, e in enumerate(sc.get("seasons") or []) if i == 0 or e["season"] in flagged]


# Room kept back for the left-out lines and the limits when a game is trimmed to whole players.
TRIM_RESERVE = 3_000


def _fit(
    groups: list[dict[str, Any]], budget: int, cut: Cut, slate: bool, short: tuple[str, ...]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Whole games, flagged first, until the next would pass the budget; the rest are named, not rendered.

    The first game is always answered: if it is over budget it keeps whole players in order, and a single
    player over budget keeps only the flagged spots that fit. Everything left out is named, so the result
    always stays under the cap. Returns the games, the omitted games and the game trimmed.
    """

    shown: list[dict[str, Any]] = []
    used = 0
    trimmed = ""
    for index, group in enumerate(groups):
        view = _view(group, cut, slate, short)
        if not shown and _size(view) > budget:
            view = _trim(view, budget - TRIM_RESERVE)
            trimmed = group["game"]
        if shown and used + _size(view) > budget:
            omitted = [
                {"game": g["game"], "flagged_spots": g["flagged_spots"], "players": len(g["scenarios"])}
                for g in groups[index:]
            ]
            return shown, omitted, trimmed
        used += _size(view)
        shown.append(view)
    return shown, [], trimmed


def _assemble(
    game: dict[str, Any],
    scenarios: list[dict[str, Any]],
    spots: list[dict[str, Any]],
    left_out: list[dict[str, Any]],
) -> dict[str, Any]:
    flagged = len(spots) + sum(_spot_count(sc) for sc in scenarios)
    view = {**game, "scenarios": scenarios, "spots": spots, "flagged_spots": flagged}
    if left_out:
        view["left_out_players"] = left_out
    return view


def _trim(game: dict[str, Any], room: int) -> dict[str, Any]:
    """The game's players in order while they fit `room`, then the rest named as left out.

    A first player who alone does not fit keeps the flagged spots that do, with the count of the others.
    """

    scenarios = game["scenarios"]
    spots = [
        [s for s in game["spots"] if s["injured"] == sc["player"] and s["status"] == sc["status"]]
        for sc in scenarios
    ]
    kept: list[dict[str, Any]] = []
    kept_spots: list[dict[str, Any]] = []
    for index, scenario in enumerate(scenarios):
        if _size(_assemble(game, [*kept, scenario], [*kept_spots, *spots[index]], [])) <= room:
            kept.append(scenario)
            kept_spots += spots[index]
            continue
        if not kept:
            kept, kept_spots = _cut(game, scenario, spots[index], room)
        break
    left = [
        {"player": sc["player"], "status": sc["status"], "flagged_spots": len(spots[i]) + _spot_count(sc)}
        for i, sc in enumerate(scenarios)
        if i >= len(kept)
    ]
    return _assemble(game, kept, kept_spots, left)


def _cut(
    game: dict[str, Any], scenario: dict[str, Any], spots: list[dict[str, Any]], room: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A first player who alone does not fit `room`: the flagged spots that do (whole teammates when they are
    grouped by teammate), with the count of the others."""

    if "flagged_teammates" in scenario:
        teammates = scenario["flagged_teammates"]
        fit = len(teammates)
        while (
            fit
            and _size(_assemble(game, [{**scenario, "flagged_teammates": teammates[:fit]}], [], [])) > room
        ):
            fit -= 1
        shown = {**scenario, "flagged_teammates": teammates[:fit]}
        return [{**shown, "spots_left_out": _spot_count(scenario) - _spot_count(shown)}], []
    fit = len(spots)
    while fit and _size(_assemble(game, [scenario], spots[:fit], [])) > room:
        fit -= 1
    return [{**scenario, "spots_left_out": len(spots) - fit}], spots[:fit]


def _game_lines(game: dict[str, Any]) -> list[str]:
    head = f"{game['game']}, {game['date']}: {counted(game['flagged_spots'], 'flagged spot')}"
    ups = [m["seasons"][0]["shift"]["full_game"] > 0 for _, _, m in _season_spots(game)]
    if ups:
        head += f" ({sum(ups)} up, {len(ups) - sum(ups)} down)"
    report = [f"report time {game['report_time']} for every player below"] if "report_time" in game else []
    lines = ["; ".join([head, *report, *game.get("limits", [])]) + "."]
    shared = _team_notes(game)
    lines += [f"Every {team} spot below: {'; '.join(notes)}." for team, notes in shared.items() if notes]
    lines += [_spot_line(s) for s in game["spots"]]
    if "by_player" in game["short"]:
        return lines + _player_blocks(game, shared) + _left_out_lines(game)
    lines += [line for _, line in _one_line_spots(game, shared)]
    for scenario in game["scenarios"]:
        lines.append(_scenario_line(scenario))
        if "seasons" not in scenario:
            lines += _rotation_lines(scenario)
            lines += [_row_line(r) for r in scenario.get("other_rows") or []]
        elif not scenario.get("one_line"):
            lines += _season_lines(scenario)
        lines += _named_lines(scenario)
    return lines + _left_out_lines(game)


def _left_out_lines(game: dict[str, Any]) -> list[str]:
    return [
        f"Left out for size: {left['player']} ({left['status']}), "
        f"{counted(left['flagged_spots'], 'flagged spot')}; call get_injury_scenarios again with "
        "player= for him."
        for left in game.get("left_out_players", [])
    ]


def _is_quiet(sc: dict[str, Any]) -> bool:
    """A listed player with no flagged spot, and no limit or report time of his own to state."""

    if sc["limits"] or "report_time" in sc or not (sc["branches"] and sc.get("seasons")):
        return False
    return not sc["tally"]["flagged_rows"]


def _player_blocks(game: dict[str, Any], shared: dict[str, list[str]]) -> list[str]:
    """A whole Slate's game at its shortest: each listed player with his flagged spots under him, then the
    players with none, one line a team."""

    spots = _one_line_spots(game, shared)
    lines: list[str] = []
    quiet: dict[tuple[str, str], list[str]] = {}
    for sc in game["scenarios"]:
        if not _is_quiet(sc):
            missed = [
                f"missed {e['missed']}, played {e['played']} in {e['season']}" for e in _spot_seasons(sc)
            ]
            report = f", report time {sc['report_time'] or 'not given'}" if "report_time" in sc else ""
            parts = [*missed, *([] if sc["branches"] else ["no branches"]), *sc["limits"]]
            if left := sc.get("spots_left_out"):
                parts.append(
                    f"{counted(left, 'flagged spot')} left out for size; call again with player= for them"
                )
            lines.append(f"{sc['player']} ({sc['team']}, {sc['status']}{report}): {'; '.join(parts)}.")
            lines += [line for owner, line in spots if owner is sc]
            continue
        now = sc["seasons"][0]
        quiet.setdefault((sc["team"], now["season"]), []).append(
            f"{sc['player']} ({sc['status']}, missed {now['missed']}, played {now['played']})"
        )
    return lines + [
        f"No flagged spots, {team}, {season}: {'; '.join(players)}."
        for (team, season), players in quiet.items()
    ]


def _season_spots(game: dict[str, Any]) -> list[Spot]:
    """Each per-season flagged spot as its scenario, its teammate and its market."""

    return [
        (sc, t, m)
        for sc in game["scenarios"]
        for t in sc.get("flagged_teammates") or []
        for m in t["markets"]
    ]


Spot = tuple[dict[str, Any], dict[str, Any], dict[str, Any]]


def _one_line_groups(game: dict[str, Any]) -> list[list[Spot]]:
    """A whole-Slate answer's flagged spots in one game, increases first, then the larger sample: a teammate's
    markets that moved the same way on the same games and minutes together. At its shortest his increases and
    declines are together too, increases first, and the lines follow the listed players' order."""

    order = {id(sc): i for i, sc in enumerate(game["scenarios"]) if "by_player" in game["short"]}
    groups: dict[tuple[Any, ...], list[Spot]] = {}
    for spot in _season_spots(game):
        sc, t, m = spot
        if not sc.get("one_line"):
            continue
        sample = m["seasons"][0]
        key = (
            id(t),
            "together" in game["short"] or _way(m),
            sample["without"]["games"],
            sample["with_him"]["games"],
            sample["off_floor"]["off_floor_minutes"],
            sample["with_him"]["on_floor_minutes"],
            m["flag_season"],
        )
        groups.setdefault(key, []).append(spot)
    return sorted(groups.values(), key=lambda spots: (order.get(id(spots[0][0]), 0), _spot_rank(spots[0])))


def _full_spots(game: dict[str, Any]) -> list[Spot]:
    """The flagged spots whose every figure a whole-Slate answer gives."""

    return [spot for spot in _season_spots(game) if _way(spot[2]) not in game["short"]]


def _way(m: dict[str, Any]) -> str:
    return "up" if m["seasons"][0]["shift"]["full_game"] > 0 else "down"


def _spot_rank(spot: Spot) -> tuple[bool, int]:
    sample = spot[2]["seasons"][0]
    return sample["shift"]["full_game"] < 0, -sample["without"]["games"]


def _one_line_order(game: dict[str, Any]) -> list[Spot]:
    return [spot for spots in _one_line_groups(game) for spot in spots]


def _notes(spots: list[Spot]) -> list[str]:
    """What the figures of one whole-Slate line leave out or limit: the limits all its markets share and the
    games missing from the on/off split."""

    _, t, first = spots[0]
    notes = [
        text for text in first["limits"] if text != NO_LINE and all(text in m["limits"] for _, _, m in spots)
    ]
    if missing := t.get("on_off_games_missing"):
        notes.append(f"on/off split missing {' and '.join(missing)}")
    return notes


def _team_notes(game: dict[str, Any]) -> dict[str, list[str]]:
    """By team, the notes every one of its whole-Slate lines carries, when it has more than one."""

    teams: dict[str, list[list[str]]] = {}
    for spots in _one_line_groups(game):
        teams.setdefault(spots[0][0]["team"], []).append(_notes(spots))
    return {
        team: [note for note in lines[0] if len(lines) > 1 and all(note in notes for notes in lines)]
        for team, lines in teams.items()
    }


def _one_line_spots(game: dict[str, Any], shared: dict[str, list[str]]) -> list[tuple[dict[str, Any], str]]:
    """Each whole-Slate line with the scenario it belongs to; under his own heading a line leaves his name and
    the direction, which each shift's sign gives, to the heading."""

    lines = []
    for spots in _one_line_groups(game):
        sc, t, m = spots[0]
        sample = m["seasons"][0]
        wo, w, off = sample["without"], sample["with_him"], sample["off_floor"]
        ways = " and ".join(dict.fromkeys(_way(m) for _, _, m in spots))
        about = f" {_condition({**sc, 'injured': sc['player']})}, {ways} on"
        head = (
            f"{t['teammate']}{',' if 'by_player' in game['short'] else about} "
            f"{m['flag_season']}, {wo['games']} vs {w['games']} games, "
            f"{off['off_floor_minutes']} vs {w['on_floor_minutes']} min"
        )
        notes = _notes(spots)
        parts = [_short_market(m, notes, figures=_way(m) not in game["short"]) for _, _, m in spots]
        parts += [note for note in notes if note not in shared[sc["team"]]]
        if "pair_window" in t:
            window = t["pair_window"]
            parts.append(f"since {window['from']} ({window['excluded_games']} out)")
        lines.append((sc, f"- {head}: " + "; ".join(parts) + "."))
    return lines


# How a whole-Slate line reads, said once above the games.
SPOT_LEGEND = (
    "Each spot line: the teammate, the listed player and their team, the way his stats moved and the season it was flagged on, "
    "then figures without the listed player vs with him: games, minutes (off-floor vs on-floor), and per market "
    "the average and the per-36 rate, each with its shift. 'PTS +20% / +15%' is the two shifts alone, average "
    "then per 36."
)
PLAYER_LEGEND = (
    "Each listed player's flagged spots, if he has any, follow his line, one line per teammate on his own team: the season it was "
    "flagged on, then figures without the listed player vs with him: games and minutes (off-floor vs on-floor), "
    "and per market two shifts, 'PTS +20% / +15%': the average, then the per-36 rate."
)
WINDOW_LEGEND = (
    " 'since 2026-02-10 (45 out)' means only games from that date count, and 45 other games of his for the team, "
    "when the two were not teammates, are left out."
)


def _short_market(m: dict[str, Any], notes: list[str], *, figures: bool) -> str:
    """One market of a whole-Slate line, whose games, minutes and shared `notes` the line states itself."""

    sample = m["seasons"][0]
    wo, w, off, shift = sample["without"], sample["with_him"], sample["off_floor"], sample["shift"]
    limits = [text for text in m["limits"] if text != NO_LINE and text not in notes]
    if not figures:
        return ", ".join(
            [f"{m['market']} {_pct(shift['full_game'])} / {_pct(shift['on_off_per36'])}", *limits]
        )
    parts = [
        f"{m['market']} avg {_avg(wo['avg'])} vs {_avg(w['avg'])} ({_pct(shift['full_game'])})",
        f"per 36 {_avg(off['per36'])} vs {_avg(w['per36'])} ({_pct(shift['on_off_per36'])})",
    ]
    if "line" in m:
        beat = sample["line"]
        parts.append(
            f"beat {_num(m['line']['value'])} ({m['line']['source']}) in {beat['beat']} of {beat['of']}"
        )
    else:
        parts.append(SHORT_NO_LINE)
    return ", ".join(parts + limits)


def _flag_word(m: dict[str, Any]) -> str:
    return f"flagged {_way(m)}"


def _named_lines(s: dict[str, Any]) -> list[str]:
    """A size-cut scenario's unflagged rows by name, one line per reason."""

    return [
        f"With {s['player']} out, {group['why']}: "
        + "; ".join(f"{', '.join(r['teammates'])}: {', '.join(r['markets'])}" for r in group["rows"])
        + "."
        for group in s.get("named_rows") or []
    ]


def _lines(d: dict[str, Any], games: list[dict[str, Any]]) -> list[str]:
    scope = "".join(f" for {d[key]}" for key in ("game", "player") if key in d)
    scope += f" for teammate {d['teammate']}" if "teammate" in d else ""
    if not d["games"]:
        return [f"{d['date']} Injury Scenarios{scope}: no scenarios."]
    lines = [
        f"{d['date']} Injury Scenarios{scope}: {d['players']} players listed Questionable, Doubtful or Out, "
        f"{counted(d['flagged_spots'], 'flagged spot')}."
    ]
    if any(_one_line_order(game) for game in games):
        windows = any("pair_window" in t for game in games for _, t, _ in _one_line_order(game))
        legend = PLAYER_LEGEND if any("by_player" in game["short"] for game in games) else SPOT_LEGEND
        lines.append(legend + (WINDOW_LEGEND if windows else ""))
    for game in games:
        lines += _game_lines(game)
    for left in d.get("omitted", []):
        lines.append(
            f"Left out for size: {left['game']}, {counted(left['flagged_spots'], 'flagged spot')}, "
            f"{left['players']} players; call get_injury_scenarios again with game or player for it."
        )
    return lines


def _span(span: str | None) -> str:
    return f" ({span})" if span else ""


def _avg(value: Any) -> str:
    return "n/a" if value is None else _num(value)


def _pct(shift: float | None) -> str:
    """A shift as a percent; the backend sends null when the baseline is zero (with `no_baseline`)."""

    return "no shift (no baseline)" if shift is None else percent_text(shift)


def _row_line(r: dict[str, Any]) -> str:
    """An unflagged scored row, compactly: the same figures as a spot, never dropped for being unflagged."""

    w, wo, off, shift = r["with_him"], r["without"], r["off_floor"], r["shift"]
    parts = [
        f"{r['teammate']} {r['market']}, not flagged: "
        f"avg {_avg(wo['avg'])} in {wo['games']} games without him{_span(wo['season_span'])} vs "
        f"{_avg(w['avg'])} in {w['games']} games with him{_span(w['season_span'])}{_window_text(r)}",
        f"per 36 {_avg(off['per36'])} in {off['off_floor_minutes']} off-floor minutes{_span(off['season_span'])} vs "
        f"{_avg(w['per36'])} in {w['on_floor_minutes']} on-floor minutes{_span(w['on_floor_season_span'])}",
    ]
    parts += _source_parts(r)
    if shift:
        parts.append(f"shifts: full-game {_pct(shift['full_game'])}, on/off {_pct(shift['on_off_per36'])}")
    if r["line"]:
        parts.append(_line_text(r["line"]))
    parts += r["limits"]
    return "; ".join(parts) + "."


def _window_text(r: dict[str, Any]) -> str:
    """The pair window beside the game samples it bounds; nothing when the backend left no game out."""

    return f", {_window_words(r['pair_window'])}" if "pair_window" in r else ""


def _window_words(w: dict[str, Any]) -> str:
    return (
        f"games from {w['from']} only ({counted(w['excluded_games'], 'other ' + w['team'] + ' game')} of his "
        "in these seasons came when the two were not teammates and are left out)"
    )


def _source_parts(r: dict[str, Any]) -> list[str]:
    """The on/off source and its missing games, beside the per-36 numbers; nothing for a PBPStats-only row."""

    if "on_off_source" not in r:
        return []
    parts = [f"on/off from {r['on_off_source']}"]
    if games := r["on_off_games_missing"]:
        parts.append(_missing_text(games, "on/off"))
    return parts


def _missing_text(games: list[str], split: str) -> str:
    return f"{games_are(games)} missing from its {split} split (no StatsPlus play-by-play): {' and '.join(games)}"


def _line_text(line: dict[str, Any]) -> str:
    return (
        f"beat {_num(line['value'])} ({line['source']}) in {line['beat']} of {line['of']} games without him"
    )


def _rotation_text(label: str, rotation: dict[str, Any]) -> str:
    """One rotation split in a line: starts and minutes without vs with, each beside its games, then the
    seasons and the limits (an insufficient sample, stored rotations missing) in the same sentence."""

    wo, w = rotation["without"], rotation["with"]
    note = (
        f" (insufficient: under {MIN_WITHOUT_GAMES} games without him, so not a finding)"
        if rotation["insufficient"]
        else ""
    )
    # A side with no games has no per-game minutes (null), and then there is no change to state.
    left = "no minutes (0 games)" if wo["minutes"] is None else f"{_num(wo['minutes'])} min a game"
    right = "no minutes (0 games)" if w["minutes"] is None else _num(w["minutes"])
    change = rotation["minutes_change"]
    shift = ", no minutes change to state" if change is None else f", {change:+.1f} min"
    text = (
        f"{label}{note}: starts {wo['starts']} in {counted(wo['games'], 'game')} without him vs "
        f"starts {w['starts']} in {counted(w['games'], 'game')} with him; {left} without vs {right} with"
        f"{shift} ({rotation['seasons']})"
    )
    missing = rotation.get("missing_games")
    if missing:
        has = "has" if missing == 1 else "have"
        text += f"; {counted(missing, 'game')} without him {has} no stored rotation"
    return text


def _rotation_lines(s: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    if "rotation_starts" in s:
        own = s["rotation_starts"]
        regular = f"{s['player']} starts {own['starts']} of his {counted(own['games'], 'game')} played"
        played = f"he starts {own['starts']} of his {counted(own['games'], 'game')} played"
        if s["replacement_starters"]:
            lines.append(
                f"Started in his place ({played}), teammates who started more often without him, most "
                "starts without him first:"
            )
            lines += [
                f"- {r['name']}: started {r['starts_without']} of {counted(r['games_without'], 'game')} without "
                f"him vs {r['starts_with']} of {counted(r['games_with'], 'game')} with him"
                for r in s["replacement_starters"]
            ]
        else:
            lines.append(
                f"{regular}; no teammate is listed as starting in his place (none started more often without "
                f"him, or under {MIN_WITHOUT_GAMES} games without him)."
            )
    if s.get("minutes_jumps"):
        lines.append(
            f"Minutes jumps {_condition({'status': s['status'], 'injured': s['player']})}: teammates outside the "
            "15-minute rotation set (no scored markets, never flagged), largest change first:"
        )
        lines += [f"- {_rotation_text(j['name'], j['rotation'])}." for j in s["minutes_jumps"]]
    return lines


def _condition(s: dict[str, Any]) -> str:
    """The absence a line reads under, with the players' team when `s` names one."""

    listed = (
        f"{s['injured']} ({s['team']}, {s['status']})" if "team" in s else f"{s['injured']} ({s['status']})"
    )
    return f"with {listed}" if s["status"] == "Out" else f"if {listed} sits"


def _spot_line(s: dict[str, Any]) -> str:
    w, wo, off, shift, line = s["with_him"], s["without"], s["off_floor"], s["shift"], s["line"]
    parts = [
        f"{s['teammate']} {s['market']}, {_condition(s)}: "
        f"avg {_num(wo['avg'])} in {wo['games']} games without him ({wo['season_span']}) vs "
        f"{_num(w['avg'])} in {w['games']} games with him ({w['season_span']}), {percent_text(shift['full_game'])}"
        f"{_window_text(s)}",
        f"per 36 {_num(off['per36'])} in {off['off_floor_minutes']} off-floor minutes ({off['season_span']}) vs "
        f"{_num(w['per36'])} in {w['on_floor_minutes']} on-floor minutes ({w['on_floor_season_span']}), "
        f"{percent_text(shift['on_off_per36'])}",
        *_source_parts(s),
    ]
    if line:
        parts.append(_line_text(line))
    if "rotation" in s:
        parts.append(
            "no stored rotation game falls in the window"
            if s["rotation"] is None
            else _rotation_text("rotation", s["rotation"])
        )
    if s["context"]:
        parts.append("context " + ", ".join(_context_text(k, v) for k, v in s["context"].items()))
    # The usage split can miss games the scored on/off split does not; a game both miss is stated once.
    named = s.get("on_off_games_missing") or []
    if usage := [g for g in s["context"].get("USG", {}).get("games_missing", []) if g not in named]:
        parts.append(_missing_text(usage, "usage"))
    parts += s["limits"]
    return "; ".join(parts) + "."


def _context_text(market: str, pair: dict[str, Any]) -> str:
    if market == "USG":
        names = (("on_floor", "on floor"), ("off_floor", "off floor"))
        label = f"{pair['source']} usage " if "source" in pair else "usage "
        return label + " vs ".join(f"{_num(pair[k])}% {t}" for k, t in names if k in pair)
    names = (("with_him", "with him"), ("without", "without"))
    return f"{market} " + " vs ".join(f"{_num(pair[k])} {t}" for k, t in names if k in pair)


def _scenario_line(s: dict[str, Any]) -> str:
    head = f"{s['player']} ({s['team']}, {s['status']}"
    if "report_time" in s:
        head += f", report time {s['report_time']}" if s["report_time"] else ", report time not given"
    head += "): "
    if s.get("seasons"):
        head += _missed_text(s) + "; "
    if not s["branches"]:
        return head + "; ".join(["no branches", *s["limits"]]) + "."
    if s["branches"] == ["sits"]:
        branches = "branch sits only"
    else:
        branches = "branches plays and sits (if he plays, a teammate's baseline is his with-him figure)"
    t = s["tally"]
    if s.get("one_line"):
        t = _short_tally(t)
    parts = [
        *([] if s.get("one_line") else [branches, counted(s["teammates"], "rotation teammate")]),
        f"{t['scored_rows']} scored rows: "
        + ", ".join(f"{t[key]} {words}" for key, words in TALLY_WORDS.items() if key in t),
    ]
    if "rotation_starts" in s:
        own = s["rotation_starts"]
        parts.append(
            ", ".join(
                f"he starts {o['starts']} of his {counted(o['games'], 'game')} played in {o['season']}"
                for o in own
            )
            if "seasons" in s
            else f"he starts {own['starts']} of his {counted(own['games'], 'game')} played"
        )
    if s.get("spots_left_out"):
        parts.append(
            f"{counted(s['spots_left_out'], 'flagged spot')} left out for size; call again with player= for them"
        )
    return head + "; ".join(parts + s["limits"]) + "."


def _missed_text(s: dict[str, Any]) -> str:
    """His team's games he missed and played in each season, the Slate season first."""

    texts = []
    for index, entry in enumerate(s["seasons"]):
        games = f" of {s['team']}'s games" if index == 0 else ""
        text = f"missed {entry['missed']} and played {entry['played']}{games} in {entry['season']}"
        if index == 0 and entry["missed"] == 0:
            later = [e["season"] for e in s["seasons"][1:]]
            text += " (he has missed none this season" + (
                f", so every sample without him is from {later[0]})" if later else ")"
            )
        texts.append(text)
    return ", ".join(texts)


def _season_lines(s: dict[str, Any]) -> list[str]:
    """A per-season scenario's lines after its own: each teammate with flagged spots, his facts once and then
    one line per market; who started in his place and the minutes jumps; then the unflagged markets."""

    lines: list[str] = []
    for t in s.get("flagged_teammates") or []:
        lines.append(_teammate_line(t, s))
        lines += [f"- {_market_text(m, _flag_word(m))}." for m in t["markets"]]
    own = s.get("rotation_starts")
    if own is not None and s["replacement_starters"]:
        lines.append(
            "Started in his place, teammates who started more often without him, most starts without him first:"
        )
        lines += [
            f"- {r['name']}: "
            + "; ".join(
                f"{e['season']} started {e['starts_without']} of {counted(e['games_without'], 'game')} without him "
                f"vs {e['starts_with']} of {counted(e['games_with'], 'game')} with him"
                for e in r["seasons"]
            )
            for r in s["replacement_starters"]
        ]
    elif own is not None:
        lines.append(
            "No teammate is listed as starting in his place (none started more often without him, or under "
            f"{MIN_WITHOUT_GAMES} games without him)."
        )
    if s.get("minutes_jumps"):
        lines.append(
            f"Minutes jumps {_condition({'status': s['status'], 'injured': s['player']})}: teammates outside the "
            "15-minute rotation set (no scored markets, never flagged), largest change first:"
        )
        lines += [
            f"- {j['name']}: " + "; ".join(_season_rotation_text(r) for r in j["rotation"]) + "."
            for j in s["minutes_jumps"]
        ]
    for t in s.get("other_teammates") or []:
        parts = [*_source_parts(t), *([_window_words(t["pair_window"])] if "pair_window" in t else [])]
        lines.append(
            f"{t['teammate']}, markets not flagged" + (": " + "; ".join(parts) if parts else "") + "."
        )
        lines += [f"- {_market_text(m, 'not flagged')}." for m in t["markets"]]
    return lines


def _teammate_line(t: dict[str, Any], s: dict[str, Any]) -> str:
    """What is the teammate's, not a market's: his rotation and context per season, on/off source, pair window."""

    parts: list[str] = []
    if "rotation" in t:
        if t["rotation"] is None:
            parts.append("no stored rotation game falls in the window")
        else:
            parts += [_season_rotation_text(r) for r in t["rotation"]]
    parts += [
        f"context {c['season']} " + ", ".join(_context_text(k, v) for k, v in c.items() if k != "season")
        for c in t["context"]
    ]
    parts += _source_parts(t)
    if t.get("usage_games_missing"):
        parts.append(_missing_text(t["usage_games_missing"], "usage"))
    if "pair_window" in t:
        parts.append(_window_words(t["pair_window"]))
    head = (
        f"{t['teammate']}, {_condition({'status': s['status'], 'injured': s['player']})}, "
        f"{counted(len(t['markets']), 'flagged market')}"
    )
    return head + (": " + "; ".join(parts) if parts else "") + "."


def _season_rotation_text(r: dict[str, Any]) -> str:
    """One season's rotation split: starts in the games he missed vs played, each side's games played and
    minutes per game played, then the limits in the same sentence."""

    def side(split: dict[str, Any], him: str) -> str:
        per_game = split["minutes_per_game_played"]
        minutes = "" if per_game is None else f", {_num(per_game)} min a game played"
        return (
            f"starts {split['starts']} in {counted(split['games'], 'game')} {him} (played {split['played']}"
            f"{minutes})"
        )

    note = (
        f" (insufficient: under {MIN_WITHOUT_GAMES} games without him, so not a finding)"
        if r["insufficient"]
        else ""
    )
    text = (
        f"rotation {r['season']}{note}: {side(r['without'], 'without him')} vs {side(r['with'], 'with him')}"
    )
    if missing := r.get("missing_games"):
        has = "has" if missing == 1 else "have"
        text += f", {counted(missing, 'game')} without him {has} no stored rotation"
    return text


def _market_text(m: dict[str, Any], verdict: str) -> str:
    """A market's flag season's sample, its limits, then the other season's sample marked as context."""

    first, *others = m["seasons"]
    line = m.get("line")
    parts = [
        f"{m['market']}, {verdict} on {m['flag_season']}"
        + (f" because {m['fallback']}" if "fallback" in m else "")
        + ": "
        + _sample_text(first, f"{_num(line['value'])} ({line['source']})" if line else None),
        *m["limits"],
    ]
    parts += [f"{o['season']} as context: {_sample_text(o, 'it')}" for o in others]
    return "; ".join(parts)


def _sample_text(s: dict[str, Any], line: str | None) -> str:
    wo, w, off, shift = s["without"], s["with_him"], s["off_floor"], s.get("shift")
    full_game = f", {_pct(shift['full_game'])}" if shift else ""
    on_off = f", {_pct(shift['on_off_per36'])}" if shift else ""
    text = (
        f"avg {_avg(wo['avg'])} in {counted(wo['games'], 'game')} without him vs {_avg(w['avg'])} in "
        f"{counted(w['games'], 'game')} with him{full_game}; per 36 {_avg(off['per36'])} in "
        f"{off['off_floor_minutes']} off-floor minutes vs {_avg(w['per36'])} in {w['on_floor_minutes']} on-floor "
        f"minutes{on_off}"
    )
    if "line" in s:
        text += f"; beat {line} in {s['line']['beat']} of {s['line']['of']} games without him"
    return "; ".join([text, *s.get("limits", [])])


async def _resolve_player(api: StatsPlusAPI, date: str, query: str) -> tuple[str, str] | ToolOutput:
    """The listed player the query names, as (display name, what the backend is sent), or the answer to give.

    Resolved against the day's report, restricted to the statuses that get a scenario, with the other tools'
    resolver: a partial name resolves, namesakes come back as `needs_choice`. The backend is sent the player's
    id when the report carries one, else his full name as the report spells it.
    """

    try:
        listing = await api.injuries(date)
    except APIError as error:
        if error.code not in UNAVAILABLE_CODES:
            raise
        return _unavailable(date, error)
    candidates = [
        Candidate(
            e["player"], e.get("team"), e["player_id"] if e.get("player_id") is not None else e["player"]
        )
        for e in listing.get("injuries") or []
        if e.get("status") in SCENARIO_STATUSES
    ]
    found = resolve_player(query, candidates)
    if found.player is not None:
        return found.player.name, str(found.player.key)
    if found.needs_choice:
        return ToolOutput(
            {"needs_choice": found.needs_choice, "reason": found.reason}, needs_choice_lines(query, found)
        )
    listed = sorted({c.name for c in candidates})
    limit = (
        f'No player matching "{query}" is listed Questionable, Doubtful or Out on {date}; that does not mean '
        "he is healthy."
    )
    data: dict[str, Any] = {"date": date, "player_not_found": query, "listed": listed, "limits": [limit]}
    lines = [f"{date} Injury Scenarios: no scenario for {query}.", *limit_lines([limit])]
    if listed:
        lines.append(f"Listed with a scenario: {', '.join(listed)}.")
    return ToolOutput(data, lines)
