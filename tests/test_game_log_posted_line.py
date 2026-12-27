"""query_game_logs counts every game over the line day's posted line when no line is named
(crf04/statsplus#238): a named line, then the posted line for the charted stat, then the closing lines,
then the season average. `line_date` names another day than today and is forwarded to the backend.
"""

from __future__ import annotations

import json
import re

import httpx
import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import (
    MIXED_CLOSING_LINES,
    POSTED_LINE,
    POSTED_LINE_SPLIT,
    FixtureTransport,
    game_logs_with_closing,
    load,
)
from parity import missing_from_text
from statsplus_mcp.tools.game_logs import _display

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content)


def posted(**kw):
    return game_logs_with_closing(MIXED_CLOSING_LINES, posted_line=POSTED_LINE, **kw)


async def test_the_posted_line_beats_the_closing_lines_for_points(call):
    data = (await call("query_game_logs", PLAYER, via=posted())).structured_content
    assert data["line"] == {
        "source": "posted_line",
        "label": "Today's line",
        "value": 27.5,
        "provider": "PrizePicks",
        "game_date": "2026-09-24",
        "matchup": "DET vs CHA",
        "note": (
            "No line was named, so every game is counted over his PTS line. Today's line 27.5 (PrizePicks, "
            "DET vs CHA on 2026-09-24), and the backend sent no provider prices or sportsbook lines for it; "
            "closing lines are not used."
        ),
        "prices": {
            "matchup": "DET vs CHA",
            "game_date": "2026-09-24",
            "providers": [],
            "books": [],
            "books_as_of": None,
            "books_closing": None,
        },
    }
    disp = data["display"]
    assert (disp["line"], disp["over_line"], disp["over_line_pct"]) == (27.5, "8/11", 72.7)
    assert (disp["over_line_last5"], disp["over_line_last10"]) == ("4/5", "7/10")
    assert not any("closing_line" in g for g in data["games"])


async def test_the_answer_names_todays_line_its_provider_and_the_game(call):
    result = await call("query_game_logs", PLAYER, via=posted())
    text = text_of(result)
    assert "line source posted_line" in text
    assert "Today's line 27.5 (PrizePicks, DET vs CHA on 2026-09-24)" in text
    assert "PTS over the line 27.5 (posted_line) in 8/11 games (72.7%)" in text
    assert ", closing line " not in text
    assert missing_from_text(result.structured_content, text) == []


async def test_the_posted_line_is_used_for_a_stat_other_than_points(call):
    data = (await call("query_game_logs", {**PLAYER, "market": "REB"}, via=posted())).structured_content
    assert (data["line"]["value"], data["line"]["provider"]) == (5.5, "DraftKings")
    assert data["display"]["over_line"] == "7/11"
    assert "Today's line 5.5 (DraftKings" in data["line"]["note"]


async def test_a_named_line_beats_the_posted_line(call):
    data = (await call("query_game_logs", {**PLAYER, "line": 30.5}, via=posted())).structured_content
    assert data["line"]["source"] == "user"
    assert (data["display"]["line"], data["display"]["over_line"]) == (30.5, "5/11")


@pytest.mark.parametrize(
    "posted_line", [{**POSTED_LINE, "lines": {}}, None, "absent"], ids=["no-lines", "null", "absent"]
)
async def test_without_a_posted_line_the_closing_lines_still_apply(call, posted_line):
    via = game_logs_with_closing(MIXED_CLOSING_LINES, posted_line=posted_line)
    if posted_line is None or posted_line == "absent":
        via = game_logs_with_closing(
            MIXED_CLOSING_LINES, posted_line=None, null_posted_line=posted_line is None
        )
    data = (await call("query_game_logs", PLAYER, via=via)).structured_content
    assert data["line"]["source"] == "closing"
    assert data["display"]["over_line"] == "6/11"


