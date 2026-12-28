"""The get_board hit rates card (crf04/statsplus#656): `record: true` draws every player's games over his line from
`_meta["courtai/board"]`, sortable, while the text and structured data stay the text-only answer. Every other
get_board answer draws nothing. The card is run under Node from the served HTML.

The body is test_board_record's: 2026-10-29 at 23:00 UTC, BKN @ BOS live, GSW @ LAL scheduled.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import load, text_of
from statsplus_mcp.results import CARD_LINE
from test_board_record import DATE, NOW, record, record_api, row, with_record

pytestmark = pytest.mark.anyio

VIEW = "courtai/board"
# The card's click and change handlers, kept so a test can press a button or pick a game.
CAPTURE = "document.addEventListener = (type, fn) => { (window.handlers ??= {})[type] = fn; };"
RENDER = """(() => {
  window.renderCard(input.d, input.meta);
  for (const [type, data] of input.steps || []) {
    const target = { dataset: data, value: data.value, closest: () => ({ dataset: data }) };
    window.handlers[type]({ target });
  }
  return document.getElementById("root").innerHTML;
})()"""


def render(result: Any, steps: list[tuple[str, dict[str, str]]] | None = None) -> str:
    payload = {"d": result.structured_content, "meta": result.meta, "steps": steps or []}
    return run_js([CAPTURE, *card_scripts("board")], RENDER, payload)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def shown(html: str) -> list[str]:
    """Each table row's words, in the order drawn."""

    return [words(r) for r in re.findall(r"<tr>(.*?)</tr>", html, re.S)[1:]]


async def board(call, arguments: dict[str, Any], body: dict[str, Any] | None = None, **options: Any):
    plain = load("board-2026-10-29-pts.json")
    counted = with_record(plain) if body is None else body
    options.setdefault("clock", NOW.timestamp)
    return await call("get_board", {"date": DATE, **arguments}, via=record_api(plain, counted), **options)


def slate(players: list[dict[str, Any]]) -> dict[str, Any]:
    """The fixture's GSW @ LAL game holding only these rows."""

    body = load("board-2026-10-29-pts.json")
    body["games"] = body["games"][1:]
    body["games"][0]["players"] = players
    return body


async def test_record_carries_every_row_in_the_card_data_and_the_card_line(call):
    result = await board(call, {"market": "PTS", "record": True})

    assert result.meta[VIEW] == {
        "today": True,
        "games": [{"label": "BKN @ BOS", "note": "started"}, {"label": "GSW @ LAL", "note": None}],
        "rows": [
            {
                "player": "Stephen Curry",
                "team": "GSW",
                "game": "GSW @ LAL",
                "status": None,
                "line": 26.5,
                "last_5": [4, 4],
                "last_10": [4, 4],
                "season": [4, 4],
            },
            {
                "player": "Egor Dëmin",
                "team": "BKN",
                "game": "BKN @ BOS",
                "status": None,
                "line": 10.5,
                "last_5": [3, 4],
                "last_10": [3, 4],
                "season": [3, 4],
            },
            {
                "player": "Luka Dončić",
                "team": "LAL",
                "game": "GSW @ LAL",
                "status": None,
                "line": 32.5,
                "last_5": [2, 3],
                "last_10": [2, 3],
                "season": [2, 3],
            },
            {
                "player": "Michael Porter Jr.",
                "team": "BKN",
                "game": "BKN @ BOS",
                "status": None,
                "line": 21.5,
                "last_5": [2, 4],
                "last_10": [2, 4],
                "season": [2, 4],
            },
            {
                "player": "Jayson Tatum",
                "team": "BOS",
                "game": "BKN @ BOS",
                "status": "Questionable",
                "line": 25.5,
                "last_5": [0, 0],
                "last_10": [0, 0],
                "season": [0, 0],
            },
        ],
    }
    text = text_of(result)
    assert text.splitlines()[1] == CARD_LINE
    # Every number the card shows is in the text's row for that player.
    assert "| Stephen Curry (small sample) | GSW | 26.5 | 4/4 | 4/4 | 4/4 | 29.5 |" in text
    assert "| Jayson Tatum (Questionable, small sample) | BOS | 25.5 | 0/0 | 0/0 | 0/0 | — |" in text
    assert (
        "Games: BKN @ BOS (7:30 PM ET; started, not known if over, closing lines), GSW @ LAL (10:00 PM ET)."
        in text
    )


async def test_a_client_without_cards_gets_the_same_answer_without_card_data_or_card_line(call):
    with_card = await board(call, {"market": "PTS", "record": True})
    without = await board(call, {"market": "PTS", "record": True}, apps=False)

    assert without.meta is None or VIEW not in without.meta
    assert without.structured_content is None
    lines = text_of(with_card).splitlines()
    assert text_of(without).splitlines() == [lines[0], *lines[2:]]
    assert VIEW not in str(with_card.structured_content)


