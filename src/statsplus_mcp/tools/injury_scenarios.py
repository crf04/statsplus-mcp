"""get_injury_scenarios: what the backend's Injury Scenarios say about each teammate's spots, grouped by game
(crf04/statsplus#220, crf04/statsplus-mcp#71).

An Injury Scenario exists for each player the stored report lists as Questionable, Doubtful or Out. Its rows
come from the backend (`/api/injury_scenarios`); this module only relabels them: flagged spots lead, grouped
by game, and every other row is summarised as a count. A spot is flagged by the backend when the full-game
split and the on/off per-36 split both move at least 10% the same way against the teammate's baseline with the
injured player; the server never computes a shift, a flag or a rate. Limits come back as data and are stated
in the same line as the number they qualify. Game and player ids never reach a result.

On/off source (crf04/statsplus#410): a row whose on/off split StatsPlus's own play-by-play serves, alone or
beside PBPStats, names that source, labels its usage StatsPlus usage and names its missing games by teams and
date. A row with only PBPStats seasons, or without the fields, reads as it did.

Rotation context (crf04/statsplus#239, crf04/statsplus-mcp#102): each flagged spot adds the teammate's starts and
minutes in the games the injured player missed vs played, each scenario names who started in his place (only for
a regular starter) and the bench players whose minutes jump. All of it is the backend's figures, trimmed and
worded; it never changes which spots are flagged.
"""

from __future__ import annotations

import json
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import Candidate, game_label, needs_choice_lines, resolve_game, resolve_player
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.tools.on_off import missing_game
from statsplus_mcp.vocabulary import percent_text

DESCRIPTION = (
    "Injury Scenarios for one Slate date (YYYY-MM-DD, US Eastern; omit for today), optionally for one `game` "
    "(e.g. 'DET @ CHA') or one injured `player` (a name or part of one; namesakes come back as needs_choice): for each player the "
    "official report lists as Questionable, Doubtful or Out, how each rotation teammate (15+ minutes a game) "
    "has produced in games the injured player missed and in minutes with him off the floor (StatsPlus or PBPStats on/off), "
    "against the teammate's baseline with him. Questionable and Doubtful players get a 'plays' and a 'sits' "
    "branch; Out players only 'sits'. Points, rebounds, assists, PRA and threes are scored; a spot is flagged "
    "when both kinds of evidence move at least 10% the same way. Each spot carries its sample sizes and season "
    "spans, and today's posted line as 'beat X of N' in the games he missed when there is one. Samples under 3 "
    "games without him or 150 off-floor minutes are insufficient and never flagged. Where the backend has "
    "stored rotations (2025-26 onward) each flagged spot also gives the teammate's starts and minutes per "
    "game in the games the injured player missed vs played, with the games behind each; a scenario names who "
    "started in his place (when he is a regular starter) and lists teammates under 15 minutes a game whose "
    "minutes jump when he sits. Rotation figures are context only and never change a flag. "
    "A whole-Slate or game answer uses on/off splits already fetched; one `player` fetches his. "
    "Cannot answer: picks, predictions or probabilities; whether the player will play or a teammate will go "
    "over a line; combinations of several absent players (use get_rotation `without` for the rotation, and "
    "compose get_on_off and query_game_logs `without` for the stats); opponent-side effects."
)
READING = (
    "Reading: lead with the flagged spots, grouped by game ('DET @ CHA', date). For each give the teammate, the "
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
SCENARIO_STATUSES = ("Out", "Doubtful", "Questionable")
UNAVAILABLE_CODES = frozenset({"provider_unavailable", "query_timeout"})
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
    "stale_report": "the injury report is stale (not refreshed for over 45 minutes before tip-off)",
    "no_baseline": "no baseline with him to compare against",
    "on_off_stale": "the on/off split is a stale cached copy",
    "on_off_unavailable": "the on/off split is unavailable",
    "on_off_not_warmed": "the on/off split is not fetched for a whole Slate or game",
    "on_off_unsliceable": "a player changed teams in a season of the window, so its on/off totals cannot match",
    "on_off_seasons_differ": "the on-floor and off-floor splits cover different seasons",
}
SCENARIO_LIMIT_WORDS = {
    "stale_report": "the injury report is stale (not refreshed for over 45 minutes before tip-off); say its "
    "report time with his status",
    "player_unresolved": "the report's name matched no player in the Athlete Catalog, so there are no rows",
}
# On/off limits that stop the backend from flagging a row (on_off_stale does not).
MIN_WITHOUT_GAMES = 3  # the backend's sample floor for a rotation split, stated beside every insufficient one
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


def _tally(scored: list[dict[str, Any]]) -> dict[str, int]:
    flagged = [r for r in scored if r["flagged"]]
    rest = [r for r in scored if not r["flagged"]]
    insufficient = [r for r in rest if "insufficient" in (r.get("limits") or [])]
    incomplete = [r for r in rest if r not in insufficient and BLOCKING & set(r.get("limits") or [])]
    return {
        "scored_rows": len(scored),
        "flagged_rows": len(flagged),
        "insufficient_rows": len(insufficient),
        "incomplete_rows": len(incomplete),
        "unflagged_rows": len(rest) - len(insufficient) - len(incomplete),
    }


