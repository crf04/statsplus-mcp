"""The Game-log card shows the new filters and the teammate explanation, in both of its states."""

from __future__ import annotations

import re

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
    "played 30-48 minutes (inclusive)",
    "home games only",
    "against OKC",
    "with Jalen Duren",
    "without Jaylen Brown",
]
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
    for words in CHIPS:
        assert f'<span class="chip main">{words}</span>' in html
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
    assert '<span class="chip">2025-26 · thru 4/9/26</span>' in html
    assert "the day before" not in html and not re.search(r"\d+ games?</span>", html)


async def test_a_rank_chip_shows_the_range_alone(call):
    vs = {"vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}]}
    html = render_card(
        "game-logs", (await call("query_game_logs", {"player": "Cade Cunningham", **vs})).structured_content
    )
    assert "</b> · ranked 1–8</span>" in html


async def test_the_over_line_tally_reads_as_hits_over_window(call):
    structured = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    disp = structured["display"]
    html = render_card("game-logs", structured)
    assert f"· L<b>{disp['over_line_last5']}</b> · L<b>{disp['over_line_last10']}</b></div>" in html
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
    assert html.count("L<b>3/3</b>") == 1


async def test_an_identity_warning_stays_beside_the_title(call):
    # crf04/statsplus#155 drops the card's limits, but never the one that says whose logs these are not.
    namesake = (await call("query_game_logs", {"player": "Cade Cunningham (MEM)"})).structured_content
    html = render_card("game-logs", namesake)
    assert (
        '<div class="title">Cade Cunningham <span class="sub">PTS game logs</span></div>\n'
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


async def test_the_legend_names_a_user_line_and_leaves_the_season_average_label_alone(call):
    mine = (await call("query_game_logs", {"player": "Cade Cunningham", "line": 27.5})).structured_content
    assert '<i class="dash"></i>Your line <b>27.5</b>' in render_card("game-logs", mine)
    default = (await call("query_game_logs", {"player": "Cade Cunningham"})).structured_content
    assert '<i class="dash"></i>Season avg <b>25.8</b>' in render_card("game-logs", default)


async def test_a_user_line_is_shown_as_given_and_the_tally_is_headed_over_line(call):
    for given, shown in ((26.96, "26.96"), (27.5, "27.5"), (28, "28")):
        structured = (
            await call("query_game_logs", {"player": "Cade Cunningham", "line": given})
        ).structured_content
        html = render_card("game-logs", structured)
        assert f'<i class="dash"></i>Your line <b>{shown}</b>' in html
        assert '<div class="k">Over line</div>' in html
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
    assert re.findall(r'<rect class="(over|under)"', svg) == [
        *("under", "over", "over", "under", "under", "over", "over", "under", "over", "under", "over")
    ]
    # A tick across every bar: solid on the 8 closing lines, dashed on the 3 season-average games; no single line.
    assert svg.count('class="tick"') == 8 and svg.count('class="tick avg"') == 3
    assert 'class="line"' not in svg
    assert '<div class="k">Over line</div><div class="v">6/11</div>' in html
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
    assert "(rank not reported): 33.0 PTS, 34.0 MIN, DraftKings closing line 30.5</title>" in svg
    assert "36.0 PTS, 37.0 MIN, FanDuel closing line 33.5</title>" in svg
    assert "28.0 PTS, 36.0 MIN, DraftKings closing line 28</title>" in svg
    # The season-average games carry no line of their own to name.
    assert svg.count("closing line") == 8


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
    assert '<i class="dash"></i>Season avg <b>25.8</b></span>' in render_card("game-logs", structured)


# The chart is 150 high with 8 above and 22 below its plot, so a value v sits at y = 128 - 120 * v / ymax, and
# the highest value here (36 points) gives ymax 40.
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
        (False, 128 - 3 * 32.5),
        (True, 128 - 3 * 25.8),
        (False, 128 - 3 * 28.5),
        (False, 128 - 3 * 31.5),
        (False, 128 - 3 * 22.5),
        (True, 128 - 3 * 25.8),
        (False, 128 - 3 * 33.5),
        (False, 128 - 3 * 26.5),
        (True, 128 - 3 * 25.8),
        (False, 128 - 3 * 28),
        (False, 128 - 3 * 30.5),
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
    assert (False, pytest.approx(128 - 120 * 60.5 / 70)) in [(a, pytest.approx(y)) for a, y in ticks(svg)]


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
