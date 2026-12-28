"""get_board (crf04/statsplus-mcp#179, crf04/statsplus#373), called as a client calls it, against `/api/games/board`
fixtures built from the contract the lead pinned for #373 (the backend lands it in crf04/statsplus-backend#639).

The fixture Slate is 2026-10-29: BKN @ BOS (live) and GSW @ LAL. PrizePicks is stale-served and Kalshi
missing; Polymarket posts no PTS line, so it gets no column. The clock is 23:00 UTC that day.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import UTC, datetime
from typing import Any, get_args

import httpx
import pytest

from fixture_api import (
    FixtureTransport,
    board_params,
    lines_of,
    load,
    size_of,
    strip_opening,
    text_of,
)
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter
from statsplus_mcp.tools.matchup import Market

pytestmark = pytest.mark.anyio

DATE = "2026-10-29"
NOW = datetime(2026, 10, 29, 23, 0, tzinfo=UTC)
BODIES = {
    None: "board-2026-10-29.json",
    "PTS": "board-2026-10-29-pts.json",
    "FG3A": "board-2026-10-29-fg3a.json",
}
SOURCES = (
    "Sources (status, age): PrizePicks stale-served, 214 min old; Underdog fresh, 12 min old; Dabble fresh, "
    "10 min old; Polymarket fresh, 15 min old; Kalshi missing; Novig fresh, 1 min old; DraftKings fresh, 2 min "
    "old; FanDuel fresh, 1 min old."
)
LEGEND = (
    "Each cell: line over/under; — = no line, or no price on that side; a line alone = no per-pick price; ≠ "
    "before a name = sources post different lines."
)
FOOTER = [
    "Data as of: Underdog retrieved under 1 hour ago, Dabble retrieved under 1 hour ago, Polymarket retrieved "
    "under 1 hour ago, Novig retrieved under 1 hour ago, DraftKings retrieved under 1 hour ago, FanDuel "
    "retrieved under 1 hour ago.",
    "Stale: PrizePicks (retrieved 3 hours ago). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    "Unavailable: Kalshi.",
]
PTS_HEAD = "| player | team | PrizePicks | Underdog | Dabble | Novig | DraftKings | FanDuel |"
PTS_RULE = "|---|---|---|---|---|---|---|---|"
DEMIN = "| ≠ Egor Dëmin | BKN | 10.5 | 10.5 +110/-136 | 10.5 -122/-122 | — | 9.5 -119/-107 | 10.5 +106/-136 |"
WILLIAMS = "| ≠ Robert Williams III (Out) | BOS | — | — | — | — | 6.5 +107/-137 | 5.5 -130/+102 |"
DONCIC = "| ≠ Luka Dončić | LAL | 32.5 | — | 33.5 -122/-122 | — | 32.5 -114/-112 | — |"


def board_api(bodies: dict[str | None, Any] | None = None) -> FixtureTransport:
    """`/games/board` by its `market` parameter, as the backend answers it; any other market is its 400."""

    served = bodies or {market: load(name) for market, name in BODIES.items()}

    def handle(request: httpx.Request) -> httpx.Response:
        market = request.url.params.get("market")
        if market not in served:
            error = {
                "code": "invalid_input",
                "message": "The board market must be a catalog market such as PTS.",
                "details": {"parameters": ["market"]},
            }
            return httpx.Response(400, json={"error": error})
        return httpx.Response(200, json=served[market])

    return FixtureTransport({"/games/board": handle})


@pytest.fixture
def board(call):
    async def run(arguments: dict[str, Any], via: FixtureTransport | None = None, **options: Any):
        return await call("get_board", arguments, via=via or board_api(), clock=NOW.timestamp, **options)

    return run


# --- the index ---------------------------------------------------------------


async def test_the_index_lists_each_market_with_its_players_and_sources_and_each_sources_age(board):
    transport = board_api()
    result = await board({"date": DATE}, via=transport)

    assert lines_of(result) == [
        "Board index for 2026-10-29: 2 games, 2 markets with posted lines. Call get_board with `market` for one "
        "market's lines and prices.",
        "Games: BKN @ BOS (7:30 PM ET; started, not known if over, closing lines), GSW @ LAL (10:00 PM ET).",
        SOURCES,
        "Markets (players with a line; sources posting it):",
        "PTS: 6 players; PrizePicks, Underdog, Dabble, Novig, DraftKings, FanDuel.",
        "FG3A: 3 players; PrizePicks, Underdog.",
        *FOOTER,
    ]
    assert board_params(transport) == [{"date": DATE}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- one market's table ------------------------------------------------------


async def test_pts_is_one_table_per_game_with_a_column_per_posting_provider_then_book(board):
    transport = board_api()
    result = await board({"date": DATE, "market": "pts"}, via=transport)

    assert lines_of(result) == [
        "PTS board for 2026-10-29: 6 players in 2 games. Prices are American odds as posted.",
        SOURCES,
        LEGEND,
        "",
        "## BKN @ BOS (7:30 PM ET; started, not known if over, closing lines)",
        PTS_HEAD,
        PTS_RULE,
        DEMIN,
        "| Michael Porter Jr. | BKN | — | 21.5 -112/-112 | 21.5 -120/+120 | — | 21.5 -125/-102 | 21.5 -122/— |",
        "| Jayson Tatum (Questionable) | BOS | 25.5 | 25.5 -120/-103 | 25.5 -122/-122 | — | — | — |",
        WILLIAMS,
        "",
        "## GSW @ LAL (10:00 PM ET)",
        PTS_HEAD,
        PTS_RULE,
        "| Stephen Curry | GSW | 26.5 | 26.5 -115/-106 | 26.5 -122/-122 | 26.5 -102/-110 | 26.5 -110/-116 | "
        "26.5 -113/-113 |",
        DONCIC,
        "",
        "Shown: 6 of 6 players (players 1-6). Omitted: 0 players. ≠ on 3 of the 6 shown. Last page: no cursor.",
        *FOOTER,
    ]
    assert board_params(transport) == [{"date": DATE, "market": "PTS"}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_structured_content_is_counts_sources_and_no_vig_cells_never_rows(board):
    result = await board({"date": DATE, "market": "PTS"})

    data = {k: v for k, v in result.structured_content.items() if k not in ("data_as_of", "data_age")}
    assert data == {
        "date": DATE,
        "market": "PTS",
        "sources": [
            {"source": "PrizePicks", "status": "stale-served", "age_minutes": 214},
            {"source": "Underdog", "status": "fresh", "age_minutes": 12},
            {"source": "Dabble", "status": "fresh", "age_minutes": 10},
            {"source": "Polymarket", "status": "fresh", "age_minutes": 15},
            {"source": "Kalshi", "status": "missing"},
            {"source": "Novig", "status": "fresh", "age_minutes": 1},
            {"source": "DraftKings", "status": "fresh", "age_minutes": 2},
            {"source": "FanDuel", "status": "fresh", "age_minutes": 1},
        ],
        "players": 6,
        "shown": 6,
        "omitted": 0,
        "disagreements": 3,
        "cursor": None,
        "no_vig": no_vig(PTS_NO_VIG),
    }


async def test_a_market_only_providers_post_has_no_sportsbook_columns(board):
    result = await board({"date": DATE, "market": "FG3A"})

    lines = lines_of(result)
    assert lines[4:7] == [
        "## BKN @ BOS (7:30 PM ET; started, not known if over, closing lines)",
        "| player | team | PrizePicks | Underdog |",
        "|---|---|---|---|",
    ]
    assert lines[7:13] == [
        "| Egor Dëmin | BKN | 2.5 | — |",
        "",
        "## GSW @ LAL (10:00 PM ET)",
        "| player | team | PrizePicks | Underdog |",
        "|---|---|---|---|",
        "| Stephen Curry | GSW | 11.5 | 11.5 +105/-135 |",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_game_with_no_line_for_the_market_is_named(board):
    body = load(BODIES["FG3A"])
    body["games"].append(
        {
            "game_id": "0022600124",
            "label": "DET @ CHA",
            "tip": "2026-10-30T00:00:00Z",
            "status": "scheduled",
            "players": [],
        }
    )
    result = await board({"date": DATE, "market": "FG3A"}, via=board_api({"FG3A": body}))

    assert lines_of(result)[:4] == [
        "FG3A board for 2026-10-29: 3 players in 3 games. Prices are American odds as posted.",
        SOURCES,
        LEGEND,
        "CourtAI has no FG3A line: DET @ CHA.",
    ]


async def test_an_out_player_stays_on_the_board_labelled_out(board):
    result = await board({"date": DATE, "market": "PTS", "team": "Celtics"})

    assert WILLIAMS in lines_of(result)


async def test_a_stale_served_source_is_stated_in_the_header_and_the_footer(board):
    body = load(BODIES["PTS"])
    dabble = next(s for s in body["sources"] if s["source"] == "dabble")
    dabble.update(status="stale-served", retrieved_at="2026-10-29T17:00:00Z")
    result = await board({"date": DATE, "market": "PTS"}, via=board_api({"PTS": body}))

    lines = lines_of(result)
    assert "; Dabble stale-served, 360 min old; " in lines[1]
    assert lines[-2] == (
        "Stale: PrizePicks (retrieved 3 hours ago), Dabble (retrieved 6 hours ago). "
        "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
    )


async def test_no_ids_reach_the_text_or_the_structured_content(board):
    result = await board({"date": DATE, "market": "PTS", "game": "GSW @ LAL"})

    rendered = text_of(result) + json.dumps(result.structured_content)
    assert "0022600" not in rendered
    for player_id in ("1641734", "1629008", "1628369", "1629057", "201939", "1629029"):
        assert player_id not in rendered


# --- filters -----------------------------------------------------------------


async def test_game_team_and_sources_are_resolved_and_sent_to_the_backend(board):
    transport = board_api()
    result = await board(
        {
            "date": DATE,
            "market": "PTS",
            "game": "Warriors at Lakers",
            "team": "Lakers",
            "sources": ["draftkings", "Dabble"],
        },
        via=transport,
    )

    assert board_params(transport) == [
        {"date": DATE},
        {"date": DATE, "market": "PTS", "game": "0022600123", "team": "LAL", "sources": "dabble,draftkings"},
    ]
    assert lines_of(result)[1] == "Filters: game GSW @ LAL; team LAL; sources Dabble, DraftKings."


async def test_a_game_not_on_the_slate_lists_the_slates_games(board):
    result = await board({"date": DATE, "market": "PTS", "game": "DET @ CHA"})

    assert lines_of(result) == [
        '"DET @ CHA" does not name exactly one game on the 2026-10-29 slate. Games: BKN @ BOS, GSW @ LAL.'
    ]


async def test_an_unknown_source_or_team_is_an_invalid_argument(board):
    source = await board({"date": DATE, "market": "PTS", "sources": ["Bovada"]})
    team = await board({"date": DATE, "market": "PTS", "team": "Sonics"})

    assert source.is_error and text_of(source) == (
        '"Bovada" is not a source. Sources: PrizePicks, Underdog, Dabble, Polymarket, Kalshi, Novig, '
        "DraftKings, FanDuel, BetMGM, Caesars, BetRivers, Fanatics, ProphetX, Pinnacle, Hard Rock."
    )
    assert (
        team.is_error
        and text_of(team) == '"Sonics" does not name one NBA team; pass a tricode such as "LAL".'
    )


async def test_only_disagreements_keeps_players_whose_sources_post_different_lines(board):
    result = await board({"date": DATE, "market": "PTS", "only": "disagreements"})

    lines = lines_of(result)
    assert lines[:2] == [
        "PTS board for 2026-10-29: 3 players in 2 games. Prices are American odds as posted.",
        "Filters: only players whose sources post different lines (3 players whose sources post the same line "
        "left out).",
    ]
    # Novig's only PTS line is Stephen Curry's, and his sources agree, so the column goes with him.
    assert [line for line in lines if line.startswith("| ")] == [
        "| player | team | PrizePicks | Underdog | Dabble | DraftKings | FanDuel |",
        "| ≠ Egor Dëmin | BKN | 10.5 | 10.5 +110/-136 | 10.5 -122/-122 | 9.5 -119/-107 | 10.5 +106/-136 |",
        "| ≠ Robert Williams III (Out) | BOS | — | — | — | 6.5 +107/-137 | 5.5 -130/+102 |",
        "| player | team | PrizePicks | Underdog | Dabble | DraftKings | FanDuel |",
        "| ≠ Luka Dončić | LAL | 32.5 | — | 33.5 -122/-122 | 32.5 -114/-112 | — |",
    ]
    assert result.structured_content["left_out"] == 3
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_boards_market_codes_are_the_codes_get_matchups_posted_lines_use(call, board):
    codes = list(get_args(Market))
    matchup = load("matchup-injuries-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["lines"]["dabble"] = dict.fromkeys(codes, 10.5)
    cade["line_prices"]["dabble"] = {code: {"over": -122, "under": +102} for code in codes}
    via = FixtureTransport()
    via.matchups["0022501151"] = matchup
    posted = await call(
        "get_matchup", {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}, via=via
    )

    index = load(BODIES[None])
    index["markets"] = [{"market": code, "players": 1, "sources": ["dabble"]} for code in codes]
    transport = board_api({None: index, **dict.fromkeys(codes, load(BODIES["PTS"]))})
    listed = await board({"date": DATE}, via=transport)
    for code in codes:
        asked = await board({"date": DATE, "market": code.lower()}, via=transport)
        assert lines_of(asked)[0].startswith(f"{code} board for 2026-10-29: "), text_of(asked)

    matchup_codes = sorted(m["market"] for m in posted.structured_content["posted_lines"])
    listed_codes = sorted(
        line.split(": ")[0] for line in lines_of(listed) if line.endswith(" players; Dabble.")
    )
    sent_codes = sorted(params["market"] for params in board_params(transport) if "market" in params)
    assert matchup_codes == listed_codes == sent_codes == sorted(codes)


# --- paging ------------------------------------------------------------------

GAMES = [
    ("ATL @ BOS", 16),
    ("BKN @ CHA", 14),
    ("CHI @ CLE", 15),
    ("DAL @ DEN", 17),
    ("DET @ GSW", 13),
    ("HOU @ IND", 15),
    ("LAC @ LAL", 15),
    ("MEM @ MIA", 16),
    ("MIL @ MIN", 14),
    ("NOP @ NYK", 15),
]
PROVIDERS = ("prizepicks", "underdog", "dabble", "polymarket", "kalshi", "novig")
BOOKS = ("draftkings", "fanduel", "betmgm", "williamhill_us", "betrivers", "fanatics")


def full_slate(differs: int | None = 3) -> dict[str, Any]:
    """150 players in 10 games in the contract's order (each game's away players, then its home players), every
    provider and book posting; every `differs`th player's Dabble line is a point higher, so sources post
    different lines for players 3, 6, 9, ... (None: every source agrees)."""

    games, number = [], 0
    for index, (label, count) in enumerate(GAMES):
        players = []
        for slot in range(count):
            number += 1
            line = 10.5 + slot
            players.append(
                {
                    "player_id": 1_600_000 + number,
                    "name": f"Player {number:03d}",
                    "team": label.split(" @ ")[slot * 2 >= count],
                    "injury_status": None,
                    "lines": {
                        p: line + (1 if p == "dabble" and differs and number % differs == 0 else 0)
                        for p in PROVIDERS
                    },
                    "line_prices": {p: {"over": -122, "under": +102} for p in PROVIDERS if p != "prizepicks"},
                    "book_lines": {
                        "as_of": "2026-10-29T22:59:00Z",
                        "closing": False,
                        "books": [
                            {
                                "book": b,
                                "line": line,
                                "over": -115,
                                "under": -105,
                                "updated_at": "2026-10-29T22:59:00Z",
                            }
                            for b in BOOKS
                        ],
                    },
                }
            )
        games.append(
            {
                "game_id": f"00226002{index:02d}",
                "label": label,
                "tip": "2026-10-29T23:00:00Z",
                "status": "scheduled",
                "players": players,
            }
        )
    sources = [
        {
            "source": s,
            "kind": "provider" if s in PROVIDERS else "sportsbook",
            "status": "fresh",
            "retrieved_at": "2026-10-29T22:59:00Z",
        }
        for s in PROVIDERS + BOOKS
    ]
    return {"date": DATE, "season": "2026-27", "games": games, "sources": sources, "players_total": 150}


def names(result) -> list[str]:
    rows = [line for line in lines_of(result) if line.startswith("| ") and not line.startswith("| player")]
    return [row.split(" | ")[0].removeprefix("| ").removeprefix("≠ ") for row in rows]


def closing(result) -> str:
    return next(line for line in lines_of(result) if line.startswith("Shown: "))


CURSOR = re.compile(r'Next page: cursor "([A-Za-z0-9_-]+)"\.$')


async def test_a_ten_game_slate_pages_by_cursor_with_no_player_lost_or_repeated(board):
    transport = board_api({"PTS": full_slate()})
    cache = SharedCache(clock=NOW.timestamp)
    seen: list[str] = []
    pages = []
    arguments: dict[str, Any] = {"date": DATE, "market": "PTS"}
    while True:
        result = await board(arguments, via=transport, cache=cache)
        assert not result.is_error, text_of(result)
        assert size_of(result) < 150_000
        assert missing_from_text(result.structured_content, text_of(result)) == []
        pages.append(result)
        seen += names(result)
        found = CURSOR.search(closing(result))
        if found is None:
            break
        arguments = {"cursor": found.group(1)}

    assert seen == [f"Player {n:03d}" for n in range(1, 151)]
    assert [len(names(page)) for page in pages] == [60, 60, 30]
    assert CURSOR.sub("", closing(pages[0])) == (
        "Shown: 60 of 150 players (players 1-60). Omitted: 90 players (90 on later pages, in DAL @ DEN, DET @ "
        "GSW, HOU @ IND, LAC @ LAL, MEM @ MIA, MIL @ MIN, NOP @ NYK). ≠ on 20 of the 60 shown. "
    )
    assert CURSOR.sub("", closing(pages[1])) == (
        "Shown: 60 of 150 players (players 61-120). Omitted: 90 players (60 before this page; 30 on later pages, "
        "in MEM @ MIA, MIL @ MIN, NOP @ NYK). ≠ on 20 of the 60 shown. "
    )
    assert closing(pages[2]) == (
        "Shown: 30 of 150 players (players 121-150). Omitted: 120 players (120 before this page). ≠ on 10 of the "
        "30 shown. Last page: no cursor."
    )
    # Page 2 opens mid-game: DAL @ DEN's last two players, under a heading that says so.
    assert "## DAL @ DEN (7:00 PM ET) continued" in lines_of(pages[1])
    # The three pages read the board once.
    assert board_params(transport) == [{"date": DATE, "market": "PTS"}]


async def test_a_cursor_for_another_board_is_refused(board):
    first = await board({"date": DATE, "market": "PTS"}, via=board_api({"PTS": full_slate()}))
    cursor = CURSOR.search(closing(first)).group(1)

    other = await board({"market": "REB", "cursor": cursor}, via=board_api({"PTS": full_slate()}))
    assert other.is_error
    assert text_of(other) == (
        "This cursor pages the PTS board for 2026-10-29, not market REB; call again with only the cursor, or "
        "without it to start over."
    )
    garbled = await board({"cursor": "not-a-cursor"})
    assert garbled.is_error


async def test_one_call_counts_once_against_the_limits_though_it_reads_the_board_twice(board):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=NOW.timestamp)
    transport = board_api()
    arguments = {"date": DATE, "market": "PTS", "game": "GSW @ LAL"}
    first = await board(arguments, via=transport, limiter=limiter)
    second = await board(arguments, via=transport, limiter=limiter)

    assert not first.is_error
    assert len(board_params(transport)) == 2
    assert second.structured_content["limit_reached"]["window"] == "minute"


# --- empty and errors --------------------------------------------------------


async def test_an_empty_slate_says_so(board):
    empty = {"date": DATE, "season": "2026-27", "games": [], "sources": [], "markets": []}
    via = board_api({None: empty, "PTS": {**empty, "players_total": 0}})
    index = await board({"date": DATE}, via=via)
    pts = await board({"date": DATE, "market": "PTS"}, via=via)

    assert lines_of(index) == ["The 2026-10-29 slate has 0 games; ask the user which date they mean."]
    assert lines_of(pts) == [
        "The 2026-10-29 slate has 0 games, so no PTS board; ask the user which date they mean."
    ]
    for result in (index, pts):
        assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_team_off_the_slate_is_not_an_empty_slate(board):
    none = {"date": DATE, "season": "2026-27", "games": [], "sources": [], "markets": [], "players_total": 0}
    via = board_api({None: load(BODIES[None]), "PTS": none})
    result = await board({"date": DATE, "market": "PTS", "team": "SAC"}, via=via)

    text = lines_of(result)[0]
    assert "0 games" not in text
    assert text.startswith("SAC has no game on the 2026-10-29 slate, so no PTS lines. Games: ")
    assert "GSW @ LAL" in text
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_team_outside_the_named_game_is_not_said_to_be_off(board):
    none = {"date": DATE, "season": "2026-27", "games": [], "sources": [], "markets": [], "players_total": 0}
    via = board_api({None: load(BODIES[None]), "PTS": none})
    result = await board({"date": DATE, "market": "PTS", "team": "BOS", "game": "GSW @ LAL"}, via=via)

    assert lines_of(result)[0].startswith(
        "BOS is not in GSW @ LAL on the 2026-10-29 slate, so no PTS lines. Games: "
    )


async def test_an_unknown_market_names_the_markets_posted_that_day(board):
    transport = board_api()
    result = await board({"date": DATE, "market": "points"}, via=transport)

    assert result.is_error
    assert text_of(result) == "POINTS is not a board market. Markets with lines on 2026-10-29: PTS, FG3A."
    assert board_params(transport) == [{"date": DATE, "market": "POINTS"}, {"date": DATE}]


async def test_an_unknown_market_on_a_day_without_lines_says_no_market_has_any(board):
    empty = {"date": DATE, "season": "2026-27", "games": [], "sources": [], "markets": [], "players_total": 0}
    result = await board({"date": DATE, "market": "XYZ"}, via=board_api({None: empty}))

    assert result.is_error
    assert text_of(result) == "XYZ is not a board market, and no market has lines on 2026-10-29."


async def test_an_unknown_market_keeps_the_backends_refusal_when_the_index_fails(board):
    refusal = {
        "code": "invalid_input",
        "message": "The board market must be a catalog market such as PTS.",
        "details": {"parameters": ["market"]},
    }

    def handle(request: httpx.Request) -> httpx.Response:
        if "market" in request.url.params:
            return httpx.Response(400, json={"error": refusal})
        return httpx.Response(503, json={"error": {"code": "unavailable", "message": "Down."}})

    result = await board({"date": DATE, "market": "points"}, via=FixtureTransport({"/games/board": handle}))

    assert result.is_error
    assert "The board market must be a catalog market such as PTS." in text_of(result)
    assert "Down." not in text_of(result)


async def test_a_market_the_backend_accepts_is_read_though_no_other_tool_lists_it(board):
    fg2a = {**load(BODIES["PTS"]), "market": "FG2A"}
    result = await board({"date": DATE, "market": "fg2a"}, via=board_api({"FG2A": fg2a}))

    assert not result.is_error
    assert (
        lines_of(result)[0]
        == "FG2A board for 2026-10-29: 6 players in 2 games. Prices are American odds as posted."
    )


# --- the backend's own body (crf04/statsplus-backend#641) -----------------------

# A PTS body crf04/statsplus-backend#641 returned: 2026-01-15, GSW @ LAL live with a closing DraftKings quote,
# BOS @ NYK scheduled, PrizePicks stale-served. Jordan Walsh, outside the Player Pool with sportsbook lines only, was
# added from the 2026-10-28 contract change. The clock is 00:00 UTC on the 16th.
BACKEND_NOW = datetime(2026, 1, 16, 0, 0, tzinfo=UTC)
WALSH = "| Jordan Walsh | BOS | — | — | 6.5 -110/-110 | 6.5 -114/-106 |"
BACKEND_TABLES = [
    "",
    "## GSW @ LAL (6:30 PM ET; started, not known if over, closing lines)",
    "| player | team | PrizePicks | Dabble | DraftKings | FanDuel |",
    "|---|---|---|---|---|---|",
    "| Stephen Curry | GSW | — | 29.5 -122/-104 | 29.5 -115/-105 | — |",
    "| LeBron James | LAL | — | 24.5 -115/-111 | — | — |",
    "",
    "## BOS @ NYK ({tip})",
    "| player | team | PrizePicks | Dabble | DraftKings | FanDuel |",
    "|---|---|---|---|---|---|",
    "| ≠ Jayson Tatum (Questionable) | BOS | 28.5 | 27.5 -122/-104 | 27.5 -128/+100 | 28.5 -105/-115 |",
    WALSH,
    "| Jalen Brunson (Out) | NYK | 26.5 | 26.5 -120/-106 | — | — |",
    "",
    "Shown: 5 of 5 players (players 1-5). Omitted: 0 players. ≠ on 1 of the 5 shown. Last page: no cursor.",
]


def tables(tip: str) -> list[str]:
    return [line.format(tip=tip) for line in BACKEND_TABLES]


async def test_the_backends_own_pts_body_renders_as_posted(call):
    transport = board_api({"PTS": load("board-2026-01-15-pts.json")})
    result = await call(
        "get_board", {"date": "2026-01-15", "market": "PTS"}, via=transport, clock=BACKEND_NOW.timestamp
    )

    assert lines_of(result) == [
        "PTS board for 2026-01-15: 5 players in 2 games. Prices are American odds as posted.",
        "Sources (status, age): PrizePicks stale-served, 20 min old; Dabble fresh, 2 min old; DraftKings fresh, "
        "3 min old; FanDuel fresh, 6 min old.",
        LEGEND,
        *tables("7:30 PM ET"),
        "Data as of: Dabble retrieved under 1 hour ago, DraftKings retrieved under 1 hour ago, FanDuel retrieved "
        "under 1 hour ago.",
        "Stale: PrizePicks (retrieved under 1 hour ago). "
        "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_slate_whose_games_have_all_started_states_each_providers_closing_lines(call):
    body = load("board-2026-01-15-pts.json")
    body["games"][1]["status"] = "live"
    for source in body["sources"]:
        if source["kind"] == "provider":
            source["status"] = "closing"
    transport = board_api({"PTS": body})
    result = await call(
        "get_board", {"date": "2026-01-15", "market": "PTS"}, via=transport, clock=BACKEND_NOW.timestamp
    )

    assert lines_of(result) == [
        "PTS board for 2026-01-15: 5 players in 2 games. Prices are American odds as posted.",
        "Sources (status, age): PrizePicks closing lines, 20 min old; Dabble closing lines, 2 min old; "
        "DraftKings fresh, 3 min old; FanDuel fresh, 6 min old.",
        LEGEND,
        *tables("7:30 PM ET; started, not known if over, closing lines"),
        "Data as of: PrizePicks closing lines, retrieved under 1 hour ago, Dabble closing lines, retrieved under 1 "
        "hour ago, DraftKings retrieved under 1 hour ago, FanDuel retrieved under 1 hour ago.",
    ]
    assert [s["status"] for s in result.structured_content["sources"]] == [
        "closing",
        "closing",
        "fresh",
        "fresh",
    ]
    assert result.structured_content["data_age"]["state"] == "fresh"
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_player_outside_the_player_pool_is_a_row_with_only_book_cells(call):
    transport = board_api({"PTS": load("board-2026-01-15-pts.json")})
    clock = BACKEND_NOW.timestamp
    everyone = await call("get_board", {"date": "2026-01-15", "market": "PTS"}, via=transport, clock=clock)
    differing = await call(
        "get_board",
        {"date": "2026-01-15", "market": "PTS", "only": "disagreements"},
        via=transport,
        clock=clock,
    )

    # His two books post the same line, so no ≠, and only=disagreements leaves him out with the agreeing players.
    assert WALSH in lines_of(everyone)
    assert "Jordan Walsh" not in text_of(differing)
    assert lines_of(differing)[1] == (
        "Filters: only players whose sources post different lines (4 players whose sources post the same line "
        "left out)."
    )
    for result in (everyone, differing):
        assert missing_from_text(result.structured_content, text_of(result)) == []


# --- the `sources` filter narrows the backend's `sources` and counts -------------


def dabble_only(body: dict[str, Any]) -> dict[str, Any]:
    """The body as the backend answers `sources=dabble`: only Dabble's status, and only what Dabble posts."""

    body["sources"] = [s for s in body["sources"] if s["source"] == "dabble"]
    if "markets" in body:
        body["markets"] = [{"market": "PTS", "players": 5, "sources": ["dabble"]}]
    return body


