"""Closing lines in every market (crf04/statsplus#429): each game's `closing_lines[market]` is its close.

1. With no line named and no posted line, every charted market with a stored close counts each game against it,
   the rest against the season average, as points already did.
2. `closing: true` counts each game only against its own close, even with a posted line; a game without one is
   not counted, and with none at all there is no hit rate.
"""

from __future__ import annotations

import re

import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import MIXED_CLOSING_LINES, POSTED_LINE, REB_CLOSING_LINES, game_logs_with_closing
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
REB = {**PLAYER, "market": "REB"}
REB_LINES = {date: {"REB": close} for date, close in REB_CLOSING_LINES.items()}
ONLY_NOTE = (
    "Each game is counted only against its own stored closing REB line, as asked, whether or not a line is "
    "posted; a game without one is not counted."
)


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content)


def hit_rate_sentence(result) -> str:
    return next(s for s in text_of(result).split("\n") if s.startswith("Chart stat"))


def reb_closes(**kw):
    return game_logs_with_closing(MIXED_CLOSING_LINES, closing_lines=REB_LINES, **kw)


async def test_another_market_counts_each_game_against_its_own_close_by_default(call):
    result = await call("query_game_logs", REB, via=reb_closes())
    data = result.structured_content
    assert data["line"] == {
        "source": "closing",
        "value": None,
        "note": (
            "No line was named, so each game with a stored closing REB line is counted against its own line "
            "and each game without one against his season average rounded to 1 decimal, as the web app "
            "draws it."
        ),
        "closing_games": 8,
        "books": ["DraftKings", "FanDuel"],
        "season_average_games": 3,
        "season_average_value": 6.2,
    }
    disp = data["display"]
    assert (disp["over_line"], disp["over_line_pct"]) == ("4/11", 36.4)
    assert (disp["over_line_last5"], disp["over_line_last10"]) == ("2/5", "4/10")
    # Oldest first: the newest four.
    assert [g["closing_line"] for g in data["games"]][-4:] == [
        {"value": 6.0, "book": "FanDuel"},
        None,
        {"value": 6.5, "book": "DraftKings"},
        {"value": 5.5, "book": "DraftKings"},
    ]
    assert missing_from_text(data, text_of(result)) == []


async def test_a_points_close_comes_from_closing_lines_when_the_row_carries_it(call):
    every = {date: {"PTS": (24.5, "fanduel")} for date in MIXED_CLOSING_LINES}
    data = (
        await call(
            "query_game_logs", PLAYER, via=game_logs_with_closing(MIXED_CLOSING_LINES, closing_lines=every)
        )
    ).structured_content
    assert (data["line"]["books"], data["line"]["closing_games"], data["display"]["over_line"]) == (
        ["FanDuel"],
        11,
        "9/11",
    )


async def test_closing_true_counts_only_games_with_a_close_even_with_a_posted_line(call):
    result = await call("query_game_logs", {**REB, "closing": True}, via=reb_closes(posted_line=POSTED_LINE))
    data = result.structured_content
    line = {k: v for k, v in data["line"].items() if k != "prices"}
    assert line == {
        "source": "closing",
        "value": None,
        "note": ONLY_NOTE,
        "closing_games": 8,
        "books": ["DraftKings", "FanDuel"],
        "uncounted_games": 3,
    }
    disp = data["display"]
    # The newest 5 with a close reach back to 2026-01-28; the newest 10 are all 8.
    assert (disp["line"], disp["over_line"], disp["over_line_pct"]) == (None, "4/8", 50.0)
    assert (disp["over_line_last5"], disp["over_line_last10"]) == ("2/5", "4/8")
    assert hit_rate_sentence(result) == (
        f"Chart stat REB; line source closing: {ONLY_NOTE} REB over his DraftKings and FanDuel closing lines "
        "in 4/8 games (50%), last 5 2/5, last 10 4/8; 8 of the 11 games had a closing line and 3 had none, "
        "which are not counted (strictly greater: a game exactly on its line is not over; a game with no "
        "reported REB counts as under its line and still counts as a game, matching the web app)."
    )
    text = text_of(result)
    assert (
        "2026-03-18 vs WAS: MIN 33, REB 4, PTS 31, AST 12, REB_CHANCES n/a, REB_CONV_PCT n/a, no closing line (not counted)"
        in text
    )
    assert (
        "2026-03-06 @ POR: MIN 38, REB 6, PTS 24, AST 8, REB_CHANCES n/a, REB_CONV_PCT n/a, closing line 6 (FanDuel)"
        in text
    )
    assert missing_from_text(data, text) == []


