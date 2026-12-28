"""get_board's record (crf04/statsplus#651, crf04/statsplus-mcp#416): `record: true` with one `market` asks the
board with `record=true`, as crf04/statsplus-backend#979 documents it, and answers one table for the whole slate:
each player's games over tonight's line in his last 5, last 10 and season, and his average.

The body is `board-2026-10-29-pts.json` with each row's `record` as #979 adds it (`with_record`). The clock is
23:00 UTC on 2026-10-29: BKN @ BOS is live, GSW @ LAL scheduled.
"""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from fixture_api import FixtureTransport, board_params, lines_of, load, size_of, text_of
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from test_board import FOOTER, NOW, SOURCES

pytestmark = pytest.mark.anyio

DATE = "2026-10-29"


def counts(over: int, games: int) -> dict[str, int]:
    return {"over": over, "games": games}


def record(line: float, source: str, average: float | None, *windows: tuple[int, int]) -> dict[str, Any]:
    last_5, last_10, season = (counts(*w) for w in windows)
    return {
        "line": line,
        "line_source": source,
        "average": average,
        "season": season,
        "last_10": last_10,
        "last_5": last_5,
    }


# Each row's `record` as #979 builds it from the fixture's lines: the line most sources post, first source naming it.
RECORDS: dict[str, Any] = {
    "Egor Dëmin": record(10.5, "prizepicks", 11.25, (3, 4), (3, 4), (3, 4)),
    "Michael Porter Jr.": record(21.5, "dabble", 20.75, (2, 4), (2, 4), (2, 4)),
    "Jayson Tatum": record(25.5, "prizepicks", None, (0, 0), (0, 0), (0, 0)),
    "Robert Williams III": None,
    "Stephen Curry": record(26.5, "prizepicks", 29.5, (4, 4), (4, 4), (4, 4)),
    "Luka Dončić": record(32.5, "prizepicks", 31.33, (2, 3), (2, 3), (2, 3)),
}


def with_record(body: dict[str, Any], records: dict[str, Any] = RECORDS) -> dict[str, Any]:
    body = copy.deepcopy(body)
    for game in body["games"]:
        for player in game["players"]:
            player["record"] = copy.deepcopy(records[player["name"]])
    return body