async def test_a_sources_filter_narrows_the_index_and_says_which_sources_it_shows(board):
    transport = board_api({None: dabble_only(load(BODIES[None]))})
    result = await board({"date": DATE, "sources": ["Dabble"]}, via=transport)

    assert board_params(transport) == [{"date": DATE, "sources": "dabble"}]
    assert lines_of(result) == [
        "Board index for 2026-10-29: 2 games, 1 market with posted lines, showing only Dabble. Call get_board "
        "with `market` for one market's lines and prices.",
        "Games: BKN @ BOS (7:30 PM ET; started, not known if over, closing lines), GSW @ LAL (10:00 PM ET).",
        "Sources (status, age): Dabble fresh, 10 min old.",
        "Markets (players with a line; sources posting it):",
        "PTS: 5 players; Dabble.",
        "Data as of: Dabble retrieved under 1 hour ago.",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- a cursor resumes after the last row it showed: refreshes, namesakes, explicit filters, forged cursors ---------

INVALID_CURSOR = (
    "`cursor` is not one get_board returned; call get_board again without `cursor` to start over."
)


def player(number: int, team: str, line: float = 10.5, name: str | None = None) -> dict[str, Any]:
    return {
        "player_id": 1_600_000 + number,
        "name": name or f"Player {number:03d}",
        "team": team,
        "injury_status": None,
        "lines": {"dabble": line},
        "line_prices": {"dabble": {"over": -122, "under": +102}},
        "book_lines": None,
    }


def refreshed(change) -> dict[str, Any]:
    """The 150-player board after a refresh: every Dabble line half a point lower, then `change` applied."""

    body = full_slate()
    for game in body["games"]:
        for row in game["players"]:
            row["lines"]["dabble"] -= 0.5
    change({game["label"]: game["players"] for game in body["games"]})
    return body


def page_two_refresh(players: dict[str, list[dict[str, Any]]]) -> None:
    del players["ATL @ BOS"][1]  # Player 002, shown on page 1
    players["MEM @ MIA"].insert(8, player(151, "MEM"))  # after page 1's last row (Player 060, DAL @ DEN)


def page_three_refresh(players: dict[str, list[dict[str, Any]]]) -> None:
    page_two_refresh(players)
    del players["HOU @ IND"][3]  # Player 079, shown on page 2
    players["ATL @ BOS"].insert(0, player(0, "ATL"))  # before page 2's last row: never shown


async def test_paging_while_the_board_refreshes_shows_each_player_present_throughout_exactly_once(board):
    bodies = {"PTS": full_slate()}
    transport = board_api(bodies)
    first = await board({"date": DATE, "market": "PTS"}, via=transport)
    bodies["PTS"] = refreshed(page_two_refresh)
    second = await board({"cursor": CURSOR.search(closing(first)).group(1)}, via=transport)
    bodies["PTS"] = refreshed(page_three_refresh)
    third = await board({"cursor": CURSOR.search(closing(second)).group(1)}, via=transport)

    for result in (first, second, third):
        assert not result.is_error, text_of(result)
        assert missing_from_text(result.structured_content, text_of(result)) == []
    seen = names(first) + names(second) + names(third)
    assert sorted(seen) == [f"Player {n:03d}" for n in range(1, 152)]
    assert names(second)[:2] == ["Player 061", "Player 062"]
    # Page 2 reads the refreshed lines: Dabble half a point lower than every other source.
    assert lines_of(second)[7] == (
        "| ≠ Player 061 | DEN | 25.5 | 25.5 -122/+102 | 25 -122/+102 | 25.5 -122/+102 | 25.5 -122/+102 | "
        "25.5 -122/+102 | 25.5 -115/-105 | 25.5 -115/-105 | 25.5 -115/-105 | 25.5 -115/-105 | 25.5 -115/-105 | "
        "25.5 -115/-105 |"
    )
    assert names(third)[0] == "Player 120"
    assert CURSOR.sub("", closing(second)) == (
        "Shown: 60 of 150 players (players 60-119). Omitted: 90 players (59 before this page; 31 on later pages, "
        "in MEM @ MIA, MIL @ MIN, NOP @ NYK). ≠ on 59 of the 60 shown. "
    )
    assert closing(third) == (
        "Shown: 31 of 150 players (players 120-150). Omitted: 119 players (119 before this page). ≠ on 31 of the "
        "31 shown. Last page: no cursor."
    )
    assert len(board_params(transport)) == 3  # each page read the board as it was then


async def test_namesakes_on_one_team_page_apart_by_their_player_ids(board, monkeypatch):
    monkeypatch.setattr("statsplus_mcp.tools.board.PAGE_SIZE", 1)
    body = full_slate()
    body["games"] = body["games"][:1]
    body["games"][0]["players"] = [
        player(1, "BOS", 6.5, "Jalen Williams"),
        player(2, "BOS", 7.5, "Jalen Williams"),
    ]
    transport = board_api({"PTS": body})
    first = await board({"date": DATE, "market": "PTS", "sources": ["Dabble"]}, via=transport)
    second = await board({"cursor": CURSOR.search(closing(first)).group(1)}, via=transport)

    rows = [line for result in (first, second) for line in lines_of(result) if line.startswith("| Jalen")]
    assert rows == ["| Jalen Williams | BOS | 6.5 -122/+102 |", "| Jalen Williams | BOS | 7.5 -122/+102 |"]
    assert closing(second) == (
        "Shown: 1 of 2 players (players 2-2). Omitted: 1 players (1 before this page). ≠ on 0 of the 1 shown. "
        "Last page: no cursor."
    )


async def test_an_explicit_only_the_cursor_does_not_page_is_refused(board):
    transport = board_api({"PTS": full_slate(differs=1)})
    cache = SharedCache(clock=NOW.timestamp)
    first = await board({"date": DATE, "market": "PTS", "only": "disagreements"}, via=transport, cache=cache)
    cursor = CURSOR.search(closing(first)).group(1)

    everyone = await board({"cursor": cursor, "only": "all"}, via=transport, cache=cache)
    assert everyone.is_error
    assert text_of(everyone) == (
        "This cursor pages the PTS board for 2026-10-29, not only=all; call again with only the cursor, or "
        "without it to start over."
    )
    for arguments in ({"cursor": cursor}, {"cursor": cursor, "only": "disagreements"}):
        result = await board(arguments, via=transport, cache=cache)
        assert not result.is_error, text_of(result)
        assert names(result)[0] == "Player 061"


async def test_no_disagreements_says_every_player_agrees_and_still_closes_with_the_counts(board):
    result = await board(
        {"date": DATE, "market": "PTS", "only": "disagreements"}, via=board_api({"PTS": full_slate(None)})
    )

    assert lines_of(result)[:2] + lines_of(result)[3:6] == [
        "PTS board for 2026-10-29: 0 players in 10 games. Prices are American odds as posted.",
        "Filters: only players whose sources post different lines (150 players whose sources post the same line "
        "left out).",
        "No player's sources post different PTS lines for these games and filters; each player with a PTS line "
        "(150 in all) has the same line from every source posting it.",
        "",
        "Shown: 0 of 0 players. Omitted: 0 players. ≠ on 0 of the 0 shown. Last page: no cursor.",
    ]
    assert result.structured_content["left_out"] == 150
    assert missing_from_text(result.structured_content, text_of(result)) == []


def recoded(cursor: str, field: int | tuple[int, int], value: Any) -> str:
    """The cursor with one field, or one part of its recorded game order or last row's key (`(7, i)`, `(8, part)`),
    replaced."""

    raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    if isinstance(field, tuple):
        raw[field[0]][field[1]] = value
    elif field >= 0:
        raw[field] = value
    return base64.urlsafe_b64encode(json.dumps(raw).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (0, 2),  # an older cursor version
        (1, "2026-1-29"),  # date
        (1, 20261029),
        (2, ""),  # market
        (2, "pts"),
        (2, 7),
        (3, 123),  # game
        (4, "XYZ"),  # team
        (4, 3),
        (5, [123]),  # sources
        (5, ["espnbet"]),
        (5, ["dabble", "dabble"]),
        (5, "dabble"),
        (6, "some"),  # only
        (7, None),  # the recorded game order
        (7, []),
        (7, "0022600200"),
        (7, ["0022600200"] * 10),
        (7, [f"00226002{i:02d}" for i in range(61)]),
        ((7, 3), 22600203),  # one recorded game id
        ((7, 3), ""),
        (8, None),  # the last row's key
        (8, 60),
        (8, [3, "DAL", "Player 060"]),
        (8, ["2026-10-29T23:00:00Z", "DAL @ DEN", "DAL", "Player 060", 1600060]),  # a version-3 key
        ((8, 0), 10),  # its game's place, past the recorded order
        ((8, 0), -1),
        ((8, 0), "3"),
        ((8, 0), True),
        ((8, 1), None),  # its team
        ((8, 2), 60),  # its player name
        ((8, 3), "1600060"),  # its player id
        ((8, 3), True),
        ((8, 3), 1600060.0),
    ],
)
async def test_a_cursor_with_any_field_get_board_never_writes_is_refused(board, field, value):
    transport = board_api({"PTS": full_slate()})
    first = await board({"date": DATE, "market": "PTS"}, via=transport)
    cursor = CURSOR.search(closing(first)).group(1)
    assert not (await board({"cursor": recoded(cursor, -1, None)}, via=transport)).is_error

    result = await board({"cursor": recoded(cursor, field, value)}, via=transport)

    assert result.is_error
    assert text_of(result) == INVALID_CURSOR