def _scenario(entry: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    injured = entry["injured"]
    branches = entry.get("branches") or []
    sits = next((b for b in branches if b["branch"] == "sits"), {"rows": []})["rows"]
    scored = [r for r in sits if r.get("kind") == "scored"]
    spots = [_spot(r, injured, sits) for r in scored if r["flagged"]]
    summary = {
        "player": injured["player"],
        "team": injured["team"],
        "status": injured["status"],
        "report_time": injured.get("report_time"),
        "branches": [b["branch"] for b in branches],
        "limits": [_words(SCENARIO_LIMIT_WORDS, code) for code in entry.get("limits") or []],
    }
    if branches:
        summary["teammates"] = len({r["player_id"] for r in sits})
        summary["tally"] = _tally(scored)
        summary["other_rows"] = [_evidence(r, injured["team"]) for r in scored if not r["flagged"]]
    summary.update(_replacement(entry))
    jumps = entry.get("minutes_jumps") or []
    if jumps:
        summary["minutes_jumps"] = [
            {"name": j["name"], "rotation": _rotation_split(j["rotation"])} for j in jumps
        ]
    return summary, spots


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
        game["flagged_spots"] += len(spots)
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


async def run(api: StatsPlusAPI, date: str, game: str | None, player: str | None) -> ToolOutput:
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
        body = await api.injury_scenarios(date, game_id, asked)
    except APIError as error:
        if error.code not in UNAVAILABLE_CODES:
            raise
        return _unavailable(date, error)

    day = body.get("date") or date
    groups = _group(body, _label_games(slate), day)
    flagged = sum(g["flagged_spots"] for g in groups)
    scenarios = sum(len(g["scenarios"]) for g in groups)
    games, omitted, counts_only, trimmed = _fit(groups)
    limits = list(RULES)
    if _ours(body):
        limits.append(STATSPLUS_RULE)
    if _has_rotation(body):
        limits.append(ROTATION_RULE)
    if unnamed:
        limits.append("The Slate could not be read, so games are named by the injured players' teams.")
    if counts_only:
        limits.append(
            f"The result is too large for per-row detail on {counts_only}: its unflagged and insufficient "
            "rows are counts only; call again with `player=` for their rows."
        )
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
        for code in row.get("limits") or []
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
            if "on_off_not_warmed" in (row.get("limits") or [])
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
            + ": nobody matching is listed Questionable, Doubtful or Out, or no report is stored yet"
            + ". That does not mean no one is hurt."
        )
    data: dict[str, Any] = {
        "date": day,
        "game": game_name,
        "player": player,
        "players": scenarios,
        "flagged_spots": flagged,
        "games": games,
        "omitted": omitted,
        "limits": limits,
    }
    if not omitted:
        del data["omitted"]
    data = {key: value for key, value in data.items() if value is not None}
    return read_from(body, ToolOutput(data, _lines(data) + limit_lines(limits), reading=READING))


def _has_rotation(body: dict[str, Any]) -> bool:
    return any(
        any(key in entry for key in ("rotation_starts", "minutes_jumps"))
        or any("rotation" in row for branch in entry.get("branches") or [] for row in branch["rows"])
        for entry in body.get("scenarios") or []
    )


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


def _view(game: dict[str, Any], detail: bool) -> dict[str, Any]:
    """The game as returned: with every unflagged row's figures (`detail`) or only the tallies."""

    scenarios = [{k: v for k, v in sc.items() if detail or k != "other_rows"} for sc in game["scenarios"]]
    return {**game, "scenarios": scenarios}


def _size(game: dict[str, Any]) -> int:
    return len("\n".join(_game_lines(game))) + len(json.dumps(game))


# Room kept back for the left-out lines and the limits when a game is trimmed to whole players.
TRIM_RESERVE = 3_000


def _fit(groups: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str]:
    """Whole games, flagged first, until the next would pass the budget; the rest are named, not rendered.

    The first game is always answered. If its rows do not fit it keeps counts only for unflagged rows; if it
    is still over budget it keeps whole players in order, and a single player over budget keeps only the
    flagged spots that fit. Everything left out is named, so the result always stays under the cap.
    Returns the games, the omitted games, the games reduced to counts and the games trimmed.
    """

    shown: list[dict[str, Any]] = []
    used = 0
    counts_only: list[str] = []
    trimmed: list[str] = []
    for index, group in enumerate(groups):
        view = _view(group, True)
        if not shown and _size(view) > BUDGET:
            view = _view(group, False)
            counts_only.append(group["game"])
            if _size(view) > BUDGET:
                view = _trim(view, BUDGET - TRIM_RESERVE)
                trimmed.append(group["game"])
        if shown and used + _size(view) > BUDGET:
            omitted = [
                {"game": g["game"], "flagged_spots": g["flagged_spots"], "players": len(g["scenarios"])}
                for g in groups[index:]
            ]
            return shown, omitted, ", ".join(counts_only), ", ".join(trimmed)
        used += _size(view)
        shown.append(view)
    return shown, [], ", ".join(counts_only), ", ".join(trimmed)


