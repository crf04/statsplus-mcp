"""get_board: every posted line for one market across a Slate, one table per game (crf04/statsplus#373).

The backend's `/api/games/board` returns each game's players with that market's provider `lines` and
`line_prices` and sportsbook `book_lines`. This module pivots them into one markdown table per game, a column
per source posting the market, and pages the players. The pivoted table was the measured winner in the #373
eval (as accurate as compact JSON at half its tokens). A price is a posted fact, quoted as American odds with
its source: never a value, an edge, a consensus line or a median. A cell with both prices also has its no-vig
percent (crf04/statsplus#490): each side's implied probability over the sum of both, from that one source's two
prices, in the structured data always and in the text when the caller asks with `no_vig`. Game and player ids
never reach the text. The opaque cursor carries the slate's game order as page 1 read it (game ids) and the key
of the last row a page showed, so the next page starts after that row however the board's lines or tip times
changed in between.

With `game` and no `market`, it is one game's board in every market (crf04/statsplus#465): the game's own index
names the markets posted in it, each market's board for that game is read side by side, and each renders as the
same table the market mode draws, with no cursor: a realistic game is about a quarter of the result cap, and a
market past `GAME_BUDGET` is named, to read with `market` and `game`.

With `record` and a `market` (crf04/statsplus#651), it is one table for the whole board, no cursor: each player's
games over his line for the date as the backend counts them, the highest share of the last 10 over first. The hit
rates card (crf04/statsplus#656) draws the same rows from `_meta["courtai/board"]` (`_record_view`).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction
from typing import Any, Literal

from statsplus_mcp.api import APIError, Params
from statsplus_mcp.fan_out import all_or_first_failure
from statsplus_mcp.provenance import EASTERN, _less_fresh, merged
from statsplus_mcp.resolve import normalize, resolve_game, resolve_team, team_list, valid_date
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, read_from
from statsplus_mcp.tools import board_moves
from statsplus_mcp.tools.board_moves import side_text
from statsplus_mcp.tools.line_prices import (
    BOOK_NAMES,
    PROVIDER_NAMES,
    book_entries,
    line_text,
    provider_entries,
    stale_text,
)
from statsplus_mcp.vocabulary import MARKET_SPELLINGS, STARTED, counted

READING = (
    "Reading: quote each line and price as posted, in American odds with its source, and a no-vig percent with "
    "its source and line; never say which side or price is better, and never a value, an edge, a consensus "
    "line, a median or a no-vig percent compared with a Matchup Score. Say a stale-served or missing source in the "
    "same sentence as the lines it affects. Page with the cursor before saying a player has no line."
)
MOVES_READING = (
    f"{READING} Quote an opening or previous value with its source and time; never say a line is moving toward "
    "anything or which side a change suits."
)
PAGE_SIZE = 60
# A page with line history (crf04/statsplus#491): with every book cell moved, no-vig on and 30 pulled lines per
# book, 60 rows measured 160,008 characters, over the result cap; 40 rows with the pulled list's budget measure
# 110,173.
MOVES_PAGE_SIZE = 40
# One game's market boards read side by side, as get_slate reads its Matchups.
MAX_CONCURRENCY = 6
# Room the one-game tables may fill: under the result cap, less what the header, footer and structuredContent
# take. A realistic game is about a quarter of it; a market past it is named, to read with `market` and `game`.
GAME_BUDGET = MAX_RESULT_CHARS - 20_000
Only = Literal["all", "disagreements"]
SOURCE_NAMES = {**PROVIDER_NAMES, **BOOK_NAMES}
# A provider's `closing` status: every game read has started, so its lines are the closing set (pool semantics).
STATUS_WORDS = {"closing": "closing lines"}
# The as-of footer's source vocabulary (provenance.footer_lines): the board's `stale-served` is its `stale`, and
# `closing` is stated in words with its age, neither fresh nor stale.
FOOTER_STATUS = {"fresh": "fresh", "stale-served": "stale", "missing": "missing", "closing": "closing lines"}
LEGEND = (
    "Each cell: line over/under; — = no line, or no price on that side; a line alone = no per-pick price; "
    "≠ before a name = sources post different lines."
)
# Said only when a shown cell carries one (crf04/statsplus#496, #495), so a backend without `stale` or
# `line_labels` gets the legend it always had.
STALE_LEGEND = (
    "(stale, read N ago) after a cell = the backend marks that sportsbook quote stale, last read that long ago; "
    "Sources gives each source's newest read."
)
LABEL_LEGENDS = {
    "alternate": (
        "(alternate) = a line with no price from a source that priced a different line for the player; it does "
        "not count toward ≠."
    ),
    "unpriced": (
        "(unpriced) = a line with no price that is not that source's line for the player; it does not count "
        "toward ≠."
    ),
}
# Added to every disagreement sentence when a labelled line was left out of the comparison.
NOT_COMPARED = "not comparing lines labelled alternate or unpriced"
NO_VIG_LEGEND = (
    "(over%/under%) after a cell's prices = that source's no-vig percent: each side's implied probability "
    "divided by the sum of both sides'."
)
# structuredContent.no_vig names its cell fields once: positional cells keep a busy game's percents a third the size
# of keyed ones, so a one-game answer that fit before still fits (crf04/statsplus#490).
NO_VIG_FIELDS = ["source", "line", "over_pct", "under_pct"]
CURSOR_VERSION = 4
# A slate has at most 15 games; the recorded order also keeps games that appeared or went after page 1. A page
# whose order outgrows this emits no cursor (ORDER_FULL), so every cursor get_board writes is one it reads.
MAX_ORDER = 60
INVALID_CURSOR = (
    "`cursor` is not one get_board returned; call get_board again without `cursor` to start over."
)
RECORD_READING = (
    "Reading: quote a count as games over his line for that date, as shown (2/3 = 2 of 3 games). Call a sample "
    "small only on a row marked `small sample` (under 10 games); never a pick, a chance or a value."
)
RECORD_NEEDS_MARKET = (
    "`record` needs one `market`, e.g. 'PTS': it counts each player's games over his line in that market. "
    "Call get_board with `market` and `record: true`, with `game` or `team` to narrow it."
)
RECORD_VIEW = "courtai/board"  # the hit rates card's data, in the result's `_meta` (see `_record_view`)
ORDER_FULL = (
    f"The slate's games changed too often while paging (over {MAX_ORDER} games read); call get_board again "
    "without `cursor` to start over."
)

Read = Callable[[Params], Awaitable[dict[str, Any]]]
# A row's place in the paging order: its game's position in the cursor's recorded game order, then team, player
# name and player id (crf04/statsplus#373 contract update #2). The game order is fixed at page 1, so a tip-time
# correction between pages moves no game, and a page resumes after its last row's key, so a refresh between pages
# never skips or repeats a player present on both reads.
Key = tuple[int, str, str, int]


@dataclass(frozen=True)
class Board:
    """Which board a call reads and where its page starts; the cursor carries exactly this."""

    date: str
    market: str
    game: str | None = None  # a game's label, "GSW @ LAL"
    team: str | None = None  # a tricode
    sources: tuple[str, ...] = ()  # backend source keys
    only: Only = "all"
    order: tuple[str, ...] = ()  # game ids in paging order, recorded at page 1
    after: Key | None = None  # the last row the previous page showed
    moves: bool = False  # the sportsbooks' line history, crf04/statsplus#491
    links: bool = False  # each row's bet-slip links, read for get_spot only (crf04/statsplus#607)
    record: bool = False  # each row's games over his line, one unpaged table (crf04/statsplus#651)


def encode_cursor(board: Board) -> str:
    raw = json.dumps(
        [
            CURSOR_VERSION,
            board.date,
            board.market,
            board.game,
            board.team,
            list(board.sources),
            board.only,
            list(board.order),
            board.after,
            # Only a moves board's cursor carries the flag, so every other cursor is the one it always was.
            *([True] if board.moves else []),
        ],
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> Board | None:
    """The board a cursor pages, or None for anything get_board did not return: every field is checked."""

    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(raw, list) or len(raw) not in (9, 10) or (len(raw) == 10 and raw[9] is not True):
        return None
    version, date, market, game, team, sources, only, order, after = raw[:9]
    valid = (
        version == CURSOR_VERSION
        and isinstance(date, str)
        and valid_date(date)
        and isinstance(market, str)
        and market != ""
        and market == market.strip().upper()
        and (game is None or (isinstance(game, str) and game != ""))
        and (team is None or (isinstance(team, str) and resolve_team(team) == team))
        and isinstance(sources, list)
        and all(isinstance(s, str) and s in SOURCE_NAMES for s in sources)
        and len(set(sources)) == len(sources)
        and only in ("all", "disagreements")
        and isinstance(order, list)
        and 0 < len(order) <= MAX_ORDER
        and all(isinstance(g, str) and g != "" for g in order)
        and len(set(order)) == len(order)
        and isinstance(after, list)
        and len(after) == 4
        and type(after[0]) is int
        and 0 <= after[0] < len(order)
        and all(isinstance(part, str) for part in after[1:3])
        and type(after[3]) is int
    )
    if not valid:
        return None
    return Board(date, market, game, team, tuple(sources), only, tuple(order), tuple(after), len(raw) == 10)


async def run(
    read: Read,
    date: str | None,
    today: str,
    *,
    market: str | None,
    game: str | None,
    team: str | None,
    sources: list[str] | None,
    only: Only | None,
    cursor: str | None,
    now: datetime,
    no_vig: bool = False,
    moves: bool = False,
    links: bool = False,
    record: bool = False,
) -> ToolOutput:
    asked = _asked(date or today, market, team, sources, only or "all")
    if isinstance(asked, ToolOutput):
        return asked
    if record:
        refused = [
            name
            for name, given in (
                ("moves", moves),
                ("only", only == "disagreements"),
                ("no_vig", no_vig),
                ("cursor", cursor),
            )
            if given
        ]
        if refused:
            return _invalid(
                f"`record` answers in one table without prices or pages, so it does not take "
                f"{' or '.join(f'`{name}`' for name in refused)}; call get_board again without "
                f"{'it' if len(refused) == 1 else 'them'}."
            )
        if not asked.market:
            return _invalid(RECORD_NEEDS_MARKET)
        return await _market(read, replace(asked, game=game, record=True), now, no_vig=False, today=today)
    if cursor:
        held = decode_cursor(cursor)
        if held is None:
            return _invalid(INVALID_CURSOR)
        clash = _clash(asked, held, date, game, only)
        if clash:
            return _invalid(
                f"This cursor pages the {held.market} board for {held.date}, not {clash}; call again with only "
                "the cursor, or without it to start over."
            )
        if moves and not held.moves:
            return _invalid(
                f"This cursor pages the {held.market} board for {held.date} without line history; call get_board "
                "again with `moves: true` and no cursor to start over."
            )
        asked = held
    elif game:
        asked = Board(asked.date, asked.market, game, asked.team, asked.sources, asked.only)
    if moves and not cursor:
        asked = replace(asked, moves=True)
    if asked.moves and not asked.market:
        return _invalid(board_moves.NEEDS_MARKET)
    if not asked.market and asked.game:
        return await _one_game(read, asked, now, no_vig)
    if not asked.market:
        return await _index(read, asked, filtered=bool(team or only == "disagreements"), now=now)
    return await _market(read, replace(asked, links=links), now, no_vig)


def _asked(
    date: str, market: str | None, team: str | None, sources: list[str] | None, only: Only
) -> Board | ToolOutput:
    tricode = None
    if team:
        tricode = resolve_team(team)
        if tricode is None:
            return _invalid(f'"{team}" does not name one NBA team. Teams: {", ".join(team_list())}.')
    keys: list[str] = []
    lookup = {normalize(name): key for key, name in SOURCE_NAMES.items()} | {
        normalize(key): key for key in SOURCE_NAMES
    }
    for name in sources or []:
        key = lookup.get(normalize(name))
        if key is None:
            return _invalid(f'"{name}" is not a source. Sources: {", ".join(SOURCE_NAMES.values())}.')
        if key not in keys:
            keys.append(key)
    code = (market or "").strip().upper()
    return Board(
        date, MARKET_SPELLINGS.get(code, code), None, tricode, tuple(sorted(keys, key=_source_rank)), only
    )


def _clash(asked: Board, held: Board, date: str | None, game: str | None, only: Only | None) -> str | None:
    """The first argument the call states that the cursor's board does not have; an omitted `only` is no claim,
    an explicit `only="all"` is."""

    for name, given, kept in (
        ("date", date, held.date),
        ("market", asked.market, held.market),
        ("team", asked.team, held.team),
        ("sources", asked.sources, held.sources),
    ):
        if given and given != kept:
            return f"{name} {given if isinstance(given, str) else ', '.join(given)}"
    if only is not None and only != held.only:
        return f"only={only}"
    if game and game != held.game:
        return f"game {game}"
    return None


async def _unknown_market(read: Read, board: Board, error: APIError) -> ToolOutput:
    """A market the backend refuses, with the markets the day's index posts lines in, so the next call can
    succeed. The backend decides what a market is; the index only names them."""

    try:
        index = await read([("date", board.date)])
    except APIError:
        raise error from None
    day = index.get("date") or board.date
    markets = [str(m["market"]) for m in index.get("markets") or []]
    if not markets:
        return _invalid(f"{board.market} is not a board market, and no market has lines on {day}.")
    return _invalid(
        f"{board.market} is not a board market. Markets with lines on {day}: {', '.join(markets)}."
    )


def _invalid(message: str) -> ToolOutput:
    return ToolOutput({}, [message], error=True)


async def _index(read: Read, board: Board, *, filtered: bool, now: datetime) -> ToolOutput:
    params = [("date", board.date)]
    if board.sources:
        params.append(("sources", ",".join(board.sources)))
    body = await read(params)
    day = body.get("date") or board.date
    games = body.get("games") or []
    if not games:
        return _no_games(body, day, market=None)
    columns = _source_rows(body, now)
    markets = [
        {
            "market": m["market"],
            "players": m["players"],
            "sources": [SOURCE_NAMES.get(s, s) for s in sorted(m.get("sources") or [], key=_source_rank)],
        }
        | _unnamed(m.get("book_only_unnamed"))
        for m in body.get("markets") or []
    ]
    showing = f", showing only {_source_names(board)}" if board.sources else ""
    lines = [
        f"Board index for {day}: {counted(len(games), 'game')}, {counted(len(markets), 'market')} with posted "
        f"lines{showing}. Call get_board with `market` for one market's lines and prices.",
        "Games: " + ", ".join(f"{g['label']} ({_tip(g)})" for g in games) + ".",
        _sources_line(columns),
    ]
    if filtered:
        lines.append(
            "`team` and `only` apply to a market's table or a game's board; this index is the whole slate."
        )
    if markets:
        lines.append("Markets (players with a line; sources posting it):")
        lines += [
            f"{m['market']}: {m['players']} players; {', '.join(m['sources'])}.{_unnamed_text(m)}"
            for m in markets
        ]
    else:
        lines.append(f"CourtAI has no line for {day} yet; CourtAI does not carry every book.")
    data = {"date": day, "games": len(games), "markets": markets, "sources": columns}
    return _finish(body, ToolOutput(data, lines, reading=READING))


async def _with_links(read: Read, params: list[tuple[str, str]]) -> dict[str, Any]:
    """The board with its bet-slip links, or without them from a backend that does not take `links` yet."""

    try:
        return await read([*params, ("links", "true")])
    except APIError as error:
        if error.status == 400 and "links" in (error.details.get("parameters") or []):
            return await read(params)
        raise


async def _market(
    read: Read, board: Board, now: datetime, no_vig: bool, today: str | None = None
) -> ToolOutput:
    params: list[tuple[str, str]] = [("date", board.date), ("market", board.market)]
    if board.game:
        index = await read([("date", board.date)])
        found = _game_id(board.game, index)
        if isinstance(found, list):
            return _no_such_game(board.game, index.get("date") or board.date, found, index)
        board = replace(board, game=found[1])
        params.append(("game", found[0]))
    if board.team:
        params.append(("team", board.team))
    if board.sources:
        params.append(("sources", ",".join(board.sources)))
    if board.moves:
        params.append(("moves", "true"))
    if board.record:
        params.append(("record", "true"))
    try:
        body = await _with_links(read, params) if board.links else await read(params)
    except APIError as error:
        if board.moves and error.status == 400 and "moves" in (error.details.get("parameters") or []):
            return _no_history(board)
        if board.record and error.status == 400 and "record" in (error.details.get("parameters") or []):
            return _no_record(board)
        if error.status == 400 and "market" in (error.details.get("parameters") or []):
            return await _unknown_market(read, board, error)
        raise
    day = body.get("date") or board.date
    history = board_moves.history(body, day) if board.moves else None
    if board.moves and history is None:
        return _no_history(board)
    games = body.get("games") or []
    if not games:
        if board.team:
            slate = [g["label"] for g in (await read([("date", day)])).get("games") or []]
            if slate:
                return _team_without_lines(body, day, board, slate)
        return _no_games(body, day, market=board.market)
    columns = _source_rows(body, now)
    if board.record:
        return _record(body, board, day, games, columns, today=day == today)
    board = replace(board, order=_order(board.order, games))
    place = {game_id: i for i, game_id in enumerate(board.order)}
    rows = sorted(
        (
            (game, _row(place[_game_key(game)], game, player, board.market, now))
            for game in games
            for player in game.get("players") or []
        ),
        key=lambda pair: pair[1].key,
    )
    agreed = 0
    labelled = _labelled([row for _, row in rows])
    if board.only == "disagreements":
        kept = [(game, row) for game, row in rows if row.differs]
        agreed, rows = len(rows) - len(kept), kept
    header = [
        f"{board.market} board for {day}: {len(rows)} players in {len(games)} games. Prices are American odds "
        "as posted.",
        *_filter_lines(board, agreed, labelled),
        _sources_line(columns),
    ]
    data: dict[str, Any] = {"date": day, "market": board.market, "sources": columns, "players": len(rows)}
    data |= _unnamed((body.get("omitted") or {}).get("book_only_unnamed"))
    if board.only == "disagreements":
        data["left_out"] = agreed
    # The backend counts unnamed players across the board, not per game, so with any of them a game or board
    # without rows has no named player's line, which says nothing about whether a source quotes one.
    named = "named " if "book_only_unnamed" in data else ""
    if not rows:
        if agreed:
            header.append(
                f"No {named}player's sources post different {board.market} lines for these games and filters; each "
                f"{named}player with a {board.market} line ({agreed} in all) has the same line from every source "
                f"posting it{f', {NOT_COMPARED}' if labelled else ''}."
            )
        elif named:
            header.append(f"No named player has a {board.market} line for these games and filters.")
        else:
            header.append(
                f"CourtAI has no {board.market} line for these games and filters; CourtAI does not carry every book."
            )
        data |= {"shown": 0, "omitted": 0, "disagreements": 0, "cursor": None, "no_vig": _no_vig_data([])}
        if history is not None:
            pulled_lines, data["pulled"], left_out = board_moves.pulled(history, body, board.market)
            data |= {"pulled_left_out": left_out} if left_out else {}
            data["moves"] = board_moves.moves_data(history, [])
            header += [board_moves.coverage(history), *pulled_lines]
        header += ["", _closing(0, 0, 0, [], 0, None, _unnamed_text(data))]
        return _finish(body, ToolOutput(data, header, reading=READING if history is None else MOVES_READING))
    start = 0
    if board.after is not None:
        start = next((i for i, (_, row) in enumerate(rows) if row.key > board.after), len(rows))
    page = rows[start : start + (PAGE_SIZE if history is None else MOVES_PAGE_SIZE)]
    lines = [*header, LEGEND, *([NO_VIG_LEGEND] if no_vig else []), *_cell_legends([row for _, row in page])]
    unposted = [g["label"] for g in games if not g.get("players")]
    if unposted and not (board.game or board.team or board.sources):
        absent = (
            f"No named player has a {board.market} line" if named else f"CourtAI has no {board.market} line"
        )
        lines.append(f"{absent}: {', '.join(unposted)}.")
    order = _columns([row for _, row in rows])
    if history is not None:
        lines += board_moves.legend(history)
    moved: list[dict[str, Any]] = []
    previous = None
    percents: list[dict[str, Any]] = []
    for index, (game, row) in enumerate(page):
        if game is not previous:
            started = start + index > 0 and rows[start + index - 1][0] is game
            lines += ["", f"## {game['label']} ({_tip(game)}){' continued' if started else ''}", _head(order)]
            lines.append("|" + "---|" * (len(order) + 2))
            previous = game
        notes = board_moves.notes(history, row.moves, row.books) if history is not None else {}
        lines.append(_table_row(row, order, no_vig, notes))
        percents += _no_vig_entries(game["label"], board.market, [row], order)
        if history is not None and (
            found := board_moves.row_data(history, row.moves, row.books, game["label"], row.name, row.team)
        ):
            moved.append(found)
    end = start + len(page)
    if end < len(rows) and len(board.order) > MAX_ORDER:
        return _invalid(ORDER_FULL)
    next_cursor = encode_cursor(replace(board, after=page[-1][1].key)) if end < len(rows) else None
    later = list(dict.fromkeys(game["label"] for game, _ in rows[end:]))
    disagreements = sum(row.differs for _, row in page)
    data |= {"shown": len(page), "omitted": len(rows) - len(page), "disagreements": disagreements}
    data["cursor"] = next_cursor
    data["no_vig"] = _no_vig_data(percents)
    if history is not None:
        pulled_lines, data["pulled"], left_out = board_moves.pulled(history, body, board.market)
        data |= {"pulled_left_out": left_out} if left_out else {}
        data["moves"] = board_moves.moves_data(history, moved)
        lines += pulled_lines
    lines += [
        "",
        _closing(start, len(page), len(rows), later, disagreements, next_cursor, _unnamed_text(data)),
    ]
    output = ToolOutput(data, lines, reading=READING if history is None else MOVES_READING)
    output.parts = [row for _, row in page]
    return _finish(body, output)


def _record(
    body: dict[str, Any],
    board: Board,
    day: str,
    games: list[dict[str, Any]],
    columns: list[dict[str, Any]],
    *,
    today: bool,
) -> ToolOutput:
    """One table of every player's backend `record`, the highest share of the last 10 over first, then the season, then
    name; a player with no games sorts below every count. A row whose `record` is null has no line to count
    against and is only counted."""

    def share(window: dict[str, Any]) -> Fraction:
        return Fraction(window["over"], window["games"]) if window["games"] else Fraction(-1)

    players = [p for g in games for p in g.get("players") or []]
    counted_rows = sorted(
        (p for p in players if p.get("record")),
        key=lambda p: (
            -share(p["record"]["last_10"]),
            -share(p["record"]["season"]),
            str(p.get("name") or ""),
            str(p.get("team") or ""),
        ),
    )
    left_out = len(players) - len(counted_rows)
    season = f"{body['season']} " if body.get("season") else ""
    lines = [
        f"{board.market} games over each player's {day} line: {counted(len(counted_rows), 'player')} in "
        f"{counted(len(games), 'game')}, highest share of the last 10 over first, then the season, then name. One "
        "table: no cursor.",
        f"Counted: his {season}Regular Season games before {day}, for any team, each against that one line, not "
        "the line that game had; a game exactly on the line is not over. The line is the one most sources "
        "post.",
    ]
    if not counted_rows:
        lines = [
            f"{board.market} games over each player's {day} line: 0 players in {counted(len(games), 'game')}. No "
            "player has a line to count against in these games and sources."
        ]
    lines += [
        *_filter_lines(board, 0, False),
        _sources_line(columns),
        "Games: " + ", ".join(f"{g['label']} ({_tip(g)})" for g in games) + ".",
    ]
    if counted_rows:
        lines += [
            "",
            "| player | team | line | last 5 | last 10 | season | average |",
            "|---|---|---|---|---|---|---|",
        ]
    for player in counted_rows:
        found = player["record"]
        status = player.get("injury_status")
        windows = " | ".join(
            f"{found[w]['over']}/{found[w]['games']}" for w in ("last_5", "last_10", "season")
        )
        notes = [note for note in (status, "small sample" if found["season"]["games"] < 10 else None) if note]
        marks = f" ({', '.join(notes)})" if notes else ""
        average = "—" if found.get("average") is None else f"{found['average']:g}"
        lines.append(
            f"| {player.get('name') or 'unnamed player'}{marks} | "
            f"{player.get('team') or ''} | {line_text(found['line'])} | "
            f"{windows} | {average} |"
        )
    data: dict[str, Any] = {
        "date": day,
        "market": board.market,
        "games": len(games),
        "players": len(counted_rows),
        "sources": columns,
    }
    data |= _unnamed((body.get("omitted") or {}).get("book_only_unnamed"))
    tail = []
    if left_out:
        data["players_left_out"] = left_out
        tail.append(
            f"{counted(left_out, 'player')} left out: no line to count against (lines labelled alternate or "
            "unpriced are not used)."
        )
    if unnamed := _unnamed_text(data):
        tail.append(unnamed.strip())
    if tail:
        lines += ["", *tail]
    view = _record_view(games, counted_rows, today, None if counted_rows else lines[0])
    output = ToolOutput(data, lines, reading=RECORD_READING, card=True, meta={RECORD_VIEW: view})
    return _finish(body, output)


def _record_view(
    games: list[dict[str, Any]], counted_rows: list[dict[str, Any]], today: bool, none: str | None
) -> dict[str, Any]:
    """The hit rates card's data, card-only: the text's rows in its order, each window as [over, games], and the
    game each row is in for the card's picker, which marks tonight's games that have tipped. With no row, the text's own sentence saying why."""

    game_of = {id(p): g["label"] for g in games for p in g.get("players") or []}
    view: dict[str, Any] = {
        "today": today,
        "games": [{"label": g["label"], "note": _picker_note(g) if today else None} for g in games],
        "rows": [
            {
                "player": p.get("name") or "unnamed player",
                "team": p.get("team") or "",
                "game": game_of[id(p)],
                "status": p.get("injury_status"),
                "line": p["record"]["line"],
                **{
                    w: [p["record"][w]["over"], p["record"][w]["games"]]
                    for w in ("last_5", "last_10", "season")
                },
            }
            for p in counted_rows
        ],
    }
    return view | ({"none": none} if none else {})