async def test_closing_true_on_points_ignores_the_season_average(call):
    data = (
        await call(
            "query_game_logs", {**PLAYER, "closing": True}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
        )
    ).structured_content
    assert (data["line"]["closing_games"], data["line"]["uncounted_games"]) == (8, 3)
    assert (data["display"]["over_line"], data["display"]["over_line_pct"]) == ("3/8", 37.5)
    assert (data["display"]["over_line_last5"], data["display"]["over_line_last10"]) == ("2/5", "3/8")


async def test_a_game_exactly_on_its_close_is_not_over(call):
    on_it = {"2026-03-06": {"REB": (6.0, "fanduel")}, "2026-01-15": {"REB": (7.0, "draftkings")}}
    data = (
        await call(
            "query_game_logs", {**REB, "closing": True}, via=game_logs_with_closing(closing_lines=on_it)
        )
    ).structured_content
    assert (data["display"]["over_line"], data["display"]["over_line_pct"]) == ("0/2", 0.0)


async def test_closing_true_with_no_close_stored_gives_no_hit_rate(call):
    result = await call(
        "query_game_logs", {**REB, "closing": True}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
    )
    data = result.structured_content
    assert data["line"] == {
        "source": "closing",
        "value": None,
        "note": ONLY_NOTE,
        "closing_games": 0,
        "books": [],
        "uncounted_games": 11,
    }
    disp = data["display"]
    assert (disp["line"], disp["over_line"], disp["over_line_pct"]) == (None, None, None)
    assert (disp["over_line_last5"], disp["over_line_last10"]) == (None, None)
    assert hit_rate_sentence(result) == (
        f"Chart stat REB; line source closing: {ONLY_NOTE} No closing REB line is stored for these games: 0 of "
        "the 11 games had a closing line and 11 had none, which are not counted, so there is no hit rate."
    )
    assert missing_from_text(data, text_of(result)) == []


@pytest.mark.parametrize(
    ("extra", "field"), [({"line": 6.5}, "line"), ({"line_date": "2026-09-24"}, "line_date")]
)
async def test_closing_with_a_line_or_a_line_day_is_refused(call, extra, field):
    result = await call("query_game_logs", {**REB, "closing": True, **extra}, via=reb_closes())
    assert result.is_error
    assert text_of(result).startswith(
        f"`closing` counts each game against its own closing line, so it cannot take `{field}` as well; "
        "pass one or the other."
    )


async def test_players_mode_states_each_players_closing_count(call):
    result = await call(
        "query_game_logs",
        {"players": ["Cade Cunningham", "Jalen Duren"], "market": "REB", "closing": True},
        via=reb_closes(),
    )
    data = result.structured_content
    row = {k: v for k, v in data["players"][0].items() if k not in ("rows", "average")}
    assert row == {
        "player": "Cade Cunningham",
        "team": "DET",
        "games": 11,
        "season_average": 6.2,
        "line": None,
        "line_source": "closing",
        "over_line": "4/8",
        "over_line_last5": "2/5",
        "over_line_last10": "4/8",
        "closing_games": 8,
        "books": ["DraftKings", "FanDuel"],
        "uncounted_games": 3,
    }
    assert (
        "over each game's closing line (closing) in 4/8, last 5 2/5, last 10 4/8; 8 of the 11 games had a "
        "closing line and 3 had none, which are not counted; books: DraftKings and FanDuel."
    ) in text_of(result)
    assert [p["over_line"] for p in data["players"]] == ["4/8", "4/8"]  # every player, not only the first
    assert missing_from_text(data, text_of(result)) == []


