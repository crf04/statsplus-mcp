"""The Game-log card shows the new filters and the teammate explanation, in both of its states."""

from __future__ import annotations

import re
from datetime import date, timedelta
from itertools import pairwise

import httpx
import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import MIXED_CLOSING_LINES, FixtureTransport, game_logs_with_closing, load

pytestmark = [pytest.mark.anyio, needs_node]

ARGUMENTS = {
    "player": "Cade Cunningham",
    "minutes": [30, 48],
    "location": "home",
    "opponent": "OKC",
    "with": ["Jalen Duren"],
    "without": ["Jaylen Brown"],
}
BASIS = "A teammate counts when he appeared in the game for his team (game-level, not on-court lineups)."
CHIPS = [
    ("Minutes", "30–48"),
    ("Where", "Home"),
    ("Opponent", "OKC"),
    ("With", "Jalen Duren"),
    ("Without", "Jaylen Brown"),
]


def chip(label: str, value: str) -> str:
    return f'<span class="filter"><span class="k">{label}</span><b>{value}</b></span>'


NO_GAMES = FixtureTransport(
    {
        "/games/game_logs": lambda r: httpx.Response(
            200, json={**load("game-logs-cade-cunningham.json"), "game_logs": [], "averages": []}
        )
    }
)


@pytest.mark.parametrize("via", [None, NO_GAMES], ids=["with-games", "empty"])
async def test_the_card_shows_each_new_filter_and_the_teammate_explanation(call, via):
    structured = (await call("query_game_logs", ARGUMENTS, via=via)).structured_content
    html = render_card("game-logs", structured)
    for label, value in CHIPS:
        assert chip(label, value) in html
    assert "All games" not in html
    # The teammate explanation stays in the tool text; the card no longer draws it (crf04/statsplus#155).
    assert BASIS not in html
    assert bool(structured["games"]) == (via is None)


async def test_the_scope_chip_is_the_season_and_its_last_day(call):
    structured = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham", "date": "2026-04-10", "season": "2025-26"},
            send_date_to=True,
        )
    ).structured_content
    html = render_card("game-logs", structured)
    assert '<span class="count"><b>11</b> of 64 games · 2025-26 thru 4/9/26</span>' in html
    assert '<span class="filter none"><b>All games</b></span>' in html
    assert "the day before" not in html


async def test_the_count_without_a_cutoff_names_the_season_alone(call):
    structured = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    html = render_card("game-logs", structured)
    assert '<span class="count"><b>11</b> of 64 games · current season</span>' in html


@pytest.mark.parametrize(
    "ranks,words",
    [
        ([23, 30], "8 teams that allow the most"),
        ([30, 30], "1 team that allows the most"),
        ([1, 8], "8 teams that allow the fewest"),
        ([1, 1], "1 team that allows the fewest"),
        ([11, 20], "ranked 11–20 of 30"),
        ([1, 30], "ranked 1–30 of 30"),
    ],
)
async def test_a_rank_chip_says_the_range_in_plain_words(call, ranks, words):
    vs = {"vs": [{"filter": "Play type: PnR ball handler", "ranks": ranks}]}
    structured = (await call("query_game_logs", {"player": "Cade Cunningham", **vs})).structured_content
    html = render_card("game-logs", structured)
    teams = " ".join(structured["applied"]["teams_matched"])
    assert teams
    assert (
        '<span class="filter"><span class="k">Opp. defense</span><b>PnR ball handler</b>'
        f'<span>{words}</span><span class="teams">{teams}</span></span>'
    ) in html


async def test_two_rank_filters_share_one_line_of_teams(call):
    vs = {
        "vs": [
            {"filter": "Play type: PnR ball handler", "ranks": [23, 30]},
            {"filter": "Traditional: Points allowed", "ranks": [1, 15]},
        ]
    }
    structured = (await call("query_game_logs", {"player": "Cade Cunningham", **vs})).structured_content
    html = render_card("game-logs", structured)
    assert "<b>PnR ball handler</b><span>8 teams that allow the most</span></span>" in html
    assert "<b>Points allowed</b><span>15 teams that allow the fewest</span></span>" in html
    assert html.count('class="teams') == 1 and '<span class="teams all">' in html


async def test_last_n_stat_and_from_date_filters_each_get_a_labelled_chip(call):
    arguments = {
        "player": "Cade Cunningham",
        "last_n": 5,
        "stats": [{"stat": "PTS", "min": 30}],
        "from_date": "2026-01-01",
    }
    structured = (await call("query_game_logs", arguments)).structured_content
    html = render_card("game-logs", structured)
    assert chip("Last", "5 games") in html
    assert chip("Stat", "PTS 30 or more") in html
    assert chip("From", "1/1/26") in html