async def test_a_missing_stat_counts_as_under_a_posted_line(call):
    body = load("game-logs-cade-cunningham.json")
    rows = [{**r, "PTS": None} if r["GAME_DATE"] == "2026-04-12" else r for r in body["game_logs"]]
    via = FixtureTransport(
        {
            "/games/game_logs": lambda r: httpx.Response(
                200, json={**body, "game_logs": rows, "posted_line": POSTED_LINE}
            )
        }
    )
    data = (await call("query_game_logs", PLAYER, via=via)).structured_content
    # The newest game has no PTS: under, and still in the denominator (8 of 11 becomes 7 of 11).
    assert (data["display"]["over_line"], data["display"]["over_line_last5"]) == ("7/11", "3/5")


async def test_the_reading_for_a_posted_line_names_its_day_provider_and_game_not_the_season_average(call):
    result = await call("query_game_logs", PLAYER, via=posted())
    reading = next(t.text for t in result.content if t.text.startswith("Reading:"))
    assert "his season average when none was named" not in reading
    assert reading.startswith(
        "Reading: no line was named, so lead with the games over the posted line in `line`: overall, last 5 and "
        "last 10, naming it as today's line or, when `line.label` names a day, that day's line, with its "
        "provider and the game; then the filtered vs season average; fewer than 8 games is thin. The game "
        "list is reference. End by offering one next step. Under 150 words, no extra sections."
    )


async def test_the_server_day_is_the_eastern_slate_date(call):
    from datetime import UTC, datetime

    late = datetime(2026, 10, 18, 2, 0, tzinfo=UTC).timestamp  # still Oct 17 in Eastern
    today = await call("query_game_logs", {**PLAYER, "line_date": "2026-10-17"}, via=posted(), clock=late)
    next_day = await call("query_game_logs", {**PLAYER, "line_date": "2026-10-18"}, via=posted(), clock=late)
    assert today.structured_content["line"]["label"] == "Today's line"
    assert next_day.structured_content["line"]["label"] == "Line on Oct 18"


async def test_a_posted_line_for_another_stat_falls_through_to_the_season_average(call):
    only_points = {**POSTED_LINE, "lines": {"PTS": POSTED_LINE["lines"]["PTS"]}}
    via = game_logs_with_closing(posted_line=only_points)
    data = (await call("query_game_logs", {**PLAYER, "market": "AST"}, via=via)).structured_content
    assert data["line"]["source"] == "season_average"


@pytest.mark.parametrize(
    "bad",
    [{"value": "27.5", "provider": "prizepicks"}, {"value": 27.5}, {"value": -1, "provider": "x"}, None, 5],
)
async def test_an_unusable_posted_line_entry_is_ignored(call, bad):
    via = game_logs_with_closing(MIXED_CLOSING_LINES, posted_line={**POSTED_LINE, "lines": {"PTS": bad}})
    data = (await call("query_game_logs", PLAYER, via=via)).structured_content
    assert data["line"]["source"] == "closing"


async def test_line_date_is_forwarded_to_the_backend_only_when_given(call):
    via = posted()
    await call("query_game_logs", PLAYER, via=via)
    await call("query_game_logs", {**PLAYER, "line_date": "2026-04-10"}, via=via)
    first, second = via.game_log_params()
    assert "line_date" not in dict(first)
    assert dict(second)["line_date"] == "2026-04-10"


async def test_the_slate_date_is_the_line_day_unless_one_is_named(call):
    via = posted()
    await call("query_game_logs", {**PLAYER, "date": "2026-04-10"}, via=via)
    await call("query_game_logs", {**PLAYER, "date": "2026-04-10", "line_date": "2026-04-08"}, via=via)
    first, second = via.game_log_params()
    assert dict(first)["line_date"] == "2026-04-10"
    assert dict(second)["line_date"] == "2026-04-08"


async def test_a_line_date_that_is_not_a_date_is_refused(call):
    result = await call("query_game_logs", {**PLAYER, "line_date": "April 10"}, via=posted())
    assert result.is_error
    assert "line_date must be a real YYYY-MM-DD date" in text_of(result)


