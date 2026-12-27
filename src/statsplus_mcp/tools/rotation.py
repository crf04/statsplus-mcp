"""get_rotation: a player's, or a team's, starts, minutes and when he plays, recent vs the season, or
one game's rotation for both teams (crf04/statsplus#233).

`GET /games/rotation` (crf04/statsplus#223) computes every average, count and recent-vs-season change;
this module only trims, relabels (periods read `Q1`..`Q4`, `OT`) and words them. It computes nothing.
Only the game view has a card (`ui://statsplus/rotation.html`); the player and team views are text-only.

`without` (crf04/statsplus#239) reads the same rotation in games named players missed vs played; the backend
computes every count, average and change, and this module only trims, relabels and words them. `with`
(crf04/statsplus#499) reads it from the other side, alone or beside `without`: the backend's `split` compares the
asked games with the other games.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.provenance import EASTERN
from statsplus_mcp.resolve import (
    PlayerMatch,
    game_label,
    needs_choice_lines,
    resolve_game,
    resolve_team,
    split_team_suffix,
)
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, read_from
from statsplus_mcp.tools.matchup import _team_not_found
from statsplus_mcp.vocabulary import EMPTY_SLATE

DESCRIPTION = (
    "Who starts, how many minutes a player has played and when he plays, and what changed recently, from the "
    "regular-season play-by-play and box scores. Pass `player` (use 'Name (TEAM)' to pick between namesakes) "
    "for his starts, minutes, stints per game and closing games, recent vs season, his minutes by period "
    "(Q1-Q4, OT) and each recent game with starter or bench, minutes and the stints he played; or pass `team` "
    "(e.g. 'DET' or 'Pistons') for each recent game's starters and every player's minutes, recent vs season, "
    "largest change first; when CourtAI has NBA.com's daily lineups feed for the team's game today or next, a "
    "team's answer opens with it: the starters with position and NBA.com's word for each (Expected until the "
    "team confirms, then Confirmed), the feed's time and the players it lists inactive. `last_n` (default 5, 1-82) counts his current team's last games, games before a trade "
    "excluded (pass `last_n: 82` with `team` to read every stretch of its season): an answer that counts 'N team games' includes games he missed and averages over the games he "
    "played; one that counts 'N games' includes only games whose box score lists him, a missed one at 0 "
    "minutes. `season` is 'YYYY-YY'; omit it for CourtAI's default season, the one query_game_logs reads. Started = box-score starter; closed = on "
    "court at the end of the fourth quarter. An ambiguous player returns `needs_choice` instead of data. "
    "Or pass `game` (e.g. 'DET @ CHA') with its `date` (YYYY-MM-DD) for one game's rotation, both teams, away "
    "first: each player's starter flag, minutes, closed flag, minutes by period and every stint with its in and "
    "out period and clock, starters first and then by minutes, with the players who did not play counted and "
    "named (shown as a card where the client supports it). `game` cannot be combined with `player` or `team`, and `last_n` and "
    "`season` are ignored with it; a game with no stored rotation says so. "
    "Add `without` (one name or a list, e.g. ['Cade Cunningham', 'Jalen Duren']) to `player` or `team` to read the "
    "rotation in the games every named player missed (0 minutes) against the games every one of them played, "
    "over the whole `season`: a player's starts, minutes (DNPs as 0) and closing games without vs with, with the "
    "games behind each, then the games without; a team's players who started in the games without, then every "
    "player, largest minute change first. A game where some named players missed and others played is left out. "
    "`without` cannot be combined with `game`, and `last_n` is ignored with it. A split from fewer than 3 games "
    "without is marked insufficient and is not a finding. "
    "A team's `without` also lists every player on its box score in a game without, with his points, rebounds, "
    "assists, threes, PRA and shot attempts per game played, without vs with, and the games behind each: use it "
    "for who does better, or whose stats go up, when a player is out (for players on today's injury report "
    "use get_injury_scenarios); a player's `without` states his own stats beside his rotation split. "
    "Add `with` (one name or a list), alone or beside `without`, to read the same split from the other side: "
    "the asked games, where every `with` player played (and every `without` player missed), against the other "
    "games (with `with` alone, those every `with` player missed; with both lists, every other game); with "
    "`with` alone, a game where the `with` players disagree is mixed and left out. `with` cannot be combined with `game`, and `last_n` "
    "is ignored with it. Fewer than 3 asked games is insufficient and not a finding. "
    "Add `game_logs: true` to `team` alone (no `with` or `without`) for every listed player's games in the "
    "team's last `last_n` games in one call, one line under his own, newest first: date, started or bench, "
    "minutes, PTS/REB/AST, FGA, FG3A and FTA, and DNP for a game he missed; use it to read a team's roles and "
    "shot volume instead of query_game_logs once per player. The answer says when the grid is not available. "
    "With a team's `without` or `with`, `game_logs: true` prints the same grid for the asked games under each "
    "player's split, a game he sat out as DNP: who played the minutes in exactly the games like tonight. A grid "
    "over the size cap leaves out the least-used players' games and names them. "
    "Cannot answer: picks, predictions or probabilities; projected lineups, five-man lineup units or plus-minus (for on/off-floor splits use get_on_off); "
    "the minutes a player will play tonight (CourtAI's minutes read: get_minutes)."
)
READING = (
    "Reading: for a player, give his starts and minutes recent vs season side by side, then when he plays "
    "(minutes by period, closing games) and what the recent games show; for a team, who starts and the "
    "biggest minute changes in the order given. Use only the figures stated; do not compute differences, "
    "averages or percentages. End by offering one next step. Under 120 words, no extra sections."
)
WITHOUT_READING = (
    "Reading: for a player, give his starts, minutes and closing games without vs with side by side, each with "
    "its games, and the minutes change as stated; for a team, say who started in the games without and the "
    "biggest minute changes in the order given; when stats are stated, name the players whose production for the "
    "stat the user asked about moved most, each with his without and with figures and games played, and say "
    "missing logs when stated. An insufficient split is said to be insufficient in the same "
    "sentence as its numbers and never presented as a finding. Use only the figures stated; do not compute "
    "differences, averages or percentages. End by offering one next step. Under 120 words, no extra sections."
)
GAME_READING = (
    "Reading: say when each team's starters sat and how its bench was used, from the stints and minutes by "
    "period stated; name only the players that matter to the question. Use only the figures stated; do not "
    "compute differences, averages or percentages. End by offering one next step. Under 120 words, no "
    "extra sections."
)
PERIOD_CHART = ("Q1", "Q2", "Q3", "Q4", "OT")
SPLIT_FIELDS = ("games", "played", "starts", "minutes", "closed")
#: Fields of a side's `stats` that are not box-score averages; every other key the backend sends is one.
NOT_STATS = ("played", "minutes", "missing_logs")
MIN_WITHOUT_GAMES = 3  # the backend's sample floor for a rotation split, stated beside every insufficient one


def _clock(point: dict[str, Any]) -> str:
    """`{period: 1, clock: "12:00"}` -> `Q1 12:00`; periods past the fourth are overtimes (`OT`, `2OT`)."""

    period = point["period"]
    label = f"Q{period}" if period <= 4 else ("OT" if period == 5 else f"{period - 4}OT")
    return f"{label} {point['clock']}"


def _stint(stint: dict[str, Any]) -> dict[str, Any]:
    return {"in": _clock(stint["in"]), "out": _clock(stint["out"]), "minutes": stint["minutes"]}


def _periods(by_period: dict[str, Any]) -> str:
    return ", ".join(f"{period} {by_period[period]}" for period in PERIOD_CHART if period in by_period)


def _games(count: int) -> str:
    return f"{count} game" if count == 1 else f"{count} games"


def _team_games(count: int) -> str:
    return f"{count} team game" if count == 1 else f"{count} team games"


def _summary_line(label: str, summary: dict[str, Any], team_window: bool) -> str:
    """A player's Recent or Season sentence: today's wording on a backend that predates team windows
    (crf04/statsplus-backend#767), else team games, games played and averages per game played."""

    if not team_window:
        return (
            f"{label}: {_games(summary['games'])}, played {summary['played']}, starts {summary['starts']}, "
            f"closed {summary['closed']}; per game {summary['minutes']} min, {summary['stints']} stints; "
            f"minutes by period {_periods(summary['minutes_by_period'])}."
        )
    line = (
        f"{label}: {_team_games(summary['games'])}, played {summary['played']}, starts {summary['starts']}, "
        f"closed {summary['closed']}"
    )
    if summary["minutes"] is None:
        return f"{line}; he has not played in these games."
    return (
        f"{line}; per game played {summary['minutes']} min, {summary['stints']} stints; minutes by period "
        f"{_periods(summary['minutes_by_period'])}."
    )


MAX_LAST_N = 82  # a team's whole regular season (crf04/statsplus#520)


def last_n_in_range(last_n: int) -> int:
    """The `last_n` field's check: refused before any request, naming the range."""

    if not 1 <= last_n <= MAX_LAST_N:
        raise ValueError(f"last_n must be 1-{MAX_LAST_N} (a team's whole season is 82), got {last_n}.")
    return last_n


def _name_list(names: str | list[str] | None) -> list[str]:
    listed = [names] if isinstance(names, str) else list(names or [])
    return [name for name in listed if name and name.strip()]


async def run(
    api: StatsPlusAPI,
    player: str | None,
    team: str | None,
    last_n: int | None,
    season: str | None,
    *,
    game: str | None = None,
    date: str | None = None,
    without: str | list[str] | None = None,
    with_: str | list[str] | None = None,
    game_logs: bool = False,
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
) -> ToolOutput:
    absent = _name_list(without)
    present = _name_list(with_)
    if len(present) != len([with_] if isinstance(with_, str) else list(with_ or [])):
        # The backend refuses a blank `with` name; dropping it would answer an unsplit rotation.
        return ToolOutput(
            {}, ["A `with` name is blank: name each player who played, or leave `with` out."], error=True
        )
    if game:
        if absent:
            return ToolOutput(
                {},
                ["`without` cannot be combined with `game`: pass `game` and `date` alone for one game."],
                error=True,
            )
        if present:
            return ToolOutput(
                {},
                ["`with` cannot be combined with `game`: pass `game` and `date` alone for one game."],
                error=True,
            )
        if player or team:
            return ToolOutput(
                {},
                ["`game` cannot be combined with `player` or `team`: pass `game` and `date` alone."],
                error=True,
            )
        if not date:
            return ToolOutput(
                {}, ["`game` needs its `date` (YYYY-MM-DD): the Slate it is played on."], error=True
            )
        return await _game(api, game, date)
    if date:
        return ToolOutput(
            {},
            ["`date` goes with `game` (one game's rotation); it is not used with `player` or `team`."],
            error=True,
        )
    params: list[tuple[str, str]] = []
    if player:
        name, player_team = split_team_suffix(player)
        params.append(("player_name", name))
        if player_team:
            params.append(("player_team", player_team))
        subject = player
    elif team:
        tricode = resolve_team(team)
        if tricode is None:
            return _team_not_found(team)
        params.append(("team", tricode))
        subject = tricode
    else:
        return ToolOutput({}, ["Name a player or a team to read a rotation for."], error=True)
    if present or absent:
        # The whole season is always split; `last_n` is not sent. The backend resolves each name against the
        # subject team's box scores, so a `(TEAM)` suffix is split off and not sent.
        params += [("with", split_team_suffix(name)[0]) for name in present]
        params += [("without", split_team_suffix(name)[0]) for name in absent]
        if game_logs:
            params.append(("game_logs", "true"))
    elif last_n is not None:
        params.append(("last_n", str(last_n)))
    grid = game_logs and team is not None and not player and not (present or absent)
    if grid:
        params.append(GRID_PARAM)
    default_season = None if season else await defaults.for_date(None)
    season = season or default_season
    if season:
        params.append(("season", season))

    try:
        body = await _read(api, params, grid)
    except APIError as error:
        if error.status == 404 and error.details.get("reason") != "no_rotation_data":
            what = "player" if player else "team"
            return ToolOutput(
                {"not_found": subject},
                [f"CourtAI has no {what} {subject} with rotation data; check the name or use 'Name (TEAM)'."],
            )
        if error.status == 404:
            when = f"the {season} season" if season else "the current season"
            output = ToolOutput(
                {"no_rotation_data": subject, "season": season},
                [
                    f"CourtAI has no rotation data for {subject} in {when}. Rotation data covers "
                    "regular-season games only."
                ],
            )
            if not player and (lineup := error.details.get("lineup")):
                _add_lineup(output, subject, lineup)
            return output
        if present and error.status == 400 and (rejected := _with_rejected(error, present)):
            return rejected
        if error.status == 400 and error.details.get("parameter") == "without":
            return _name_rejected(error, "without")
        candidates = error.details.get("candidates") if error.status == 400 else None
        if not candidates or not player:
            raise
        # Namesakes the backend could not tell apart: the user picks one by team.
        choices = sorted(
            (
                {"name": c["name"], "team": c["team"]} if c.get("team") else {"name": c["name"]}
                for c in candidates
            ),
            key=lambda c: (c["name"], c.get("team") or ""),
        )
        match = PlayerMatch(None, choices, "identical_names")
        return ToolOutput(
            {"needs_choice": choices, "reason": match.reason}, needs_choice_lines(player, match)
        )

    if present:
        if "split" not in body:
            return _with_unavailable(present)
        output = _with_player_output(body) if "player" in body else _with_team_output(body, game_logs)
        output.reading = WITH_READING
        if game_logs:
            output.meta = {GAME_LOGS_KEY: _game_logs(body["split"], ("asked", "other"))}
            output.meta_requested = True
    elif absent:
        output = _without_player_output(body) if "player" in body else _without_team_output(body, game_logs)
        output.reading = WITHOUT_READING
        if game_logs:
            output.meta = {GAME_LOGS_KEY: _game_logs(body["without"])}
            output.meta_requested = True
    else:
        output = _player_output(body) if "player" in body else _team_output(body, grid)
        output.reading = READING
    if not player and (lineup := body.get("lineup")):
        _add_lineup(output, subject, lineup)
        output.reading += LINEUP_READING
    if missing := body.get("games_missing"):
        _add_games_missing(output, missing)
    return read_from(body, output, default_season)


def _add_games_missing(output: ToolOutput, missing: list[dict[str, Any]]) -> None:
    """The finished games the backend has no rotation for (crf04/statsplus#615): no count includes them."""

    games = [f"{game['matchup']} {game['game_date']}" for game in missing]
    output.data["games_missing"] = games
    output.lines.append(
        f"Limit: every count and average here leaves out {len(games)} finished "
        f"{'game' if len(games) == 1 else 'games'} with no stored rotation: {', '.join(games)}."
    )


async def _read(api: StatsPlusAPI, params: list[tuple[str, str]], grid: bool) -> dict[str, Any]:
    """The rotation; a backend before crf04/statsplus#504 refuses `game_logs` without a split, so the team view
    is read again without it and says the grid is not available."""

    try:
        return await api.rotation(params)
    except APIError as error:
        if not grid or error.status != 400 or "game_logs" not in (error.details.get("parameters") or []):
            raise
    return await api.rotation([p for p in params if p != GRID_PARAM])


# --- The team's game today or next (crf04/statsplus#492) -------------------------------

LINEUP_READING = (
    " Give the stated NBA.com lineup first, in the feed's own word with its time: never call Expected "
    "starters confirmed."
)


def _eastern(stamp: str) -> str:
    """`2026-11-10T22:29:43-05:00` -> `2026-11-10 10:29 PM ET`."""

    at = datetime.fromisoformat(stamp).astimezone(EASTERN)
    return f"{at:%Y-%m-%d} {at.hour % 12 or 12}:{at:%M} {at:%p} ET"


def _add_lineup(output: ToolOutput, team: str, lineup: dict[str, Any]) -> None:
    """The backend's `lineup` (crf04/statsplus-backend#783) as lines under the answer's first: what NBA.com's
    daily lineups feed lists, in its own words, and nothing projected."""

    status = lineup["status"]
    if status == "no_game":
        output.data["lineup"] = None
        output.lines[1:1] = [
            f"No {team} game today or scheduled after it, so NBA.com's daily lineups feed has no lineup for {team}."
        ]
        return
    game = f"Lineup for {lineup['matchup']}, {lineup['game_date']} ({team}'s game today or next)"
    if lineup.get("feed_timestamp"):
        as_of = _eastern(lineup["feed_timestamp"])
        source = f"from NBA.com's daily lineups feed at {as_of}"
    elif lineup.get("collected_at"):
        as_of = _eastern(lineup["collected_at"])
        source = f"from NBA.com's daily lineups feed as CourtAI read it at {as_of} (the feed gave no time)"
    else:
        as_of = None
        source = "from NBA.com's daily lineups feed (no time given)"
    starters = [
        {"name": s["name"], "position": s["position"], "lineup_status": s["lineup_status"]}
        for s in lineup["starters"]
    ]
    output.data["lineup"] = {
        "game_date": lineup["game_date"],
        "matchup": lineup["matchup"],
        "as_of": as_of,
        "starters": starters,
        "inactive": [p["name"] for p in lineup["inactive"]],
    }
    if status != "posted":
        when = f" as of {as_of}" if as_of else ""
        listed = output.data["lineup"]["inactive"]
        inactive = f", which lists inactive: {', '.join(listed)}" if listed else ""
        output.lines[1:1] = [f"{game}: not posted yet on NBA.com's daily lineups feed{when}{inactive}."]
        return
    inactive_ids = {p["player_id"] for p in lineup["inactive"]}
    words = {s["lineup_status"] for s in starters}
    shared = words.pop() if len(words) == 1 and words <= {"Expected", "Confirmed"} else None
    named = []
    for s, raw in zip(starters, lineup["starters"], strict=True):
        notes = [s["position"]]
        if shared is None:
            notes.append(s["lineup_status"])
        if raw["player_id"] in inactive_ids:
            notes.append("also listed inactive")
        named.append(f"{s['name']} ({', '.join(notes)})")
    if shared == "Confirmed":
        heading = "Confirmed starters (NBA.com's word)"
    elif shared == "Expected":
        heading = "Expected starters (NBA.com's word: not yet confirmed by the team)"
    else:
        heading = "Starters, each with NBA.com's word (Expected = not yet confirmed by the team)"
    count = "" if len(starters) == 5 else f" The feed lists {len(starters)} starters, not five."
    inactive = ", ".join(output.data["lineup"]["inactive"]) or "none listed"
    output.lines[1:1] = [
        f"{game}, {source}.",
        f"{heading}: {', '.join(named)}.{count}",
        f"Inactive on the feed: {inactive}.",
    ]


#: `_meta` key for a split's per-game rows `game_logs=true` asks for, both sides, for a script or card. Never in
#: structuredContent, so they are exempt from text parity and the result cap (as Backtest records are); a team
#: split also prints its asked side in the text, where the grid budget counts it (crf04/statsplus#520).
GAME_LOGS_KEY = "courtai/game_logs"


def _game_logs(split: dict[str, Any], keys: tuple[str, str] = ("without", "with")) -> dict[str, Any]:
    """Each side's games as the backend sends them: the player's own sides, or every teammate's by name."""

    def sides(entry: dict[str, Any]) -> dict[str, Any]:
        return {side: entry[side].get("game_logs") or [] for side in keys}

    if "players" in split:
        return {"players": {p["name"]: sides(p) for p in split["players"]}}
    return sides(split)


def _name_rejected(error: APIError, parameter: str) -> ToolOutput:
    """A `without` or `with` name the backend refused: namesakes are listed, anything else is the backend's own
    words."""

    candidates = error.details.get("candidates")
    if candidates:
        choices = sorted(
            (
                {"name": c["name"], "team": c["team"]} if c.get("team") else {"name": c["name"]}
                for c in candidates
            ),
            key=lambda c: (c["name"], c.get("team") or ""),
        )
        options = [f"- {c['name']}" + (f" ({c['team']})" if c.get("team") else "") for c in choices]
        return ToolOutput(
            {"needs_choice": choices, "reason": f"{parameter}_ambiguous"},
            [
                f"A `{parameter}` name matches {len(choices)} players on this team's box scores. Ask the user "
                "which one they mean:",
                *options,
            ],
        )
    return ToolOutput(
        {f"{parameter}_rejected": error.message},
        [f"CourtAI could not read the rotation {parameter} that player: {error.message}"],
    )


def _names(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _split_text(split: dict[str, Any]) -> str:
    # A side with no games has no per-game minutes (the backend sends null): say so rather than a figure.
    minutes = (
        "no per-game minutes (no games)" if split["minutes"] is None else f"per game {split['minutes']} min"
    )
    return (
        f"{_games(split['games'])}, played {split['played']}, starts {split['starts']}, "
        f"closed {split['closed']}; {minutes}"
    )


def _change_text(change: float | None) -> str:
    return (
        "no minutes change to state (a side has no games)"
        if change is None
        else f"{change:+.1f} min per game"
    )


def _side_text(label: str, split: dict[str, Any]) -> str:
    minutes = "no minutes figure" if split["minutes"] is None else f"{split['minutes']} min"
    return (
        f"{label} {minutes} over {_games(split['games'])} (played {split['played']}, "
        f"starts {split['starts']}, closed {split['closed']})"
    )


def _insufficient(insufficient: bool, games_without: int) -> str:
    if not insufficient:
        return ""
    return (
        f" (insufficient sample: {_games(games_without)} without, under the {MIN_WITHOUT_GAMES} needed; "
        "not a finding)"
    )


def _split(split: dict[str, Any]) -> dict[str, Any]:
    shown = {key: split[key] for key in SPLIT_FIELDS}
    if "stats" in split:  # absent on a backend that predates crf04/statsplus#252: today's output
        stats = split["stats"]
        # `missing_logs` is stated only when non-zero, so structured content carries it only then.
        shown["stats"] = stats and {k: v for k, v in stats.items() if k != "missing_logs" or v}
    return shown


def _stats_text(label: str, split: dict[str, Any]) -> str:
    """One side's box-score averages per game played, or that he played none; `None` on an older backend."""

    if "stats" not in split:
        return ""
    stats = split["stats"]
    if stats is None and split["played"]:
        return f"{label} game logs missing for the {_games(split['played'])} he played"
    if stats is None:
        return f"{label} no games played"
    # Every average the backend sends, in its order: the server relays the box score, it does not choose from it.
    figures = ", ".join(
        f"{key} {value}" for key, value in stats.items() if key not in NOT_STATS and value is not None
    )
    missing = stats.get("missing_logs") or 0
    note = f"; {_games(missing)} played without a game log, left out" if missing else ""
    minutes = f", {stats['minutes']} min" if stats.get("minutes") is not None else ""
    return f"{label} {figures}{minutes}, per game (played {stats['played']}){note}"


DEFINITION = (
    "Without = games every named player had 0 minutes (DNP or inactive) on the team's box score; with = games "
    "every named player played. A game where some named players missed and others played, or where one had no "
    "box-score line for the team, is left out. Minutes are per game with a DNP counted as 0; started = "
    "box-score starter; closed = on court at the end of the fourth quarter. The whole season is split, not "
    "the last games."
)


def _stats_lines(without: dict[str, Any], with_: dict[str, Any], names: str, note: str) -> list[str]:
    if "stats" not in without and "stats" not in with_:
        return []
    return [
        f"Stats per game played, without vs with {names}: "
        f"{_stats_text('without', without)}; {_stats_text('with', with_)}{note}."
    ]


def _without_player_output(body: dict[str, Any]) -> ToolOutput:
    split = body["without"]
    absent = split["absent"]
    games = [
        {key: g[key] for key in ("game_date", "matchup", "started", "minutes", "closed")}
        for g in split["games"]
    ]
    shown = {
        "absent": absent,
        "without": _split(split["without"]),
        "with": _split(split["with"]),
        "minutes_change": split["minutes_change"],
        "insufficient": split["insufficient"],
        "games": games,
    }
    who = body["player"]
    n_without, n_with = split["without"]["games"], split["with"]["games"]
    note = _insufficient(split["insufficient"], n_without)
    names = _names(absent)
    lines = [
        f"{who['name']} ({who['team']}), {body['season']} regular season rotation without {names}.",
        DEFINITION,
        f"Without {names}: {_split_text(split['without'])}{note}.",
        f"With {names}: {_split_text(split['with'])}.",
        *_stats_lines(split["without"], split["with"], names, note),
        f"Minutes change, without vs with: {_change_text(split['minutes_change'])}, over "
        f"{_games(n_without)} without and {_games(n_with)} with{note}.",
        f"Games without {names}, newest first:" if games else f"No stored games without {names}.",
    ]
    for game in games:
        if game["minutes"] == 0:
            lines.append(f"- {game['game_date']} {game['matchup']}: did not play ({game['minutes']} min)")
        else:
            role = "started" if game["started"] else "bench"
            lines.append(
                f"- {game['game_date']} {game['matchup']}: {role}, {game['minutes']} min"
                f"{', closed' if game['closed'] else ''}"
            )
    return ToolOutput({"season": body["season"], "player": who, "without": shown}, lines)


def _without_team_output(body: dict[str, Any], grid: bool = False) -> ToolOutput:
    split = body["without"]
    absent = split["absent"]
    n_without, n_with = split["games_without"], split["games_with"]
    note = _insufficient(split["insufficient"], n_without)
    names = _names(absent)
    # A starter's denominators are his own games on each side (his `players` entry), not the team's: he may
    # have missed some of the team's games. Looked up in the whole list, before it is trimmed to the largest
    # changes; the team's counts stand in only if the backend sends no entry for him.
    own = {p["name"]: p for p in split["players"]}
    starters = []
    for s in split["starters"]:
        mine = own.get(s["name"])
        starters.append(
            {
                "name": s["name"],
                "starts_without": s["starts_without"],
                "games_without": mine["without"]["games"] if mine else n_without,
                "starts_with": s["starts_with"],
                "games_with": mine["with"]["games"] if mine else n_with,
                **({"insufficient": mine["insufficient"]} if mine and "insufficient" in mine else {}),
            }
        )
    # Every player the backend sends, in its order (crf04/statsplus#499).
    with_stats = any("stats" in p["without"] for p in split["players"])
    players = [
        {
            "name": p["name"],
            "without": _split(p["without"]),
            "with": _split(p["with"]),
            "minutes_change": p["minutes_change"],
            **({"insufficient": p["insufficient"]} if "insufficient" in p else {}),
        }
        for p in split["players"]
    ]
    shown = {
        "absent": absent,
        "games_without": n_without,
        "games_with": n_with,
        "insufficient": split["insufficient"],
        "starters": starters,
        "players": players,
    }
    lines = [
        f"{body['team']} rotation without {names}, {body['season']} regular season: {_games(n_without)} "
        f"without and {_games(n_with)} with{note}.",
        DEFINITION,
    ]
    if starters:
        lines.append(f"Started in the {_games(n_without)} without {names}{note}, most starts first:")
        lines += [
            f"- {s['name']}: started {s['starts_without']} of {_games(s['games_without'])} without vs "
            f"{s['starts_with']} of {_games(s['games_with'])} with"
            f"{_insufficient(s.get('insufficient', False), s['games_without'])}"
            for s in starters
        ]
    else:
        lines.append(f"No listed player started in the {_games(n_without)} without {names}{note}.")
    lines.append(
        f"Every player on {body['team']}'s box score in a game without {names}: minutes per game, then stats "
        f"per game played, without vs with, largest minute change first (the order CourtAI gives){note}:"
        if with_stats
        else f"Minutes per game without vs with, each over his own games for {body['team']}, largest "
        f"change first (the order CourtAI gives){note}:"
    )
    first = len(lines)
    for p in players:
        change = (
            "not available (a side has no games)"
            if p["minutes_change"] is None
            else f"{p['minutes_change']:+.1f} min"
        )
        stats_text = (
            f"; stats per game played: {_stats_text('without', p['without'])}; {_stats_text('with', p['with'])}"
            if with_stats
            else ""
        )
        lines.append(
            f"- {p['name']}: {_side_text('without', p['without'])}; {_side_text('with', p['with'])}; "
            f"change {change}{stats_text}{_insufficient(p.get('insufficient', False), p['without']['games'])}"
        )
    output = ToolOutput({"season": body["season"], "team": body["team"], "without": shown}, lines)
    if not grid:
        return output
    return _add_split_grid(output, first, split["players"], "without", f"his games without {names}")


# --- `with` (crf04/statsplus#499) -------------------------------------------------


WITH_READING = (
    "Reading: name the `with` and `without` players and give the asked and other game counts, and any mixed "
    "games left out, as stated; for a player, give his starts, minutes and closing games in the asked vs the "
    "other games side by side, each with its games, and the minutes change as stated; for a team, say who "
    "started in the asked games and the biggest minute changes in the order given; when stats are stated, name "
    "the players whose production for the stat the user asked about moved most, each with his asked and other "
    "figures and games played. An insufficient split is said to be insufficient in the same sentence as its "
    "numbers and never presented as a finding. Use only the figures stated; do not compute differences, "
    "averages or percentages. End by offering one next step. Under 120 words, no extra sections."
)


def _counted(count: int, kind: str) -> str:
    return f"{count} {kind} game" if count == 1 else f"{count} {kind} games"


def _asked_label(split: dict[str, Any]) -> str:
    label = f"with {_names(split['with'])}"
    return f"{label} and without {_names(split['without'])}" if split["without"] else label


def _other_label(split: dict[str, Any]) -> str:
    return "every other game" if split["without"] else f"without {_names(split['with'])}"


def _with_definition(split: dict[str, Any]) -> str:
    if split["without"]:
        sides = (
            f"Asked games = games where {_names(split['with'])} played (more than 0 minutes on the team's box "
            f"score) and {_names(split['without'])} missed (0 minutes, DNP or inactive); other games = every "
            "other game."
        )
    else:
        sides = (
            f"Asked games = games where {_names(split['with'])} played (more than 0 minutes on the team's box "
            f"score); other games = games {_names(split['with'])} missed (0 minutes, DNP or inactive). A mixed "
            "game, where some named players played and others missed, is on neither side."
        )
    return (
        f"{sides} A game outside a named player's time with the team is not counted. Minutes are per game "
        "with a DNP counted as 0; started = box-score starter; closed = on court at the end of the fourth "
        "quarter. The whole season is split, not the last games."
    )


def _with_counts(split: dict[str, Any]) -> str:
    return (
        f"{_counted(split['games_asked'], 'asked')} ({_asked_label(split)}) against "
        f"{_counted(split['games_other'], 'other')} ({_other_label(split)}); "
        f"{_counted(split['games_mixed'], 'mixed')} left out"
    )


def _asked_insufficient(insufficient: bool, games_asked: int) -> str:
    if not insufficient:
        return ""
    return (
        f" (insufficient sample: {_counted(games_asked, 'asked')}, under the {MIN_WITHOUT_GAMES} needed; "
        "not a finding)"
    )


def _with_header(split: dict[str, Any]) -> dict[str, Any]:
    return {
        "with": split["with"],
        "without": split["without"],
        "games_asked": split["games_asked"],
        "games_other": split["games_other"],
        "games_mixed": split["games_mixed"],
        "insufficient": split["insufficient"],
    }


def _with_player_output(body: dict[str, Any]) -> ToolOutput:
    split = body["split"]
    games = [
        {key: g[key] for key in ("game_date", "matchup", "started", "minutes", "closed")}
        for g in split["games"]
    ]
    shown = {
        **_with_header(split),
        "asked": _split(split["asked"]),
        "other": _split(split["other"]),
        "minutes_change": split["minutes_change"],
        "games": games,
    }
    who = body["player"]
    n_asked, n_other = split["asked"]["games"], split["other"]["games"]
    note = _asked_insufficient(split["insufficient"], n_asked)
    lines = [
        f"{who['name']} ({who['team']}), {body['season']} regular season rotation {_asked_label(split)}.",
        _with_definition(split),
        f"Team games: {_with_counts(split)}.",
        f"Asked games ({_asked_label(split)}): {_split_text(split['asked'])}{note}.",
        f"Other games ({_other_label(split)}): {_split_text(split['other'])}.",
    ]
    if "stats" in split["asked"] or "stats" in split["other"]:
        lines.append(
            "Stats per game played, asked vs other games: "
            f"{_stats_text('asked', split['asked'])}; {_stats_text('other', split['other'])}{note}."
        )
    lines += [
        f"Minutes change, asked vs other: {_change_text(split['minutes_change'])}, over "
        f"{_counted(n_asked, 'asked')} and {_counted(n_other, 'other')}{note}.",
        "Asked games, newest first:" if games else "No stored asked games.",
    ]
    for game in games:
        if game["minutes"] == 0:
            lines.append(f"- {game['game_date']} {game['matchup']}: did not play ({game['minutes']} min)")
        else:
            role = "started" if game["started"] else "bench"
            lines.append(
                f"- {game['game_date']} {game['matchup']}: {role}, {game['minutes']} min"
                f"{', closed' if game['closed'] else ''}"
            )
    return ToolOutput({"season": body["season"], "player": who, "split": shown}, lines)


def _with_team_output(body: dict[str, Any], grid: bool = False) -> ToolOutput:
    split = body["split"]
    n_asked = split["games_asked"]
    note = _asked_insufficient(split["insufficient"], n_asked)
    # As in the `without` view, a starter's denominators are his own games on each side.
    own = {p["name"]: p for p in split["players"]}
    starters = []
    for s in split["starters"]:
        mine = own.get(s["name"])
        starters.append(
            {
                "name": s["name"],
                "starts_asked": s["starts_asked"],
                "games_asked": mine["asked"]["games"] if mine else n_asked,
                "starts_other": s["starts_other"],
                "games_other": mine["other"]["games"] if mine else split["games_other"],
                **({"insufficient": mine["insufficient"]} if mine and "insufficient" in mine else {}),
            }
        )
    players = [
        {
            "name": p["name"],
            "asked": _split(p["asked"]),
            "other": _split(p["other"]),
            "minutes_change": p["minutes_change"],
            **({"insufficient": p["insufficient"]} if "insufficient" in p else {}),
        }
        for p in split["players"]
    ]
    shown = {**_with_header(split), "starters": starters, "players": players}
    lines = [
        f"{body['team']} rotation {_asked_label(split)}, {body['season']} regular season: "
        f"{_with_counts(split)}{note}.",
        _with_definition(split),
    ]
    if starters:
        lines.append(f"Started in the {_counted(n_asked, 'asked')}{note}, most starts first:")
        lines += [
            f"- {s['name']}: started {s['starts_asked']} of {_counted(s['games_asked'], 'asked')} vs "
            f"{s['starts_other']} of {_counted(s['games_other'], 'other')}"
            f"{_asked_insufficient(s.get('insufficient', False), s['games_asked'])}"
            for s in starters
        ]
    else:
        lines.append(f"No listed player started in the {_counted(n_asked, 'asked')}{note}.")
    if players:
        lines.append(
            f"Every player on {body['team']}'s box score in an asked game: minutes per game, then stats per game "
            f"played, asked vs other, largest minute change first (the order CourtAI gives){note}:"
        )
    first = len(lines)
    for p in players:
        change = (
            "not available (a side has no games)"
            if p["minutes_change"] is None
            else f"{p['minutes_change']:+.1f} min"
        )
        lines.append(
            f"- {p['name']}: {_side_text('asked', p['asked'])}; {_side_text('other', p['other'])}; "
            f"change {change}; stats per game played: {_stats_text('asked', p['asked'])}; "
            f"{_stats_text('other', p['other'])}"
            f"{_asked_insufficient(p.get('insufficient', False), p['asked']['games'])}"
        )
    output = ToolOutput({"season": body["season"], "team": body["team"], "split": shown}, lines)
    if not grid:
        return output
    return _add_split_grid(
        output, first, split["players"], "asked", f"his asked games ({_asked_label(split)})"
    )


def _with_rejected(error: APIError, present: list[str]) -> ToolOutput | None:
    """A refusal that names `with`: a backend before crf04/statsplus#499 (an unknown parameter), a `with`
    name it could not resolve, or one player named in both lists. `None` for any other refusal."""

    parameters = error.details.get("parameters") or []
    if "with" in parameters and "without" in parameters:
        return ToolOutput(
            {"with_rejected": error.message},
            [
                "The same player is named in both `with` and `without`, so there is no split to read: "
                f"{error.message} Name each player in one list."
            ],
        )
    if error.details.get("parameter") == "with":
        return _name_rejected(error, "with")
    if "with" in parameters:
        return _with_unavailable(present)
    return None


def _with_unavailable(present: list[str]) -> ToolOutput:
    """A backend that cannot split by `with`: no other answer stands in for one."""

    names = _names(present)
    return ToolOutput(
        {"with_unavailable": present},
        [
            f"The rotation split with {names} is not available: CourtAI's rotation service does not read "
            "`with` yet, so no split was read and nothing here is a with answer. Ask for the split without a "
            f"player with `without`, or for one player's games with {names} with query_game_logs and `with`."
        ],
    )


PLAYER_DEFINITION = (
    "Recent is up to his current team's last {last_n} games that list him on the box score (games before a "
    "trade do not count; a listed game he missed counts as 0 minutes). Season is all his stored games. "
    "Started = box-score starter; closed = on court at the end of the fourth quarter."
)
TEAM_WINDOW_DEFINITION = (
    "Recent is his current team's last {last_n} games inside his time with it (games before a trade do not "
    "count), whether or not the box score lists him: a game he missed or sat out counts as a team game he "
    "did not play. Season is every game of each team he played for inside his time with it. Minutes, stints "
    "and minutes by period are per game played. Started = box-score starter; closed = on court at the end "
    "of the fourth quarter."
)


def _counts_team_games(body: dict[str, Any]) -> bool:
    """crf04/statsplus-backend#767 marks the player and team views `team_games_counted`: their summaries count
    team games and average over games played. Without it, the backend counts games that list him, DNPs as 0
    minutes."""

    return body.get("team_games_counted") is True


def _player_output(body: dict[str, Any]) -> ToolOutput:
    team_window = _counts_team_games(body)
    games = [
        {
            "game_date": g["game_date"],
            "matchup": g["matchup"],
            "started": g["started"],
            "minutes": g["minutes"],
            "closed": g["closed"],
            **({"on_box_score": g["on_box_score"]} if "on_box_score" in g else {}),
            # A missed game's status on its stored report (crf04/statsplus#494); null when no report lists him.
            **(
                {"injury_status": g["injury_status"], "injury_reason": g.get("injury_reason") or None}
                if g.get("injury_status")
                else {}
            ),
            "minutes_by_period": g["minutes_by_period"],
            "stints": [_stint(s) for s in g["stints"]],
        }
        for g in body["games"]
    ]
    data = {
        "season": body["season"],
        "last_n": body["last_n"],
        "player": body["player"],
        "recent": body["recent"],
        "season_summary": body["season_summary"],
        "games": games,
    }
    who = body["player"]
    recent, whole = body["recent"], body["season_summary"]
    lines = [
        f"{who['name']} ({who['team']}), {body['season']} regular season rotation.",
        (TEAM_WINDOW_DEFINITION if team_window else PLAYER_DEFINITION).format(last_n=body["last_n"]),
        _summary_line(f"Recent (up to last {body['last_n']} games)", recent, team_window),
        _summary_line(f"Season ({body['season']})", whole, team_window),
        "Recent games, newest first:",
    ]
    for game in games:
        if team_window and game.get("on_box_score") is False:
            reported = ", ".join(r for r in (game.get("injury_status"), game.get("injury_reason")) if r)
            missed = f"missed: {reported};" if reported else "missed,"
            lines.append(
                f"- {game['game_date']} {game['matchup']}: {missed} not on the box score ({game['minutes']} min)"
            )
            continue
        if game["minutes"] == 0 and not game["stints"]:
            lines.append(f"- {game['game_date']} {game['matchup']}: did not play ({game['minutes']} min)")
            continue
        role = "started" if game["started"] else "bench"
        line = (
            f"- {game['game_date']} {game['matchup']}: {role}, {game['minutes']} min"
            f"{', closed' if game['closed'] else ''}; by period {_periods(game['minutes_by_period'])}"
        )
        lines.append(line)
        if game["stints"]:
            lines.append(
                "  Stints: "
                + "; ".join(f"{s['in']} to {s['out']} ({s['minutes']} min)" for s in game["stints"])
            )
    return ToolOutput(data, lines)


def _window_text(label: str, summary: dict[str, Any]) -> str:
    counts = (
        f"over {_team_games(summary['games'])} (played {summary['played']}, starts {summary['starts']}, "
        f"closed {summary['closed']})"
    )
    if summary["minutes"] is None:
        return f"{label} {counts}, not played"
    return f"{label} {summary['minutes']} min per game played {counts}"


# --- The team grid (crf04/statsplus#504) ------------------------------------------

GRID_PARAM = ("game_logs", "true")
#: The box-score figures each grid game shows, after its date, started marker and minutes.
GRID_BOX = ("PTS", "REB", "AST", "FGA", "FG3A", "FTA")
GRID_NOT_AVAILABLE = (
    "The game-by-game grid is not available: CourtAI's rotation service does not send each player's games on the "
    "team view yet, so none is printed. query_game_logs reads one player's games."
)
# The grid's text, leaving room under the result cap for the rest of the team view. The grid is text only: its
# rows are never copied into structuredContent, which would triple its size (crf04/statsplus#521).
GRID_BUDGET = MAX_RESULT_CHARS - 30_000
# Kept free under the result cap when a grid is fitted into the room the rest of the answer leaves: the opening
# Reading line, the as-of footer and provenance, the lineup lines and the left-out line, all added after it.
RESULT_RESERVE = 10_000


def _grid_games(games: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "game_date": g["game_date"],
            "started": g["started"],
            "minutes": g["minutes"],
            "box": None if g["box"] is None else {key: g["box"].get(key) for key in GRID_BOX},
        }
        for g in games
    ]


def _figure(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _grid_cell(game: dict[str, Any]) -> str:
    box = game["box"]
    if box is None and not game["minutes"]:
        return f"{game['game_date']} DNP"
    head = f"{game['game_date']} {'S' if game['started'] else 'B'} {_figure(game['minutes'])}m"
    if box is None:
        return f"{head}, no box score"
    return (
        f"{head} {_figure(box['PTS'])}/{_figure(box['REB'])}/{_figure(box['AST'])} FGA {_figure(box['FGA'])} "
        f"FG3A {_figure(box['FG3A'])} FTA {_figure(box['FTA'])}"
    )


def _grid_legend(games: str) -> str:
    return (
        f"Under each player, {games}, newest first (the order CourtAI gives): date, S = started or B = bench, "
        "minutes, PTS/REB/AST, FGA, FG3A, FTA; DNP = he did not play (no box score)."
    )


def _grid_line(player: dict[str, Any]) -> str:
    return "  Games: " + ("; ".join(_grid_cell(g) for g in player["game_logs"]) or "none listed")


def _fit_grids(grids: list[list[dict[str, Any]]], room: int) -> list[list[dict[str, Any]] | None]:
    """The grids that fit in `room` characters, taken most-used player first (his minutes over the listed
    games, only to order them): once one does not fit, he and every less-used player are left out (`None`), so
    the players left out are the least used."""

    def used_minutes(n: int) -> float:
        return -sum(g["minutes"] or 0 for g in grids[n])

    kept: list[list[dict[str, Any]] | None] = [None] * len(grids)
    used = 0
    for n in sorted(range(len(grids)), key=used_minutes):
        size = len(_grid_line({"game_logs": grids[n]}))
        if used + size > room:
            break
        used += size
        kept[n] = grids[n]
    return kept


def _add_grid(
    output: ToolOutput, first: int, grids: list[list[dict[str, Any]]], legend: str
) -> list[list[dict[str, Any]] | None]:
    """Fit one grid per player line (the lines from `first`, one per player) into the grid budget and the room
    the rest of the answer leaves under the result cap, then print the legend before those lines and each kept
    grid under its player's line. Returns the kept grids, `None` for a player left out."""

    rest = len(output.text) + len(json.dumps(output.data))
    kept = _fit_grids(grids, min(GRID_BUDGET, MAX_RESULT_CHARS - RESULT_RESERVE - rest))
    lines = output.lines
    shown = [*lines[:first], legend]
    for n, games in enumerate(kept):
        shown.append(lines[first + n])
        if games is not None:
            shown.append(_grid_line({"game_logs": games}))
    output.lines = [*shown, *lines[first + len(kept) :]]
    return kept


def _add_split_grid(
    output: ToolOutput, first: int, players: list[dict[str, Any]], side: str, games: str
) -> ToolOutput:
    """A team split's grid (crf04/statsplus#520): each player's games on the asked `side`, in the text only
    (both sides already ride `_meta`). No grid when no player has a game. `last_n` does not apply to a split,
    so a player left out is pointed to query_game_logs."""

    logs = [p[side].get("game_logs") for p in players]
    if not any(isinstance(listed, list) and listed for listed in logs):
        return output
    grids = [_grid_games(listed or []) for listed in logs]
    kept = _add_grid(output, first, grids, _grid_legend(games))
    left_out = [p["name"] for p, grid in zip(players, kept, strict=True) if grid is None]
    if left_out:
        output.data["grid_left_out"] = left_out
        output.lines.append(
            f"Games left out to fit the size cap ({len(left_out)} players): {', '.join(left_out)}. Read one "
            "player's games with query_game_logs."
        )
    return output


def _team_output(body: dict[str, Any], grid: bool = False) -> ToolOutput:
    games = [
        {"game_date": g["game_date"], "matchup": g["matchup"], "starters": g["starters"]}
        for g in body["games"]
    ]
    # Every player the backend sends, in its order (crf04/statsplus#499).
    players = body["players"]
    # A grid needs every player's games as a list and at least one game; anything less is not available.
    has_grid = (
        grid
        and all(isinstance(p.get("game_logs"), list) for p in players)
        and any(p["game_logs"] for p in players)
    )
    shown = [{k: v for k, v in p.items() if k != "game_logs"} for p in players] if grid else players
    data = {
        "season": body["season"],
        "last_n": body["last_n"],
        "team": body["team"],
        "games": games,
        "players": shown,
    }
    lines = [
        f"{body['team']} rotation, {body['season']} regular season, last {body['last_n']} team games "
        "with rotation data.",
        f"Starters are the team's own games: its last {body['last_n']} games with rotation data, newest first:",
        *(f"- {g['game_date']} {g['matchup']}: {', '.join(g['starters'])}" for g in games),
    ]
    if not _counts_team_games(body):
        lines.append(
            "Minute changes are per player, each over his own windows (they are not the games above). Players "
            "listed were on the team's box score in at least one of those games. Recent = up to his last "
            f"{body['last_n']} games for {body['team']} that list him, where a DNP or inactive counts as 0 "
            "minutes; season = all his games, every team included. Minutes are per game; started = box-score "
            "starter; closed = on court at the end of the fourth quarter. Largest change first (the order "
            "CourtAI gives):"
        )
        first = len(lines)
        for p in shown:
            recent, whole = p["recent"], p["season_summary"]
            lines.append(
                f"- {p['name']}: recent {recent['minutes']} min over {_games(recent['games'])} "
                f"(played {recent['played']}, starts {recent['starts']}, closed {recent['closed']}); "
                f"season {whole['minutes']} min over {_games(whole['games'])} "
                f"(played {whole['played']}, starts {whole['starts']}, closed {whole['closed']}); "
                f"change {p['minutes_change']:+.1f} min"
            )
    else:
        lines.append(
            "Minute changes are per player, each over his own windows (they are not the games above). Players "
            "listed were on the team's box score in at least one of those games, or are on its roster and "
            f"missed them all. Recent = {body['team']}'s last {body['last_n']} games inside his time with it "
            "(from his first game for it); season = every game of each team he played for inside his time with "
            "it. A game he missed or sat out counts as a team game he did not play. Minutes are per game played; "
            "started = box-score starter; closed = on court at the end of the fourth quarter. Largest change "
            "first, players with no minutes change last (the order CourtAI gives):"
        )
        first = len(lines)
        for p in shown:
            change = (
                "no minutes change (no game played on a side)"
                if p["minutes_change"] is None
                else f"change {p['minutes_change']:+.1f} min"
            )
            lines.append(
                f"- {p['name']}: {_window_text('recent', p['recent'])}; "
                f"{_window_text('season', p['season_summary'])}; {change}"
            )
    output = ToolOutput(data, lines)
    if not has_grid:
        if grid:
            output.lines.append(GRID_NOT_AVAILABLE)
        return output
    legend = _grid_legend(f"his games in {body['team']}'s last {body['last_n']} games")
    grids = [_grid_games(p["game_logs"]) for p in players]
    kept = _add_grid(output, first, grids, legend)
    if left_out := [p["name"] for p, g in zip(shown, kept, strict=True) if g is None]:
        data["grid_left_out"] = left_out
        output.lines.append(
            f"Games left out to fit the size cap ({len(left_out)} players): {', '.join(left_out)}. Ask again with "
            "a smaller `last_n`, or read one player's games with query_game_logs."
        )
    return output


# --- One game ------------------------------------------------------------------


async def _game(api: StatsPlusAPI, query: str, date: str) -> ToolOutput:
    slate = await api.slate(date)
    slate_date = slate.get("slate_date") or date
    games = slate.get("games") or []
    match = resolve_game(query, games)
    if match.game is None:
        data = {"game": query, "date": slate_date, "game_candidates": match.candidates}
        if not games:
            lines = [f'No games on the {slate_date} Slate (asked for "{query}"). {EMPTY_SLATE}']
        else:
            lines = [
                f'"{query}" does not name exactly one game on the {slate_date} Slate. Games: '
                + ", ".join(match.candidates)
                + "."
            ]
        return read_from(slate, ToolOutput(data, lines))

    label = game_label(match.game)
    try:
        body = await api.rotation([("game_id", str(match.game["game_id"]))])
    except APIError as error:
        if error.status != 404 or error.details.get("reason") != "no_rotation_data":
            raise
        return ToolOutput(
            {"no_rotation_data": label, "date": slate_date},
            [
                f"CourtAI has no stored rotation for {label} on {slate_date}: the game may not have been "
                "played yet, may be in progress, or its play-by-play feed was rejected. Do not read this as "
                "nobody playing. Rotation data covers regular-season games only."
            ],
        )
    output = _game_output(body)
    output.reading = GAME_READING
    output.card = True
    return output


def _did_not_play(p: dict[str, Any]) -> bool:
    return p["minutes"] == 0 and not p["stints"]


def _game_output(body: dict[str, Any]) -> ToolOutput:
    info = body["game"]
    teams = []
    for t in body["teams"]:
        # A player with no minutes and no stints is a DNP: named once, in the server's order, never a row.
        played = [
            {
                "name": p["name"],
                "started": p["started"],
                "minutes": p["minutes"],
                "closed": p["closed"],
                "minutes_by_period": p["minutes_by_period"],
                "stints": [_stint(s) for s in p["stints"]],
            }
            for p in t["players"]
            if not _did_not_play(p)
        ]
        dnp = [p["name"] for p in t["players"] if _did_not_play(p)]
        teams.append({"team": t["team"], "players": played, "dnp": dnp})
    data = {
        "game": {
            "label": f"{info['away']} @ {info['home']}",
            "game_date": info["game_date"],
            "season": info["season"],
            "away": info["away"],
            "home": info["home"],
            "periods": info["periods"],
        },
        "teams": teams,
    }
    overtimes = info["periods"] - 4
    extra = "" if overtimes <= 0 else (", 1 overtime" if overtimes == 1 else f", {overtimes} overtimes")
    lines = [
        f"{info['away']} @ {info['home']}, {info['game_date']}, {info['season']} regular season rotation: "
        f"{info['periods']} periods{extra}.",
        "Away team first. Players run in CourtAI's order: starters, then minutes, high to low. Started = "
        "box-score starter; closed = on court at the end of the fourth quarter; a stint is one stretch on "
        "court, from the period and clock he came in to those he went out (the clock counts down).",
    ]
    for team in teams:
        lines.append(f"{team['team']}: {len(team['players'])} played, {len(team['dnp'])} DNP.")
        for p in team["players"]:
            role = "started" if p["started"] else "bench"
            stints = "; ".join(
                f"in {s['in']} \u2192 out {s['out']} ({s['minutes']} min)" for s in p["stints"]
            )
            lines.append(
                f"- {p['name']}: {role}, {p['minutes']} min, "
                f"{'closed' if p['closed'] else 'did not close'}; "
                f"by period {_periods(p['minutes_by_period'])}; stints: {stints}"
            )
        if team["dnp"]:
            lines.append(f"DNP: {', '.join(team['dnp'])}.")
    return ToolOutput(data, lines)
