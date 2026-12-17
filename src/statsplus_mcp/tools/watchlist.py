"""get_watchlist, watch_players, unwatch_players and get_changes (crf04/statsplus#558).

The backend stores each user's watchlist and last check and answers "what changed" from stored data
(crf04/statsplus `docs/contracts/watchlist-changes.md`). These tools relabel its answers, never re-derive
them: every item is a stored fact, never read as a signal or a side. The MCP adds only each change's
drill-in call and 'Name (TEAM)' for namesakes, which it sends as the matching candidate's id.

Every backend field name is read in the parsing section below and nowhere else.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.resolve import split_team_suffix
from statsplus_mcp.results import ToolOutput
from statsplus_mcp.tools.board_moves import EASTERN, _value_text, _when
from statsplus_mcp.tools.line_prices import BOOK_NAMES

MAX_PLAYERS = 100
# get_changes' text past which later watched players are named, not listed: 100 watched players whose every
# book moved would pass the result cap.
CHANGES_BUDGET = 120_000

WATCHLIST_DESCRIPTION = (
    "The user's CourtAI watchlist: each watched player with his team and the day he was added, and how many "
    "of the 100 it can hold. get_changes reports what changed for these players. Cannot answer: picks, "
    "predictions or probabilities; what changed (get_changes)."
)
WATCH_DESCRIPTION = (
    "Add players to the user's CourtAI watchlist (at most 100), by name, e.g. ['Jayson Tatum', 'Jalen "
    "Brunson']; 'Name (TEAM)' picks between namesakes. Call it only when the user asks to watch or follow "
    "players. Each name is reported as added, already watched, not added because the watchlist is full, "
    "ambiguous (ask the user which player they mean) or not found; the others still apply, and repeating "
    "the call changes nothing. Returns the watchlist after the call. Cannot answer: picks, predictions or "
    "probabilities; what changed (get_changes)."
)
UNWATCH_DESCRIPTION = (
    "Remove players from the user's CourtAI watchlist, by name; 'Name (TEAM)' picks between namesakes. Call "
    "it only when the user asks to stop watching players. Each name is reported as removed, not on the "
    "watchlist, ambiguous (ask the user which player they mean) or not found; the others still apply. "
    "Returns the watchlist after the call. Cannot answer: picks, predictions or probabilities."
)
CHANGES_DESCRIPTION = (
    "What changed since the user last checked, in one call: for each watched player, his own and his "
    "teammates' status changes on the official NBA injury report (old and new status, reason, report time) "
    "and each sportsbook line of his posted, moved (old and new line and prices, with when each was first "
    "seen) or pulled (its last value; when it was pulled is not stored), on one Slate date (default today). "
    "With an empty watchlist, every status change on that day's report. `since` defaults to the user's "
    "previous get_changes call, else 24 hours ago, and reaches back at most 48 hours; every call becomes the "
    "new last check. 'Nothing changed' is a complete answer. Each change names the call to drill in with "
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
}


async def edit_watchlist(
    post: Callable[[Sequence[str | int]], Awaitable[dict[str, Any]]], players: list[str]
) -> ToolOutput:
    """watch_players or unwatch_players: `post` is the add or the remove. A 'Name (TEAM)' reference is sent
    as the name; when the backend finds it ambiguous and exactly one candidate plays for TEAM, that
    candidate is sent again by id, so the user never has to see one."""

    references = [split_team_suffix(p) for p in players]
    body = await post([name for name, _ in references])
    results = _results(body)
    picks = {
        index: chosen[0].player_id
        for index, (result, (_, team)) in enumerate(zip(results, references, strict=True))
        if team
        and result.status == "ambiguous"
        and len(chosen := [c for c in result.candidates if (c.team or "").upper() == team]) == 1
    }
    if picks:
        body = await post(list(picks.values()))
        for index, result in zip(picks, _results(body), strict=True):
            results[index] = result
    # The user's own words, never an id or the bare name sent.
    results = [replace(r, input=typed) for r, typed in zip(results, players, strict=True)]

    listing = _listing(body)
    entries, lines, choices = [], [], []
    for result in results:
        who = _label(result.player) if result.player and result.player.name else result.input
        if result.status == "ambiguous":
            options = ", ".join(_label(c) for c in result.candidates)
            words = (
                f"matches {len(result.candidates)} players: {options}. Ask the user which one they mean "
                "and pass it as 'Name (TEAM)'"
            )
            choices.append(result.input)
        else:
            words = _STATUS_WORDS.get(result.status, result.status).format(limit=listing.limit)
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


async def get_changes(api: StatsPlusAPI, day: str, since: str | None) -> ToolOutput:
    found = _changes(await api.changes(day, since))
    window = f"since {_at(found.since, found.date)} ({_SINCE_WORDS.get(found.since_from, found.since_from)})"
    if since and found.since_from == "request" and _instant(since) != _instant(found.since):
        window += ", moved to 48 hours before this check, the furthest back CourtAI compares"
    data: dict[str, Any] = {
        "date": found.date,
        "since": window,
        "checked": f"checked {_at(found.checked_at, found.date)}",
        "watchlist_size": found.watchlist_size,
    }
    scope = (
        f"your {found.watchlist_size} watched players"
        if found.watchlist_size
        else "the injury report (0 watched players, so every status change on it)"
    )
    opening = f"What changed for {scope} on the {found.date} Slate, {window}; {data['checked']}."
    if not found.players and not found.injuries:
        data["changed"] = False
        return ToolOutput(data, [opening, "Nothing changed."])
    data["changed"] = True
    lines = [opening]
    if found.watchlist_size:
        entries, left_out = [], []
        size = len(opening)
        for player in found.players:
            entry, block = _player_block(player, found.date)
            block_size = sum(len(line) + 1 for line in block)
            if left_out or size + block_size > CHANGES_BUDGET:
                left_out.append(entry["player"])
                continue
            entries.append(entry)
            lines += block
            size += block_size
        data["players"] = entries
        if left_out:
            data["players_left_out"] = len(left_out)
            lines.append(
                f"{len(left_out)} player{'s' if len(left_out) > 1 else ''} left out to fit this answer: {', '.join(left_out)}. Their changes are "
                f"counted as seen; call get_changes again with since='{found.since}' to read them."
            )
    else:
        items = [_status_item(i, found.date, "Injury") for i in found.injuries]
        data["injuries"] = items
        lines += [_status_line(i) for i in items]
    return ToolOutput(data, lines)


def _instant(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