@pytest.mark.parametrize("raw", ["not-a-cursor", "e30", "WzEsMl0"])  # garbage, {}, [1,2]
async def test_a_cursor_that_is_not_a_board_list_is_refused(board, raw):
    result = await board({"cursor": raw})

    assert result.is_error
    assert text_of(result) == INVALID_CURSOR


# --- the game order is fixed at page 1: tip corrections, games gone or new between pages --------------------------


def retimed(body: dict[str, Any], tips: dict[str, str]) -> dict[str, Any]:
    for game in body["games"]:
        game["tip"] = tips.get(game["label"], game["tip"])
    return body


def extra_game(index: int, label: str, tip: str, first: int) -> dict[str, Any]:
    away, home = label.split(" @ ")
    return {
        "game_id": f"00226003{index:02d}",
        "label": label,
        "tip": tip,
        "status": "scheduled",
        "players": [player(first, away), player(first + 1, away), player(first + 2, home)],
    }


async def pages_of(board, bodies: dict[str | None, Any], refreshes: list) -> list:
    """Page the PTS board to its end, applying `refreshes[i]` to the board before page i + 2."""

    transport = board_api(bodies)
    results = [await board({"date": DATE, "market": "PTS"}, via=transport)]
    while found := CURSOR.search(closing(results[-1])):
        refresh = refreshes[len(results) - 1] if len(results) - 1 < len(refreshes) else None
        if refresh:
            bodies["PTS"] = refresh(bodies["PTS"])
        results.append(await board({"cursor": found.group(1)}, via=transport))
    for result in results:
        assert not result.is_error, text_of(result)
        assert missing_from_text(result.structured_content, text_of(result)) == []
    return results