async def test_another_date_carries_today_false(call):
    result = await board(
        call, {"market": "PTS", "record": True}, clock=NOW.replace(day=30, hour=16).timestamp
    )

    assert result.meta[VIEW]["today"] is False
    # Only tonight's picker marks a game that has tipped.
    assert [g["note"] for g in result.meta[VIEW]["games"]] == [None, None]


@pytest.mark.parametrize(
    "arguments",
    [
        {"market": "PTS"},
        {},
        {"game": "GSW @ LAL"},
        {"market": "PTS", "record": True, "moves": True},
        {"record": True},
    ],
    ids=["market", "index", "game", "refused", "no-market"],
)
async def test_every_other_board_answer_draws_no_card(call, arguments):
    from test_board import board_api

    result = await call("get_board", {"date": DATE, **arguments}, via=board_api(), clock=NOW.timestamp)

    assert result.meta is None or VIEW not in result.meta
    assert "The user sees this answer's card" not in text_of(result)


async def test_a_backend_without_record_draws_no_card(call):
    plain = load("board-2026-10-29-pts.json")
    result = await call(
        "get_board",
        {"date": DATE, "market": "PTS", "record": True},
        via=record_api(plain, None),
        clock=NOW.timestamp,
    )

    assert "not available from CourtAI yet" in text_of(result)
    assert result.meta is None or VIEW not in result.meta
    assert "The user sees this answer's card" not in text_of(result)


async def test_no_line_to_count_against_carries_the_texts_sentence(call):
    body = load("board-2026-10-29-pts.json")
    for game in body["games"]:
        game["players"] = [p | {"record": None} for p in game["players"]]
    result = await board(call, {"market": "PTS", "record": True}, body)

    sentence = (
        "PTS games over each player's 2026-10-29 line: 0 players in 2 games. No player has a line to count against "
        "in these games and sources."
    )
    assert result.meta[VIEW]["rows"] == []
    assert result.meta[VIEW]["none"] == sentence
    assert sentence in text_of(result).splitlines()


@needs_node
async def test_the_card_draws_the_title_toggle_picker_and_rows(call):
    html = render(await board(call, {"market": "PTS", "record": True}))

    assert words(html).startswith(
        "Points hit rates CourtAI Over tonight’s line · Thu, Oct 29 · 2 games Highest Lowest All games "
        "BKN @ BOS (started) GSW @ LAL Player Line Last 5 Last 10 Season"
    )
    assert shown(html) == [
        "Stephen Curry S. Curry GSW 26.5 4/4 4/4 4/4",
        "Egor Dëmin E. Dëmin BKN 10.5 3/4 3/4 3/4",
        "Luka Dončić L. Dončić LAL 32.5 2/3 2/3 2/3",
        "Michael Porter Jr. M. Porter Jr. BKN 21.5 2/4 2/4 2/4",
        "Jayson Tatum J. Tatum BOS Q Questionable 25.5 0/0 0/0 0/0",
    ]
    assert 'aria-pressed="true">Highest' in html
    assert re.search(r'<th aria-sort="descending"><button[^>]*>Last 10', html)
    assert 'aria-label="Game"' in html
    # Under 10 games: marked and never coloured, as the text marks it.
    assert html.count('class="pill few"') == 15
    assert "rgba(var(--up-rgb)" not in html
    assert "Show all" not in html
    assert "Data as of" in html
    for name in ("DraftKings", "PrizePicks", "FanDuel", "average", "29.5"):
        assert name not in html


def ranked(count: int) -> list[dict[str, Any]]:
    """`count` players whose last 10 runs 10/10 down; each has 30 season games, so none is a small sample."""

    return [
        row(f"Player {i:02d}", (max(0, 10 - i), 10), (15, 30))
        | {"record": record(10.5, "dabble", 10.0, (i % 6, 5), (max(0, 10 - i), 10), (30 - i, 30))}
        for i in range(count)
    ]


@needs_node
async def test_ten_rows_then_show_all_and_show_fewer(call):
    result = await board(call, {"market": "PTS", "record": True}, slate(ranked(13)))

    first = render(result)
    assert len(shown(first)) == 10
    assert '<button type="button" class="more" data-more="">Show all 13</button>' in first
    every = render(result, [("click", {"more": ""})])
    assert len(shown(every)) == 13
    assert "Show fewer" in every
    fewer = render(result, [("click", {"more": ""}), ("click", {"less": ""})])
    assert len(shown(fewer)) == 10


