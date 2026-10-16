"""get_injury_scenarios: what the backend's Injury Scenarios say about each teammate's spots, grouped by game
(crf04/statsplus#220, crf04/statsplus-mcp#71).

An Injury Scenario exists for each player the stored report lists as Questionable, Doubtful or Out. Its rows
come from the backend (`/api/injury_scenarios`); this module only relabels them: flagged spots lead, grouped
by game, and every other row is summarised as a count. A spot is flagged by the backend when the full-game
split and the on/off per-36 split both move at least 10% the same way against the teammate's baseline with the
injured player; the server never computes a shift, a flag or a rate. Limits come back as data and are stated
in the same line as the number they qualify. Game and player ids never reach a result.
"""

from __future__ import annotations

from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import game_label, resolve_game
from statsplus_mcp.results import ToolOutput, limit_lines, read_from
from statsplus_mcp.vocabulary import percent_text

DESCRIPTION = (
    "Injury Scenarios for one Slate date (YYYY-MM-DD, US Eastern; omit for today), optionally for one `game` "
    "(e.g. 'DET @ CHA') or one injured `player` (full name as the report spells it): for each player the "
    "official report lists as Questionable, Doubtful or Out, how each rotation teammate (15+ minutes a game) "
    "has produced in games the injured player missed and in minutes with him off the floor (PBPStats on/off), "
    "against the teammate's baseline with him. Questionable and Doubtful players get a 'plays' and a 'sits' "
    "branch; Out players only 'sits'. Points, rebounds, assists, PRA and threes are scored; a spot is flagged "
    "when both kinds of evidence move at least 10% the same way. Each spot carries its sample sizes and season "
    "spans, and today's posted line as 'beat X of N' in the games he missed when there is one. Samples under 3 "
    "games without him or 150 off-floor minutes are insufficient and never flagged. "
    "Cannot answer: picks, predictions or probabilities; whether the player will play or a teammate will go "
    "over a line; combinations of several absent players (compose get_on_off and query_game_logs `without`); "
    "opponent-side effects."
)
READING = (
    "Reading: lead with the flagged spots, grouped by game ('DET @ CHA', date). For each give the teammate, the "
    "market, both shifts with their samples (games, off-floor minutes) and season spans, and 'beat X of N' "
    "against today's line when the result has one; say each limit in the same sentence as the number it "
    "qualifies (a stale report, a missing line, a stale on/off split). Report what happened in past games and "
    "minutes, never what will happen: no 'will go over' language. Summarise unflagged and insufficient rows in "
    "one line per injured player. State the player's status and report time. End by offering one next step. "
    "Under 200 words unless the user asks for more."
)
UNAVAILABLE_CODES = frozenset({"provider_unavailable", "query_timeout"})
RULES = [
    "A flag means the full-game split and the on/off per-36 split both moved at least 10% the same way against "
    "the teammate's baseline with the injured player; it reports two past samples, not a forecast.",
    "Off-floor minutes skew toward bench lineups, so read the on/off split beside the full-game split, never "
    "alone. A split under 3 games without him or under 150 off-floor minutes is insufficient and never flagged.",
]
ROW_LIMIT_WORDS = {
    "no_line": "no posted line for this market today",
    "stale_report": "the injury report is stale (not refreshed for over 45 minutes before tip-off)",
    "no_baseline": "no baseline with him to compare against",
    "on_off_stale": "the on/off split is a stale cached copy",
    "on_off_unavailable": "the on/off split is unavailable",
    "on_off_not_warmed": "the on/off split is not cached yet",
    "on_off_unsliceable": "a player changed teams in a season of the window, so its on/off totals cannot match",
    "on_off_seasons_differ": "the on-floor and off-floor splits cover different seasons",
}
SCENARIO_LIMIT_WORDS = {
    "stale_report": "the injury report is stale (not refreshed for over 45 minutes before tip-off); say its "
    "report time with his status",
    "player_unresolved": "the report's name matched no player in the Athlete Catalog, so there are no rows",
}
# On/off limits that stop the backend from flagging a row (on_off_stale does not).
BLOCKING = frozenset(
    {"on_off_unavailable", "on_off_not_warmed", "on_off_unsliceable", "on_off_seasons_differ", "no_baseline"}
)


def _num(value: Any) -> str:
    return f"{value:g}"


def _words(table: dict[str, str], code: str) -> str:
    return table.get(code, code)


def _context(rows: list[dict[str, Any]], teammate: int) -> dict[str, dict[str, Any]]:
    """The teammate's MIN, FGA and USG rows as with-him and without figures; absent values are dropped."""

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
        if pair:
            context[row["market"]] = pair
    return context


