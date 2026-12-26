"""query_game_logs counts each game against its own stored closing points line when no line is named
(crf04/statsplus-mcp#76, crf04/statsplus#216, with the line priority recorded on crf04/statsplus#180):

1. a line the user names wins, for every game;
2. otherwise a game with a `closing_line` is counted against it (source `closing`, the book named);
3. a game without one is counted against the season average rounded to 1 decimal, as before.
"""

from __future__ import annotations

import httpx
import pytest

from fixture_api import MIXED_CLOSING_LINES, FixtureTransport, game_logs_with_closing, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content)


def hit_rate_sentence(result) -> str:
    return next(s for s in text_of(result).split("\n") if s.startswith("Chart stat"))


async def test_each_game_with_a_closing_line_counts_against_its_own_and_the_rest_against_the_season_average(
    call,
):
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES))
    data = result.structured_content
    disp = data["display"]
    assert (disp["over_line"], disp["over_line_pct"]) == ("6/11", 54.5)
    assert (disp["over_line_last5"], disp["over_line_last10"]) == ("3/5", "6/10")
    assert data["line"] == {
        "source": "closing",
        "value": None,
        "note": (
            "No line was named, so each game with a stored closing points line is counted against its own "
            "line and each game without one against his season average rounded to 1 decimal, as the web "
            "app draws it."
        ),
        "closing_games": 8,
        "books": ["DraftKings", "FanDuel"],
        "season_average_games": 3,
        "season_average_value": 25.8,
    }
    assert disp["line"] is None


async def test_the_games_carry_the_line_they_were_counted_against(call):
    data = (
        await call("query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES))
    ).structured_content
    # Oldest first.
    assert [(g["date"], g["closing_line"]) for g in data["games"]][:4] == [
        ("2025-11-21", {"value": 32.5, "book": "DraftKings"}),
        ("2025-12-12", None),
        ("2025-12-30", {"value": 28.5, "book": "DraftKings"}),
        ("2026-01-15", {"value": 31.5, "book": "DraftKings"}),
    ]
    assert data["games"][-5]["closing_line"] == {"value": 33.5, "book": "FanDuel"}


async def test_the_hit_rate_sentence_names_the_book_and_how_many_games_had_a_real_line(call):
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES))
    assert hit_rate_sentence(result) == (
        "Chart stat PTS; line source closing: No line was named, so each game with a stored closing points "
        "line is counted against its own line and each game without one against his season average rounded "
        "to 1 decimal, as the web app draws it. PTS over his DraftKings and FanDuel closing lines in 6/11 "
        "games (54.5%), last 5 3/5, last 10 6/10; 8 of the 11 games had a closing line and 3 had none, "
        "counted against his 25.8 season average (strictly greater: a game exactly on its line is not "
        "over; a game with no reported PTS counts as under its line and still counts as a game, matching "
        "the web app)."
    )


async def test_each_game_with_a_closing_line_states_it_in_the_games_list(call):
    text = text_of(await call("query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES)))
    assert "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, closing line 30.5 (DraftKings)" in text
    assert "2026-03-27 vs CHA: MIN 36, PTS 28, REB 7, AST 9, closing line 28 (DraftKings)" in text
    assert "2026-02-22 @ SAC: MIN 37, PTS 36, REB 8, AST 10, closing line 33.5 (FanDuel)" in text
    # A game without one carries nothing: the sentence says it was counted against the season average.
    assert "2026-03-18 vs WAS: MIN 33, PTS 31, REB 4, AST 12\n" in text + "\n"


async def test_text_and_structure_agree(call):
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES))
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_single_book_and_all_games_with_a_line_read_without_a_fallback(call):
    every = {date: (24.5, "draftkings") for date in MIXED_CLOSING_LINES}
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(every))
    data = result.structured_content
    # PTS > 24.5, oldest first count: only the 24 and 22 point games are not over.
    assert data["display"]["over_line"] == "9/11"
    line = data["line"]
    assert (line["closing_games"], line["season_average_games"], line["season_average_value"]) == (
        11,
        0,
        None,
    )
    assert line["books"] == ["DraftKings"]
    assert (
        "PTS over his DraftKings closing line in 9/11 games (81.8%), last 5 4/5, last 10 8/10; "
        "11 of the 11 games had a closing line and 0 had none (strictly greater:"
    ) in hit_rate_sentence(result)
    assert missing_from_text(data, text_of(result)) == []