async def test_the_over_line_tally_reads_as_hits_over_window(call):
    structured = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    disp = structured["display"]
    html = render_card("game-logs", structured)
    assert '<span class="corner recent">L5 <b>4/5</b> · L10 <b>8/10</b></span>' in html
    assert (disp["over_line_last5"], disp["over_line_last10"]) == ("4/5", "8/10")


async def test_fewer_than_five_games_show_one_tally(call):
    body = load("game-logs-cade-cunningham.json")
    three = FixtureTransport(
        {
            "/games/game_logs": lambda r: httpx.Response(
                200, json={**body, "game_logs": body["game_logs"][-3:]}
            )
        }
    )
    structured = (await call("query_game_logs", {"player": "Cade Cunningham"}, via=three)).structured_content
    assert structured["display"]["over_line_last5"] == structured["display"]["over_line_last10"]
    html = render_card("game-logs", structured)
    assert '<span class="corner recent">L3 <b>3/3</b></span>' in html


async def test_an_identity_warning_stays_beside_the_title(call):
    # crf04/statsplus#155 drops the card's limits, but never the one that says whose logs these are not.
    namesake = (await call("query_game_logs", {"player": "Cade Cunningham (MEM)"})).structured_content
    html = render_card("game-logs", namesake)
    assert (
        '<div class="title">Cade Cunningham</div><div class="sub">PTS game logs · DET</div></div></div>\n'
        '        <div class="brand">CourtAI</div>\n'
        '      </div><p class="identity">CourtAI looks players up by name alone, and these logs are for the DET '
        "player named Cade Cunningham, not the MEM one; a namesake cannot be selected by team.</p>"
    ) in html
    typo = (await call("query_game_logs", {"player": "Cade Cuningham"})).structured_content
    html = render_card("game-logs", typo)
    assert (
        '<p class="identity">CourtAI matched this name itself; these logs may be for the closest catalog name, '
        "not necessarily &quot;Cade Cuningham&quot;</p>"
    ) in html
    # The routine limits stay in the tool text only, and a confirmed player gets no warning line.
    plain = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    assert 'class="identity"' not in render_card("game-logs", plain)


def tag(svg: str) -> str:
    """The text of the chart line's tag."""

    found = re.findall(r'<div class="tag" style="[^"]*">([^<]*)</div>', svg)
    assert len(found) == 1, svg[-400:]
    return found[0]


async def test_the_chart_tags_a_user_line_and_the_season_average(call):
    mine = (await call("query_game_logs", {"player": "Cade Cunningham", "line": 27.5})).structured_content
    assert tag(chart_svg(mine)) == "Your line 27.5"
    default = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    assert tag(chart_svg(default)) == "Season avg 25.8"


async def test_a_user_line_is_shown_as_given_and_the_tally_is_headed_hit_rate(call):
    for given, shown in ((26.96, "26.96"), (27.5, "27.5"), (28, "28")):
        structured = (
            await call("query_game_logs", {"player": "Cade Cunningham", "line": given})
        ).structured_content
        assert tag(chart_svg(structured)) == f"Your line {shown}"
        assert '<div class="k">Hit rate</div>' in render_card("game-logs", structured)
    default = render_card(
        "game-logs", (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    )
    assert '<div class="k">Over avg</div>' in default


async def test_a_line_far_beyond_the_scale_cannot_hang_the_chart(call):
    structured = (
        await call("query_game_logs", {"player": "Cade Cunningham", "line": 1000})
    ).structured_content
    structured["display"]["line"] = 1e6  # fixed steps of 10 would draw 10,001 grid lines
    expression = '(window.renderCard(input), document.getElementById("chart").innerHTML)'
    svg = run_js(card_scripts("game-logs"), expression, structured)
    assert 0 < svg.count('class="grid"') <= 45


# --- crf04/statsplus-mcp#76: games counted against their own closing line --------------------------------


def chart_svg(structured) -> str:
    expression = '(window.renderCard(input), document.getElementById("chart").innerHTML)'
    return run_js(card_scripts("game-logs"), expression, structured)


async def test_the_card_draws_each_games_closing_line_and_counts_the_bars_against_it(call):
    structured = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham"},
            via=game_logs_with_closing(MIXED_CLOSING_LINES),
        )
    ).structured_content
    html, svg = render_card("game-logs", structured), chart_svg(structured)
    # Oldest first: 31/32.5 29/25.8 32/28.5 30/31.5 22/22.5 27/25.8 36/33.5 24/26.5 31/25.8 28/28 33/30.5.
    assert re.findall(r'<path class="(over|under)"', svg) == [
        *("under", "over", "over", "under", "under", "over", "over", "under", "over", "under", "over")
    ]
    # A tick across every bar: solid on the 8 closing lines, dashed on the 3 season-average games; no single line.
    assert svg.count('class="tick"') == 8 and svg.count('class="tick avg"') == 3
    assert 'class="line"' not in svg and 'class="tag"' not in svg
    assert '<div class="k">Hit rate</div><div class="v">6/11</div>' in html
    assert '<i class="tick"></i>Closing line <b>DraftKings, FanDuel</b>' in html
    assert '<i class="dash"></i>Season avg <b>25.8</b> · 3 games' in html