def _picker_note(game: dict[str, Any]) -> str | None:
    """Tonight's game that has tipped, in the text's word: "started" while live, else its status ("final")."""

    status = game.get("status")
    return None if status in (None, "scheduled") else "started" if status == "live" else str(status)


def _no_record(board: Board) -> ToolOutput:
    data = {"date": board.date, "market": board.market}
    lines = [
        f"Games over each player's line are not available from CourtAI yet for the {board.market} board on "
        f"{board.date}. Call get_board without `record` for the lines, or query_game_logs for a player's games "
        "over a line."
    ]
    return ToolOutput(data, lines, unavailable="all")


def _no_history(board: Board) -> ToolOutput:
    data = {"date": board.date, "market": board.market}
    return ToolOutput(data, [board_moves.unavailable_text(board.market, board.date)], unavailable="all")


async def _one_game(read: Read, board: Board, now: datetime, no_vig: bool) -> ToolOutput:
    """One game's board in every market posted for it (crf04/statsplus#465): the game's index, then each market's
    board for the game, side by side. Each market's table is the market mode's, so a cell is the same numbers."""

    index = await read([("date", board.date)])
    found = _game_id(board.game or "", index)
    if isinstance(found, list):
        return _no_such_game(board.game or "", index.get("date") or board.date, found, index)
    game_id, label = found
    board = replace(board, game=label)
    sources = [("sources", ",".join(board.sources))] if board.sources else []
    game_index = await read([("date", board.date), ("game", game_id), *sources])
    day = game_index.get("date") or board.date
    game = next((g for g in game_index.get("games") or [] if _game_key(g) == game_id), None)
    if game is None:
        return _no_such_game(label, day, [str(g.get("label")) for g in index.get("games") or []], index)
    markets = [str(m["market"]) for m in game_index.get("markets") or []]
    team = [("team", board.team)] if board.team else []
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def fetch(market: str) -> dict[str, Any] | APIError:
        async with semaphore:
            try:
                return await read(
                    [("date", board.date), ("market", market), ("game", game_id), *team, *sources]
                )
            except APIError as error:
                if error.refuses_the_account:
                    raise
                return error

    bodies = await all_or_first_failure(fetch(market) for market in markets)
    read_bodies = [game_index] + [b for b in bodies if not isinstance(b, APIError)]
    merged_body = {**game_index, "sources": _least_fresh_sources(read_bodies)}
    columns = _source_rows(merged_body, now)

    sections: list[str] = []
    shown: list[dict[str, Any]] = []
    shown_rows: list[Row] = []
    percents: list[dict[str, Any]] = []
    empty: list[dict[str, Any]] = []
    failed: list[str] = []
    too_big: list[str] = []
    size = 0
    agreed = 0
    labelled = False
    for market, body in zip(markets, bodies, strict=True):
        if isinstance(body, APIError):
            failed.append(f"{market} ({body.status} {body.code})")
            continue
        unnamed = _unnamed((body.get("omitted") or {}).get("book_only_unnamed"))
        players = next(
            (g.get("players") or [] for g in body.get("games") or [] if _game_key(g) == game_id), []
        )
        rows = sorted((_row(0, game, player, market, now) for player in players), key=lambda row: row.key)
        market_labelled = _labelled(rows)
        labelled = labelled or market_labelled
        if board.only == "disagreements":
            kept = [row for row in rows if row.differs]
            agreed, rows = agreed + len(rows) - len(kept), kept
        if not rows:
            empty.append({"market": market} | unnamed | ({"labelled": True} if market_labelled else {}))
            continue
        entry = {"market": market, "players": len(rows)} | unnamed
        order = _columns(rows)
        differing = sum(row.differs for row in rows)
        section = [
            "",
            f"## {market}: {counted(len(rows), 'player')}, ≠ on {differing}.{_unnamed_text(entry)}",
            _head(order),
            "|" + "---|" * (len(order) + 2),
            *(_table_row(row, order, no_vig) for row in rows),
        ]
        section_percents = _no_vig_entries(label, market, rows, order)
        # The structured no-vig entries count too: structuredContent shares the result cap with the text.
        section_size = sum(len(line) + 1 for line in section) + len(json.dumps(section_percents))
        if too_big or size + section_size > GAME_BUDGET:
            too_big.append(market)
            continue
        size += section_size
        shown.append(entry)
        shown_rows += rows
        sections += section
        percents += section_percents

    lines = [
        f"{label} board for {day} ({_tip(game)}): {counted(len(shown), 'market')} with lines shown of "
        f"{len(markets)} posted for this game. Prices are American odds as posted.",
        *_filter_lines(replace(board, game=None), agreed, labelled),
        _sources_line(columns),
    ]
    data: dict[str, Any] = {
        "date": day,
        "game": label,
        "sources": columns,
        "markets": shown,
        "no_vig": _no_vig_data(percents),
    }
    if board.only == "disagreements":
        data["left_out"] = agreed
    if shown:
        lines += [LEGEND, *([NO_VIG_LEGEND] if no_vig else []), *_cell_legends(shown_rows)]
    lines += sections
    lines.append("")
    if empty:
        data["markets_without_rows"] = [{k: v for k, v in e.items() if k != "labelled"} for e in empty]
    for entry in empty:
        # With players the catalog cannot name, an empty table says nothing about whether a source quotes one.
        named = "named " if "book_only_unnamed" in entry else ""
        absent = (
            f"No {named}player's sources post different lines{f', {NOT_COMPARED}' if entry.get('labelled') else ''}"
            if board.only == "disagreements"
            else f"No {named}player has a line for these filters"
        )
        lines.append(f"{entry['market']}: {absent}.{_unnamed_text(entry)}")
    if failed:
        data["markets_unavailable"] = [f.split(" ")[0] for f in failed]
        lines.append(f"Unavailable (CourtAI returned an error): {', '.join(failed)}.")
    if not markets:
        lines.append(f"CourtAI has no line for {label} on {day} yet; CourtAI does not carry every book.")
    if too_big:
        data["markets_left_for_size"] = too_big
        lines.append(
            f"Left out to keep this answer under its size limit: {', '.join(too_big)}; call get_board with "
            "`market` and `game` for each."
        )
    elif not failed:
        lines.append("Every market for this game is in this one answer: no cursor.")
    output = ToolOutput(data, lines, reading=READING, unavailable="part" if failed else None)
    return _finish(merged_body, output)