@needs_node
async def test_colour_runs_green_from_60_percent_and_red_to_40(call):
    rows = [
        row("Six", (6, 10), (15, 30)),
        row("Five", (5, 10), (15, 30)),
        row("Four", (4, 10), (15, 30)),
        row("Nine", (9, 10), (15, 30)),
    ]
    html = render(await board(call, {"market": "PTS", "record": True}, slate(rows)))
    cells = dict(re.findall(r'<span class="pill" style="([^"]*)">(\d+/10)</span>', html)[::-1])

    assert {v: k for k, v in cells.items()} == {
        "9/10": "background:rgba(var(--up-rgb),0.30);color:var(--up)",
        "6/10": "background:rgba(var(--up-rgb),0.12);color:var(--up)",
        "5/10": "",
        "4/10": "background:rgba(var(--down-rgb),0.12);color:var(--down)",
    }


@needs_node
async def test_sorting_by_a_column_and_the_lowest_end(call):
    result = await board(call, {"market": "PTS", "record": True}, slate(ranked(4)))
    name = lambda r: r.split(" P. ")[0]  # noqa: E731

    assert [name(r) for r in shown(render(result))] == ["Player 00", "Player 01", "Player 02", "Player 03"]
    # Last 5 runs 0/5, 1/5, 2/5, 3/5: the highest is Player 03.
    by_5 = render(result, [("click", {"k": "by", "v": "last_5"})])
    assert [name(r) for r in shown(by_5)] == ["Player 03", "Player 02", "Player 01", "Player 00"]
    assert re.search(r'<th aria-sort="descending"><button[^>]*>Last 5', by_5)
    lowest = render(result, [("click", {"k": "end", "v": "under"})])
    assert [name(r) for r in shown(lowest)] == ["Player 03", "Player 02", "Player 01", "Player 00"]
    assert re.search(r'<th aria-sort="ascending"><button[^>]*>Last 10', lowest)


@needs_node
async def test_ties_go_to_the_season_then_the_last_10_then_the_name(call):
    rows = [
        row("Bee", (5, 10), (10, 30)) | {"record": record(10.5, "dabble", 1.0, (3, 5), (5, 10), (10, 30))},
        row("Aye", (5, 10), (10, 30)) | {"record": record(10.5, "dabble", 1.0, (3, 5), (5, 10), (10, 30))},
        row("Cee", (6, 10), (10, 30)) | {"record": record(10.5, "dabble", 1.0, (3, 5), (6, 10), (10, 30))},
        row("Dee", (1, 10), (20, 30)) | {"record": record(10.5, "dabble", 1.0, (3, 5), (1, 10), (20, 30))},
    ]
    result = await board(call, {"market": "PTS", "record": True}, slate(rows))
    html = render(result, [("click", {"k": "by", "v": "last_5"})])

    assert [r.split(" ")[0] for r in shown(html)] == ["Dee", "Cee", "Aye", "Bee"]


@needs_node
async def test_a_player_with_no_games_stays_last_at_either_end(call):
    rows = [row("None", (0, 0), (0, 0)), row("Some", (2, 10), (9, 30)), row("More", (8, 10), (20, 30))]
    result = await board(call, {"market": "PTS", "record": True}, slate(rows))

    for steps in ([], [("click", {"k": "end", "v": "under"})]):
        drawn = shown(render(result, steps))
        assert drawn[-1] == "None None BOS 10.5 0/5 0/0 0/0"
    assert "0/0" in render(result) and 'class="pill few"' in render(result)


@needs_node
async def test_two_players_of_one_name_keep_their_own_rows_and_teams(call):
    rows = [
        row("Gee Two", (3, 10), (9, 30)),
        row("Gee Two", (3, 10), (9, 30)) | {"player_id": 7, "team": "BKN"},
    ]
    html = render(await board(call, {"market": "PTS", "record": True}, slate(rows)))

    assert shown(html) == ["Gee Two G. Two BKN 10.5 0/5 3/10 9/30", "Gee Two G. Two BOS 10.5 0/5 3/10 9/30"]


@needs_node
async def test_picking_a_game_keeps_its_rows_and_one_game_has_no_picker(call):
    result = await board(call, {"market": "PTS", "record": True})
    picked = render(result, [("change", {"k": "game", "value": "GSW @ LAL"})])

    assert [r.split(" ")[0] for r in shown(picked)] == ["Stephen", "Luka"]
    assert "<option selected>GSW @ LAL</option>" in picked.replace(' value="GSW @ LAL"', "")
    alone = with_record(load("board-2026-10-29-pts.json"))
    alone["games"] = alone["games"][1:]
    one = render(await board(call, {"market": "PTS", "record": True, "game": "GSW @ LAL"}, alone))
    assert "<select" not in one
    assert "Over tonight’s line · Thu, Oct 29 · 1 game " in words(one) + " "


