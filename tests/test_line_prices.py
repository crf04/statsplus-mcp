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

PTS_BOOKS = [
    {
        "book": "DraftKings",
        "line": 27.5,
        "over": -115,
        "under": -105,
        "best_over": False,
        "best_under": True,
    },
    {"book": "FanDuel", "line": 27.5, "over": -110, "under": -110, "best_over": True, "best_under": False},
    {"book": "BetMGM", "line": 28.5, "over": -125, "under": 100, "best_over": False, "best_under": False},
]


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
                {"provider": "Underdog", "line": 27.5, "over": -118, "under": -104},
                {"provider": "Dabble", "line": 27.5, "over": -122, "under": -122},
            ],
            "books": PTS_BOOKS,
        }
    ]
    assert text.splitlines()[-8:-1] == [
        "PTS posted lines, American odds as posted (providers, then sportsbooks as of 2026-04-10T21:04:11Z):",
        "  PrizePicks 27.5: no per-pick price.",
        "  Underdog 27.5: Over -118, Under -104.",
        "  Dabble 27.5: Over -122, Under -122.",
        "  DraftKings 27.5: Over -115, Under -105 (best Under).",
        "  FanDuel 27.5: Over -110, Under -110 (best Over).",
        "  BetMGM 28.5: Over -125, Under +100.",
    ]
    assert missing_from_text(stated(data), text) == []


async def test_matchup_without_market_lists_every_market_with_a_line_scored_or_not(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via())
    data, text = result.structured_content, text_of(result)
    posted = {m["market"]: m for m in data["posted_lines"]}
    assert list(posted) == ["PTS", "REB", "3PM", "PRA", "FGA"]
    assert "FGA" not in [m["market"] for m in data["markets"]]
    assert posted["FGA"]["providers"] == [
        {"provider": "PrizePicks", "line": 19.5, "over": None, "under": None}
    ]
    assert posted["REB"]["providers"] == [
        {"provider": "PrizePicks", "line": 5.5, "over": None, "under": None},
        {"provider": "Novig", "line": 5.5, "over": 105, "under": -135},
    ]
    assert posted["REB"]["books"] == [
        {
            "book": "DraftKings",
            "line": 5.5,
            "over": -120,
            "under": 100,
            "best_over": False,
            "best_under": True,
        },
        {"book": "FanDuel", "line": 5.5, "over": -105, "under": -115, "best_over": True, "best_under": False},
    ]
    assert posted["PRA"]["providers"] == [
        {"provider": "PrizePicks", "line": 38.5, "over": None, "under": None},
        {"provider": "Underdog", "line": 38.5, "over": -125, "under": None},
    ]
    assert posted["3PM"]["books"] == [
        {"book": "FanDuel", "line": 3.5, "over": -105, "under": None, "best_over": False, "best_under": False}
    ]
    lines = text.splitlines()
    assert "  Novig 5.5: Over +105, Under -135." in lines
    assert "  DraftKings 5.5: Over -120, Under +100 (best Under)." in lines
    assert "  FanDuel 5.5: Over -105, Under -115 (best Over)." in lines
    assert "  Underdog 38.5: Over -125, no Under price." in lines
    assert "  FanDuel 3.5: Over -105, no Under price." in lines
    assert "  PrizePicks 19.5: no per-pick price." in lines
    assert missing_from_text(data, text) == []


async def test_matchup_market_narrows_the_prices_to_that_market(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "REB"}, via=matchup_via())
    assert [m["market"] for m in result.structured_content["posted_lines"]] == ["REB"]
    assert "Underdog" not in text_of(result)
    assert "BetMGM" not in text_of(result)


async def test_matchup_reads_an_asked_market_with_book_quotes_but_no_score(call):
    def unscored_reb(matchup):
        cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
        del cade["scores"]["REB"]
        cade["lines"] = {}
        cade["line_prices"] = {}

    result = await call("get_matchup", {**GAME, **PLAYER, "market": "REB"}, via=matchup_via(unscored_reb))
    data, text = result.structured_content, text_of(result)
    assert "REB" not in [m["market"] for m in data["markets"]]
    assert "Limit: Cade Cunningham has no REB score in this Matchup." in text
    assert [m["market"] for m in data["posted_lines"]] == ["REB"]
    assert block(text, "REB posted lines", 3) == [
        "REB posted lines, American odds as posted (sportsbooks as of 2026-04-10T20:55:00Z):",
        "  DraftKings 5.5: Over -120, Under +100 (best Under).",
        "  FanDuel 5.5: Over -105, Under -115 (best Over).",
    ]
    assert "has no line for" not in text


async def test_matchup_says_courtai_has_no_line_for_the_asked_market(call):
    result = await call("get_matchup", {**GAME, **PLAYER, "market": "AST"}, via=matchup_via())
    data, text = result.structured_content, text_of(result)
    assert data["posted_lines"] == []
    assert "Lines: CourtAI has no line for his AST in this game; CourtAI does not carry every book." in text
    assert "posted a line" not in text
    assert [m["market"] for m in data["markets"] if m.get("no_line")] == ["AST", "TOV"]