async def test_players_mode_says_which_games_fell_back_to_the_season_average(call):
    result = await call(
        "query_game_logs",
        {"players": ["Cade Cunningham", "Jalen Duren"], "market": "REB"},
        via=reb_closes(),
    )
    data = result.structured_content
    assert data["players"][0]["season_average_games"] == 3
    assert (
        "in 4/11, last 5 2/5, last 10 4/10; 8 of the 11 games had a closing line and 3 had none, "
        "counted against his 6.2 season average; books: DraftKings and FanDuel."
    ) in text_of(result)
    assert missing_from_text(data, text_of(result)) == []


@pytest.mark.parametrize("market", ["AST", "3PM", "PRA", "FGM", "STL"])
async def test_every_charted_market_reads_its_own_close(call, market):
    lines = {"2026-03-06": {"PTS": (90.0, "betmgm"), market: (0.0, "fanduel")}}
    data = (
        await call(
            "query_game_logs",
            {**PLAYER, "market": market, "closing": True},
            via=game_logs_with_closing(closing_lines=lines),
        )
    ).structured_content
    assert (data["line"]["books"], data["line"]["closing_games"]) == (["FanDuel"], 1)


async def test_a_posted_line_still_wins_when_closing_is_not_asked(call):
    data = (await call("query_game_logs", REB, via=reb_closes(posted_line=POSTED_LINE))).structured_content
    assert data["line"]["source"] == "posted_line"


async def test_the_link_says_it_cannot_carry_closing(call):
    data = (await call("query_game_logs", {**REB, "closing": True}, via=reb_closes())).structured_content
    assert data["url_limits"][0] == (
        "The link cannot carry `closing`, so it opens on the web app's default line, not each game's closing line."
    )


def chart_svg(structured) -> str:
    expression = '(window.renderCard(input), document.getElementById("chart").innerHTML)'
    return run_js(card_scripts("game-logs"), expression, structured)


@needs_node
async def test_the_card_draws_an_uncounted_game_as_a_faint_bar_and_says_so(call):
    structured = (
        await call("query_game_logs", {**REB, "closing": True}, via=reb_closes())
    ).structured_content
    html, svg = render_card("game-logs", structured), chart_svg(structured)
    # Oldest first: 6/6.5 5/- 6/5.5 7/6.5 5/5.5 6/- 8/6.5 6/6 4/- 7/6.5 5/5.5.
    assert re.findall(r'<path class="(over|under|uncounted)"', svg) == [
        *("under", "uncounted", "over", "over", "under", "uncounted", "over", "under", "uncounted", "over"),
        "under",
    ]
    assert svg.count('class="tick"') == 8 and 'class="tick avg"' not in svg and 'class="line"' not in svg
    assert svg.count("no closing line, not counted") == 3
    assert '<div class="k">Beat close</div><div class="v">4/8</div>' in html
    assert (
        '<div class="legend"><span><i class="tick"></i>Closing line <b>DraftKings, FanDuel</b></span>'
        '<span><i class="faint"></i>No closing line · 3 games, not counted</span></div>'
    ) in html
    tip = "window.gameTip(input.games[1], 'REB', null, ['PTS', 'AST'], true)"
    assert run_js(card_scripts("game-logs"), tip, structured) == (
        '<div class="tip-h">Dec 12 · vs UTA</div>'
        '<div class="tip-v"><b class="uncounted">5.0</b> REB · no closing line, not counted</div>'
        '<div class="tip-o">MIN 35.0 · PTS 29.0 · AST 8.0</div>'
    )


@needs_node
async def test_the_card_with_no_close_stored_draws_every_bar_faint(call):
    structured = (
        await call(
            "query_game_logs", {**REB, "closing": True}, via=game_logs_with_closing(MIXED_CLOSING_LINES)
        )
    ).structured_content
    html, svg = render_card("game-logs", structured), chart_svg(structured)
    assert re.findall(r'<path class="(\w+)"', svg) == ["uncounted"] * 11
    assert '<div class="k">Beat close</div><div class="v">n/a</div>' in html
    assert (
        '<div class="legend"><span><i class="faint"></i>No closing line · 11 games, not counted</span></div>'
        in html
    )