async def test_a_closing_line_bar_names_its_line_and_book_in_its_tooltip(call):
    structured = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham"},
            via=game_logs_with_closing(MIXED_CLOSING_LINES),
        )
    ).structured_content
    svg = chart_svg(structured)
    assert ': 33.0 PTS, 34.0 MIN, DraftKings closing line 30.5"' in svg
    assert '36.0 PTS, 37.0 MIN, FanDuel closing line 33.5"' in svg
    assert '28.0 PTS, 36.0 MIN, DraftKings closing line 28"' in svg
    assert "rank not reported" not in svg
    # The season-average games carry no line of their own to name.
    assert svg.count("closing line") == 8


async def test_hovering_a_bar_shows_its_opponent_its_line_and_the_rest_of_its_row(call):
    structured = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham"},
            via=game_logs_with_closing(MIXED_CLOSING_LINES),
        )
    ).structured_content
    tip = "window.gameTip(input.games[input.i], 'PTS', 25.8, ['REB', 'AST'], true)"
    closing, fallback = (run_js(card_scripts("game-logs"), tip, {**structured, "i": i}) for i in (10, 1))
    assert closing == (
        '<div class="tip-h">Apr 12 · @ UTA</div>'
        '<div class="tip-v"><b class="over">33.0</b> PTS · <span class="over">Over 30.5</span> · DraftKings close</div>'
        '<div class="tip-o">MIN 34.0 · REB 5.0 · AST 11.0</div>'
    )
    # A game without its own closing line is counted against the season average, and says so.
    assert '<b class="over">29.0</b> PTS · <span class="over">Over 25.8</span> · season avg</div>' in fallback
    assert '<div class="tip-h">Dec 12 · vs UTA</div>' in fallback


async def test_every_game_with_a_closing_line_shows_no_season_average_entry(call):
    every = {date: (24.5, "draftkings") for date in MIXED_CLOSING_LINES}
    structured = (
        await call("query_game_logs", {"player": "Cade Cunningham"}, via=game_logs_with_closing(every))
    ).structured_content
    html, svg = render_card("game-logs", structured), chart_svg(structured)
    assert '<i class="tick"></i>Closing line <b>DraftKings</b>' in html
    assert "Season avg" not in html
    assert svg.count('class="tick"') == 11 and 'class="tick avg"' not in svg


async def test_one_game_on_the_season_average_reads_game_not_games(call):
    closing = {**MIXED_CLOSING_LINES, "2026-03-18": (28.5, "draftkings"), "2026-02-09": (26.5, "draftkings")}
    structured = (
        await call("query_game_logs", {"player": "Cade Cunningham"}, via=game_logs_with_closing(closing))
    ).structured_content
    assert "Season avg <b>25.8</b> · 1 game</span>" in render_card("game-logs", structured)


async def test_without_closing_lines_the_card_keeps_its_single_dashed_line(call):
    structured = (
        await call("query_game_logs", {"player": "Cade Cunningham"}, via=game_logs_with_closing())
    ).structured_content
    svg = chart_svg(structured)
    assert svg.count('class="line"') == 1 and 'class="tick' not in svg and "closing line" not in svg
    assert tag(svg) == "Season avg 25.8"
    assert 'class="legend"' not in render_card("game-logs", structured)


# The chart is 190 high with 10 above and 20 below its plot, so a value v sits at y = 170 - 160 * v / ymax,
# and the highest value here (36 points) gives ymax 40.
CLOSING_TICK = r'<line class="tick( avg)?" x1="[\d.]+" x2="[\d.]+" y1="([\d.]+)"'


def ticks(svg: str) -> list[tuple[bool, float]]:
    """(fell back to the season average, y) of each tick, oldest game first."""

    return [(bool(avg), float(y)) for avg, y in re.findall(CLOSING_TICK, svg)]


async def test_each_tick_sits_at_its_own_games_line(call):
    structured = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham"},
            via=game_logs_with_closing(MIXED_CLOSING_LINES),
        )
    ).structured_content
    # Oldest first: 32.5, 25.8 (average), 28.5, 31.5, 22.5, 25.8 (average), 33.5, 26.5, 25.8 (average), 28, 30.5.
    expected = [
        (False, 170 - 4 * 32.5),
        (True, 170 - 4 * 25.8),
        (False, 170 - 4 * 28.5),
        (False, 170 - 4 * 31.5),
        (False, 170 - 4 * 22.5),
        (True, 170 - 4 * 25.8),
        (False, 170 - 4 * 33.5),
        (False, 170 - 4 * 26.5),
        (True, 170 - 4 * 25.8),
        (False, 170 - 4 * 28),
        (False, 170 - 4 * 30.5),
    ]
    assert [(avg, pytest.approx(y)) for avg, y in ticks(chart_svg(structured))] == expected


