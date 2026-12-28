"""get_bet_links: the bet-slip links for the picks a user names, in one call.

The backend's `/games/board?links=true` gives each row the links its sources have at the line the row shows
(crf04/statsplus#607). This module reads that board once per distinct market, finds each pick's row and lists
the asked side's link at each source with the line and price it opens. A source at another line than the one
asked for is listed and marked, never passed off as the asked line. A pick that cannot be linked says why, and
the others still answer. Which pick, side or source to take is the user's: nothing here ranks one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from statsplus_mcp.api import APIError
from statsplus_mcp.fan_out import all_or_first_failure
from statsplus_mcp.resolve import Candidate, needs_choice_lines, resolve_player
from statsplus_mcp.results import ToolOutput
from statsplus_mcp.tools.board import SOURCE_NAMES, Read, Row, _finish, _least_fresh_sources, _no_games, _row
from statsplus_mcp.tools.game_logs import MAX_LINE
from statsplus_mcp.tools.line_prices import line_text, price_text, stale_text
from statsplus_mcp.tools.matchup import MarketArg
from statsplus_mcp.tools.spot import LINK_NAMES

READING = (
    "Reading: give each link as a clickable link with its source, line and price. Where a link opens another line "
    "than the one asked for, say so beside it. A link only fills the slip: the user reviews and places the bet "
    "there. Never say which pick, side or source to take, and never call a price better."
)
MAX_PICKS = 10
Side = Literal["over", "under"]


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    player: Annotated[
        str,
        Field(
            min_length=1,
            description="Player name, e.g. 'Cade Cunningham'. Use 'Name (TEAM)' to pick between namesakes.",
        ),
    ]
    market: Annotated[MarketArg, Field(description="The pick's market, e.g. 'PTS' or 'REB'.")]
    side: Annotated[
        Side | None,
        Field(description="The side the user named. Omit it when they named none: both are linked."),
    ] = None
    line: Annotated[
        float | None,
        Field(
            ge=0,
            le=MAX_LINE,
            allow_inf_nan=False,
            description="The line the user named, e.g. 24.5; omit for each source's posted line.",
        ),
    ] = None


async def run(read: Read, date: str, picks: list[Pick], now: datetime) -> ToolOutput:
    markets = list(dict.fromkeys(pick.market for pick in picks))

    async def fetch(market: str) -> dict[str, Any] | APIError:
        try:
            return await read([("date", date), ("market", market), ("links", "true")])
        except APIError as error:
            if error.refuses_the_account:
                raise
            return error

    boards = dict(zip(markets, await all_or_first_failure(fetch(m) for m in markets), strict=True))
    bodies = [body for body in boards.values() if not isinstance(body, APIError)]
    if not bodies:
        raise next(error for error in boards.values() if isinstance(error, APIError))
    day = bodies[0].get("date") or date
    if len(bodies) == len(boards) and not any(body.get("games") for body in bodies):
        return _no_games(bodies[0], day, market=None)

    rows = {
        market: [
            (game, _row(0, game, player, market, now))
            for game in body.get("games") or []
            for player in game.get("players") or []
        ]
        for market, body in boards.items()
        if not isinstance(body, APIError)
    }
    # Everyone posted in any market read, so one name never means two players in one call.
    posted = [Candidate(row.name, row.team, _player_id(row)) for found in rows.values() for _, row in found]

    lines = [f"Bet slip links for {day}. Prices are American odds as posted."]
    found: list[dict[str, Any]] = []
    for pick in picks:
        board = boards[pick.market]
        entry, told = _pick(pick, board if isinstance(board, APIError) else rows[pick.market], posted, day)
        found.append(entry)
        lines += ["", *told]
    output = ToolOutput(
        {"date": day, "picks": found},
        lines,
        reading=READING,
        unavailable="part" if len(bodies) < len(boards) else None,
    )
    return _finish({**bodies[0], "sources": _least_fresh_sources(bodies)}, output)


def _player_id(row: Row) -> int:
    return row.key[3]


def _pick(
    pick: Pick, board: list[tuple[dict[str, Any], Row]] | APIError, posted: list[Candidate], day: str
) -> tuple[dict[str, Any], list[str]]:
    """One pick's structured entry and its lines."""

    asked = " ".join([pick.market, *([pick.side] if pick.side else [])])
    if pick.line is not None:
        asked += f" {line_text(pick.line)}"

    def without(status: str, *told: str, **more: Any) -> tuple[dict[str, Any], list[str]]:
        return {"player": pick.player, "asked": asked, "status": status, **more}, [
            f"## {pick.player}, {asked}: {status}",
            *told,
        ]

    if isinstance(board, APIError):
        return without("unavailable", f"CourtAI returned an error ({board.status} {board.code}).")
    match = resolve_player(pick.player, posted)
    if match.needs_choice:
        return without(
            "needs_choice", *needs_choice_lines(pick.player, match), needs_choice=match.needs_choice
        )
    found = next(
        ((game, row) for game, row in board if match.player and _player_id(row) == match.player.key), None
    )
    if found is None:
        return without("no line", f"CourtAI has no posted {pick.market} line for that name on {day}.")

    game, row = found
    started = game.get("status") not in (None, "scheduled")
    links = [] if started else _links(row, pick)
    status = "game started" if started else "linked" if links else "no link"
    entry = {"player": row.name, "team": row.team, "game": game["label"], "asked": asked, "status": status}
    told = [f"## {row.name} ({row.team}), {game['label']}, {asked}: {status}"]
    if started:
        return entry, [*told, "His game has started, so CourtAI has no links for it."]
    entry["links"] = links
    told += [_link_text(link) for link in links]
    unlinked = _unlinked(row, pick)
    if unlinked:
        entry["posted_without_link"] = unlinked
        told += ["CourtAI has no link at:", *(_unlinked_text(posted) for posted in unlinked)]
    return entry, told