async def test_matchup_names_each_scored_market_courtai_has_no_line_for(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via())
    data, text = result.structured_content, text_of(result)
    assert [(m["market"], m.get("no_line", False)) for m in data["markets"]] == [
        ("PTS", False),
        ("REB", False),
        ("AST", True),
        ("3PM", False),
        ("PRA", False),
        ("TOV", True),
    ]
    assert (
        "Lines: CourtAI has no line for his AST, TOV in this game; CourtAI does not carry every book."
        in text.splitlines()
    )


async def test_matchup_with_no_line_at_all_says_courtai_has_none(call):
    def no_lines(matchup):
        for p in matchup["players"]:
            p.update(lines={}, line_prices={}, book_lines={})

    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via(no_lines))
    data, text = result.structured_content, text_of(result)
    assert data["posted_lines"] == []
    assert "Lines: CourtAI has no line for him in this game; CourtAI does not carry every book." in text
    assert "posted a line" not in text
    assert all(m["no_line"] for m in data["markets"])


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


def strip_lines(matchup):
    for p in matchup["players"]:
        for key in ("lines", "line_prices", "book_lines"):
            p.pop(key, None)


async def test_a_backend_that_sends_no_line_fields_reads_without_a_posted_lines_section(call):
    result = await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via(strip_lines))
    assert "posted_lines" not in result.structured_content
    assert "osted lines" not in text_of(result)


async def test_matchup_prices_never_become_a_probability_value_or_edge(call):
    text = text_of(await call("get_matchup", {**GAME, **PLAYER}, via=matchup_via())).lower()
    for word in ("implied", "probability", "edge", "value"):
        assert word not in text.split("posted lines")[1], word


# --- query_game_logs -------------------------------------------------------------------------------

PTS_PRICES = {
    "matchup": "DET vs CHA",
    "game_date": "2026-09-24",
    "providers": [
        {"provider": "PrizePicks", "line": 27.5, "over": None, "under": None},
        {"provider": "Underdog", "line": 27.5, "over": -118, "under": -104},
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
        {"book": "BetMGM", "line": 28.5, "over": -125, "under": 100, "best_over": False, "best_under": False},
    ],
    "books_as_of": "2026-09-24T21:04:11Z",
    "books_closing": False,
}
PTS_PRICE_TEXT = [
    "PTS posted prices for DET vs CHA on 2026-09-24, American odds as posted "
    "(providers, then sportsbooks as of 2026-09-24T21:04:11Z):",
    "  PrizePicks 27.5: no per-pick price.",
    "  Underdog 27.5: Over -118, Under -104.",
    "  Dabble 27.5: Over -122, Under -122.",
    "  DraftKings 27.5: Over -115, Under +105 (best Under).",
    "  FanDuel 27.5: Over -110, Under -110 (best Over).",
    "  BetMGM 28.5: Over -125, Under +100.",
]


def block(text: str, header_start: str, size: int) -> list[str]:
    lines = text.splitlines()
    at = next(n for n, line in enumerate(lines) if line.startswith(header_start))
    return lines[at : at + size]


async def test_game_logs_give_every_provider_and_book_price_for_the_posted_lines_game(call):
    result = await call("query_game_logs", PLAYER, via=logs_via(POSTED_LINE_PRICED))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["prices"] == PTS_PRICES
    assert data["line"]["note"] == (
        "No line was named, so every game is counted over his PTS line. Today's line 27.5 (PrizePicks, "
        "DET vs CHA on 2026-09-24), posted by 5 of 6 sources; closing lines are not used."
    )
    assert (data["line"]["posted_by"], data["line"]["source_count"]) == (5, 6)
    assert block(text, "PTS posted prices", 7) == PTS_PRICE_TEXT
    assert missing_from_text(data, text) == []


async def test_game_logs_prices_follow_the_charted_market(call):
    result = await call("query_game_logs", {**PLAYER, "market": "REB"}, via=logs_via(POSTED_LINE_PRICED))
    prices = result.structured_content["line"]["prices"]
    assert prices["providers"] == [{"provider": "PrizePicks", "line": 5.5, "over": None, "under": None}]
    assert (prices["books"], prices["books_as_of"]) == ([], None)
    assert "Underdog" not in text_of(result)


async def test_game_logs_a_3pm_chart_reads_the_3pm_prices(call):
    result = await call("query_game_logs", {**PLAYER, "market": "3PM"}, via=logs_via(POSTED_LINE_PRICED))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["prices"]["providers"] == [
        {"provider": "PrizePicks", "line": 2.5, "over": None, "under": None},
        {"provider": "Underdog", "line": 2.5, "over": -108, "under": -112},
    ]
    assert block(text, "3PM posted prices", 3) == [
        "3PM posted prices for DET vs CHA on 2026-09-24, American odds as posted (providers):",
        "  PrizePicks 2.5: no per-pick price.",
        "  Underdog 2.5: Over -108, Under -112.",
    ]