async def test_a_shown_game_moved_later_between_pages_is_not_shown_again(board):
    # ATL @ BOS, all of it on page 1, is corrected to the last tip of the night.
    later = lambda body: retimed(body, {"ATL @ BOS": "2026-10-30T02:30:00Z"})  # noqa: E731
    pages = await pages_of(board, {"PTS": full_slate()}, [later])

    assert [n for page in pages for n in names(page)] == [f"Player {n:03d}" for n in range(1, 151)]
    assert [len(names(page)) for page in pages] == [60, 60, 30]
    assert closing(pages[2]) == (
        "Shown: 30 of 150 players (players 121-150). Omitted: 120 players (120 before this page). ≠ on 10 of the "
        "30 shown. Last page: no cursor."
    )


async def test_an_unseen_game_moved_earlier_between_pages_is_still_shown(board):
    # NOP @ NYK, the last game and unseen on page 1, is corrected to the first tip of the night.
    earlier = lambda body: retimed(body, {"NOP @ NYK": "2026-10-29T22:00:00Z"})  # noqa: E731
    pages = await pages_of(board, {"PTS": full_slate()}, [earlier, earlier])

    assert [n for page in pages for n in names(page)] == [f"Player {n:03d}" for n in range(1, 151)]
    assert [line for line in lines_of(pages[2]) if line.startswith("## ")] == [
        "## MEM @ MIA (7:00 PM ET) continued",
        "## MIL @ MIN (7:00 PM ET)",
        "## NOP @ NYK (6:00 PM ET)",
    ]


