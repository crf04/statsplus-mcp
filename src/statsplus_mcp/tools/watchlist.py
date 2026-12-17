"""get_watchlist, watch_players, unwatch_players and get_changes (crf04/statsplus#558).

The backend stores each user's watchlist and last check and answers "what changed" from stored data
(crf04/statsplus `docs/contracts/watchlist-changes.md`). These tools relabel its answers, never re-derive
them: every item is a stored fact, never read as a signal or a side. The MCP adds only each change's
drill-in call, the `players` filter on get_changes, and 'Name (TEAM)', which it resolves before any write and
sends as that player's id. A get_changes answer cut to fit the result cap names the rest with its `check`
token: `from_check` re-reads exactly that answer and records nothing, so no change is consumed or missed.

Every backend field name is read in the parsing section below and nowhere else.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import normalize, split_team_suffix
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput
from statsplus_mcp.tools.board_moves import EASTERN, _value_text, _when
from statsplus_mcp.tools.line_prices import BOOK_NAMES

MAX_PLAYERS = 100
# get_changes' whole result (text and structured content, as `to_result` counts it) past which later watched
# players are named, not listed: 100 watched players whose every book moved would pass the result cap.
CHANGES_BUDGET = MAX_RESULT_CHARS

WATCHLIST_DESCRIPTION = (
    "The user's CourtAI watchlist: each watched player with his team and the day he was added, and how many "
    "of the 100 it can hold. get_changes reports what changed for these players. Cannot answer: picks, "
    "predictions or probabilities; what changed (get_changes)."
)
WATCH_DESCRIPTION = (
    "Add players to the user's CourtAI watchlist (at most 100), by name, e.g. ['Jayson Tatum', 'Jalen "
    "Brunson']; 'Name (TEAM)' names the player on that team. Call it only when the user asks to watch or follow "
    "players. Each name is reported as added, already watched, not added because the watchlist is full, "
    "ambiguous (ask the user which player they mean), not on the team named (nothing is changed for it) or "
    "not found; the others still apply, and repeating "
    "the call changes nothing. Returns the watchlist after the call. Cannot answer: picks, predictions or "
    "probabilities; what changed (get_changes)."
)
UNWATCH_DESCRIPTION = (
    "Remove players from the user's CourtAI watchlist, by name; 'Name (TEAM)' names the player on that team. Call "
    "it only when the user asks to stop watching players. Each name is reported as removed, not on the "
    "watchlist, ambiguous (ask the user which player they mean), not on the team named (nothing is changed "
    "for it) or not found; the others still apply. "
    "Returns the watchlist after the call. Cannot answer: picks, predictions or probabilities."
)
CHANGES_DESCRIPTION = (
    "What changed since the user last checked, in one call: for each watched player, his own and his "
    "teammates' status changes on the official NBA injury report (old and new status, reason, report time) "
    "and each sportsbook line of his posted, moved (old and new line and prices, with when each was first "
    "seen) or pulled (its last value; when it was pulled is not stored), on one Slate date (default today). "
    "With an empty watchlist, every status change on that day's report. `players` narrows the answer to "
    "those watched players. Each call records this check, so the next call starts from it: `since` defaults "
    "to the user's previous get_changes call, else 24 hours ago, and reaches back at most 48 hours; `since` "
    "starts from a time the user names and records a check too. `from_check` (an earlier answer's check, as in "
    "its read_left_out call) re-reads exactly that answer and records nothing. 'Nothing changed' is a "
    "complete answer. Each change names the call to drill in with "
    "(get_injury_scenarios, get_spot, get_board). Facts only: never say a change favours a side. Cannot "
    "answer: picks, predictions or probabilities; DFS or prediction-market line moves; confirmed starting "
    "lineups."
)

# --- parsing: the contract's field names -------------------------------------------------------------


@dataclass(frozen=True)
class Player:
    player_id: int | None
    name: str | None
    team: str | None


@dataclass(frozen=True)
class Listing:
    players: list[tuple[Player, str | None]]  # each watched player and when he was added
    limit: int


@dataclass(frozen=True)
class Result:
    input: str
    status: str
    player: Player | None
    candidates: list[Player]


@dataclass(frozen=True)
class StatusChange:
    name: str
    team: str
    old_status: str | None
    new_status: str | None
    reason: str | None
    report_time: str | None


@dataclass(frozen=True)
class LineValue:
    line: float
    over: int | None
    under: int | None
    seen_at: str | None


@dataclass(frozen=True)
class LineChange:
    kind: str  # posted, moved or pulled
    market: str
    book: str
    old: LineValue | None
    new: LineValue | None


@dataclass(frozen=True)
class WatchedChanges:
    name: str
    team: str
    injury: StatusChange | None
    teammates: list[StatusChange]
    lines: list[LineChange]


@dataclass(frozen=True)
class Changes:
    date: str
    since: str
    since_from: str  # request, last_check or default
    checked_at: str
    check: str  # the token that re-reads this answer's window
    recorded: bool  # false for a from_check re-read
    watchlist_size: int
    players: list[WatchedChanges]
    injuries: list[StatusChange]


def _player(raw: dict[str, Any]) -> Player:
    return Player(raw.get("player_id"), raw.get("name"), raw.get("team"))


def _listing(body: dict[str, Any]) -> Listing:
    return Listing([(_player(p), p.get("added_at")) for p in body["players"]], body["limit"])


def _results(body: dict[str, Any]) -> list[Result]:
    return [
        Result(
            str(r["input"]),
            r["status"],
            _player(r["player"]) if r.get("player") else None,
            [_player(c) for c in r.get("candidates") or []],
        )
        for r in body["results"]
    ]


def _status_change(raw: dict[str, Any]) -> StatusChange:
    return StatusChange(
        raw["name"],
        raw["team"],
        raw.get("old_status"),
        raw.get("new_status"),
        raw.get("reason"),
        raw.get("report_time"),
    )


def _line_value(raw: dict[str, Any] | None) -> LineValue | None:
    if raw is None:
        return None
    return LineValue(raw["line"], raw.get("over"), raw.get("under"), raw.get("seen_at"))


def _changes(body: dict[str, Any]) -> Changes:
    return Changes(
        date=body["date"],
        since=body["since"],
        since_from=body["since_from"],
        checked_at=body["checked_at"],
        check=body["check"],
        recorded=body["recorded"],
        watchlist_size=body["watchlist_size"],
        players=[
            WatchedChanges(
                p["name"],
                p["team"],
                _status_change(p["injury"]) if p.get("injury") else None,
                [_status_change(t) for t in p.get("teammates") or []],
                [
                    LineChange(
                        line["kind"],
                        line["market"],
                        line["book"],
                        _line_value(line["old"]),
                        _line_value(line["new"]),
                    )
                    for line in p.get("lines") or []
                ],
            )
            for p in body["players"]
        ],
        injuries=[_status_change(i) for i in body["injuries"]],
    )


# --- the watchlist -----------------------------------------------------------------------------------


def _label(player: Player) -> str:
    return f"{player.name} ({player.team})" if player.team else f"{player.name} (no team this season)"


def _added_words(added_at: str | None) -> str:
    try:
        local = datetime.fromisoformat(str(added_at)).astimezone(EASTERN)
    except ValueError:
        return "added at a time not reported"
    return f"added {local.date().isoformat()}"


def _listing_output(listing: Listing) -> tuple[dict[str, Any], list[str]]:
    watched = [{"player": _label(p), "added": _added_words(at)} for p, at in listing.players]
    data = {"watching": len(watched), "watchlist_limit": listing.limit, "watchlist": watched}
    head = f"Your watchlist holds {len(watched)} of {listing.limit} players"
    if not watched:
        return data, [f"{head}: it is empty. Add players with watch_players."]
    return data, [f"{head}:", *(f"- {w['player']}, {w['added']}" for w in watched)]


async def get_watchlist(api: StatsPlusAPI) -> ToolOutput:
    data, lines = _listing_output(_listing(await api.watchlist()))
    return ToolOutput(data, lines)


_STATUS_WORDS = {
    "added": "added",
    "already_watched": "already on your watchlist",
    "limit_reached": "not added: your watchlist already holds the {limit} players it can",
    "removed": "removed",
    "not_watched": "not on your watchlist",
    "not_found": "matches no player in this season's catalog",
    "unconfirmed": "not changed: CourtAI could not look up who plays for {team} right now; try again later",
}


async def _on_team(api: StatsPlusAPI, typed: str, name: str, team: str, day: str) -> int | Result:
    """The id of the one player `name` names on `team`, else the result to report. It only reads: the
    injuries lookup resolves a name in the catalog exactly as the watchlist does (the contract), so a team
    that does not match is caught before anything is written."""

    try:
        candidates = [_player((await api.injury_history([("player", name), ("from_date", day)]))["player"])]
    except APIError as error:
        if error.status >= 500:
            return Result(typed, "unconfirmed", None, [])
        if error.status != 400 or "player" not in (error.details.get("parameters") or []):
            raise
        candidates = [_player(c) for c in error.details.get("candidates") or []]
    on_team = [c for c in candidates if (c.team or "").upper() == team]
    if len(on_team) == 1 and on_team[0].player_id is not None:
        return on_team[0].player_id
    if not candidates:
        return Result(typed, "not_found", None, [])
    if len(candidates) == 1:
        return Result(typed, "other_team", None, candidates)
    return Result(typed, "ambiguous", None, candidates)


async def edit_watchlist(
    api: StatsPlusAPI,
    post: Callable[[Sequence[str | int]], Awaitable[dict[str, Any]]],
    players: list[str],
    day: str,
) -> ToolOutput:
    """watch_players or unwatch_players: `post` is the add or the remove. A 'Name (TEAM)' reference is
    resolved first and sent as that player's id; one that names no player on TEAM is never sent."""

    results: list[Result | None] = []
    sent: list[str | int] = []
    for typed in players:
        name, team = split_team_suffix(typed)
        reference = name if team is None else await _on_team(api, typed, name, team, day)
        if isinstance(reference, Result):
            results.append(reference)
        else:
            results.append(None)
            sent.append(reference)
    body = await post(sent) if sent else await api.watchlist()
    answered = iter(_results(body) if sent else [])
    # The user's own words, never an id or the bare name sent.
    final = [
        replace(next(answered), input=typed) if result is None else result
        for result, typed in zip(results, players, strict=True)
    ]

    listing = _listing(body)
    entries, lines, choices = [], [], []
    for result in final:
        team = split_team_suffix(result.input)[1]
        who = _label(result.player) if result.player and result.player.name else result.input
        if result.status == "ambiguous":
            options = ", ".join(_label(c) for c in result.candidates)
            words = (
                f"matches {len(result.candidates)} players: {options}. Ask the user which one they mean "
                "and pass it as 'Name (TEAM)'"
            )
            choices.append(result.input)
        elif result.status == "other_team":
            words = (
                f"not changed: the only player by that name is {_label(result.candidates[0])}, not on {team}. "
                "Ask the user whether they mean him"
            )
            choices.append(result.input)
        else:
            words = _STATUS_WORDS.get(result.status, result.status).format(limit=listing.limit, team=team)
        entries.append({"player": who, "status": words})
        lines.append(f"- {who}: {words}.")
    data, listing_lines = _listing_output(listing)
    data = {"results": entries, **data}
    if choices:
        data["needs_choice"] = choices
    return ToolOutput(data, [*lines, *listing_lines])


