"""A sportsbook quote the backend marks stale is said so with its age and never tagged best
(crf04/statsplus#496), and a board cell the backend labels `alternate` or `unpriced` shows its label and never
sets ≠ (crf04/statsplus#495). The MCP reads `books[].stale` and `line_labels`; it never judges an age or a label.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest

from card_js import needs_node
from fixture_api import POSTED_LINE_SPLIT, game_logs_with_closing, load
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS
from test_board import BODIES, DATE, LEGEND, board_api, lines_of
from test_board import NOW as BOARD_NOW
from test_board_moves import NOW as MOVES_NOW
from test_board_moves import moves_api, slate_with_moves, with_moves
from test_game_log_posted_line import click, groups, sources
from test_line_prices import GAME, PLAYER, matchup_via, stated, text_of
from test_matchup_rotation_players import BOOKS_ONLY, served
from test_matchup_rotation_players import with_rotation as matchup_with_rotation

pytestmark = pytest.mark.anyio

# 19 hours and 5 minutes before each suite's clock.
MATCHUP_STALE_AT = "2026-09-23T20:55:00Z"
BOARD_STALE_AT = "2026-10-29T03:55:00Z"


def stale(book: dict[str, Any], at: str) -> None:
    book.update(stale=True, updated_at=at, best_over=False, best_under=False)


def cade(matchup: dict[str, Any]) -> dict[str, Any]:
    return next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")


def pts_books(matchup: dict[str, Any]) -> list[dict[str, Any]]:
    return cade(matchup)["book_lines"]["PTS"]["books"]


def block(text: str, head: str) -> list[str]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(head))
    end = next((i for i in range(start + 1, len(lines)) if not lines[i].startswith("  ")), len(lines))
    return lines[start:end]


# --- get_matchup -----------------------------------------------------------------------------------


async def test_a_stale_book_prints_its_prices_marked_stale_with_its_age_and_the_fresh_best_keeps_its_tag(
    call,
):
    def fanduel_stale(matchup):
        books = pts_books(matchup)
        fanduel = next(b for b in books if b["book"] == "fanduel")
        stale(fanduel, MATCHUP_STALE_AT)
        draftkings = next(b for b in books if b["book"] == "draftkings")
        draftkings.update(best_over=True, best_under=True, stale=False)

    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via(fanduel_stale))
    assert block(text_of(result), "PTS posted lines") == [
        "PTS posted lines, American odds as posted (providers, then sportsbooks as of 2026-04-10T21:04:11Z):",
        "  PrizePicks 27.5: no per-pick price.",
        "  Underdog 27.5: Over -118, Under -104.",
        "  Dabble 27.5: Over -122, Under -122.",
        "  DraftKings 27.5: Over -115, Under -105 (best Over, best Under).",
        "  FanDuel 27.5: Over -110, Under -110 (stale, read 19 h ago).",
        "  BetMGM 28.5: Over -125, Under +100.",
    ]
    fanduel = next(b for b in result.structured_content["posted_lines"][0]["books"] if b["book"] == "FanDuel")
    assert fanduel == {
        "book": "FanDuel",
        "line": 27.5,
        "over": -110,
        "under": -110,
        "best_over": False,
        "best_under": False,
        "stale": True,
        "read_ago": "19 h",
    }
    assert missing_from_text(stated(result.structured_content), text_of(result)) == []


@pytest.mark.parametrize("flags", [{"best_over": True}, {"best_under": True}])
async def test_a_stale_book_is_never_tagged_best_even_when_the_payload_flags_it(call, flags):
    def flagged(matchup):
        fanduel = next(b for b in pts_books(matchup) if b["book"] == "fanduel")
        stale(fanduel, MATCHUP_STALE_AT)
        fanduel.update(flags)

    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via(flagged))
    assert "  FanDuel 27.5: Over -110, Under -110 (stale, read 19 h ago)." in text_of(result).splitlines()
    fanduel = next(b for b in result.structured_content["posted_lines"][0]["books"] if b["book"] == "FanDuel")
    assert (fanduel["best_over"], fanduel["best_under"]) == (False, False)


async def test_every_book_stale_prints_no_best_tag_and_one_clause_says_why(call):
    def all_stale(matchup):
        for book in pts_books(matchup):
            stale(book, MATCHUP_STALE_AT)

    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via(all_stale))
    assert block(text_of(result), "PTS posted lines")[0] == (
        "PTS posted lines, American odds as posted (providers, then sportsbooks as of 2026-04-10T21:04:11Z; every "
        "sportsbook quote is stale, so none is tagged best):"
    )
    assert block(text_of(result), "PTS posted lines")[4:] == [
        "  DraftKings 27.5: Over -115, Under -105 (stale, read 19 h ago).",
        "  FanDuel 27.5: Over -110, Under -110 (stale, read 19 h ago).",
        "  BetMGM 28.5: Over -125, Under +100 (stale, read 19 h ago).",
    ]


async def test_a_stale_book_with_an_unreadable_update_time_says_so(call):
    def unreadable(matchup):
        stale(next(b for b in pts_books(matchup) if b["book"] == "betmgm"), "yesterday")

    text = text_of(
        await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via(unreadable))
    )
    assert "  BetMGM 28.5: Over -125, Under +100 (stale, read at an unreported time)." in text.splitlines()


async def test_closing_lines_after_tip_keep_their_closing_label(call):
    def closing(matchup):
        entry = cade(matchup)["book_lines"]["PTS"]
        entry["closing"] = True
        for book in entry["books"]:
            book["stale"] = False

    text = text_of(await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via(closing)))
    head = block(text, "PTS posted lines")
    assert head[0] == (
        "PTS posted lines, American odds as posted (providers, then sportsbook closing lines as of "
        "2026-04-10T21:04:11Z):"
    )
    assert "stale" not in "\n".join(head)


# --- query_game_logs -------------------------------------------------------------------------------


async def test_game_logs_posted_prices_mark_a_stale_book_and_keep_it_out_of_best(call):
    posted = deepcopy(POSTED_LINE_SPLIT)
    books = posted["book_lines"]["PTS"]["books"]
    books[0].update(stale=False, best_over=False, best_under=True)
    stale(books[1], MATCHUP_STALE_AT)
    books[1]["best_over"] = True
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(posted_line=posted))
    lines = text_of(result).splitlines()
    assert "  DraftKings 29.5: Over -115, Under -105 (best Under)." in lines
    assert "  FanDuel 29.5: Over -112, Under -108 (stale, read 19 h ago)." in lines
    assert missing_from_text(result.structured_content, text_of(result)) == []


@needs_node
async def test_the_game_log_card_never_gilds_a_stale_books_price(call):
    posted = deepcopy(POSTED_LINE_SPLIT)
    stale(posted["book_lines"]["PTS"]["books"][1], MATCHUP_STALE_AT)
    structured = (
        await call("query_game_logs", PLAYER, via=game_logs_with_closing(posted_line=posted))
    ).structured_content
    html = click(structured, {"group": "29.5"})
    # FanDuel's -112 was the 29.5 group's best Over; stale, the best fresh Over is -115 (Novig and DraftKings).
    assert groups(html)[0][0] == ("29.5", "7 sources", "o<b>-115</b> u<b>+108</b>")
    opened = sources(html)[0]
    assert opened[4:] == [
        ("Novig", "<-115>", "-105"),
        ("DraftKings", "<-115>", "-105"),
        ("FanDuel", "-112", "-108"),
    ]
    assert 'FanDuel</span> <span class="px">o<span>-112</span> u<span>-108</span> stale</span>' in html


@needs_node
async def test_a_stale_book_tied_with_the_best_fresh_price_is_not_gilded(call):
    posted = deepcopy(POSTED_LINE_SPLIT)
    fanduel = posted["book_lines"]["PTS"]["books"][1]
    stale(fanduel, MATCHUP_STALE_AT)
    # Ties DraftKings' and Novig's fresh -115 Over and Kalshi's fresh +108 Under.
    fanduel.update(over=-115, under=108)
    structured = (
        await call("query_game_logs", PLAYER, via=game_logs_with_closing(posted_line=posted))
    ).structured_content
    opened = sources(click(structured, {"group": "29.5"}))[0]
    assert opened[3:] == [
        ("Kalshi", "-127", "<+108>"),
        ("Novig", "<-115>", "-105"),
        ("DraftKings", "<-115>", "-105"),
        ("FanDuel", "-115", "+108"),
    ]


# --- get_board -------------------------------------------------------------------------------------


def board_with(change) -> Any:
    bodies = {market: load(name) for market, name in {"PTS": "board-2026-10-29-pts.json"}.items()}
    change(bodies["PTS"])
    return board_api(bodies)


def player(body: dict[str, Any], name: str) -> dict[str, Any]:
    return next(p for g in body["games"] for p in g["players"] if p["name"] == name)


def row(result, name: str) -> str:
    return next(line for line in lines_of(result) if f" {name} " in line)


STALE_LEGEND = (
    "(stale, read N ago) after a cell = the backend marks that sportsbook quote stale, last read that long ago; "
    "Sources gives each source's newest read."
)
ALTERNATE_LEGEND = (
    "(alternate) = a line with no price from a source that priced a different line for the player; it does not "
    "count toward ≠."
)
UNPRICED_LEGEND = "(unpriced) = a line with no price that is not that source's line for the player; it does not count toward ≠."


async def test_a_stale_board_cell_prints_its_prices_marked_stale_with_its_age(call):
    def fanduel_stale(body):
        stale(player(body, "Stephen Curry")["book_lines"]["books"][1], BOARD_STALE_AT)

    result = await call(
        "get_board", {"date": DATE, "market": "PTS"}, via=board_with(fanduel_stale), clock=BOARD_NOW.timestamp
    )
    assert row(result, "Stephen Curry") == (
        "| Stephen Curry | GSW | 26.5 | 26.5 -115/-106 | 26.5 -122/-122 | 26.5 -102/-110 | 26.5 -110/-116 | "
        "26.5 -113/-113 (stale, read 19 h ago) |"
    )
    assert lines_of(result)[2:4] == [LEGEND, STALE_LEGEND]


async def test_an_alternate_cell_shows_its_label_and_never_sets_the_disagreement_flag(call):
    def dabble_alternate(body):
        doncic = player(body, "Luka Dončić")
        del doncic["line_prices"]["dabble"]
        doncic["line_labels"] = {"dabble": "alternate", "prizepicks": "line-only"}

    result = await call(
        "get_board",
        {"date": DATE, "market": "PTS"},
        via=board_with(dabble_alternate),
        clock=BOARD_NOW.timestamp,
    )
    assert (
        row(result, "Luka Dončić")
        == "| Luka Dončić | LAL | 32.5 | — | 33.5 (alternate) | — | 32.5 -114/-112 | — |"
    )
    assert lines_of(result)[2:5] == [LEGEND, ALTERNATE_LEGEND, ""]
    assert result.structured_content["disagreements"] == 2


@pytest.mark.parametrize(
    ("doncic_label", "tatum_label", "legends"),
    [
        ("alternate", None, [ALTERNATE_LEGEND, ""]),
        (None, "unpriced", [UNPRICED_LEGEND, ""]),
        ("alternate", "unpriced", [ALTERNATE_LEGEND, UNPRICED_LEGEND]),
    ],
)
async def test_the_legend_names_only_the_labels_shown(call, doncic_label, tatum_label, legends):
    def label(body):
        for name, given in (("Luka Dončić", doncic_label), ("Jayson Tatum", tatum_label)):
            if given:
                entry = player(body, name)
                del entry["line_prices"]["dabble"]
                entry["line_labels"] = {"dabble": given}

    result = await call(
        "get_board", {"date": DATE, "market": "PTS"}, via=board_with(label), clock=BOARD_NOW.timestamp
    )
    assert lines_of(result)[2:5] == [LEGEND, *legends]
    if tatum_label:
        assert row(result, "Jayson Tatum").startswith(
            "| Jayson Tatum (Questionable) | BOS | 25.5 | 25.5 -120/-103 | 25.5 (unpriced) |"
        )


async def test_only_disagreements_leaves_out_a_row_whose_only_other_line_is_unpriced(call):
    def novig_unpriced(body):
        doncic = player(body, "Luka Dončić")
        del doncic["line_prices"]["dabble"]
        doncic["line_labels"] = {"dabble": "unpriced"}

    result = await call(
        "get_board",
        {"date": DATE, "market": "PTS", "only": "disagreements"},
        via=board_with(novig_unpriced),
        clock=BOARD_NOW.timestamp,
    )
    assert not result.is_error
    lines = lines_of(result)
    assert lines[1] == (
        "Filters: only players whose sources post different lines, not comparing lines labelled alternate or "
        "unpriced (4 players whose sources post the same line left out)."
    )
    assert [line.split(" | ")[0] for line in lines if line.startswith("| ≠ ")] == [
        "| ≠ Egor Dëmin",
        "| ≠ Robert Williams III (Out)",
    ]
    assert not any("Dončić" in line for line in lines)
    data = result.structured_content
    assert (data["players"], data["left_out"], data["disagreements"]) == (2, 4, 2)


async def test_with_no_disagreement_left_the_answer_says_labelled_lines_were_not_compared(call):
    def only_lal(body):
        body["games"] = [g for g in body["games"] if g["label"] == "GSW @ LAL"]
        doncic = player(body, "Luka Dončić")
        del doncic["line_prices"]["dabble"]
        doncic["line_labels"] = {"dabble": "unpriced"}

    result = await call(
        "get_board",
        {"date": DATE, "market": "PTS", "only": "disagreements"},
        via=board_with(only_lal),
        clock=BOARD_NOW.timestamp,
    )
    assert (
        "No player's sources post different PTS lines for these games and filters; each player with a PTS line "
        "(2 in all) has the same line from every source posting it, not comparing lines labelled alternate or "
        "unpriced."
    ) in lines_of(result)


async def test_a_line_only_cell_prints_and_disagrees_exactly_as_before(call):
    def dabble_line_only(body):
        doncic = player(body, "Luka Dončić")
        del doncic["line_prices"]["dabble"]
        doncic["line_labels"] = {"dabble": "line-only"}

    result = await call(
        "get_board",
        {"date": DATE, "market": "PTS"},
        via=board_with(dabble_line_only),
        clock=BOARD_NOW.timestamp,
    )
    assert row(result, "Luka Dončić") == "| ≠ Luka Dončić | LAL | 32.5 | — | 33.5 | — | 32.5 -114/-112 | — |"
    assert lines_of(result)[2:4] == [LEGEND, ""]


async def test_the_sources_line_states_a_stale_served_book_and_a_closing_book(call):
    def statuses(body):
        for source in body["sources"]:
            if source["source"] == "fanduel":
                source.update(status="stale-served", retrieved_at=BOARD_STALE_AT)
            if source["source"] == "draftkings":
                source["status"] = "closing"

    result = await call(
        "get_board", {"date": DATE, "market": "PTS"}, via=board_with(statuses), clock=BOARD_NOW.timestamp
    )
    sources_line = lines_of(result)[1]
    assert "DraftKings closing lines, 2 min old" in sources_line
    assert sources_line.endswith("FanDuel stale-served, 1145 min old.")


async def test_one_games_empty_disagreement_market_says_labelled_lines_were_not_compared(call):
    bodies = {market: load(name) for market, name in BODIES.items()}
    doncic = player(bodies["PTS"], "Luka Dončić")
    del doncic["line_prices"]["dabble"]
    doncic["line_labels"] = {"dabble": "unpriced"}

    result = await call(
        "get_board",
        {"date": DATE, "game": "GSW @ LAL", "only": "disagreements"},
        via=board_api(bodies),
        clock=BOARD_NOW.timestamp,
    )
    lines = lines_of(result)
    assert (
        "PTS: No player's sources post different lines, not comparing lines labelled alternate or unpriced."
        in lines
    )
    assert lines[1].startswith(
        "Filters: only players whose sources post different lines, not comparing lines labelled alternate or "
        "unpriced ("
    )
    assert result.structured_content["markets_without_rows"][0] == {"market": "PTS"}


# --- with origin/main's Rotation Players, line moves and brief answers ------------------------------

MOVES_STALE_AT = "2026-01-15T04:55:00Z"  # 19 hours and 5 minutes before MOVES_NOW


async def test_a_rotation_player_with_a_stale_quote_keeps_his_no_provider_line_wording(call):
    matchup = matchup_with_rotation()
    diabate = next(p for p in matchup["players"] if p["name"] == "Moussa Diabate")
    diabate["book_lines"] = deepcopy(diabate["book_lines"])
    for book in diabate["book_lines"]["PTS"]["books"]:
        if book["book"] == "fanduel":
            stale(book, MATCHUP_STALE_AT)
            book["best_over"] = True
    result = await call(
        "get_matchup", {**GAME, "player": "Moussa Diabate", "market": "PTS"}, via=served(matchup)
    )
    assert not result.is_error, text_of(result)
    lines = text_of(result).splitlines()
    assert f"Moussa Diabate: {BOOKS_ONLY}." in lines
    assert "PTS posted lines, American odds as posted (sportsbooks as of 2026-04-10T21:04:11Z):" in lines
    assert "  FanDuel 27.5: Over -110, Under -110 (stale, read 19 h ago)." in lines
    assert missing_from_text(stated(result.structured_content), text_of(result)) == []


async def test_a_rotation_player_whose_every_quote_is_stale_still_has_sportsbook_quotes(call):
    matchup = matchup_with_rotation()
    diabate = next(p for p in matchup["players"] if p["name"] == "Moussa Diabate")
    diabate["book_lines"] = deepcopy(diabate["book_lines"])
    for entry in diabate["book_lines"].values():
        for book in entry["books"]:
            stale(book, MATCHUP_STALE_AT)
    result = await call("get_matchup", {**GAME, "player": "Moussa Diabate"}, via=served(matchup))
    assert not result.is_error, text_of(result)
    assert result.structured_content["player"]["rotation"] == BOOKS_ONLY
    assert f"Moussa Diabate: {BOOKS_ONLY}." in text_of(result).splitlines()


def tatum_stale_and_alternate(body: dict[str, Any]) -> dict[str, Any]:
    tatum = player(body, "Jayson Tatum")
    stale(tatum["book_lines"]["books"][0], MOVES_STALE_AT)
    tatum["lines"]["novig"] = 9.5
    tatum["line_labels"] = {"novig": "alternate", "prizepicks": "line-only"}
    return body


@pytest.mark.parametrize("no_vig", [False, True])
async def test_with_moves_a_stale_cell_keeps_its_move_note_and_an_alternate_cell_has_none(call, no_vig):
    body = tatum_stale_and_alternate(load("board-2026-01-15-pts.json"))
    result = await call(
        "get_board",
        {"date": "2026-01-15", "market": "PTS", "moves": True, "no_vig": no_vig},
        via=moves_api(body, with_moves(body)),
        clock=MOVES_NOW.timestamp,
    )
    assert not result.is_error, text_of(result)
    draftkings = "27.5 -128/+100" + (" (52.9%/47.1%)" if no_vig else "")
    fanduel = "28.5 -105/-115" + (" (48.9%/51.1%)" if no_vig else "")
    dabble = "27.5 -122/-104" + (" (51.9%/48.1%)" if no_vig else "")
    assert row(result, "Jayson Tatum") == (
        f"| ≠ Jayson Tatum (Questionable) | BOS | 28.5 | {dabble} | 9.5 (alternate) | {draftkings} (stale, read 19 h "
        "ago) (opened 27.5 -110/-110, stored 10:00 PM Jan 14; was 28.5 -115/-105 until 6:57 PM) | "
        f"{fanduel} (opened 28.5 -105/-115, stored 10:00 PM Jan 14; was 29.5 -110/-110 until 6:54 PM) |"
    )
    legends = lines_of(result)
    assert STALE_LEGEND in legends and ALTERNATE_LEGEND in legends
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_moves_page_names_only_the_labels_on_its_40_rows(call):
    body = slate_with_moves()
    # Row 41 opens page 2 of a moves board, inside the 60 rows a plain page holds.
    row_41 = next(p for g in body["games"] for p in g["players"] if p["name"] == "Player 041")
    row_41["lines"] = {**(row_41.get("lines") or {}), "novig": 9.5}
    row_41["line_prices"] = {k: v for k, v in (row_41.get("line_prices") or {}).items() if k != "novig"}
    row_41["line_labels"] = {"novig": "alternate"}
    transport = moves_api(body, body)
    first = await call(
        "get_board",
        {"date": "2026-10-29", "market": "PTS", "moves": True},
        via=transport,
        clock=BOARD_NOW.timestamp,
    )
    assert not first.is_error, text_of(first)
    assert first.structured_content["shown"] == 40
    assert ALTERNATE_LEGEND not in lines_of(first)
    assert not any("Player 041" in line for line in lines_of(first))
    second = await call(
        "get_board", {"cursor": first.structured_content["cursor"]}, via=transport, clock=BOARD_NOW.timestamp
    )
    assert ALTERNATE_LEGEND in lines_of(second)
    assert "9.5 (alternate)" in row(second, "Player 041")


async def test_every_moves_page_with_every_book_stale_stays_under_the_result_cap(call, capsys):
    body = slate_with_moves()
    for game in body["games"]:
        for entry in game["players"]:
            for book in (entry.get("book_lines") or {}).get("books", []):
                stale(book, BOARD_STALE_AT)
    transport = moves_api(body, body)
    arguments: dict[str, Any] = {"date": "2026-10-29", "market": "PTS", "moves": True, "no_vig": True}
    sizes = []
    while True:
        result = await call("get_board", arguments, via=transport, clock=BOARD_NOW.timestamp)
        assert not result.is_error, text_of(result)
        assert "(stale, read 19 h ago)" in text_of(result)
        sizes.append(len(text_of(result)) + len(json.dumps(result.structured_content)))
        cursor = result.structured_content["cursor"]
        if cursor is None:
            break
        arguments = {"cursor": cursor, "no_vig": True}
    assert len(sizes) == 4
    assert max(sizes) < MAX_RESULT_CHARS, sizes
    with capsys.disabled():
        print(f"\nworst-case moves page with every book stale: {max(sizes)} chars of {MAX_RESULT_CHARS}")


async def test_brief_answers_keep_the_stale_age_the_labels_and_their_legends(call):
    def both(body):
        stale(player(body, "Stephen Curry")["book_lines"]["books"][1], BOARD_STALE_AT)
        doncic = player(body, "Luka Dončić")
        del doncic["line_prices"]["dabble"]
        doncic["line_labels"] = {"dabble": "alternate"}

    result = await call(
        "get_board",
        {"date": DATE, "market": "PTS", "brief": True},
        via=board_with(both),
        clock=BOARD_NOW.timestamp,
    )
    lines = lines_of(result)
    assert lines[2:5] == [LEGEND, STALE_LEGEND, ALTERNATE_LEGEND]
    assert row(result, "Stephen Curry").endswith("26.5 -113/-113 (stale, read 19 h ago) |")
    assert (
        row(result, "Luka Dončić")
        == "| Luka Dončić | LAL | 32.5 | — | 33.5 (alternate) | — | 32.5 -114/-112 | — |"
    )

    plain = await call(
        "get_board",
        {"date": DATE, "market": "PTS", "brief": True},
        via=board_with(lambda body: None),
        clock=BOARD_NOW.timestamp,
    )
    assert STALE_LEGEND not in lines_of(plain) and ALTERNATE_LEGEND not in lines_of(plain)

    def fanduel_stale(matchup):
        stale(next(b for b in pts_books(matchup) if b["book"] == "fanduel"), MATCHUP_STALE_AT)

    matchup = await call(
        "get_matchup", {**GAME, **PLAYER, "market": "PTS", "brief": True}, via=matchup_via(fanduel_stale)
    )
    assert "  FanDuel 27.5: Over -110, Under -110 (stale, read 19 h ago)." in text_of(matchup).splitlines()