async def test_a_game_gone_between_pages_is_skipped_and_the_rest_page_on(board):
    def without_dal_den(body: dict[str, Any]) -> dict[str, Any]:
        body["games"] = [g for g in body["games"] if g["label"] != "DAL @ DEN"]
        return body

    # Page 1 ended inside DAL @ DEN (Player 060); its last two players go with it.
    pages = await pages_of(board, {"PTS": full_slate()}, [without_dal_den])

    assert [n for page in pages for n in names(page)] == [
        f"Player {n:03d}" for n in range(1, 151) if n not in (61, 62)
    ]
    assert lines_of(pages[1])[4] == "## DET @ GSW (7:00 PM ET)"
    assert CURSOR.sub("", closing(pages[1])) == (
        "Shown: 60 of 133 players (players 46-105). Omitted: 73 players (45 before this page; 28 on later pages, "
        "in MIL @ MIN, NOP @ NYK). ≠ on 20 of the 60 shown. "
    )


async def test_games_new_since_page_one_follow_the_recorded_games_in_the_order_they_were_first_read(board):
    def add_orl_phi(body: dict[str, Any]) -> dict[str, Any]:
        body["games"].insert(0, extra_game(0, "ORL @ PHI", "2026-10-29T22:00:00Z", 201))
        return body

    def add_por_sac(body: dict[str, Any]) -> dict[str, Any]:
        # POR @ SAC now tips first and ORL @ PHI last; ORL @ PHI was placed on page 2, so it keeps its place.
        body = retimed(add_orl_phi(full_slate()), {"ORL @ PHI": "2026-10-30T03:00:00Z"})
        body["games"].insert(0, extra_game(1, "POR @ SAC", "2026-10-29T21:00:00Z", 301))
        return body

    pages = await pages_of(board, {"PTS": full_slate()}, [add_orl_phi, add_por_sac])

    assert [n for page in pages for n in names(page)] == [f"Player {n:03d}" for n in range(1, 151)] + [
        "Player 201",
        "Player 202",
        "Player 203",
        "Player 301",
        "Player 302",
        "Player 303",
    ]
    assert [line for line in lines_of(pages[2]) if line.startswith("## ")] == [
        "## MEM @ MIA (7:00 PM ET) continued",
        "## MIL @ MIN (7:00 PM ET)",
        "## NOP @ NYK (7:00 PM ET)",
        "## ORL @ PHI (11:00 PM ET)",
        "## POR @ SAC (5:00 PM ET)",
    ]


async def test_a_game_gone_for_one_page_and_back_is_not_shown_again(board):
    # ATL @ BOS, all of it on page 1, is missing from page 2's read and back for page 3's.
    gone = lambda body: {**body, "games": [g for g in body["games"] if g["label"] != "ATL @ BOS"]}  # noqa: E731
    pages = await pages_of(board, {"PTS": full_slate()}, [gone, lambda _body: full_slate()])

    assert [n for page in pages for n in names(page)] == [f"Player {n:03d}" for n in range(1, 151)]
    assert [len(names(page)) for page in pages] == [60, 60, 30]


async def test_a_game_whose_label_is_corrected_between_pages_keeps_its_place(board):
    # The game page 1 read as ATL @ BOS comes back, same game id, labelled CHA @ BOS.
    def relabelled(body: dict[str, Any]) -> dict[str, Any]:
        body["games"][0]["label"] = "CHA @ BOS"
        return body

    pages = await pages_of(board, {"PTS": full_slate()}, [relabelled])

    assert [n for page in pages for n in names(page)] == [f"Player {n:03d}" for n in range(1, 151)]
    assert [line for line in lines_of(pages[2]) if line.startswith("## ")] == [
        "## MEM @ MIA (7:00 PM ET) continued",
        "## MIL @ MIN (7:00 PM ET)",
        "## NOP @ NYK (7:00 PM ET)",
    ]


def with_gone_games(cursor: str, gone: int) -> str:
    """The cursor as if `gone` games read on earlier pages had since left the slate: their ids lead its recorded
    order, so its last row's game sits `gone` places later."""

    raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    raw[7] = [f"00226009{i:02d}" for i in range(gone)] + raw[7]
    raw[8][0] += gone
    return base64.urlsafe_b64encode(json.dumps(raw).encode()).decode().rstrip("=")


async def test_every_cursor_get_board_writes_is_one_it_reads_however_many_games_paging_has_seen(board):
    body = full_slate()
    transport = board_api({"PTS": body})
    first = await board({"date": DATE, "market": "PTS"}, via=transport)
    cursor = CURSOR.search(closing(first)).group(1)
    body["games"].append(extra_game(0, "ORL @ PHI", "2026-10-30T02:00:00Z", 201))

    # 49 gone + the 10 page 1 read + ORL @ PHI: 60 games, the most a cursor carries.
    full = await board({"cursor": with_gone_games(cursor, 49)}, via=transport)
    assert not full.is_error, text_of(full)
    assert names(full)[0] == "Player 061"
    following = await board({"cursor": CURSOR.search(closing(full)).group(1)}, via=transport)
    assert not following.is_error, text_of(following)
    assert names(following)[-3:] == ["Player 201", "Player 202", "Player 203"]

    # One more gone game and the page would write a 61-game cursor no call reads; it asks to start over instead.
    over = await board({"cursor": with_gone_games(cursor, 50)}, via=transport)
    assert over.is_error
    assert text_of(over) == (
        "The slate's games changed too often while paging (over 60 games read); call get_board again without "
        "`cursor` to start over."
    )


async def test_a_fifteen_game_cursor_stays_small(board):
    body = full_slate()
    body["games"] += [
        extra_game(i, f"T{i:02d} @ H{i:02d}", "2026-10-30T01:00:00Z", 400 + 3 * i) for i in range(5)
    ]
    first = await board({"date": DATE, "market": "PTS"}, via=board_api({"PTS": body}))

    assert len(CURSOR.search(closing(first)).group(1)) < 400


# --- players a sportsbook quotes whom the catalog cannot name -------------------------------------------------

UNNAMED = " 3 players with sportsbook lines aren't shown because CourtAI's player catalog can't name them."