# --- what changed ------------------------------------------------------------------------------------

_SINCE_WORDS = {
    "request": "the time you gave",
    "last_check": "your last check",
    "default": "24 hours ago: your first check",
}


def _at(value: str | None, day: str) -> str:
    words = _when(value, day)
    return words if words == "time not reported" else f"{words} ET"


def _status_item(change: StatusChange, day: str, kind: str) -> dict[str, Any]:
    return {
        "change": kind,
        "player": f"{change.name} ({change.team})",
        "old_status": change.old_status or "not listed",
        "new_status": change.new_status or "no longer listed",
        **({"reason": change.reason} if change.reason else {}),
        "report_time": f"report {_at(change.report_time, day)}",
        "drill_in": f"get_injury_scenarios(date='{day}', game='{change.team}')",
    }


def _status_line(item: dict[str, Any]) -> str:
    reason = f" ({item['reason']})" if "reason" in item else ""
    return (
        f"- {item['change']}: {item['player']} {item['old_status']} → {item['new_status']}{reason}, "
        f"{item['report_time']}. Drill in: {item['drill_in']}."
    )


def _value_words(value: LineValue, day: str) -> str:
    return f"{_value_text(value.line, value.over, value.under)} (first seen {_at(value.seen_at, day)})"


def _line_item(change: LineChange, player: WatchedChanges, day: str) -> dict[str, Any]:
    book = BOOK_NAMES.get(change.book, change.book)
    item: dict[str, Any] = {"change": f"Line {change.kind}", "line": f"{change.market} at {book}"}
    if change.kind == "posted" and change.new:
        item["new"] = _value_words(change.new, day)
    elif change.kind == "moved" and change.old and change.new:
        item["old"], item["new"] = _value_words(change.old, day), _value_words(change.new, day)
    elif change.old:  # pulled
        item["old"] = f"last {_value_words(change.old, day)}; when it was pulled is not stored"
    item["drill_in"] = (
        f"get_spot(player='{player.name}', market='{change.market}', date='{day}') or "
        f"get_board(date='{day}', market='{change.market}', game='{player.team}')"
    )
    return item