async def test_books_are_ordered_by_games_and_shown_by_their_display_names(call):
    closing = {
        "2026-04-12": (30.5, "williamhill_us"),
        "2026-03-27": (28.5, "williamhill_us"),
        "2026-03-18": (28.5, "betmgm"),
        "2026-03-06": (26.5, "betrivers"),
        "2026-02-22": (33.5, "fanatics"),
        "2026-02-09": (26.5, "fanduel"),
        "2026-01-28": (22.5, "draftkings"),
        "2026-01-15": (31.5, "draftkings"),
        "2025-12-30": (28.5, "draftkings"),
        "2025-12-12": (28.5, "someotherbook"),
        "2025-11-21": (30.5, "draftkings"),
    }
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(closing))
    # DraftKings 4 games, Caesars 2, then one each in name order.
    assert result.structured_content["line"]["books"] == [
        "DraftKings",
        "Caesars",
        "BetMGM",
        "BetRivers",
        "Fanatics",
        "FanDuel",
        "someotherbook",
    ]
    assert (
        "PTS over his DraftKings, Caesars, BetMGM, BetRivers, Fanatics, FanDuel and someotherbook closing lines"
        in (hit_rate_sentence(result))
    )


async def test_a_named_line_overrides_every_closing_line(call):
    named = (
        await call(
            "query_game_logs", {**PLAYER, "line": 27.5}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
        )
    ).structured_content
    plain = (
        await call("query_game_logs", {**PLAYER, "line": 27.5}, via=game_logs_with_closing())
    ).structured_content
    # Counted over 27.5 for all 11 games, as with no closing lines at all.
    assert named == plain
    assert named["line"]["source"] == "user"
    assert (named["display"]["over_line"], named["display"]["over_line_last5"]) == ("8/11", "4/5")
    assert not any("closing_line" in g for g in named["games"])


async def test_a_named_line_reads_the_same_text_with_or_without_closing_lines(call):
    named = await call(
        "query_game_logs", {**PLAYER, "line": 27.5}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
    )
    plain = await call("query_game_logs", {**PLAYER, "line": 27.5}, via=game_logs_with_closing())
    assert text_of(named) == text_of(plain)
    assert "closing" not in text_of(named)


async def test_a_named_line_of_zero_still_overrides_the_closing_lines(call):
    data = (
        await call("query_game_logs", {**PLAYER, "line": 0}, via=game_logs_with_closing(MIXED_CLOSING_LINES))
    ).structured_content
    assert (data["line"]["source"], data["display"]["over_line"]) == ("user", "11/11")


@pytest.mark.parametrize(
    "transport_for",
    [
        lambda: game_logs_with_closing(every_row=None),
        lambda: game_logs_with_closing(drop_key=True),
    ],
    ids=["closing_line-null-on-every-row", "no-closing_line-key"],
)
async def test_no_closing_lines_is_exactly_the_season_average_answer(call, transport_for):
    result = await call("query_game_logs", PLAYER, via=transport_for())
    data = result.structured_content
    assert (data["line"]["source"], data["line"]["value"]) == ("season_average", 25.8)
    assert set(data["line"]) == {"source", "value", "note"}
    assert (data["display"]["line"], data["display"]["over_line"]) == (25.8, "9/11")
    assert (data["display"]["over_line_last5"], data["display"]["over_line_last10"]) == ("4/5", "8/10")
    assert not any("closing_line" in g for g in data["games"])
    assert "closing" not in text_of(result)
    assert hit_rate_sentence(result) == (
        "Chart stat PTS; line source season_average: No posted line is used, so the chart line is his season "
        "average rounded to 1 decimal, as the web app draws it. PTS over the line 25.8 (season_average) in "
        "9/11 games (81.8%), last 5 4/5, last 10 8/10 (strictly greater: a game exactly on the line is not "
        "over; a game with no reported PTS counts as under the line and still counts as a game, matching "
        "the web app)."
    )


async def test_a_missing_key_and_a_null_closing_line_give_the_same_whole_answer(call):
    keyed = await call("query_game_logs", PLAYER, via=game_logs_with_closing())
    unkeyed = await call("query_game_logs", PLAYER, via=game_logs_with_closing(drop_key=True))
    assert keyed.structured_content == unkeyed.structured_content
    assert text_of(keyed) == text_of(unkeyed)


async def test_a_row_without_closing_lines_has_a_points_close_only_so_another_market_ignores_it(call):
    result = await call(
        "query_game_logs", {**PLAYER, "market": "REB"}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
    )
    data = result.structured_content
    assert (data["line"]["source"], data["line"]["value"]) == ("season_average", 6.2)
    assert set(data["line"]) == {"source", "value", "note"}
    assert not any("closing_line" in g for g in data["games"])
    assert "closing" not in text_of(result)