async def test_a_named_day_is_worded_as_that_day_with_the_books_name(call):
    body = {
        "game_id": "0022500900",
        "game_date": "2026-04-10",
        "matchup": "DET @ CHA",
        "lines": {"PTS": {"value": 27.5, "provider": "draftkings"}},
    }
    via = game_logs_with_closing(posted_line=body)
    result = await call("query_game_logs", {**PLAYER, "line_date": "2026-04-10"}, via=via)
    data = result.structured_content
    assert (data["line"]["label"], data["line"]["provider"]) == ("Line on Apr 10", "DraftKings")
    assert "Line on Apr 10 27.5 (DraftKings, DET @ CHA on 2026-04-10)" in text_of(result)


async def test_with_no_day_named_his_next_games_line_is_worded_as_that_day(call):
    via = game_logs_with_closing(
        posted_line={**POSTED_LINE, "game_date": "2026-09-25", "matchup": "DET @ CHA"}
    )
    result = await call("query_game_logs", PLAYER, via=via)
    assert result.structured_content["line"]["label"] == "Line on Sep 25"
    assert "Line on Sep 25 27.5 (PrizePicks, DET @ CHA on 2026-09-25)" in text_of(result)


async def test_line_date_of_today_is_worded_as_todays_line(call):
    result = await call("query_game_logs", {**PLAYER, "line_date": "2026-09-24"}, via=posted())
    assert result.structured_content["line"]["label"] == "Today's line"


@needs_node
async def test_the_card_draws_one_line_and_names_todays_line_provider_and_game(call):
    structured = (await call("query_game_logs", PLAYER, via=posted())).structured_content
    html = render_card("game-logs", structured)
    svg = run_js(
        card_scripts("game-logs"),
        '(window.renderCard(input), document.getElementById("chart").innerHTML)',
        structured,
    )
    assert svg.count('class="line"') == 1 and 'class="tick' not in svg
    # The line (y 60) is tagged 22 px above with its source and game; the day sits beside the Posted lines label.
    assert '<div class="tag" style="left:34px;top:38.0px">PrizePicks 27.5 · DET vs CHA</div>' in svg
    assert (
        '<div class="posted"><span class="label">Posted lines</span> DET vs CHA · Thu, Sep 24</div>' in html
    )
    assert '<div class="k">Hit rate</div><div class="v">8/11</div>' in html


@needs_node
async def test_the_card_names_a_past_line_day(call):
    body = {
        "game_date": "2026-04-10",
        "matchup": "DET @ CHA",
        "lines": {"PTS": {"value": 27.5, "provider": "draftkings"}},
    }
    structured = (
        await call(
            "query_game_logs",
            {**PLAYER, "line_date": "2026-04-10"},
            via=game_logs_with_closing(posted_line=body),
        )
    ).structured_content
    html = render_card("game-logs", structured)
    assert '<span class="label">Posted lines</span> DET @ CHA · Fri, Apr 10</div>' in html
    assert ">DraftKings 27.5 · DET @ CHA</div>" in chart_of(structured)


@needs_node
async def test_a_user_named_line_is_tagged_as_given_and_hides_the_posted_lines(call):
    structured = (await call("query_game_logs", {**PLAYER, "line": 27.5}, via=posted())).structured_content
    html = render_card("game-logs", structured)
    assert 'class="posted"' not in html and ">Your line 27.5</div>" in chart_of(structured)


@pytest.mark.parametrize("key,name", [("dabble", "Dabble"), ("polymarket", "Polymarket")])
async def test_a_dfs_or_market_provider_is_named(call, key, name):
    via = game_logs_with_closing(
        posted_line={**POSTED_LINE, "lines": {"PTS": {"value": 29.5, "provider": key}}}
    )
    result = await call("query_game_logs", PLAYER, via=via)
    assert result.structured_content["line"]["provider"] == name
    assert f"Today's line 29.5 ({name}, DET vs CHA on 2026-09-24)" in text_of(result)


# A `without` split counted over the next game's posted line (crf04/statsplus#269): the line was set for
# a game the teammate is expected to play, so the split leads and the count is reference.
WITHOUT = {**PLAYER, "without": ["Jalen Duren"]}
SPLIT_NOTE = (
    "The line was set for DET vs CHA on 2026-09-24; the games counted are only those without Jalen Duren, "
    "so this count is reference for a different role, not his record against this line."
)


