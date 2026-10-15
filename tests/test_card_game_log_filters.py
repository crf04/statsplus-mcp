"""The Game-log card shows the new filters and the teammate explanation, in both of its states."""

from __future__ import annotations

import re

import httpx
import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import FixtureTransport, load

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
        await call("query_game_logs", {"player": "Cade Cunningham", "date": "2026-04-10"}, send_date_to=True)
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