async def test_a_closing_line_above_every_score_widens_the_chart_to_hold_it(call):
    closing = {**MIXED_CLOSING_LINES, "2026-01-28": (60.5, "draftkings")}
    structured = (
        await call("query_game_logs", {"player": "Cade Cunningham"}, via=game_logs_with_closing(closing))
    ).structured_content
    svg = chart_svg(structured)
    # 60.5 needs the axis to reach 70 (step 10, top x 1.08 rounded up); the scores alone stop at 40.
    assert ">70</text>" in svg
    assert (False, pytest.approx(170 - 160 * 60.5 / 70)) in [(a, pytest.approx(y)) for a, y in ticks(svg)]


async def test_a_resize_redraws_the_ticks_and_the_bars_against_the_same_lines(call):
    structured = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham"},
            via=game_logs_with_closing(MIXED_CLOSING_LINES),
        )
    ).structured_content
    # The card builds its observer before the bridge does, so the first callback captured is the card's.
    capture = (
        "globalThis.ResizeObserver = class { constructor(cb) { globalThis.resized ??= cb; } observe() {} };"
    )
    expression = (
        'window.renderCard(input), document.getElementById("chart").innerHTML = "", globalThis.resized(), '
        'document.getElementById("chart").innerHTML'
    )
    redrawn = run_js([capture, *card_scripts("game-logs")], f"({expression})", structured)
    assert redrawn == chart_svg(structured)
    assert redrawn.count('class="tick avg"') == 3 and redrawn.count('class="tick"') == 8


async def test_a_season_average_game_is_counted_against_the_rounded_average(call):
    # 26.96 rounds to 27.0: the 27-point game without a closing line is not over 27.0 (it is over 26.96).
    data = (
        await call(
            "query_game_logs",
            {"player": "Cade Cunningham"},
            via=game_logs_with_closing(MIXED_CLOSING_LINES, season_pts=26.96),
        )
    ).structured_content
    assert data["line"]["season_average_value"] == 27.0
    assert data["display"]["over_line"] == "5/11"


@pytest.mark.parametrize(
    "change,pill",
    [
        (0.0, '<span class="chg">±0%</span>'),
        (-0.0, '<span class="chg">±0%</span>'),
        (0.1, '<span class="chg up"><span class="up">+0.1%</span></span>'),
        (-2.5, '<span class="chg down"><span class="down">−2.5%</span></span>'),
    ],
)
async def test_a_change_that_rounds_to_zero_is_a_neutral_pill(call, change, pill):
    structured = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    structured["display"]["raw_change_pct"] = change
    structured["display"]["per36_change_pct"] = change
    html = render_card("game-logs", structured)
    assert html.count(f'<span class="corner">{pill}</span>') == 2


def with_games(structured, n: int):
    """`structured` with `n` games on consecutive days from 2025-10-21, cycling the fixture's rows."""

    rows = structured["games"]
    start = date(2025, 10, 21)
    games = [{**rows[i % len(rows)], "date": (start + timedelta(days=i)).isoformat()} for i in range(n)]
    return {**structured, "games": games}


LABEL = r'<text class="day" x="([\d.]+)" y="186" text-anchor="middle">([\d/]+)</text>'


@pytest.mark.parametrize("width", [260, 308, 600])
@pytest.mark.parametrize("n", [1, 5, 11, 40, 82])
async def test_date_labels_never_overlap_and_always_name_the_newest_game(call, n, width):
    structured = with_games(
        (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content, n
    )
    expression = (
        f'(document.getElementById("chart").clientWidth = {width}, window.renderCard(input), '
        'document.getElementById("chart").innerHTML)'
    )
    labels = [
        (float(x), day)
        for x, day in re.findall(LABEL, run_js(card_scripts("game-logs"), expression, structured))
    ]
    newest = date.fromisoformat(structured["games"][-1]["date"])
    assert labels[0][1] == f"{newest.month}/{newest.day}"
    xs = [x for x, _ in labels]
    gaps = [a - b for a, b in pairwise(xs)]
    # A label is at most 5 characters of 9.5 px monospace (about 29 px): 34 px apart, they never touch.
    assert all(gap >= 34 for gap in gaps)
    # Thinned, not dropped: the next label is never more than two label widths and two games away.
    slot = (width - 28) / n
    assert all(gap <= 68 + 2 * slot for gap in gaps)
    assert all(16 + 28 <= x <= width - 16 for x in xs)