async def test_game_logs_a_combo_market_with_a_one_sided_price(call):
    result = await call("query_game_logs", {**PLAYER, "market": "PRA"}, via=logs_via(POSTED_LINE_PRICED))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["prices"]["providers"] == [
        {"provider": "PrizePicks", "line": 38.5, "over": None, "under": None},
        {"provider": "Underdog", "line": 38.5, "over": -125, "under": None},
    ]
    assert block(text, "PRA posted prices", 3)[2] == "  Underdog 38.5: Over -125, no Under price."
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize("fields", ["absent", "empty"])
async def test_game_logs_say_in_the_line_sentence_when_the_backend_sent_no_prices(call, fields):
    posted = dict(POSTED_LINE)
    if fields == "empty":
        posted.update(provider_lines={}, line_prices={}, book_lines={})
    result = await call("query_game_logs", PLAYER, via=logs_via(posted))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["prices"] == {
        "matchup": "DET vs CHA",
        "game_date": "2026-09-24",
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


async def test_game_logs_with_provider_lines_but_no_prices_say_no_prices_were_sent(call):
    posted = {
        **POSTED_LINE,
        "provider_lines": {"prizepicks": {"PTS": 27.5}},
        "line_prices": {},
        "book_lines": {},
    }
    result = await call("query_game_logs", PLAYER, via=logs_via(posted))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["note"].endswith(
        "and the backend sent no provider prices or sportsbook lines for it; closing lines are not used."
    )
    assert block(text, "PTS posted prices", 2) == [
        "PTS posted prices for DET vs CHA on 2026-09-24, American odds as posted (providers):",
        "  PrizePicks 27.5: no per-pick price.",
    ]
    assert missing_from_text(data, text) == []


async def test_a_named_line_is_still_counted_and_the_posted_prices_are_listed(call):
    result = await call("query_game_logs", {**PLAYER, "line": 30.5}, via=logs_via(POSTED_LINE_PRICED))
    data, text = result.structured_content, text_of(result)
    assert data["line"]["source"] == "user"
    assert data["display"]["line"] == 30.5
    assert data["line"]["prices"] == PTS_PRICES
    assert block(text, "PTS posted prices", 7) == PTS_PRICE_TEXT
    assert "line source user" in text
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize(
    ("posted", "after"),
    [
        (POSTED_LINE, []),
        (
            {**POSTED_LINE, "provider_lines": {}, "line_prices": {}, "book_lines": {}},
            [],
        ),
        (
            {
                **POSTED_LINE,
                "provider_lines": {"prizepicks": {"PTS": 27.5}},
                "line_prices": {},
                "book_lines": {},
            },
            [
                "PTS posted prices for DET vs CHA on 2026-09-24, American odds as posted (providers):",
                "  PrizePicks 27.5: no per-pick price.",
            ],
        ),
    ],
    ids=["older-backend", "empty-fields", "prizepicks-only"],
)
async def test_a_named_line_still_says_when_the_backend_sent_no_prices(call, posted, after):
    result = await call("query_game_logs", {**PLAYER, "line": 30.5}, via=logs_via(posted))
    data, text = result.structured_content, text_of(result)
    sentence = "The PTS posted line for DET vs CHA on 2026-09-24: the backend sent no provider prices or sportsbook lines for it."
    lines = text.splitlines()
    at = lines.index(sentence)
    assert lines[at + 1 : at + 1 + len(after)] == after
    assert data["line"]["source"] == "user"
    assert data["line"]["prices"]["books"] == []
    assert missing_from_text(data, text) == []


async def test_a_named_line_with_no_posted_line_lists_no_prices(call):
    result = await call("query_game_logs", {**PLAYER, "line": 30.5})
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
        assert "never as a probability, value or edge, and never against a Matchup Score" in text, name
        assert "Cannot answer: picks, predictions or probabilities" in text, name
    assert "sportsbook lines the backend lacks" not in descriptions["query_game_logs"]
    assert "lines the backend lacks" not in descriptions["get_matchup"]
    assert (
        "A named `line` is still the line counted; the posted prices are listed beside it."
        in descriptions["query_game_logs"]
    )
    told = instructions(False)
    assert (
        "quote a price as posted, in American odds with its provider or book (a provider with no per-pick "
        "price, such as PrizePicks, has only its line), and never turn it into an implied probability, a "
        "'value' or an 'edge', or relate it to a Matchup Score."
    ) in told


@pytest.mark.parametrize(
    ("key", "name"),
    [("prophetx", "ProphetX"), ("pinnacle", "Pinnacle"), ("hardrockbet", "Hard Rock")],
)
def test_the_newer_sportsbooks_are_named_for_the_user(key, name):
    from datetime import UTC, datetime

    from statsplus_mcp.tools.line_prices import book_entries

    entries = book_entries(
        {
            "PTS": {
                "as_of": "2026-12-14T20:00:00Z",
                "books": [{"book": key, "line": 24.5, "over": -110, "under": -110}],
            }
        },
        "PTS",
        datetime(2026, 12, 14, 20, 5, tzinfo=UTC),
    )

    assert [book["book"] for book in entries["books"]] == [name]