async def test_a_combined_points_market_ignores_a_points_only_close_too(call):
    data = (
        await call(
            "query_game_logs", {**PLAYER, "market": "PRA"}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
        )
    ).structured_content
    assert data["line"]["source"] == "season_average"


async def test_last_n_counts_only_the_returned_games_each_against_its_own_line(call):
    transport = game_logs_with_closing(MIXED_CLOSING_LINES, games=5)
    data = (await call("query_game_logs", {**PLAYER, "last_n": 5}, via=transport)).structured_content
    # The newest 5: over, on the line, fallback over, under, over.
    assert data["display"]["over_line"] == "3/5"
    line = data["line"]
    assert (line["closing_games"], line["season_average_games"], line["books"]) == (
        4,
        1,
        ["DraftKings", "FanDuel"],
    )


async def test_the_line_of_a_cutoff_season_average_is_the_fallback_and_is_named_through_its_date(call):
    result = await call(
        "query_game_logs",
        {**PLAYER, "to_date": "2026-04-09"},
        via=game_logs_with_closing(MIXED_CLOSING_LINES),
    )
    note = result.structured_content["line"]["note"]
    assert note.endswith(
        "his season average rounded to 1 decimal through 2026-04-09 (inclusive), as the web app draws it."
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"value": "24.5", "book": "draftkings"},
        {"value": True, "book": "draftkings"},
        {"value": -1, "book": "draftkings"},
        {"value": 1000.5, "book": "draftkings"},
        {"value": 24.5},
        {"value": 24.5, "book": ""},
        {"value": 24.5, "book": None},
        {"book": "draftkings"},
        24.5,
        [],
    ],
    ids=[
        "string-value",
        "bool-value",
        "negative",
        "beyond-max",
        "no-book",
        "empty-book",
        "null-book",
        "no-value",
        "bare-number",
        "list",
    ],
)
async def test_a_closing_line_that_is_not_a_value_and_a_book_is_no_closing_line(call, bad):
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(every_row=bad))
    plain = await call("query_game_logs", PLAYER, via=game_logs_with_closing())
    assert result.structured_content == plain.structured_content
    assert text_of(result) == text_of(plain)


async def test_one_malformed_closing_line_is_skipped_and_the_rest_still_count(call):
    body = load("game-logs-cade-cunningham.json")
    for row in body["game_logs"]:
        row["closing_line"] = None
    body["game_logs"][0]["closing_line"] = {"value": "bad", "book": "draftkings"}
    body["game_logs"][1]["closing_line"] = {"value": 28.0, "book": "draftkings"}
    transport = FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})
    data = (await call("query_game_logs", PLAYER, via=transport)).structured_content
    assert (data["line"]["closing_games"], data["line"]["season_average_games"]) == (1, 10)


async def test_a_game_with_no_closing_line_and_no_season_average_leaves_the_answer_uncounted(call):
    # No season average means no fallback line: a game with no closing line would have no line at all,
    # so the answer stays today's (no line, no hit rate) instead of counting some games and not others.
    result = await call(
        "query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES, season_average=False)
    )
    data = result.structured_content
    assert (data["line"]["source"], data["line"]["value"]) == ("season_average", None)
    assert data["display"] is None
    assert not any("closing_line" in g for g in data["games"])


async def test_closing_lines_on_every_game_need_no_season_average(call):
    every = {date: (24.5, "draftkings") for date in MIXED_CLOSING_LINES}
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(every, season_average=False))
    data = result.structured_content
    assert data["line"]["source"] == "closing"
    assert data["display"]["over_line"] == "9/11"
    assert (data["line"]["closing_games"], data["line"]["season_average_games"]) == (11, 0)


async def test_zero_games_with_closing_lines_in_the_backend_body_keep_the_empty_answer(call):
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES, games=0))
    data = result.structured_content
    assert data["games"] == []
    assert (data["line"]["source"], data["display"]["over_line"]) == ("season_average", "0/0")
    assert "closing" not in text_of(result)


async def test_a_game_with_no_points_still_counts_as_a_game_against_its_closing_line(call):
    body = load("game-logs-cade-cunningham.json")
    for row in body["game_logs"]:
        row["closing_line"] = {"value": 0.5, "book": "draftkings"}
    body["game_logs"][0]["PTS"] = None
    transport = FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})
    data = (await call("query_game_logs", PLAYER, via=transport)).structured_content
    assert data["display"]["over_line"] == "10/11"
    assert data["display"]["over_line_pct"] == 90.9