def reading_of(result) -> str:
    return next(t.text for t in result.content if t.text.startswith("Reading:"))


async def test_a_without_split_leads_with_its_averages_and_calls_the_posted_line_count_reference(call):
    result = await call("query_game_logs", WITHOUT, via=posted())
    data = result.structured_content
    assert data["line"]["split_note"] == SPLIT_NOTE
    assert data["line"]["note"].endswith("closing lines are not used. " + SPLIT_NOTE)
    assert reading_of(result).startswith(
        "Reading: no line was named and these are only the games without a teammate, so lead with the "
        "filtered vs season average; then give the games over the posted line in `line` (overall, last 5 "
        "and last 10) as reference, saying the line was set for its game while these games are only those "
        "without the named teammates; never call the count his record against the line."
    )
    text = text_of(result)
    assert SPLIT_NOTE in text
    # Wording only: the count is unchanged.
    assert (data["display"]["line"], data["display"]["over_line"]) == (27.5, "8/11")
    assert missing_from_text(data, text) == []


async def test_a_named_line_still_leads_a_without_split(call):
    result = await call("query_game_logs", {**WITHOUT, "line": 8.5}, via=posted())
    assert "split_note" not in result.structured_content["line"]
    assert reading_of(result).startswith("Reading: the user named a line, so lead with the games over it")


async def test_a_with_only_filter_keeps_the_posted_line_reading(call):
    result = await call("query_game_logs", {**PLAYER, "with": ["Jalen Duren"]}, via=posted())
    assert "split_note" not in result.structured_content["line"]
    assert reading_of(result).startswith(
        "Reading: no line was named, so lead with the games over the posted line"
    )


@needs_node
async def test_the_card_says_why_a_without_splits_count_is_reference(call):
    structured = (await call("query_game_logs", WITHOUT, via=posted())).structured_content
    html = render_card("game-logs", structured)
    assert (
        '<div class="others-note split-note">The line was set for DET vs CHA on 2026-09-24; the games counted '
        "are only those without Jalen Duren, so this count is reference for a different role, not his record "
        "against this line.</div>"
    ) in html
    plain = render_card("game-logs", (await call("query_game_logs", PLAYER, via=posted())).structured_content)
    assert "split-note" not in plain


async def test_an_unconfirmed_without_name_stays_the_closest_match_in_the_caveat(call):
    result = await call("query_game_logs", {**PLAYER, "without": ["Jalen Duran"]}, via=posted())
    note = result.structured_content["line"]["split_note"]
    assert 'only those without the closest match to "Jalen Duran",' in note
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- crf04/statsplus#274: every provider and book posting the line, one chosen on the card ---------------

# One chip per line, most sources first, each with its group's highest Over and Under (FanDuel's -112 and
# Kalshi's +108 for 29.5).
SPLIT_GROUPS = [
    ("29.5", "7 sources", "o<b>-112</b> u<b>+108</b>"),
    ("30.5", "BetRivers", "o<b>+102</b> u<b>-128</b>"),
]
GROUP_CHIP = (
    r'<button type="button" class="grp( on)?( open)?" data-group="[\d.]+" aria-expanded="(?:true|false)">'
    r'<b>([\d.]+)</b> <span class="src-name">([^<]+)</span><span class="best">(.*?)</span>'
)
# The 29.5 group opened: every source in posting order with its prices, the best per side marked "top".
SPLIT_OPEN = [
    ("Underdog", "-118", "-104"),
    ("Dabble", "-122", "-122"),
    ("Polymarket", "-120", "+102"),
    ("Kalshi", "-127", "<+108>"),
    ("Novig", "-115", "-105"),
    ("DraftKings", "-115", "-105"),
    ("FanDuel", "<-112>", "-108"),
]
SOURCE_CHIP = (
    r'<button type="button" class="src( on)?" data-source="(\d+)" aria-pressed="(?:true|false)">'
    r'<span class="src-name">([^<]+)</span> <span class="px">(.*?)</span></button>'
)