async def test_the_market_closing_line_says_how_many_book_only_players_the_catalog_cannot_name(board):
    body = load(BODIES["PTS"]) | {"omitted": {"book_only_unnamed": 3}}
    result = await board({"date": DATE, "market": "PTS"}, via=board_api({"PTS": body}))

    assert closing(result) == (
        "Shown: 6 of 6 players (players 1-6). Omitted: 0 players. ≠ on 3 of the 6 shown. 3 players with "
        "sportsbook lines aren't shown because CourtAI's player catalog can't name them. Last page: no cursor."
    )
    assert result.structured_content["book_only_unnamed"] == 3
    assert missing_from_text(result.structured_content, text_of(result)) == []

    one = await board(
        {"date": DATE, "market": "PTS"}, via=board_api({"PTS": body | {"omitted": {"book_only_unnamed": 1}}})
    )
    assert closing(one).endswith(
        "≠ on 3 of the 6 shown. 1 player with a sportsbook line isn't shown because CourtAI's player catalog "
        "can't name them. Last page: no cursor."
    )
    none = await board(
        {"date": DATE, "market": "PTS"}, via=board_api({"PTS": body | {"omitted": {"book_only_unnamed": 0}}})
    )
    assert closing(none) == (
        "Shown: 6 of 6 players (players 1-6). Omitted: 0 players. ≠ on 3 of the 6 shown. Last page: no cursor."
    )
    assert "book_only_unnamed" not in none.structured_content


async def test_the_index_says_per_market_how_many_book_only_players_the_catalog_cannot_name(board):
    body = load(BODIES[None])
    body["markets"][0]["book_only_unnamed"] = 3
    body["markets"][1]["book_only_unnamed"] = 0
    result = await board({"date": DATE}, via=board_api({None: body}))

    assert lines_of(result)[4:6] == [
        "PTS: 6 players; PrizePicks, Underdog, Dabble, Novig, DraftKings, FanDuel. 3 players with sportsbook lines "
        "aren't shown because CourtAI's player catalog can't name them.",
        "FG3A: 3 players; PrizePicks, Underdog.",
    ]
    assert result.structured_content["markets"][0]["book_only_unnamed"] == 3
    assert "book_only_unnamed" not in result.structured_content["markets"][1]
    assert missing_from_text(result.structured_content, text_of(result)) == []


def unposted(game_id: str, label: str, tip: str) -> dict[str, Any]:
    return {"game_id": game_id, "label": label, "tip": tip, "status": "scheduled", "players": []}


async def test_a_market_only_unnamed_players_are_quoted_for_never_says_no_source_posts_it(board):
    body = load(BODIES["PTS"])
    body["games"] = [
        unposted("0022600121", "BKN @ BOS", "2026-10-29T23:30:00Z"),
        unposted("0022600122", "GSW @ LAL", "2026-10-30T02:00:00Z"),
    ]
    body |= {"players_total": 0, "omitted": {"book_only_unnamed": 2}}
    result = await board({"date": DATE, "market": "REB"}, via=board_api({"REB": body}))

    assert lines_of(result)[:-3] == [
        "REB board for 2026-10-29: 0 players in 2 games. Prices are American odds as posted.",
        SOURCES,
        "No named player has a REB line for these games and filters.",
        "",
        "Shown: 0 of 0 players. Omitted: 0 players. ≠ on 0 of the 0 shown. 2 players with sportsbook lines aren't "
        "shown because CourtAI's player catalog can't name them. Last page: no cursor.",
    ]
    assert result.structured_content["book_only_unnamed"] == 2
    assert missing_from_text(result.structured_content, text_of(result)) == []

    named = await board({"date": DATE, "market": "REB"}, via=board_api({"REB": body | {"omitted": {}}}))
    assert (
        lines_of(named)[2]
        == "CourtAI has no REB line for these games and filters; CourtAI does not carry every book."
    )


