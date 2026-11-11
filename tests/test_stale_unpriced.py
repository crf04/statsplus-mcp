"""A sportsbook quote the backend marks stale is said so with its age and never tagged best
(crf04/statsplus#496), and a board cell the backend labels `alternate` or `unpriced` shows its label and never
sets ≠ (crf04/statsplus#495). The MCP reads `books[].stale` and `line_labels`; it never judges an age or a label.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from card_js import needs_node
from fixture_api import POSTED_LINE_SPLIT, game_logs_with_closing, load
from parity import missing_from_text
from test_board import BODIES, DATE, LEGEND, board_api, lines_of
from test_board import NOW as BOARD_NOW
from test_game_log_posted_line import click, groups, sources
from test_line_prices import GAME, PLAYER, matchup_via, stated, text_of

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