def _least_fresh_sources(bodies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each source as the least fresh read of it reported it (worse status, then older retrieval; the first read on
    a tie), as `provenance.merged` picks for the footer: an answer never claims fresher lines than it read."""

    kept: dict[str, dict[str, Any]] = {}
    for body in bodies:
        for source in body.get("sources") or []:
            key = str(source.get("source"))
            if key not in kept or _staleness(source) > _staleness(kept[key]):
                kept[key] = source
    return list(kept.values())


def _staleness(source: dict[str, Any]) -> tuple[int, float]:
    return _less_fresh({**source, "status": FOOTER_STATUS.get(source.get("status"), source.get("status"))})


def _game_key(game: dict[str, Any]) -> str:
    return str(game.get("game_id") or game.get("label") or "")


def _order(recorded: tuple[str, ...], games: list[dict[str, Any]]) -> tuple[str, ...]:
    """The paging order: the games page 1 recorded, in that order, then each game new since, in the contract's
    order (tip, then label) as of the page that first reads it. A cursor carries the extended order on, so a later
    tip change moves no game a page has already placed. A recorded game that has gone stays, holding no rows."""

    new = sorted(
        (g for g in games if _game_key(g) not in recorded),
        key=lambda g: (str(g.get("tip") or ""), str(g.get("label") or ""), _game_key(g)),
    )
    return recorded + tuple(dict.fromkeys(_game_key(g) for g in new))


def _game_id(label: str, index: dict[str, Any]) -> tuple[str, str] | list[str]:
    """The Slate game a label names, as (id, label); else the game labels to choose from."""

    games = []
    for game in index.get("games") or []:
        away, _, home = str(game.get("label") or "").partition(" @ ")
        games.append({**game, "away_team": {"tricode": away}, "home_team": {"tricode": home}})
    match = resolve_game(label, games)
    if match.game is None:
        return match.candidates
    return str(match.game["game_id"]), match.game["label"]


def _no_such_game(game: str, day: str, candidates: list[str], index: dict[str, Any]) -> ToolOutput:
    if not candidates:
        return _no_games(index, day, market=None)
    data = {"game": game, "date": day, "game_candidates": candidates}
    lines = [f'"{game}" does not name exactly one game on the {day} slate. Games: {", ".join(candidates)}.']
    return read_from(index, ToolOutput(data, lines))


def _team_without_lines(body: dict[str, Any], day: str, board: Board, slate: list[str]) -> ToolOutput:
    """An empty board on a day with games: the team is off, or plays in a game the `game` filter left out."""

    where = f"is not in {board.game}" if any(board.team in g.split(" @ ") for g in slate) else "has no game"
    data = {"date": day, "market": board.market, "team": board.team, "slate_games": slate}
    lines = [
        f"{board.team} {where} on the {day} slate, so no {board.market} lines. Games: {', '.join(slate)}."
    ]
    return read_from(body, ToolOutput(data, lines))


def _no_games(body: dict[str, Any], day: str, market: str | None) -> ToolOutput:
    data: dict[str, Any] = {"date": day, "games": 0}
    if market:
        data |= {"market": market, "no_vig": _no_vig_data([])}
    suffix = f", so no {market} board" if market else ""
    lines = [f"The {day} slate has 0 games{suffix}; ask the user which date they mean."]
    return read_from(body, ToolOutput(data, lines))


@dataclass(frozen=True)
class Row:
    key: Key
    name: str
    team: str
    status: str | None
    cells: dict[str, list[dict[str, Any]]]  # column name -> its entries, in the backend's order
    books: frozenset[str]
    moves: Any = None  # the backend's `moves` for the row, by sportsbook key, with `moves: true`
    links: Any = None  # the backend's `bet_links` for the row, by source key

    @property
    def differs(self) -> bool:
        """Whether the sources post different lines, leaving out a line the backend labels as not its source's
        line for the player (crf04/statsplus#495)."""

        return len({e["line"] for entries in self.cells.values() for e in entries if "label" not in e}) > 1


def _row(place: int, game: dict[str, Any], player: dict[str, Any], market: str, now: datetime) -> Row:
    """One player's entries by column: providers through `provider_entries`, books through `book_entries`,
    the shapes get_matchup reads, so a cell and get_matchup's posted lines are the same numbers. A player outside
    the Player Pool has book entries only, so every provider column reads —."""

    def per_market(value: Any) -> Any:
        return {key: {market: v} for key, v in value.items()} if isinstance(value, dict) else None

    cells: dict[str, list[dict[str, Any]]] = {}
    for entry in provider_entries(
        per_market(player.get("lines")),
        per_market(player.get("line_prices")),
        market,
        per_market(player.get("line_labels")),
    ):
        cells.setdefault(entry["provider"], []).append(entry)
    books = (book_entries({market: player.get("book_lines")}, market, now) or {}).get("books", [])
    for entry in books:
        cells.setdefault(entry["book"], []).append(entry)
    status = player.get("injury_status")
    name, team = str(player.get("name") or "unnamed player"), str(player.get("team") or "")
    player_id = player.get("player_id")
    return Row(
        (place, team, name, player_id if type(player_id) is int else 0),
        name,
        team,
        status if isinstance(status, str) and status else None,
        cells,
        frozenset(entry["book"] for entry in books),
        player.get("moves"),
        player.get("bet_links"),
    )


def _source_rank(key: str) -> tuple[int, int, str]:
    """Providers first, in `provider_entries`' order, then books; an unknown key after its kind's."""

    if key in PROVIDER_NAMES:
        return 0, list(PROVIDER_NAMES).index(key), key
    if key in BOOK_NAMES:
        return 1, list(BOOK_NAMES).index(key), key
    return 2, 0, key


def _columns(rows: list[Row]) -> list[str]:
    """One column per source that posts a line on this board, so a market no book posts has no book column."""

    order = list(PROVIDER_NAMES.values()) + list(BOOK_NAMES.values())
    books = {name for row in rows for name in row.books}
    present = {name for row in rows for name in row.cells}
    return sorted(present, key=lambda n: (n in books, order.index(n) if n in order else len(order), n))


def _head(order: list[str]) -> str:
    return "| " + " | ".join(["player", "team", *order]) + " |"


def _table_row(row: Row, order: list[str], no_vig: bool, notes: dict[str, str] | None = None) -> str:
    name = ("≠ " if row.differs else "") + row.name + (f" ({row.status})" if row.status else "")
    notes = notes or {}
    cells = [
        ", ".join(_entry_text(e, no_vig) for e in row.cells[c]) + (f" {notes[c]}" if c in notes else "")
        if c in row.cells
        else "—"
        for c in order
    ]
    return "| " + " | ".join([name, row.team, *cells]) + " |"


def _entry_text(entry: dict[str, Any], no_vig: bool) -> str:
    line = line_text(entry["line"])
    stale = f" ({stale_text(entry)})" if entry.get("stale") else ""
    if entry["over"] is None and entry["under"] is None:
        return line + (f" ({entry['label']})" if "label" in entry else "") + stale
    text = f"{line} {side_text(entry['over'])}/{side_text(entry['under'])}"
    percents = _no_vig(entry) if no_vig else None
    return (f"{text} ({percents[0]:.1f}%/{percents[1]:.1f}%)" if percents else text) + stale


def _cell_legends(rows: list[Row]) -> list[str]:
    entries = [e for row in rows for entries in row.cells.values() for e in entries]
    labels = {e.get("label") for e in entries}
    return [STALE_LEGEND] * any(e.get("stale") for e in entries) + [
        text for label, text in LABEL_LEGENDS.items() if label in labels
    ]


def _labelled(rows: list[Row]) -> bool:
    return any("label" in e for row in rows for entries in row.cells.values() for e in entries)


def _no_vig(entry: dict[str, Any]) -> tuple[float, float] | None:
    """One entry's no-vig over and under percent, to one decimal, from its own two prices: each side's implied
    probability over their sum. The under is the over's complement, so the pair always sums to 100. None
    without both prices: a one-sided entry is never paired with another entry's price."""

    if entry["over"] is None or entry["under"] is None:
        return None
    over, under = _implied(entry["over"]), _implied(entry["under"])
    percent = round(100 * over / (over + under), 1)
    return percent, round(100 - percent, 1)


def _implied(price: int) -> float:
    return 100 / (price + 100) if price > 0 else -price / (100 - price)


def _no_vig_data(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"fields": NO_VIG_FIELDS, "rows": rows}


def _no_vig_entries(game: str, market: str, rows: list[Row], order: list[str]) -> list[dict[str, Any]]:
    """Each row's no-vig cells as `NO_VIG_FIELDS`, in the table's column order; a row with no two-sided cell has
    none."""

    found = []
    for row in rows:
        cells = [
            [column, entry["line"], *percents]
            for column in order
            for entry in row.cells.get(column, [])
            if (percents := _no_vig(entry))
        ]
        if cells:
            found.append(
                {"game": game, "market": market, "player": row.name, "team": row.team, "cells": cells}
            )
    return found


def _tip(game: dict[str, Any]) -> str:
    try:
        tip = datetime.fromisoformat(str(game.get("tip"))).astimezone(EASTERN).strftime("%-I:%M %p ET")
    except ValueError:
        tip = "tip time not reported"
    # The backend calls a game live once its tip passes, over or not (crf04/statsplus#646).
    status = STARTED if game.get("status") == "live" else game.get("status")
    return tip if status in (None, "scheduled") else f"{tip}; {status}, closing lines"


def _source_rows(body: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    """Each source's status as the backend gives it, and its age in whole minutes when it was retrieved."""

    found = []
    for source in sorted(body.get("sources") or [], key=lambda s: _source_rank(str(s.get("source")))):
        key = str(source.get("source"))
        entry: dict[str, Any] = {"source": SOURCE_NAMES.get(key, key), "status": source.get("status")}
        try:
            at = datetime.fromisoformat(str(source.get("retrieved_at")))
        except ValueError:
            at = None
        if at is not None and at.tzinfo is not None:
            entry["age_minutes"] = max(0, int((now - at).total_seconds() // 60))
        found.append(entry)
    return found


def _source_text(source: dict[str, Any]) -> str:
    age = f", {source['age_minutes']} min old" if "age_minutes" in source else ""
    return f"{source['source']} {STATUS_WORDS.get(source['status'], source['status'])}{age}"


def _sources_line(columns: list[dict[str, Any]]) -> str:
    if not columns:
        return "Sources: none reported."
    return "Sources (status, age): " + "; ".join(_source_text(s) for s in columns) + "."


def _filter_lines(board: Board, agreed: int, labelled: bool) -> list[str]:
    parts = [f"game {board.game}"] if board.game else []
    parts += [f"team {board.team}"] if board.team else []
    if board.sources:
        parts.append(f"sources {_source_names(board)}")
    if board.only == "disagreements":
        parts.append(
            f"only players whose sources post different lines{f', {NOT_COMPARED}' if labelled else ''} ({agreed} "
            "players whose sources post the same line left out)"
        )
    return [f"Filters: {'; '.join(parts)}."] if parts else []


def _source_names(board: Board) -> str:
    return ", ".join(SOURCE_NAMES[s] for s in board.sources)


def _closing(
    before: int,
    shown: int,
    total: int,
    later: list[str],
    disagreements: int,
    cursor: str | None,
    unnamed: str = "",
) -> str:
    after = total - before - shown
    if before or after:
        parts = [f"{before} before this page"] if before else []
        parts += [f"{after} on later pages, in {', '.join(later)}"] if after else []
        omitted = f"Omitted: {before + after} players ({'; '.join(parts)})."
    else:
        omitted = "Omitted: 0 players."
    page = f'Next page: cursor "{cursor}".' if cursor else "Last page: no cursor."
    span = f" (players {before + 1}-{before + shown})" if shown else ""
    return (
        f"Shown: {shown} of {total} players{span}. {omitted} ≠ on {disagreements} of the {shown} shown.{unnamed} "
        f"{page}"
    )


def _unnamed(count: Any) -> dict[str, int]:
    """The backend's count of players a sportsbook quotes whom the athlete catalog cannot name; kept only when
    some are left out, since those players are never rows."""

    return {"book_only_unnamed": count} if type(count) is int and count > 0 else {}


def _unnamed_text(data: dict[str, Any]) -> str:
    count = data.get("book_only_unnamed")
    if not count:
        return ""
    who = (
        "1 player with a sportsbook line isn't"
        if count == 1
        else f"{count} players with sportsbook lines aren't"
    )
    return f" {who} shown because CourtAI's player catalog can't name them."


def _finish(body: dict[str, Any], output: ToolOutput) -> ToolOutput:
    """The answer, its as-of footer stating each source's status and age beside any backend provenance."""

    output = read_from(body, output)
    sources = {
        SOURCE_NAMES.get(str(s.get("source")), str(s.get("source"))): {
            "status": FOOTER_STATUS.get(s.get("status"), s.get("status")),
            "retrieved_at": s.get("retrieved_at"),
        }
        for s in sorted(body.get("sources") or [], key=lambda s: _source_rank(str(s.get("source"))))
    }
    output.as_of = merged([output.as_of, {"generation": [], "sources": sources}])
    return output