async def test_a_game_whose_only_quotes_may_be_unnamed_is_not_called_unposted(board):
    body = load(BODIES["FG3A"])
    body["games"].append(unposted("0022600124", "DET @ CHA", "2026-10-30T00:00:00Z"))
    body["omitted"] = {"book_only_unnamed": 2}
    result = await board({"date": DATE, "market": "FG3A"}, via=board_api({"FG3A": body}))

    assert lines_of(result)[:4] == [
        "FG3A board for 2026-10-29: 3 players in 3 games. Prices are American odds as posted.",
        SOURCES,
        LEGEND,
        "No named player has a FG3A line: DET @ CHA.",
    ]
    assert closing(result) == (
        "Shown: 3 of 3 players (players 1-3). Omitted: 0 players. ≠ on 0 of the 3 shown. 2 players with sportsbook "
        "lines aren't shown because CourtAI's player catalog can't name them. Last page: no cursor."
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- one game, every market (crf04/statsplus#465) ------------------------------

GSW_LAL = "0022600123"
CURRY_PTS = "| Stephen Curry | GSW | 26.5 | 26.5 -115/-106 | 26.5 -122/-122 | 26.5 -102/-110 | 26.5 -110/-116 | 26.5 -113/-113 |"
CURRY_FG3A = "| Stephen Curry | GSW | 11.5 | 11.5 +105/-135 |"
DONCIC_FG3A = "| Luka Dončić | LAL | — | 9.5 -120/-110 |"


def game_api(bodies: dict[str | None, Any] | None = None, failures: dict[str, httpx.Response] | None = None):
    """`/games/board` as the backend answers it with `game`: the slate index without it, else the bodies cut to
    that game, the index being the game's own (`board-2026-10-29-gsw-lal.json`). `failures` answers a market
    with that response instead."""

    served = bodies or {market: load(name) for market, name in BODIES.items()}
    game_index = load("board-2026-10-29-gsw-lal.json")

    def handle(request: httpx.Request) -> httpx.Response:
        market, game = request.url.params.get("market"), request.url.params.get("game")
        if market in (failures or {}):
            return failures[market]
        if game and market is None:
            return httpx.Response(200, json=game_index)
        body = json.loads(json.dumps(served[market]))
        if game:
            body["games"] = [g for g in body["games"] if g["game_id"] == game]
        return httpx.Response(200, json=body)

    return FixtureTransport({"/games/board": handle})


async def test_a_game_with_no_market_is_every_markets_table_for_that_game_in_one_call(board):
    transport = game_api()
    result = await board({"date": DATE, "game": "Warriors at Lakers"}, via=transport)

    assert lines_of(result) == [
        "GSW @ LAL board for 2026-10-29 (10:00 PM ET): 2 markets with lines shown of 2 posted for this game. "
        "Prices are American odds as posted.",
        SOURCES,
        LEGEND,
        "",
        "## PTS: 2 players, ≠ on 1.",
        PTS_HEAD,
        PTS_RULE,
        CURRY_PTS,
        DONCIC,
        "",
        "## FG3A: 2 players, ≠ on 0.",
        "| player | team | PrizePicks | Underdog |",
        "|---|---|---|---|",
        CURRY_FG3A,
        DONCIC_FG3A,
        "",
        "Every market for this game is in this one answer: no cursor.",
        *FOOTER,
    ]
    assert board_params(transport) == [
        {"date": DATE},
        {"date": DATE, "game": GSW_LAL},
        {"date": DATE, "market": "PTS", "game": GSW_LAL},
        {"date": DATE, "market": "FG3A", "game": GSW_LAL},
    ]
    data = {
        k: v for k, v in result.structured_content.items() if k not in ("data_as_of", "data_age", "sources")
    }
    assert data == {
        "date": DATE,
        "game": "GSW @ LAL",
        "markets": [{"market": "PTS", "players": 2}, {"market": "FG3A", "players": 2}],
        "no_vig": no_vig(
            [
                {
                    "game": "GSW @ LAL",
                    "market": "PTS",
                    "player": "Stephen Curry",
                    "team": "GSW",
                    "cells": [
                        cell("Underdog", 26.5, 51.0, 49.0),
                        cell("Dabble", 26.5, 50.0, 50.0),
                        cell("Novig", 26.5, 49.1, 50.9),
                        cell("DraftKings", 26.5, 49.4, 50.6),
                        cell("FanDuel", 26.5, 50.0, 50.0),
                    ],
                },
                {
                    "game": "GSW @ LAL",
                    "market": "PTS",
                    "player": "Luka Dončić",
                    "team": "LAL",
                    "cells": [cell("Dabble", 33.5, 50.0, 50.0), cell("DraftKings", 32.5, 50.2, 49.8)],
                },
                {
                    "game": "GSW @ LAL",
                    "market": "FG3A",
                    "player": "Stephen Curry",
                    "team": "GSW",
                    "cells": [cell("Underdog", 11.5, 45.9, 54.1)],
                },
                {
                    "game": "GSW @ LAL",
                    "market": "FG3A",
                    "player": "Luka Dončić",
                    "team": "LAL",
                    "cells": [cell("Underdog", 9.5, 51.0, 49.0)],
                },
            ]
        ),
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_each_game_table_is_the_market_boards_table_for_that_game(board):
    one_game = lines_of(await board({"date": DATE, "game": "GSW @ LAL"}, via=game_api()))
    for market in ("PTS", "FG3A"):
        per_market = lines_of(
            await board({"date": DATE, "market": market, "game": "GSW @ LAL"}, via=game_api())
        )
        table = per_market[per_market.index("## GSW @ LAL (10:00 PM ET)") + 1 : per_market.index("", 5)]
        start = next(i for i, line in enumerate(one_game) if line.startswith(f"## {market}:")) + 1
        assert one_game[start : start + len(table)] == table


async def test_a_source_staler_in_one_markets_read_is_stated_at_its_least_fresh(board):
    pts = load(BODIES["PTS"])
    dabble = next(s for s in pts["sources"] if s["source"] == "dabble")
    dabble.update(status="stale-served", retrieved_at="2026-10-29T17:00:00Z")
    result = await board(
        {"date": DATE, "game": "GSW @ LAL"},
        via=game_api({**{m: load(n) for m, n in BODIES.items()}, "PTS": pts}),
    )

    lines = lines_of(result)
    assert "; Dabble stale-served, 360 min old; " in lines[1]
    assert lines[-2] == (
        "Stale: PrizePicks (retrieved 3 hours ago), Dabble (retrieved 6 hours ago). "
        "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
    )


async def test_only_disagreements_names_a_market_where_every_source_agrees(board):
    result = await board({"date": DATE, "game": "GSW @ LAL", "only": "disagreements"}, via=game_api())

    assert lines_of(result)[:9] == [
        "GSW @ LAL board for 2026-10-29 (10:00 PM ET): 1 market with lines shown of 2 posted for this game. "
        "Prices are American odds as posted.",
        "Filters: only players whose sources post different lines (3 players whose sources post the same line "
        "left out).",
        SOURCES,
        LEGEND,
        "",
        "## PTS: 1 player, ≠ on 1.",
        "| player | team | PrizePicks | Dabble | DraftKings |",
        "|---|---|---|---|---|",
        "| ≠ Luka Dončić | LAL | 32.5 | 33.5 -122/-122 | 32.5 -114/-112 |",
    ]
    assert lines_of(result)[9:12] == [
        "",
        "FG3A: No player's sources post different lines.",
        "Every market for this game is in this one answer: no cursor.",
    ]
    assert result.structured_content["left_out"] == 3
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_team_and_sources_filter_every_markets_read_for_the_game(board):
    transport = game_api()
    result = await board(
        {"date": DATE, "game": "GSW @ LAL", "team": "Warriors", "sources": ["Underdog"]}, via=transport
    )

    assert board_params(transport)[1:] == [
        {"date": DATE, "game": GSW_LAL, "sources": "underdog"},
        {"date": DATE, "market": "PTS", "game": GSW_LAL, "team": "GSW", "sources": "underdog"},
        {"date": DATE, "market": "FG3A", "game": GSW_LAL, "team": "GSW", "sources": "underdog"},
    ]
    assert lines_of(result)[1] == "Filters: team GSW; sources Underdog."


async def test_a_market_whose_read_fails_is_named_and_the_others_still_render(board):
    error = {"error": {"code": "internal_error", "message": "Board failed."}}
    result = await board(
        {"date": DATE, "game": "GSW @ LAL"}, via=game_api(failures={"PTS": httpx.Response(500, json=error)})
    )

    lines = lines_of(result)
    assert not result.is_error
    assert lines[0] == (
        "GSW @ LAL board for 2026-10-29 (10:00 PM ET): 1 market with lines shown of 2 posted for this game. "
        "Prices are American odds as posted."
    )
    assert "## PTS: 2 players, ≠ on 1." not in lines
    assert lines[
        lines.index("## FG3A: 2 players, ≠ on 0.") + 3 : lines.index("## FG3A: 2 players, ≠ on 0.") + 5
    ] == [
        CURRY_FG3A,
        DONCIC_FG3A,
    ]
    assert lines[-5:-3] == ["", "Unavailable (CourtAI returned an error): PTS (500 internal_error)."]
    assert result.structured_content["markets_unavailable"] == ["PTS"]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_refused_account_fails_the_whole_one_game_call(board):
    refusal = {"error": {"code": "waitlisted", "message": "The beta is full right now."}}
    result = await board(
        {"date": DATE, "game": "GSW @ LAL"},
        via=game_api(failures={"FG3A": httpx.Response(403, json=refusal)}),
    )

    assert result.is_error
    assert text_of(result) == "Your CourtAI account is on the beta waitlist: The beta is full right now."


async def test_one_game_every_market_counts_once_against_the_limits(board):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=NOW.timestamp)
    transport = game_api()
    first = await board({"date": DATE, "game": "GSW @ LAL"}, via=transport, limiter=limiter)
    second = await board({"date": DATE, "game": "GSW @ LAL"}, via=transport, limiter=limiter)

    assert not first.is_error
    assert len(board_params(transport)) == 4
    assert second.structured_content["limit_reached"]["window"] == "minute"


async def test_a_game_not_on_the_slate_with_no_market_lists_the_slates_games(board):
    result = await board({"date": DATE, "game": "DET @ CHA"}, via=game_api())

    assert lines_of(result)[0] == (
        '"DET @ CHA" does not name exactly one game on the 2026-10-29 slate. Games: BKN @ BOS, GSW @ LAL.'
    )


async def test_markets_past_the_size_budget_are_named_to_read_one_by_one(board, monkeypatch):
    from statsplus_mcp.tools import board as board_tool

    # Room for the PTS section (337 characters with its newlines, 414 of structured no-vig rows) and not
    # FG3A's 179 and 300 after it.
    monkeypatch.setattr(board_tool, "GAME_BUDGET", 1100)
    result = await board({"date": DATE, "game": "GSW @ LAL"}, via=game_api())

    lines = lines_of(result)
    assert lines[0] == (
        "GSW @ LAL board for 2026-10-29 (10:00 PM ET): 1 market with lines shown of 2 posted for this game. "
        "Prices are American odds as posted."
    )
    assert "## FG3A: 2 players, ≠ on 0." not in lines
    assert lines[lines.index(DONCIC) + 1 : lines.index(DONCIC) + 3] == [
        "",
        "Left out to keep this answer under its size limit: FG3A; call get_board with `market` and `game` for "
        "each.",
    ]
    assert result.structured_content["markets_left_for_size"] == ["FG3A"]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_market_with_only_unnamed_players_keeps_their_count_and_says_why(board):
    pts = load(BODIES["PTS"])
    for game in pts["games"]:
        game["players"] = []
    pts["omitted"] = {"book_only_unnamed": 7}
    result = await board(
        {"date": DATE, "game": "GSW @ LAL"},
        via=game_api({**{m: load(n) for m, n in BODIES.items()}, "PTS": pts}),
    )

    lines = lines_of(result)
    assert lines[lines.index(DONCIC_FG3A) + 1 : lines.index(DONCIC_FG3A) + 4] == [
        "",
        "PTS: No named player has a line for these filters. 7 players with sportsbook lines aren't shown because "
        "CourtAI's player catalog can't name them.",
        "Every market for this game is in this one answer: no cursor.",
    ]
    assert result.structured_content["markets_without_rows"] == [{"market": "PTS", "book_only_unnamed": 7}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


def with_dabble(status: str, retrieved_at: str) -> FixtureTransport:
    pts = load(BODIES["PTS"])
    dabble = next(s for s in pts["sources"] if s["source"] == "dabble")
    dabble.update(status=status, retrieved_at=retrieved_at)
    return game_api({**{m: load(n) for m, n in BODIES.items()}, "PTS": pts})


async def test_of_two_reads_with_one_status_the_older_is_stated(board):
    # The game index read Dabble fresh at 22:50; the PTS read reports it fresh at 22:30.
    result = await board(
        {"date": DATE, "game": "GSW @ LAL"}, via=with_dabble("fresh", "2026-10-29T22:30:00Z")
    )

    assert "; Dabble fresh, 30 min old; " in lines_of(result)[1]


async def test_a_newer_stale_read_outranks_an_older_fresh_one(board):
    # The game index read Dabble fresh at 22:50; the PTS read reports it stale-served at 22:55.
    result = await board(
        {"date": DATE, "game": "GSW @ LAL"}, via=with_dabble("stale-served", "2026-10-29T22:55:00Z")
    )

    assert "; Dabble stale-served, 5 min old; " in lines_of(result)[1]


# --- no-vig percent on request (crf04/statsplus#490) ---------------------------

NO_VIG_LEGEND = (
    "(over%/under%) after a cell's prices = that source's no-vig percent: each side's implied probability "
    "divided by the sum of both sides'."
)
DEMIN_NV = (
    "| ≠ Egor Dëmin | BKN | 10.5 | 10.5 +110/-136 (45.2%/54.8%) | 10.5 -122/-122 (50.0%/50.0%) | — | "
    "9.5 -119/-107 (51.2%/48.8%) | 10.5 +106/-136 (45.7%/54.3%) |"
)
DONCIC_NV = (
    "| ≠ Luka Dončić | LAL | 32.5 | — | 33.5 -122/-122 (50.0%/50.0%) | — | 32.5 -114/-112 (50.2%/49.8%) | — |"
)
CURRY_PTS_NV = (
    "| Stephen Curry | GSW | 26.5 | 26.5 -115/-106 (51.0%/49.0%) | 26.5 -122/-122 (50.0%/50.0%) | "
    "26.5 -102/-110 (49.1%/50.9%) | 26.5 -110/-116 (49.4%/50.6%) | 26.5 -113/-113 (50.0%/50.0%) |"
)


def cell(source: str, line: float, over: float, under: float) -> list[Any]:
    return [source, line, over, under]


def no_vig(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"fields": ["source", "line", "over_pct", "under_pct"], "rows": rows}


PTS_NO_VIG = [
    {
        "game": "BKN @ BOS",
        "market": "PTS",
        "player": "Egor Dëmin",
        "team": "BKN",
        "cells": [
            cell("Underdog", 10.5, 45.2, 54.8),
            cell("Dabble", 10.5, 50.0, 50.0),
            cell("DraftKings", 9.5, 51.2, 48.8),
            cell("FanDuel", 10.5, 45.7, 54.3),
        ],
    },
    {
        "game": "BKN @ BOS",
        "market": "PTS",
        "player": "Michael Porter Jr.",
        "team": "BKN",
        "cells": [
            cell("Underdog", 21.5, 50.0, 50.0),
            cell("Dabble", 21.5, 54.5, 45.5),
            cell("DraftKings", 21.5, 52.4, 47.6),
        ],
    },
    {
        "game": "BKN @ BOS",
        "market": "PTS",
        "player": "Jayson Tatum",
        "team": "BOS",
        "cells": [cell("Underdog", 25.5, 51.8, 48.2), cell("Dabble", 25.5, 50.0, 50.0)],
    },
    {
        "game": "BKN @ BOS",
        "market": "PTS",
        "player": "Robert Williams III",
        "team": "BOS",
        "cells": [cell("DraftKings", 6.5, 45.5, 54.5), cell("FanDuel", 5.5, 53.3, 46.7)],
    },
    {
        "game": "GSW @ LAL",
        "market": "PTS",
        "player": "Stephen Curry",
        "team": "GSW",
        "cells": [
            cell("Underdog", 26.5, 51.0, 49.0),
            cell("Dabble", 26.5, 50.0, 50.0),
            cell("Novig", 26.5, 49.1, 50.9),
            cell("DraftKings", 26.5, 49.4, 50.6),
            cell("FanDuel", 26.5, 50.0, 50.0),
        ],
    },
    {
        "game": "GSW @ LAL",
        "market": "PTS",
        "player": "Luka Dončić",
        "team": "LAL",
        "cells": [cell("Dabble", 33.5, 50.0, 50.0), cell("DraftKings", 32.5, 50.2, 49.8)],
    },
]


async def test_no_vig_prints_each_two_sided_cells_over_and_under_percent_beside_its_prices(board):
    result = await board({"date": DATE, "market": "PTS", "no_vig": True})

    assert lines_of(result) == [
        "PTS board for 2026-10-29: 6 players in 2 games. Prices are American odds as posted.",
        SOURCES,
        LEGEND,
        NO_VIG_LEGEND,
        "",
        "## BKN @ BOS (7:30 PM ET; started, not known if over, closing lines)",
        PTS_HEAD,
        PTS_RULE,
        DEMIN_NV,
        "| Michael Porter Jr. | BKN | — | 21.5 -112/-112 (50.0%/50.0%) | 21.5 -120/+120 (54.5%/45.5%) | — | "
        "21.5 -125/-102 (52.4%/47.6%) | 21.5 -122/— |",
        "| Jayson Tatum (Questionable) | BOS | 25.5 | 25.5 -120/-103 (51.8%/48.2%) | 25.5 -122/-122 (50.0%/50.0%) | "
        "— | — | — |",
        "| ≠ Robert Williams III (Out) | BOS | — | — | — | — | 6.5 +107/-137 (45.5%/54.5%) | "
        "5.5 -130/+102 (53.3%/46.7%) |",
        "",
        "## GSW @ LAL (10:00 PM ET)",
        PTS_HEAD,
        PTS_RULE,
        CURRY_PTS_NV,
        DONCIC_NV,
        "",
        "Shown: 6 of 6 players (players 1-6). Omitted: 0 players. ≠ on 3 of the 6 shown. Last page: no cursor.",
        *FOOTER,
    ]
    assert result.structured_content["no_vig"] == no_vig(PTS_NO_VIG)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_structured_content_carries_every_two_sided_cells_percents_without_the_flag(board):
    plain = await board({"date": DATE, "market": "PTS"})
    asked = await board({"date": DATE, "market": "PTS", "no_vig": True})

    assert plain.structured_content["no_vig"] == no_vig(PTS_NO_VIG)
    assert {k: v for k, v in plain.structured_content.items() if k != "data_age"} == {
        k: v for k, v in asked.structured_content.items() if k != "data_age"
    }
    assert "%" not in strip_opening(text_of(plain))


async def test_a_cell_with_one_price_or_none_has_no_no_vig_percent(board):
    result = await board({"date": DATE, "market": "PTS", "no_vig": True})

    porter = next(
        e for e in result.structured_content["no_vig"]["rows"] if e["player"] == "Michael Porter Jr."
    )
    assert [c[0] for c in porter["cells"]] == ["Underdog", "Dabble", "DraftKings"]
    demin = next(e for e in result.structured_content["no_vig"]["rows"] if e["player"] == "Egor Dëmin")
    assert "PrizePicks" not in [c[0] for c in demin["cells"]]
    assert "| 21.5 -122/— |" in text_of(result) and "| 10.5 | 10.5 +110/-136 (45.2%/54.8%) |" in text_of(
        result
    )


async def test_even_money_on_either_side_is_fifty_percent(board):
    pts = load(BODIES["PTS"])
    curry = next(p for g in pts["games"] for p in g["players"] if p["name"] == "Stephen Curry")
    curry["line_prices"] |= {
        "underdog": {"over": 100, "under": -100},
        "dabble": {"over": -100, "under": 100},
        "novig": {"over": 100, "under": 100},
    }
    result = await board({"date": DATE, "market": "PTS", "no_vig": True}, via=board_api({"PTS": pts}))

    assert (
        "| Stephen Curry | GSW | 26.5 | 26.5 +100/-100 (50.0%/50.0%) | 26.5 -100/+100 (50.0%/50.0%) | "
        "26.5 +100/+100 (50.0%/50.0%) | 26.5 -110/-116 (49.4%/50.6%) | 26.5 -113/-113 (50.0%/50.0%) |"
    ) in lines_of(result)
    curry_cells = next(
        e for e in result.structured_content["no_vig"]["rows"] if e["player"] == "Stephen Curry"
    )["cells"]
    assert curry_cells[:3] == [
        cell("Underdog", 26.5, 50.0, 50.0),
        cell("Dabble", 26.5, 50.0, 50.0),
        cell("Novig", 26.5, 50.0, 50.0),
    ]


async def test_one_games_every_market_carries_no_vig_per_market_and_prints_it_on_request(board):
    plain = await board({"date": DATE, "game": "GSW @ LAL"}, via=game_api())
    asked = await board({"date": DATE, "game": "GSW @ LAL", "no_vig": True}, via=game_api())

    expected = [{**entry, "market": "PTS"} for entry in PTS_NO_VIG if entry["game"] == "GSW @ LAL"] + [
        {
            "game": "GSW @ LAL",
            "market": "FG3A",
            "player": "Stephen Curry",
            "team": "GSW",
            "cells": [cell("Underdog", 11.5, 45.9, 54.1)],
        },
        {
            "game": "GSW @ LAL",
            "market": "FG3A",
            "player": "Luka Dončić",
            "team": "LAL",
            "cells": [cell("Underdog", 9.5, 51.0, 49.0)],
        },
    ]
    assert plain.structured_content["no_vig"] == asked.structured_content["no_vig"] == no_vig(expected)
    lines = lines_of(asked)
    assert lines[2:9] == [
        LEGEND,
        NO_VIG_LEGEND,
        "",
        "## PTS: 2 players, ≠ on 1.",
        PTS_HEAD,
        PTS_RULE,
        CURRY_PTS_NV,
    ]
    assert "| Stephen Curry | GSW | 11.5 | 11.5 +105/-135 (45.9%/54.1%) |" in lines
    assert "| Luka Dončić | LAL | — | 9.5 -120/-110 (51.0%/49.0%) |" in lines
    assert missing_from_text(asked.structured_content, text_of(asked)) == []


async def test_a_one_game_market_whose_no_vig_data_would_pass_the_budget_is_named_to_read_alone(
    board, monkeypatch
):
    from statsplus_mcp.tools import board as board_tool

    # PTS's text (337 characters) fits in 600; with its structured no-vig rows (414) it does not.
    monkeypatch.setattr(board_tool, "GAME_BUDGET", 600)
    result = await board({"date": DATE, "game": "GSW @ LAL"}, via=game_api())

    assert result.structured_content["markets_left_for_size"] == ["PTS", "FG3A"]
    assert result.structured_content["no_vig"] == no_vig([])


async def test_the_index_ignores_no_vig(board):
    plain = await board({"date": DATE})
    asked = await board({"date": DATE, "no_vig": True})

    assert lines_of(asked) == lines_of(plain)
    assert "no_vig" not in asked.structured_content


async def test_a_full_page_with_no_vig_on_stays_well_under_the_result_cap(board):
    from statsplus_mcp.results import MAX_RESULT_CHARS

    result = await board(
        {"date": DATE, "market": "PTS", "no_vig": True}, via=board_api({"PTS": full_slate()})
    )

    cells = sum(len(e["cells"]) for e in result.structured_content["no_vig"]["rows"])
    size = size_of(result)
    assert (cells, closing(result)[:28]) == (660, "Shown: 60 of 150 players (pl")
    # 660 cells at about 40 characters of structured data each, beside the text's own percents: about 53,000.
    assert size < MAX_RESULT_CHARS * 0.4


async def test_an_empty_market_answer_still_carries_an_empty_no_vig(board):
    empty_slate = {**load(BODIES["PTS"]), "games": []}
    no_slate = await board({"date": DATE, "market": "PTS"}, via=board_api({"PTS": empty_slate}))
    pts = load(BODIES["PTS"])
    for game in pts["games"]:
        game["players"] = []
    no_players = await board({"date": DATE, "market": "PTS"}, via=board_api({"PTS": pts}))

    assert no_slate.structured_content["no_vig"] == no_vig([])
    assert no_players.structured_content["no_vig"] == no_vig([])


def test_the_reading_forbids_saying_which_side_is_better():
    from statsplus_mcp.tools import board as board_tool

    assert "which side or price is better" in board_tool.READING
    assert "edge" in board_tool.READING and "a value" in board_tool.READING