def record_api(plain: dict[str, Any], counted: dict[str, Any] | None) -> FixtureTransport:
    """`/games/board` with `record=true` answered by `counted` (None: the backend before #979, whose parameter
    allowlist refuses `record` with its 400), and without it by `plain`."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("record") != "true":
            return httpx.Response(200, json=plain)
        if counted is None:
            error = {
                "code": "invalid_input",
                "message": "Unknown parameter.",
                "details": {"parameters": ["record"]},
            }
            return httpx.Response(400, json={"error": error})
        return httpx.Response(200, json=counted)

    return FixtureTransport({"/games/board": handle})


@pytest.fixture
def board(call):
    async def run(arguments: dict[str, Any], via: FixtureTransport | None = None, **options: Any):
        body = load("board-2026-10-29-pts.json")
        transport = via or record_api(body, with_record(body))
        return await call(
            "get_board", {"date": DATE, **arguments}, via=transport, clock=NOW.timestamp, **options
        )

    return run


HEAD = "| player | team | line | last 5 | last 10 | season | average |"
RULE = "|---|---|---|---|---|---|---|"
COUNTED = (
    "Counted: his 2026-27 Regular Season games before 2026-10-29, for any team, each against that one line, not "
    "the line that game had; a game exactly on the line is not over. The line is the one most sources post."
)


async def test_record_is_one_table_for_the_slate_sorted_by_overs_in_the_last_10_then_the_season(board):
    body = load("board-2026-10-29-pts.json")
    transport = record_api(body, with_record(body))
    result = await board({"market": "pts", "record": True}, via=transport)

    assert not result.is_error, text_of(result)
    assert lines_of(result) == [
        "PTS games over each player's 2026-10-29 line: 5 players in 2 games, highest share of the last 10 over "
        "first, then the season, then name. One table: no cursor.",
        COUNTED,
        SOURCES,
        "Games: BKN @ BOS (7:30 PM ET; started, not known if over, closing lines), GSW @ LAL (10:00 PM ET).",
        "",
        HEAD,
        RULE,
        "| Stephen Curry (small sample) | GSW | 26.5 | 4/4 | 4/4 | 4/4 | 29.5 |",
        "| Egor Dëmin (small sample) | BKN | 10.5 | 3/4 | 3/4 | 3/4 | 11.25 |",
        "| Luka Dončić (small sample) | LAL | 32.5 | 2/3 | 2/3 | 2/3 | 31.33 |",
        "| Michael Porter Jr. (small sample) | BKN | 21.5 | 2/4 | 2/4 | 2/4 | 20.75 |",
        "| Jayson Tatum (Questionable, small sample) | BOS | 25.5 | 0/0 | 0/0 | 0/0 | — |",
        "",
        "1 player left out: no line to count against (lines labelled alternate or unpriced are not used).",
        *FOOTER,
    ]
    assert board_params(transport) == [{"date": DATE, "market": "PTS", "record": "true"}]
    data = result.structured_content
    assert {k: v for k, v in data.items() if k not in ("sources", "data_as_of", "data_age")} == {
        "date": DATE,
        "market": "PTS",
        "games": 2,
        "players": 5,
        "players_left_out": 1,
    }
    assert missing_from_text(data, text_of(result)) == []
    assert "Reading: quote a count as games over his line for that date" in text_of(result)
    assert "never a pick, a chance or a value" in text_of(result)


def row(name: str, last_10: tuple[int, int], season: tuple[int, int]) -> dict[str, Any]:
    return {
        "player_id": abs(hash(name)) % 10_000_000,
        "name": name,
        "team": "BOS",
        "injury_status": None,
        "lines": {"dabble": 10.5},
        "line_prices": {"dabble": {"over": -122, "under": -122}},
        "book_lines": None,
        "record": record(10.5, "dabble", 10.0, (0, 5), last_10, season),
    }


async def test_ties_in_the_last_10_go_to_the_season_share_then_the_name(board):
    body = load("board-2026-10-29-pts.json")
    body["games"] = body["games"][1:]
    body["games"][0]["players"] = [
        row("Cee", (5, 10), (10, 30)),
        row("Bee", (5, 10), (20, 30)),
        row("Aye", (5, 10), (10, 30)),
        row("Dee", (1, 2), (3, 3)),  # 1/2 is the same share as 5/10, and 3/3 the most of the season
        # Under 10 games is a small sample; 10 is not.
        row("Nine", (6, 9), (6, 9)),
        row("Ten", (6, 10), (6, 10)),
        row("Eff", (0, 0), (0, 0)),  # no games: last
        row("Gee", (0, 10), (0, 30)),
        row("Gee", (0, 10), (0, 30)) | {"player_id": 7, "team": "BKN"},  # a namesake keeps his own row
        row("Top", (9, 10), (1, 30)),
    ]
    result = await board({"market": "PTS", "record": True}, via=record_api(body, body))

    table = [line.split(" | ")[0].removeprefix("| ") for line in lines_of(result) if line.startswith("| ")]
    assert table == [
        "player",
        "Top",
        "Nine (small sample)",
        "Ten",
        "Dee (small sample)",
        "Bee",
        "Aye",
        "Cee",
        "Gee",
        "Gee",
        "Eff (small sample)",
    ]


async def test_one_game_team_and_sources_read_the_board_with_record(board):
    body = load("board-2026-10-29-pts.json")
    transport = record_api(body, with_record(body))
    result = await board(
        {
            "market": "PTS",
            "game": "Warriors at Lakers",
            "team": "LAL",
            "sources": ["DraftKings"],
            "record": True,
        },
        via=transport,
    )

    assert not result.is_error, text_of(result)
    assert board_params(transport) == [
        {"date": DATE},
        {
            "date": DATE,
            "market": "PTS",
            "game": "0022600123",
            "team": "LAL",
            "sources": "draftkings",
            "record": "true",
        },
    ]
    assert "Filters: game GSW @ LAL; team LAL; sources DraftKings." in lines_of(result)


@pytest.mark.parametrize(
    "arguments", [{}, {"game": "GSW @ LAL"}, {"team": "LAL"}], ids=["slate", "game", "team"]
)
async def test_record_without_a_market_says_it_needs_one_without_reading_the_board(board, arguments):
    transport = record_api(load("board-2026-10-29-pts.json"), None)
    result = await board({**arguments, "record": True}, via=transport)

    assert result.is_error
    assert text_of(result) == (
        "`record` needs one `market`, e.g. 'PTS': it counts each player's games over his line in that market. "
        "Call get_board with `market` and `record: true`, with `game` or `team` to narrow it."
    )
    assert board_params(transport) == []


@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        ({"moves": True}, "`moves`; call get_board again without it"),
        ({"only": "disagreements"}, "`only`; call get_board again without it"),
        ({"no_vig": True}, "`no_vig`; call get_board again without it"),
        ({"cursor": "abc"}, "`cursor`; call get_board again without it"),
        ({"moves": True, "no_vig": True}, "`moves` or `no_vig`; call get_board again without them"),
    ],
    ids=["moves", "only", "no_vig", "cursor", "two"],
)
async def test_record_refuses_what_a_one_table_count_without_prices_cannot_take(board, arguments, named):
    transport = record_api(load("board-2026-10-29-pts.json"), None)
    result = await board({"market": "PTS", "record": True, **arguments}, via=transport)

    assert result.is_error
    assert text_of(result) == (
        f"`record` answers in one table without prices or pages, so it does not take {named}."
    )
    assert board_params(transport) == []


async def test_record_takes_only_all(board):
    result = await board({"market": "PTS", "record": True, "only": "all"})

    assert not result.is_error, text_of(result)


async def test_a_backend_that_refuses_record_says_the_count_is_not_available_yet(board):
    result = await board(
        {"market": "PTS", "record": True}, via=record_api(load("board-2026-10-29-pts.json"), None)
    )

    assert not result.is_error
    assert lines_of(result) == [
        "Games over each player's line are not available from CourtAI yet for the PTS board on 2026-10-29. Call "
        "get_board without `record` for the lines, or query_game_logs for a player's games over a line."
    ]
    assert not any(line.startswith("| ") for line in lines_of(result))


async def test_without_record_the_request_and_answer_are_the_boards_own(board, call):
    from test_board import board_api

    plain = await call("get_board", {"date": DATE, "market": "PTS"}, via=board_api(), clock=NOW.timestamp)
    transport = record_api(load("board-2026-10-29-pts.json"), None)
    flag_off = await board({"market": "PTS", "record": False}, via=transport)

    assert text_of(flag_off) == text_of(plain)
    assert flag_off.structured_content == plain.structured_content
    assert board_params(transport) == [{"date": DATE, "market": "PTS"}]


async def test_the_shared_board_cache_keeps_record_apart(call):
    body = load("board-2026-10-29-pts.json")
    transport = record_api(body, with_record(body))
    cache = SharedCache(clock=NOW.timestamp)
    record_call = {"market": "PTS", "record": True}
    for arguments in ({"market": "PTS"}, record_call, {"market": "PTS"}, record_call | {"brief": True}):
        result = await call(
            "get_board", {"date": DATE, **arguments}, via=transport, cache=cache, clock=NOW.timestamp
        )
        assert ("| player | team | line |" in text_of(result)) == ("record" in arguments)

    assert board_params(transport) == [
        {"date": DATE, "market": "PTS"},
        {"date": DATE, "market": "PTS", "record": "true"},
    ]


@pytest.mark.parametrize("listed", [False, True], ids=["no-players", "every-record-null"])
async def test_with_no_line_to_count_against_it_says_so_instead_of_an_empty_table(board, listed):
    body = load("board-2026-10-29-pts.json")
    for game in body["games"]:
        game["players"] = [p | {"record": None} for p in game["players"]] if listed else []
    result = await board({"market": "PTS", "record": True, "team": "LAL"}, via=record_api(body, body))
    lines = lines_of(result)

    assert lines[:3] == [
        "PTS games over each player's 2026-10-29 line: 0 players in 2 games. No player has a line to count against "
        "in these games and sources.",
        "Filters: team LAL.",
        SOURCES,
    ]
    assert not any(line.startswith("|") or "One table" in line for line in lines)
    assert missing_from_text(result.structured_content, text_of(result)) == []


# Real-length names: the longest on recent rosters, each with a status, a sportsbook source and three-digit counts.
LONG_NAMES = [
    "Nickeil Alexander-Walker",
    "Shai Gilgeous-Alexander",
    "Giannis Antetokounmpo",
    "Thanasis Antetokounmpo",
    "Kentavious Caldwell-Pope",
    "Jaime Jaquez Jr.",
    "Trayce Jackson-Davis",
    "Jeremiah Robinson-Earl",
    "Brandon Boston Jr.",
    "Dorian Finney-Smith",
    "Karl-Anthony Towns",
    "Michael Porter Jr.",
]


async def test_180_players_in_15_games_answer_in_one_call_under_50000_characters(board):
    template = load("board-2026-10-29-pts.json")["games"][1]
    games = []
    for g in range(15):
        players = [
            {
                "player_id": 1_700_000 + g * 12 + slot,
                "name": f"{LONG_NAMES[slot]} {g:02d}",
                "team": "LAL",
                "injury_status": "Questionable",
                "lines": {},
                "line_prices": {},
                "book_lines": {
                    "as_of": "2026-10-29T22:59:00Z",
                    "closing": False,
                    "books": [
                        {
                            "book": "hardrockbet",
                            "line": 112.5,
                            "over": -110,
                            "under": -110,
                            "updated_at": "2026-10-29T22:58:00Z",
                        }
                    ],
                },
                "record": record(112.5, "hardrockbet", 113.81, (5, 5), (10, 10), (31, 34)),
            }
            for slot in range(12)
        ]
        games.append(
            {**template, "game_id": f"00226001{g:02d}", "label": f"G{g:02d} @ LAL", "players": players}
        )
    body = load("board-2026-10-29-pts.json") | {"games": games}
    result = await board({"market": "PTS", "record": True}, via=record_api(body, body))

    assert not result.is_error, text_of(result)
    rows = [line for line in lines_of(result) if line.startswith("| ") and not line.startswith("| player")]
    assert len(rows) == 180
    assert rows[0] == (
        "| Brandon Boston Jr. 00 (Questionable) | LAL | 112.5 | 5/5 | 10/10 | 31/34 | 113.81 |"
    )
    assert size_of(result) < 50_000, size_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []
