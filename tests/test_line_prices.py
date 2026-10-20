"""get_matchup and query_game_logs list every provider's line with its price and every sportsbook's line
and prices (crf04/statsplus#265), quoted as posted: American odds with the provider or book, never a
probability, a value or an edge.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import (
    MIXED_CLOSING_LINES,
    POSTED_LINE,
    POSTED_LINE_PRICED,
    FixtureTransport,
    game_logs_with_closing,
    load,
)
from parity import missing_from_text
from statsplus_mcp.server import instructions

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER = {"player": "Cade Cunningham"}


def text_of(result) -> str:
    return result.content[0].text


def matchup_via(mutate=None) -> FixtureTransport:
    matchup = load("matchup-injuries-0022501151.json")
    if mutate:
        mutate(matchup)
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


def logs_via(posted_line, **kw) -> FixtureTransport:
    return game_logs_with_closing(MIXED_CLOSING_LINES, posted_line=posted_line, **kw)


def stated(data):
    """The structured data the text promises to state: the asked market only (the card has the rest)."""

    asked = data.get("asked_market")
    return {**data, "markets": [m for m in data["markets"] if not asked or m["market"] == asked]}


def historical(matchup):
    matchup["experience"]["mode"] = "historical"
    matchup["experience"]["player_source"] = "game_logs"


# --- get_matchup -----------------------------------------------------------------------------------


async def test_matchup_lists_every_provider_and_book_with_prices_for_the_market(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via())
    data, text = result.structured_content, text_of(result)
    assert data["posted_lines"] == [
        {
            "market": "PTS",
            "books_as_of": "2026-04-10T21:04:11Z",
            "books_closing": False,
            "providers": [
                {"provider": "PrizePicks", "line": 27.5, "over": None, "under": None},
                {"provider": "Underdog", "line": 27.5, "over": -112, "under": -112},
                {"provider": "Dabble", "line": 27.5, "over": -122, "under": -122},
            ],
            "books": [
                {
                    "book": "DraftKings",
                    "line": 27.5,
                    "over": -115,
                    "under": -105,
                    "best_over": False,
                    "best_under": True,
                },
                {
                    "book": "FanDuel",
                    "line": 27.5,
                    "over": -110,
                    "under": -110,
                    "best_over": True,
                    "best_under": False,
                },
            ],
        }
    ]
    assert text.splitlines()[-7:-1] == [
        "PTS posted lines, American odds as posted (providers, then sportsbooks as of 2026-04-10T21:04:11Z):",
        "  PrizePicks 27.5: no per-pick price.",
        "  Underdog 27.5: Over -112, Under -112.",
        "  Dabble 27.5: Over -122, Under -122.",
        "  DraftKings 27.5: Over -115, Under -105 (best Under).",
        "  FanDuel 27.5: Over -110, Under -110 (best Over).",
    ]
    assert missing_from_text(stated(data), text) == []


async def test_matchup_without_market_lists_each_market_that_has_a_line(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via())
    data, text = result.structured_content, text_of(result)
    assert [m["market"] for m in data["posted_lines"]] == ["PTS", "REB"]
    assert data["posted_lines"][1]["providers"] == [
        {"provider": "PrizePicks", "line": 5.5, "over": None, "under": None}
    ]
    assert data["posted_lines"][1]["books"] == []
    assert (
        "REB posted lines, American odds as posted (providers):\n  PrizePicks 5.5: no per-pick price." in text
    )
    assert missing_from_text(data, text) == []


async def test_matchup_market_narrows_the_prices_to_that_market(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "REB"}, via=matchup_via())
    assert [m["market"] for m in result.structured_content["posted_lines"]] == ["REB"]
    assert "Underdog" not in text_of(result)
    assert "DraftKings" not in text_of(result)


async def test_matchup_says_when_the_asked_market_has_no_posted_line(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "AST"}, via=matchup_via())
    assert result.structured_content["posted_lines"] == []
    assert (
        "Posted lines: none; no provider or sportsbook has posted a line for his AST in this game."
        in text_of(result)
    )


async def test_matchup_best_prices_follow_the_backends_flags_for_a_one_sided_book(call):
    def one_sided(matchup):
        cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
        books = cade["book_lines"]["PTS"]
        books["closing"] = True
        books["books"][1].update(under=None, best_under=False, best_over=False)
        books["books"][0].update(best_over=True, best_under=False)

    result = await call("get_matchup", {**GAME, **PLAYER, "market": "PTS"}, via=matchup_via(one_sided))
    text = text_of(result)
    assert "(providers, then sportsbook closing lines as of 2026-04-10T21:04:11Z):" in text
    assert "  DraftKings 27.5: Over -115, Under -105 (best Over)." in text
    assert "  FanDuel 27.5: Over -110, no Under price." in text


async def test_a_historical_matchup_says_it_has_no_posted_lines(call):
    def empty(matchup):
        historical(matchup)
        for p in matchup["players"]:
            p.update(lines={}, line_prices={}, book_lines={})

    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via(empty))
    assert result.structured_content["posted_lines"] == []
    assert "Posted lines: none; a Historical Matchup has no posted lines." in text_of(result)


async def test_an_unscheduled_matchup_says_it_has_no_posted_lines(call):
    result = await call("get_matchup", {**PLAYER, "opponent": "CHA"})
    assert result.structured_content["posted_lines"] == []
    assert "Posted lines: none; an Unscheduled Matchup has no posted lines." in text_of(result)


async def test_a_backend_that_sends_no_line_fields_reads_without_a_posted_lines_section(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via(strip_lines))
    assert "posted_lines" not in result.structured_content
    assert "Posted lines" not in text_of(result)
    assert "posted lines" not in text_of(result)


def strip_lines(matchup):
    for p in matchup["players"]:
        for key in ("lines", "line_prices", "book_lines"):
            p.pop(key, None)


async def test_matchup_prices_never_become_a_probability_value_or_edge(call):
    text = text_of(await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via())).lower()
    for word in ("implied", "probability", "edge", "value"):
        assert word not in text.split("posted lines")[1], word


# --- query_game_logs -------------------------------------------------------------------------------


async def test_game_logs_give_every_provider_and_book_price_for_the_posted_lines_game(call):
    result = await call("query_game_logs", PLAYER, via=logs_via(POSTED_LINE_PRICED))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["prices"] == {
        "providers": [
            {"provider": "PrizePicks", "line": 27.5, "over": None, "under": None},
            {"provider": "Underdog", "line": 27.5, "over": -112, "under": -112},
            {"provider": "Dabble", "line": 27.5, "over": -122, "under": -122},
        ],
        "books": [
            {
                "book": "DraftKings",
                "line": 27.5,
                "over": -115,
                "under": 105,
                "best_over": False,
                "best_under": True,
            },
            {
                "book": "FanDuel",
                "line": 27.5,
                "over": -110,
                "under": -110,
                "best_over": True,
                "best_under": False,
            },
        ],
        "books_as_of": "2026-09-24T21:04:11Z",
        "books_closing": False,
    }
    assert data["line"]["note"] == (
        "No line was named, so every game is counted over his PTS line. Today's line 27.5 (PrizePicks, "
        "DET vs CHA on 2026-09-24); closing lines are not used."
    )
    lines = text.splitlines()
    at = lines.index(
        "PTS posted prices for DET vs CHA on 2026-09-24, American odds as posted "
        "(providers, then sportsbooks as of 2026-09-24T21:04:11Z):"
    )
    assert lines[at + 1 : at + 6] == [
        "  PrizePicks 27.5: no per-pick price.",
        "  Underdog 27.5: Over -112, Under -112.",
        "  Dabble 27.5: Over -122, Under -122.",
        "  DraftKings 27.5: Over -115, Under +105 (best Under).",
        "  FanDuel 27.5: Over -110, Under -110 (best Over).",
    ]
    assert missing_from_text(data, text) == []


async def test_game_logs_prices_follow_the_charted_market(call):
    result = await call("query_game_logs", {**PLAYER, "market": "REB"}, via=logs_via(POSTED_LINE_PRICED))
    prices = result.structured_content["line"]["prices"]
    assert prices["providers"] == [{"provider": "PrizePicks", "line": 5.5, "over": None, "under": None}]
    assert (prices["books"], prices["books_as_of"]) == ([], None)
    assert "Underdog" not in text_of(result)


@pytest.mark.parametrize("fields", ["absent", "empty"])
async def test_game_logs_say_in_the_line_sentence_when_the_backend_sent_no_prices(call, fields):
    posted = dict(POSTED_LINE)
    if fields == "empty":
        posted.update(provider_lines={}, line_prices={}, book_lines={})
    result = await call("query_game_logs", PLAYER, via=logs_via(posted))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["prices"] == {
        "providers": [],
        "books": [],
        "books_as_of": None,
        "books_closing": None,
    }
    sentence = (
        "Today's line 27.5 (PrizePicks, DET vs CHA on 2026-09-24), and the backend sent no provider prices "
        "or sportsbook lines for it; closing lines are not used."
    )
    assert sentence in data["line"]["note"]
    assert sentence in text
    assert "posted prices" not in text
    assert missing_from_text(data, text) == []


async def test_a_named_line_lists_no_posted_prices(call):
    arguments = {**PLAYER, "line": 30.5}
    result = await call("query_game_logs", arguments, via=logs_via(POSTED_LINE_PRICED))
    assert "prices" not in result.structured_content["line"]
    assert "posted prices" not in text_of(result)


async def test_game_logs_prices_never_become_a_probability_value_or_edge(call):
    text = text_of(await call("query_game_logs", PLAYER, via=logs_via(POSTED_LINE_PRICED)))
    prices = text.split("posted prices")[1].split("Games, oldest first:")[0].lower()
    for word in ("implied", "probability", "edge", "value"):
        assert word not in prices, word


async def test_tool_descriptions_and_instructions_state_the_price_rule(server_for):
    server = server_for(FixtureTransport())
    descriptions = {t.name: t.description for t in await server.list_tools()}
    for name in ("get_matchup", "query_game_logs"):
        text = descriptions[name]
        assert "Quote a price as posted (American odds, with its provider or book)" in text, name
        assert "never as a probability, value or edge" in text, name
        assert "Cannot answer: picks, predictions or probabilities" in text, name
    assert "sportsbook lines the backend lacks" not in descriptions["query_game_logs"]
    assert "lines the backend lacks" not in descriptions["get_matchup"]
    told = instructions(False)
    assert (
        "quote a price as posted, in American odds with its provider or book (a provider with no per-pick "
        "price, such as PrizePicks, has only its line), and never turn it into an implied probability, a "
        "'value' or an 'edge', or relate it to a Matchup Score."
    ) in told