def _line_line(item: dict[str, Any]) -> str:
    values = " → ".join(item[k] for k in ("old", "new") if k in item)
    return f"- {item['change']}: {item['line']}, {values}. Drill in: {item['drill_in']}."


def _player_block(player: WatchedChanges, day: str) -> tuple[dict[str, Any], list[str]]:
    items = [_status_item(player.injury, day, "Injury")] if player.injury else []
    items += [_status_item(t, day, "Teammate injury") for t in player.teammates]
    lines = [_status_line(i) for i in items]
    lines_items = [_line_item(change, player, day) for change in player.lines]
    lines += [_line_line(i) for i in lines_items]
    entry = {"player": f"{player.name} ({player.team})", "changes": [*items, *lines_items]}
    return entry, [f"## {entry['player']}", *lines]


def _named(player: WatchedChanges, wanted: list[tuple[str, str | None]]) -> bool:
    return any(
        normalize(name) == normalize(player.name) and team in (None, player.team.upper())
        for name, team in wanted
    )


def _size(output: ToolOutput) -> int:
    """What `to_result` counts against the result cap: the text and the structured content."""

    return len(output.text) + len(json.dumps(output.data))


async def get_changes(
    api: StatsPlusAPI,
    day: str,
    since: str | None,
    players: list[str] | None = None,
    from_check: str | None = None,
) -> ToolOutput:
    found = _changes(await api.changes(day, since, from_check))
    window = f"since {_at(found.since, found.date)} ({_SINCE_WORDS.get(found.since_from, found.since_from)})"
    if since and found.since_from == "request" and _instant(since) != _instant(found.since):
        window += ", moved to 48 hours before this check, the furthest back CourtAI compares"
    data: dict[str, Any] = {
        "date": found.date,
        "since": window,
        "checked": (
            f"checked {_at(found.checked_at, found.date)}"
            if found.recorded
            else f"a re-read of the check at {_at(found.checked_at, found.date)}, which records nothing"
        ),
        "watchlist_size": found.watchlist_size,
    }
    watched = found.players
    if players and found.watchlist_size:
        wanted = [split_team_suffix(p) for p in players]
        watched = [p for p in watched if _named(p, wanted)]
        data["players_asked"] = players
        scope = f"{', '.join(players)} on your watchlist"
    elif found.watchlist_size:
        scope = f"your {found.watchlist_size} watched players"
    else:
        scope = "the injury report (0 watched players, so every status change on it)"
    opening = f"What changed for {scope} on the {found.date} Slate, {window}; {data['checked']}."
    if not watched and not found.injuries:
        data["changed"] = False
        return ToolOutput(data, [opening, "Nothing changed."])
    data["changed"] = True
    if not found.watchlist_size:
        items = [_status_item(i, found.date, "Injury") for i in found.injuries]
        data["injuries"] = items
        return ToolOutput(data, [opening, *(_status_line(i) for i in items)])
    blocks = [_player_block(player, found.date) for player in watched]
    shown = len(blocks)
    output = _changes_output(data, opening, blocks, shown, found)
    while _size(output) > CHANGES_BUDGET:
        shown -= 1
        output = _changes_output(data, opening, blocks, shown, found)
    return output


def _changes_output(
    data: dict[str, Any],
    opening: str,
    blocks: list[tuple[dict[str, Any], list[str]]],
    shown: int,
    found: Changes,
) -> ToolOutput:
    """The first `shown` watched players' changes, naming the rest with the call that reads them."""

    data = {**data, "players": [entry for entry, _ in blocks[:shown]]}
    lines = [opening, *(line for _, block in blocks[:shown] for line in block)]
    left_out = [entry["player"] for entry, _ in blocks[shown:]]
    if left_out:
        again = (
            f"get_changes(date='{found.date}', from_check='{found.check}', players={json.dumps(left_out)})"
        )
        data["players_left_out"] = left_out
        data["read_left_out"] = again
        lines.append(
            f"{len(left_out)} player{'s' if len(left_out) > 1 else ''} left out to fit this answer: "
            f"{', '.join(left_out)}. The next check starts after this one; {again} reads them as of this "
            "check and records nothing."
        )
    return ToolOutput(data, lines)


def _instant(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