def _spot(row: dict[str, Any], injured: dict[str, Any], sits_rows: list[dict[str, Any]]) -> dict[str, Any]:
    baseline, without, off = row["baseline"], row["without"], row["off_floor"]
    shift = row["shift"]
    line = row.get("line")
    return {
        "teammate": row["player"],
        "market": row["market"],
        "injured": injured["player"],
        "status": injured["status"],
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
        "shift": {"full_game": shift["full_game"], "on_off_per36": shift["on_off_per36"]},
        "line": None
        if line is None
        else {"value": line["value"], "source": line["source"], "beat": line["beat"], "of": line["of"]},
        "context": _context(sits_rows, row["player_id"]),
        "limits": [_words(ROW_LIMIT_WORDS, code) for code in row.get("limits") or []],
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
    return summary, spots


def _label_games(slate: dict[str, Any] | None) -> dict[str, str]:
    return {str(g["game_id"]): game_label(g) for g in (slate or {}).get("games") or []}


def _group(body: dict[str, Any], labels: dict[str, str], date: str) -> list[dict[str, Any]]:
    games: dict[str, dict[str, Any]] = {}
    for entry in body.get("scenarios") or []:
        injured = entry["injured"]
        label = labels.get(str(injured["game_id"])) or f"{injured['team']} game"
        game = games.setdefault(
            label, {"game": label, "date": date, "flagged_spots": 0, "spots": [], "scenarios": []}
        )
        summary, spots = _scenario(entry)
        game["scenarios"].append(summary)
        game["spots"] += spots
        game["flagged_spots"] += len(spots)
    # Games with flagged spots lead; the Slate's order (the backend's) holds within each group.
    return sorted(games.values(), key=lambda g: g["flagged_spots"] == 0)


def _unavailable(date: str, error: APIError) -> ToolOutput:
    limit = (
        f"Injury Scenarios are unavailable ({error.code}); say so, and do not infer that no one is injured "
        "or that no teammate's role changes."
    )
    data = {"date": date, "games": [], "unavailable": error.code, "limits": [limit]}
    return ToolOutput(data, [f"{date} Injury Scenarios: unavailable.", *limit_lines([limit])], degraded=True)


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
    try:
        body = await api.injury_scenarios(date, game_id, player)
    except APIError as error:
        if error.code not in UNAVAILABLE_CODES:
            raise
        return _unavailable(date, error)

    day = body.get("date") or date
    games = _group(body, _label_games(slate), day)
    flagged = sum(g["flagged_spots"] for g in games)
    scenarios = sum(len(g["scenarios"]) for g in games)
    limits = list(RULES)
    if unnamed:
        limits.append("The Slate could not be read, so games are named by the injured player's team.")
    present = {
        code
        for entry in body.get("scenarios") or []
        for branch in entry.get("branches") or []
        for row in branch["rows"]
        for code in row.get("limits") or []
        if code in BLOCKING or code == "on_off_stale"
    }
    for code in ROW_LIMIT_WORDS:
        if code in present:
            limits.append(
                f"Some rows: {_words(ROW_LIMIT_WORDS, code)}"
                + ("; the scheduled warm fills it, so ask again later" if code == "on_off_not_warmed" else "")
                + "."
            )
    if not games:
        limits.append(
            f"No Injury Scenario for {day}"
            + (f" and {game_name}" if game_name else "")
            + (f" and {player}" if player else "")
            + ": nobody matching is listed Questionable, Doubtful or Out, or no report is stored yet"
            + ("; a player is matched by his full name as the report spells it" if player else "")
            + ". That does not mean no one is hurt."
        )
    data: dict[str, Any] = {
        "date": day,
        "game": game_name,
        "player": player,
        "players": scenarios,
        "flagged_spots": flagged,
        "games": games,
        "limits": limits,
    }
    data = {key: value for key, value in data.items() if value is not None}
    return read_from(body, ToolOutput(data, _lines(data) + limit_lines(limits), reading=READING))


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


def _lines(d: dict[str, Any]) -> list[str]:
    scope = "".join(f" for {d[key]}" for key in ("game", "player") if key in d)
    if not d["games"]:
        return [f"{d['date']} Injury Scenarios{scope}: no scenarios."]
    lines = [
        f"{d['date']} Injury Scenarios{scope}: {d['players']} players listed Questionable, Doubtful or Out, "
        f"{_plural(d['flagged_spots'], 'flagged spot')}."
    ]
    for game in d["games"]:
        lines.append(f"{game['game']}, {game['date']}: {_plural(game['flagged_spots'], 'flagged spot')}.")
        lines += [_spot_line(s) for s in game["spots"]]
        lines += [_scenario_line(s) for s in game["scenarios"]]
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
        f"{_num(w['avg'])} in {w['games']} games with him ({w['season_span']}), {percent_text(shift['full_game'])}",
        f"per 36 {_num(off['per36'])} in {off['off_floor_minutes']} off-floor minutes ({off['season_span']}) vs "
        f"{_num(w['per36'])} in {w['on_floor_minutes']} on-floor minutes ({w['on_floor_season_span']}), "
        f"{percent_text(shift['on_off_per36'])}",
    ]
    if line:
        parts.append(
            f"beat {_num(line['value'])} ({line['source']}) in {line['beat']} of {line['of']} games without him"
        )
    if s["context"]:
        parts.append("context " + ", ".join(_context_text(k, v) for k, v in s["context"].items()))
    parts += s["limits"]
    return "; ".join(parts) + "."


def _context_text(market: str, pair: dict[str, Any]) -> str:
    if market == "USG":
        names = (("on_floor", "on floor"), ("off_floor", "off floor"))
        return "usage " + " vs ".join(f"{_num(pair[k])}% {t}" for k, t in names if k in pair)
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
    return head + "; ".join(parts + s["limits"]) + "."