def _assemble(
    game: dict[str, Any],
    scenarios: list[dict[str, Any]],
    spots: list[dict[str, Any]],
    left_out: list[dict[str, Any]],
) -> dict[str, Any]:
    view = {**game, "scenarios": scenarios, "spots": spots, "flagged_spots": len(spots)}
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
            fit = len(spots[index])
            while fit and _size(_assemble(game, [scenario], spots[index][:fit], [])) > room:
                fit -= 1
            kept = [{**scenario, "spots_left_out": len(spots[index]) - fit}]
            kept_spots = spots[index][:fit]
        break
    left = [
        {"player": sc["player"], "status": sc["status"], "flagged_spots": len(spots[i])}
        for i, sc in enumerate(scenarios)
        if i >= len(kept)
    ]
    return _assemble(game, kept, kept_spots, left)


def _game_lines(game: dict[str, Any]) -> list[str]:
    lines = [f"{game['game']}, {game['date']}: {_plural(game['flagged_spots'], 'flagged spot')}."]
    lines += [_spot_line(s) for s in game["spots"]]
    for scenario in game["scenarios"]:
        lines.append(_scenario_line(scenario))
        lines += _rotation_lines(scenario)
        lines += [_row_line(r) for r in scenario.get("other_rows") or []]
    for left in game.get("left_out_players", []):
        lines.append(
            f"Left out for size: {left['player']} ({left['status']}), "
            f"{_plural(left['flagged_spots'], 'flagged spot')}; call get_injury_scenarios again with "
            "player= for him."
        )
    return lines


def _lines(d: dict[str, Any]) -> list[str]:
    scope = "".join(f" for {d[key]}" for key in ("game", "player") if key in d)
    if not d["games"]:
        return [f"{d['date']} Injury Scenarios{scope}: no scenarios."]
    lines = [
        f"{d['date']} Injury Scenarios{scope}: {d['players']} players listed Questionable, Doubtful or Out, "
        f"{_plural(d['flagged_spots'], 'flagged spot')}."
    ]
    for game in d["games"]:
        lines += _game_lines(game)
    for left in d.get("omitted", []):
        lines.append(
            f"Left out for size: {left['game']}, {_plural(left['flagged_spots'], 'flagged spot')}, "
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

    if "pair_window" not in r:
        return ""
    w = r["pair_window"]
    return (
        f", games from {w['from']} only ({_plural(w['excluded_games'], 'other ' + w['team'] + ' game')} of his "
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
    count = "1 game is" if len(games) == 1 else f"{len(games)} games are"
    return f"{count} missing from its {split} split (no StatsPlus play-by-play): {' and '.join(games)}"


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
        f"{label}{note}: starts {wo['starts']} in {_plural(wo['games'], 'game')} without him vs "
        f"starts {w['starts']} in {_plural(w['games'], 'game')} with him; {left} without vs {right} with"
        f"{shift} ({rotation['seasons']})"
    )
    missing = rotation.get("missing_games")
    if missing:
        has = "has" if missing == 1 else "have"
        text += f"; {_plural(missing, 'game')} without him {has} no stored rotation"
    return text


def _rotation_lines(s: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    if "rotation_starts" in s:
        own = s["rotation_starts"]
        regular = f"{s['player']} starts {own['starts']} of his {_plural(own['games'], 'game')} played"
        played = f"he starts {own['starts']} of his {_plural(own['games'], 'game')} played"
        if s["replacement_starters"]:
            lines.append(
                f"Started in his place ({played}), teammates who started more often without him, most "
                "starts without him first:"
            )
            lines += [
                f"- {r['name']}: started {r['starts_without']} of {_plural(r['games_without'], 'game')} without "
                f"him vs {r['starts_with']} of {_plural(r['games_with'], 'game')} with him"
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
    if s["status"] == "Out":
        return f"with {s['injured']} (Out)"
    return f"if {s['injured']} ({s['status']}) sits"


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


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
    when = f"report time {s['report_time']}" if s["report_time"] else "report time not given"
    head = f"{s['player']} ({s['team']}, {s['status']}, {when}): "
    if not s["branches"]:
        return head + "; ".join(["no branches", *s["limits"]]) + "."
    if s["branches"] == ["sits"]:
        branches = "branch sits only"
    else:
        branches = "branches plays and sits (if he plays, a teammate's baseline is his with-him figure)"
    t = s["tally"]
    parts = [
        branches,
        _plural(s["teammates"], "rotation teammate"),
        f"{t['scored_rows']} scored rows: {t['flagged_rows']} flagged, {t['insufficient_rows']} insufficient, "
        f"{t['incomplete_rows']} without complete on/off evidence, {t['unflagged_rows']} not flagged",
    ]
    if "rotation_starts" in s:
        own = s["rotation_starts"]
        parts.append(f"he starts {own['starts']} of his {_plural(own['games'], 'game')} played")
    if s.get("spots_left_out"):
        parts.append(
            f"{_plural(s['spots_left_out'], 'flagged spot')} left out for size; call again with player= for them"
        )
    return head + "; ".join(parts + s["limits"]) + "."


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