def _unlinked(row: Row, pick: Pick) -> list[dict[str, Any]]:
    """Each line a source without a link posts for him, the asked line's before any other line's. A line the
    backend labels as not that source's line for him is left out."""

    linked = {SOURCE_NAMES.get(key, key) for key in row.links or {}}
    found = []
    for source, cells in row.cells.items():
        if source in linked:
            continue
        for cell in cells:
            if "label" in cell:
                continue
            posted: dict[str, Any] = {"source": source, "line": cell["line"]}
            if cell.get("stale"):
                posted["stale"] = stale_text(cell)
            if pick.line is not None and cell["line"] != pick.line:
                posted["different_line"] = f"not the {line_text(pick.line)} asked for"
            found.append(posted)
    return sorted(found, key=lambda posted: "different_line" in posted)


def _unlinked_text(posted: dict[str, Any]) -> str:
    return f"- {posted['source']} posts {line_text(posted['line'])}{_notes(posted)}"


def _links(row: Row, pick: Pick) -> list[dict[str, Any]]:
    """The asked side's link at each source, or both sides', the asked line's before any other line's."""

    found = []
    for key, urls in (row.links or {}).items():
        cells = row.cells.get(SOURCE_NAMES.get(key, key))
        if not cells:
            continue
        cell = cells[0]
        for side in (pick.side,) if pick.side else ("over", "under"):
            link = {
                "source": LINK_NAMES.get(key, SOURCE_NAMES.get(key, key)),
                "side": side,
                "line": cell["line"],
                "price": None if cell[side] is None else price_text(cell[side]),
                "url": urls[side],
            }
            if cell.get("stale"):
                link["stale"] = stale_text(cell)
            if pick.line is not None and cell["line"] != pick.line:
                link["different_line"] = f"not the {line_text(pick.line)} asked for"
            found.append(link)
    return sorted(found, key=lambda link: "different_line" in link)


def _link_text(link: dict[str, Any]) -> str:
    price = link["price"] or "no price"
    return (
        f"- {link['source']} {link['side']} {line_text(link['line'])}, {price}{_notes(link)}: {link['url']}"
    )


def _notes(posted: dict[str, Any]) -> str:
    return "".join(f" ({posted[key]})" for key in ("different_line", "stale") if key in posted)