def split(posted_line=POSTED_LINE_SPLIT):
    return game_logs_with_closing(posted_line=posted_line)


def split_with_points(date: str, points: int | None) -> FixtureTransport:
    """The split sources over the fixture's games, with the game on `date` scoring `points`."""

    body = load("game-logs-cade-cunningham.json")
    rows = [{**r, "PTS": points} if r["GAME_DATE"] == date else r for r in body["game_logs"]]
    return FixtureTransport(
        {
            "/games/game_logs": lambda r: httpx.Response(
                200, json={**body, "game_logs": rows, "posted_line": POSTED_LINE_SPLIT}
            )
        }
    )


def groups(html: str) -> tuple[list[tuple[str, str, str]], list[str], list[str]]:
    """Each line chip's (line, sources, best prices), the lines highlighted as counted, and the open ones."""

    found = re.findall(GROUP_CHIP, html)
    return (
        [(line, who, best) for _, _, line, who, best in found],
        [line for on, _, line, _, _ in found if on],
        [line for _, open_, line, _, _ in found if open_],
    )


def sources(html: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The open row's (name, over, under), a best price as <price>, and the names of the chosen ones."""

    def side(px: str, letter: str) -> str:
        price = re.search(rf'{letter}<span( class="top")?>([^<]+)</span>', px)
        return px if price is None else f"<{price[2]}>" if price[1] else price[2]

    found = re.findall(SOURCE_CHIP, html)
    return [(name, side(px, "o"), side(px, "u")) for _, _, name, px in found], [
        n for on, _, n, _ in found if on
    ]


def click(structured, *targets: dict[str, str], element: str = "root") -> str:
    """Render, tap each target in turn (a `data-group` or `data-source` dataset), and read `element` back."""

    root = 'document.getElementById("root")'
    taps = "".join(
        f", {root}.onclick({{ target: {{ closest: () => ({{ dataset: {json.dumps(t)}, parentNode: {{ scrollLeft: 0 }} }}) }} }})"
        for t in targets
    )
    expression = f'(window.renderCard(input), {root}.querySelector = () => ({{}}){taps}, document.getElementById("{element}").innerHTML)'
    return run_js(card_scripts("game-logs"), expression, structured)


def choose(structured, index: int, element: str = "root") -> str:
    return click(structured, {"source": str(index)}, element=element)


def chart_of(structured) -> str:
    return click(structured, element="chart")


async def test_the_answer_says_how_many_sources_post_the_default_line(call):
    result = await call("query_game_logs", PLAYER, via=split())
    data, text = result.structured_content, text_of(result)
    assert (data["line"]["value"], data["line"]["provider"]) == (29.5, "Dabble")
    assert (data["line"]["posted_by"], data["line"]["source_count"]) == (7, 8)
    assert "Today's line 29.5 (Dabble, DET vs CHA on 2026-09-24), posted by 7 of 8 sources;" in text
    assert (data["display"]["over_line"], data["display"]["over_line_pct"]) == ("6/11", 54.5)
    assert (data["display"]["over_line_last5"], data["display"]["over_line_last10"]) == ("3/5", "5/10")
    assert missing_from_text(data, text) == []


async def test_a_single_source_is_one_source(call):
    only = {
        **POSTED_LINE,
        "provider_lines": {"prizepicks": {"PTS": 27.5}},
        "line_prices": {},
        "book_lines": {},
    }
    result = await call("query_game_logs", PLAYER, via=game_logs_with_closing(posted_line=only))
    assert "Today's line 27.5 (PrizePicks, DET vs CHA on 2026-09-24), posted by 1 of 1 source," in text_of(
        result
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


@needs_node
async def test_the_card_lists_every_source_and_starts_on_the_one_the_server_names(call):
    structured = (await call("query_game_logs", PLAYER, via=split())).structured_content
    html = render_card("game-logs", structured)
    assert groups(html) == (SPLIT_GROUPS, ["29.5"], [])
    assert sources(html) == ([], [])
    assert (
        '<div class="k">Hit rate</div><div class="v">6/11</div><div class="from">54.5%</div>'
        '<span class="corner recent">L5 <b>3/5</b> · L10 <b>5/10</b></span>'
    ) in html
    assert ">Dabble 29.5 · DET vs CHA</div>" in chart_of(structured)


@needs_node
async def test_tapping_a_line_chip_opens_its_sources_with_the_best_price_per_side(call):
    structured = (await call("query_game_logs", PLAYER, via=split())).structured_content
    html = click(structured, {"group": "29.5"})
    assert groups(html) == (SPLIT_GROUPS, ["29.5"], ["29.5"])
    assert sources(html) == (SPLIT_OPEN, ["Dabble"])
    # Opening a chip only shows its sources: the counted line and its tally stay the server's.
    assert '<div class="v">6/11</div>' in html
    # A second tap closes it; opening the other line shows its one source.
    assert sources(click(structured, {"group": "29.5"}, {"group": "29.5"})) == ([], [])
    assert sources(click(structured, {"group": "30.5"})) == ([("BetRivers", "<+102>", "<-128>")], [])


@needs_node
async def test_a_line_no_source_prices_says_no_prices_and_sorts_after_bigger_groups(call):
    structured = (await call("query_game_logs", PLAYER, via=split())).structured_content
    prices = structured["line"]["prices"]
    # PrizePicks has no per-pick price and posts first; two unpriced books share 28.5 after BetRivers.
    prices["providers"].insert(0, {"provider": "PrizePicks", "line": 31.5, "over": None, "under": None})
    prices["books"] += [
        {"book": "Caesars", "line": 28.5, "over": None, "under": None},
        {"book": "BetMGM", "line": 28.5, "over": -110, "under": None},
    ]
    html = render_card("game-logs", structured)
    assert groups(html)[0] == [
        ("29.5", "7 sources", "o<b>-112</b> u<b>+108</b>"),
        ("28.5", "2 sources", "o<b>-110</b>"),
        ("31.5", "PrizePicks", "no prices"),
        ("30.5", "BetRivers", "o<b>+102</b> u<b>-128</b>"),
    ]
    assert sources(click(structured, {"group": "28.5"}))[0] == [
        ("Caesars", "no price", "no price"),
        ("BetMGM", "<-110>", "–"),
    ]
    assert '<span class="src-name">PrizePicks</span> <span class="px">no price</span>' in click(
        structured, {"group": "31.5"}
    )


@needs_node
async def test_choosing_a_source_redraws_its_line_and_recounts_the_games(call):
    structured = (await call("query_game_logs", PLAYER, via=split())).structured_content
    html = click(structured, {"group": "30.5"}, {"source": "7"})
    assert groups(html)[1:] == (["30.5"], ["30.5"]) and sources(html)[1] == ["BetRivers"]
    # Over 30.5, oldest first 31 29 32 30 22 27 36 24 31 28 33: five games, three of the last five, four of ten.
    assert (
        '<div class="k">Hit rate</div><div class="v">5/11</div><div class="from">45.5%</div>'
        '<span class="corner recent">L5 <b>3/5</b> · L10 <b>4/10</b></span>'
    ) in html
    # The highest score, 36, gives ymax 40, so 30.5 sits at y = 170 - 160 * 30.5 / 40.
    svg = choose(structured, 7, "chart")
    assert ">BetRivers 30.5 · DET vs CHA</div>" in svg
    found = re.findall(r'<line class="line" x1="[\d.]+" x2="[\d.]+" y1="([\d.]+)"', svg)
    assert [float(y) for y in found] == [pytest.approx(48)]
    assert re.findall(r'<path class="(over|under)"', svg) == [
        *("over", "under", "over", "under", "under", "under", "over", "under", "over", "under", "over")
    ]
    # With the oldest game at 20, the last ten (no 2025-11-21) hold four games over 30.5, the first ten three.
    early = (
        await call("query_game_logs", PLAYER, via=split_with_points("2025-11-21", 20))
    ).structured_content
    assert (
        '<div class="v">4/11</div><div class="from">36.4%</div><span class="corner recent">L5 <b>3/5</b> · L10 <b>4/10</b>'
        in choose(early, 7)
    )


@needs_node
async def test_a_chosen_source_counts_a_missing_stat_as_under(call):
    structured = (
        await call("query_game_logs", PLAYER, via=split_with_points("2026-04-12", None))
    ).structured_content
    html = choose(structured, 7)
    assert (
        '<div class="v">4/11</div><div class="from">36.4%</div><span class="corner recent">L5 <b>2/5</b> · L10 <b>3/10</b>'
        in html
    )


@needs_node
async def test_the_picker_is_absent_without_sources_or_with_a_named_line(call):
    plain = render_card("game-logs", (await call("query_game_logs", PLAYER, via=posted())).structured_content)
    assert 'class="groups"' not in plain and 'class="posted"' in plain
    named = (await call("query_game_logs", {**PLAYER, "line": 28.5}, via=split())).structured_content
    html = render_card("game-logs", named)
    assert 'class="groups"' not in html and ">Your line 28.5</div>" in chart_of(named)


@needs_node
async def test_a_game_equal_to_a_chosen_whole_line_is_not_over_it(call):
    books = POSTED_LINE_SPLIT["book_lines"]["PTS"]["books"]
    whole = {
        **POSTED_LINE_SPLIT,
        "book_lines": {
            "PTS": {**POSTED_LINE_SPLIT["book_lines"]["PTS"], "books": [*books[:2], {**books[2], "line": 31}]}
        },
    }
    structured = (await call("query_game_logs", PLAYER, via=split(posted_line=whole))).structured_content
    # The two 31-point games are not over 31: only 32, 36 and 33 are.
    assert (
        '<div class="v">3/11</div><div class="from">27.3%</div><span class="corner recent">L5 <b>2/5</b> · L10 <b>3/10</b>'
        in choose(structured, 7)
    )


@needs_node
def test_the_card_rounds_a_chosen_percentage_as_the_server_does():
    # Python rounds a tie to the even tenth: 1 of 16 is 6.25, so 6.2, where toFixed and Math.round give 6.3.
    samples = [(hits, n) for n in range(1, 83) for hits in range(n + 1)]
    games = {f"{hits}/{n}": [{"PTS": 32}] * hits + [{"PTS": 20}] * (n - hits) for hits, n in samples}
    card = run_js(
        card_scripts("game-logs"),
        "Object.fromEntries(Object.entries(input).map(([k, g]) => [k, overCounts(g, 'PTS', 31).over_line_pct]))",
        games,
    )
    server = {
        key: _display("PTS", None, None, rows, ["PTS"], 31)["over_line_pct"] for key, rows in games.items()
    }
    assert (card["1/16"], card["3/16"], card["1/8"], card["5/16"], card["7/16"]) == (
        6.2,
        18.8,
        12.5,
        31.2,
        43.8,
    )
    assert {key: pct for key, pct in card.items() if pct != server[key]} == {}


@needs_node
async def test_the_card_escapes_every_provider_and_opponent_it_draws(call):
    structured = (await call("query_game_logs", PLAYER, via=split())).structured_content
    hostile = "<i>D&amp</i>"
    shown = "&lt;i&gt;D&amp;amp&lt;/i&gt;"
    line = structured["line"]
    prices = line["prices"]
    providers = [
        {**p, "provider": hostile} if p["provider"] == line["provider"] else p for p in prices["providers"]
    ]
    games = [{**structured["games"][0], "opp": "</title><img src=x>"}, *structured["games"][1:]]
    hostile_card = {
        **structured,
        "games": games,
        "line": {**line, "provider": hostile, "prices": {**prices, "providers": providers}},
    }
    chart = chart_of(hostile_card)
    assert f">{shown} 29.5 · DET vs CHA</div>" in chart
    assert "&lt;/title&gt;&lt;img src=x&gt;" in chart and "<img" not in chart
    opened = click(hostile_card, {"group": "29.5"})
    assert shown in opened and "<i>D" not in opened
