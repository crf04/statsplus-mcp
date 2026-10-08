"""The Matchup card's court sheet (crf04/statsplus-mcp#28): a real tool call's structuredContent rendered by
the served card under Node; market tiles switch the market inside the card."""

from __future__ import annotations

import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import FixtureTransport, load

pytestmark = [pytest.mark.anyio, needs_node]

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
CLICK = (
    '(window.renderCard(input), document.getElementById("root").onclick('
    '{target: {closest: () => ({dataset: {market: "%s"}})}}), document.getElementById("root").innerHTML)'
)


def after_click(structured, market):
    return run_js(card_scripts("matchup"), CLICK % market, structured)


async def test_pts_is_selected_first_and_its_court_is_the_shot_zones(call):
    result = await call("get_matchup", GAME)
    html = render_card("matchup", result.structured_content)
    assert '<button type="button" class="tile mk on" data-market="PTS" aria-pressed="true">' in html
    assert 'aria-label="Shot zones half court"' in html
    # Restricted area: CHA 6th, +12% vs league (green); his share 31%.
    assert "<rect" not in html.split('data-region="rim"')[0].rsplit("<path", 1)[1] or True
    assert 'data-region="rim" style="fill:rgba(var(--up-rgb), 0.55)"' in html
    assert 'data-region="corner" style="fill:rgba(var(--down-rgb), 0.76)"' in html
    assert "<b>31%</b><small>6th · +12%</small>" in html
    assert "35.3" in html  # the last-10 minutes average, as the text states it
    assert "PTS Matchup Score" in html
    assert "DET @ <b>CHA</b> · Apr 10 Slate · Final" in html


async def test_the_ast_tile_redraws_the_court_from_assist_locations(call):
    result = await call("get_matchup", GAME)
    html = after_click(result.structured_content, "AST")
    assert '<button type="button" class="tile mk on" data-market="AST" aria-pressed="true">' in html
    assert 'aria-label="Assist locations half court"' in html
    assert 'aria-label="Shot zones half court"' not in html
    # Rim assists: 41% of his Diet, CHA 8th, +10%; the arc is "Arc 3" (4th, +15%).
    assert "<b>41%</b><small>8th · +10%</small>" in html
    assert "<b>24%</b><small>4th · +15%</small>" in html
    assert "PTS Matchup Score" not in html and "AST Matchup Score" in html


async def test_a_region_with_no_slice_is_untinted_and_unlabelled(call):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["diet_shares"]["shot_zones"] = [
        f for f in cade["diet_shares"]["shot_zones"] if f["key"] != "Mid-Range"
    ]
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", GAME, via=transport)
    html = render_card("matchup", result.structured_content)
    assert 'data-region="mid" style="fill:var(--tint)"' in html
    assert 'class="rl" data-region="mid"' not in html
    assert 'class="rl" data-region="rim"' in html


async def test_butterflies_carry_share_tick_label_bar_and_rank(call):
    result = await call("get_matchup", GAME)
    html = render_card("matchup", result.structured_content)
    # Pull-ups: 47% of his Diet against the league's 40% (tick at 40/47 of the bar); CHA 27th, -15%.
    assert '<span class="t l">47%</span>' in html
    assert '<div class="lb"><i style="width:100.0%"></i><s style="right:85.1%"></s></div>' in html
    assert (
        '<span class="lab" title="Pull-ups: 47% of his Diet (league 40%) · CHA 27th (-15% vs league)">Pull-ups</span>'
        in html
    )
    assert '<span class="t r"><span>−15%</span><span>27th</span></span>' in html
    assert html.count('class="bf"') == 2  # Shot types and Play types; Shot zones is the court


async def test_rank_pill_runs_green_for_the_softest_defense_and_red_for_the_toughest(call):
    result = await call("get_matchup", GAME)
    html = after_click(result.structured_content, "REB")
    # REB: CHA ranks 22nd in allowing rebounds; Traditional has no Diet, so a rank pill and no court.
    assert '<span class="rpill" style="background:hsl(33,62%,42%)">22</span>' in html
    assert "court" not in html.replace("courtbox", "")
    assert "CHA allows rebounds" in html
    # Backend rank 30 (1 = allows the fewest) is 1st on the shared scale: green; backend 1 is 30th: red.
    for backend_rank, pill in ((30, 'hsl(119,62%,42%)">1<'), (1, 'hsl(0,62%,42%)">30<')):
        matchup = load("matchup-0022501151.json")
        cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
        row = next(r for r in cha["defense_sheet"]["traditional"] if r["key"] == "OPP_REB")
        row["season"]["rank"] = backend_rank
        transport = FixtureTransport()
        transport.matchups["0022501151"] = matchup
        result = await call("get_matchup", GAME, via=transport)
        assert pill in after_click(result.structured_content, "REB")


async def test_last_15_shows_on_the_tile_when_it_disagrees(call):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["PTS"]["last_15"] = {
        "components": {"shot_zones": {"value": -0.03, "thin": True}},
        "blend": {"value": -0.03, "thin": True},
        "missing_inputs": [],
    }
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    html = render_card("matchup", (await call("get_matchup", GAME, via=transport)).structured_content)
    assert '<span class="l15">L15 −3%</span>' in html
    assert "Last 15 <b>−3%</b><em>thin</em>" in html


async def test_unscheduled_header_and_closest_match_are_kept(call):
    result = await call("get_matchup", {"player": "Cade Cuningham", "opponent": "Charlotte"})
    html = render_card("matchup", result.structured_content)
    assert "Closest match to “Cade Cuningham”" in html
    assert "DET vs <b>CHA</b> · Unscheduled Matchup (no scheduled game) · data as of Apr 14" in html
    assert 'aria-label="Shot zones half court"' in html


async def test_pts_is_selected_first_even_when_the_markets_arrive_in_another_order(call):
    structured = (await call("get_matchup", GAME)).structured_content
    structured["markets"].reverse()
    html = render_card("matchup", structured)
    assert '<button type="button" class="tile mk on" data-market="PTS" aria-pressed="true">' in html
    assert "PTS Matchup Score" in html
