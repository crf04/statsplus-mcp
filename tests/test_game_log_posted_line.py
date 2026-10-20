"""query_game_logs counts every game over the line day's posted line when no line is named
(crf04/statsplus#238): a named line, then the posted line for the charted stat, then the closing lines,
then the season average. `line_date` names another day than today and is forwarded to the backend.
"""

from __future__ import annotations

import httpx
import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import MIXED_CLOSING_LINES, POSTED_LINE, FixtureTransport, game_logs_with_closing, load
from parity import missing_from_text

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
    # Solid, unlike a line the user named: the chart and the legend marker both say so.
    assert '<div class="chart solid" id="chart">' in html and '<i class="dash solid"></i>' in html
    assert '<i class="dash solid"></i>Today&#39;s line <b>27.5</b> · PrizePicks · DET vs CHA</span>' in html
    assert '<div class="k">Over line</div><div class="v">8/11</div>' in html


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
    assert "Line on Apr 10 <b>27.5</b> · DraftKings · DET @ CHA</span>" in html


@needs_node
async def test_a_user_named_line_stays_dashed_on_the_card(call):
    structured = (await call("query_game_logs", {**PLAYER, "line": 27.5}, via=posted())).structured_content
    html = render_card("game-logs", structured)
    assert '<div class="chart" id="chart">' in html and '<i class="dash"></i>Your line' in html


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