@needs_node
async def test_a_picked_game_with_no_line_says_so_and_keeps_the_picker(call):
    body = with_record(load("board-2026-10-29-pts.json"))
    body["games"][0]["players"] = []
    result = await board(call, {"market": "PTS", "record": True}, body)
    html = render(result, [("change", {"k": "game", "value": "BKN @ BOS"})])

    assert "No player has a line to count against in this game." in words(html)
    assert "<select" in html and "<table" not in html


@needs_node
async def test_the_card_sorts_the_season_and_equal_rows_by_name_itself(call):
    rows = [row("Aye", (5, 10), (10, 30)), row("Bee", (5, 10), (10, 30)), row("Cee", (1, 10), (20, 30))]
    result = await board(call, {"market": "PTS", "record": True}, slate(rows))
    result.meta[VIEW]["rows"].reverse()  # not already in the card's order

    assert [r.split(" ")[0] for r in shown(render(result))] == ["Aye", "Bee", "Cee"]
    by_season = render(result, [("click", {"k": "by", "v": "season"})])
    assert [r.split(" ")[0] for r in shown(by_season)] == ["Cee", "Aye", "Bee"]


@needs_node
async def test_a_name_is_escaped(call):
    result = await board(
        call, {"market": "PTS", "record": True}, slate([row("<i>A</i> Bee", (5, 10), (10, 30))])
    )
    html = render(result)

    assert "&lt;i&gt;A&lt;/i&gt; Bee" in html and "<i>" not in html


@needs_node
async def test_each_status_carries_its_short_tag(call):
    rows = [
        row(name, (5, 10), (15, 30)) | {"injury_status": status}
        for name, status in (
            ("A Out", "Out"),
            ("B Doubtful", "Doubtful"),
            ("C Questionable", "Questionable"),
            ("D Probable", "Probable"),
            ("E Available", "Available"),
        )
    ]
    html = render(await board(call, {"market": "PTS", "record": True}, slate(rows)))

    tags = re.findall(r'<span class="st (\w+)"><span aria-hidden="true">(\w+)</span>', html)
    assert tags == [("Out", "Out"), ("Doubtful", "D"), ("Questionable", "Q"), ("Probable", "P")]


@needs_node
async def test_no_line_shows_the_texts_sentence_not_a_table(call):
    body = load("board-2026-10-29-pts.json")
    for game in body["games"]:
        game["players"] = [p | {"record": None} for p in game["players"]]
    html = render(await board(call, {"market": "PTS", "record": True}, body))

    assert "<table" not in html and "Highest" not in html
    assert "No player has a line to count against in these games and sources." in words(html)


@needs_node
@pytest.mark.parametrize(
    ("market", "title"), [("REB", "Rebounds hit rates"), ("PRA", "Points + rebounds + assists hit rates")]
)
async def test_the_title_names_the_stat(call, market, title):
    body = with_record(load("board-2026-10-29-pts.json"))
    result = await board(call, {"market": market, "record": True}, body)

    assert words(render(result)).startswith(f"{title} CourtAI")


@needs_node
async def test_another_date_says_over_the_line(call):
    result = await board(
        call, {"market": "PTS", "record": True}, clock=NOW.replace(day=30, hour=16).timestamp
    )

    assert "Over the line · Thu, Oct 29 · 2 games" in words(render(result))


@needs_node
@pytest.mark.parametrize(
    "arguments",
    [{"market": "PTS"}, {"market": "PTS", "record": True, "moves": True}],
    ids=["no-record", "refused"],
)
async def test_an_answer_without_card_data_draws_nothing(call, arguments):
    from test_board import board_api

    result = await call("get_board", {"date": DATE, **arguments}, via=board_api(), clock=NOW.timestamp)
    expression = (
        '(window.renderCard(input.d, input.meta), [document.getElementById("root").innerHTML, '
        'document.getElementById("root").className])'
    )
    drawn = run_js(card_scripts("board"), expression, {"d": result.structured_content, "meta": result.meta})

    assert drawn == ["", ""]


async def test_get_board_names_the_board_card(server_for, transport):
    from mcp import Client

    from conftest import APPS

    async with Client(server_for(transport), extensions=[APPS]) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        card = (await client.read_resource("ui://statsplus/board.html")).contents[0].text

    assert tools["get_board"].meta["ui"]["resourceUri"] == "ui://statsplus/board.html"
    assert "/*SHARED_CSS*/" not in card and "/*BRIDGE_JS*/" not in card
