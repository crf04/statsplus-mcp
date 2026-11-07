"""The Matchup card's court sheet (crf04/statsplus-mcp#28): a real tool call's structuredContent rendered by
the served card under Node; market tiles switch the market inside the card."""

from __future__ import annotations

import re

import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from fixture_api import FixtureTransport, load
from test_shooting_markets import matchup_with_dabble

pytestmark = [pytest.mark.anyio, needs_node]

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
CLICK = (
    '(window.renderCard(input), document.getElementById("root").onclick('
    '{target: {closest: () => ({dataset: {market: "%s"}})}}), document.getElementById("root").innerHTML)'
)


def up(alpha):
    return f"rgba(var(--up-rgb), {alpha})"


def down(alpha):
    return f"rgba(var(--down-rgb), {alpha})"


# Each region's geometry and tint, in drawing order: the arc is the court's whole floor, the corners are the
# two 30-wide strips, mid is the area inside the 3-point line, paint is the lane, rim the arc under the hoop.
ARC = '<rect width="500" height="400"'
MID = '<path d="M30 0 L30 140 A237.5 237.5 0 0 0 470 140 L470 0 Z"'
PAINT = '<rect x="170" width="160" height="190"'
RIM = '<path d="M190 0 L190 75 A60 60 0 0 0 310 75 L310 0 Z"'
LEFT = '<rect width="30" height="140"'
RIGHT = '<rect x="470" width="30" height="140"'


def regions(tints):
    return [
        ("arc", ARC, tints["arc"]),
        ("corner", LEFT, tints["corner"]),
        ("corner", RIGHT, tints["corner"]),
        ("mid", MID, tints["mid"]),
        ("paint", PAINT, tints["paint"]),
        ("rim", RIM, tints["rim"]),
    ]


# Shot zones, PTS vs CHA: Above-break 3 +18%, Corner 3 -18%, Mid-range +3%, Paint -3%, Restricted area +12%.
SHOT_ZONE_SHAPES = regions(
    {"arc": up(0.76), "corner": down(0.76), "mid": up(0.23), "paint": down(0.23), "rim": up(0.55)}
)
SHOT_ZONE_LABELS = [
    ("rim", False, "31%", "25th · +12%"),
    ("paint", False, "18%", "13th · −3%"),
    ("mid", False, "21%", "18th · +3%"),
    ("arc", False, "26%", "29th · +18%"),
    ("corner", True, "4%", None),
    ("corner", True, "4%", None),
]
# Assist locations, AST vs CHA: Arc 3 +15%, Corner 3 +6%, Long mid-range -2%, Short mid-range +5%, Rim +10%.
ASSIST_SHAPES = regions(
    {"arc": up(0.66), "corner": up(0.33), "mid": down(0.19), "paint": up("0.30"), "rim": up(0.48)}
)
ASSIST_LABELS = [
    ("rim", False, "41%", "23rd · +10%"),
    ("paint", False, "13%", "19th · +5%"),
    ("mid", False, "10%", "14th · −2%"),
    ("arc", False, "24%", "27th · +15%"),
    ("corner", True, "12%", None),
    ("corner", True, "12%", None),
]


def shapes(html):
    """(region, opening of its shape, fill) for each tinted court shape, in drawing order."""

    found = re.findall(r'(<(?:rect|path)[^>]*?) data-region="(\w+)" style="fill:([^"]*)"/>', html)
    return [(region, shape, fill) for shape, region, fill in found]


def labels(html):
    found = re.findall(
        r'<div class="rl( rot)?" data-region="(\w+)"[^>]*><b>([^<]*)</b>(?:<small>([^<]*)</small>)?</div>',
        html,
    )
    return [(region, bool(rot), share, second or None) for rot, region, share, second in found]


def after_click(structured, market):
    return run_js(card_scripts("matchup"), CLICK % market, structured)


async def test_pts_is_selected_first_and_its_court_is_the_shot_zones(call):
    result = await call("get_matchup", GAME)
    html = render_card("matchup", result.structured_content)
    assert '<button type="button" class="tile mk on" data-market="PTS" aria-pressed="true">' in html
    assert 'aria-label="Shot zones half court"' in html
    # Restricted area: CHA 25th, +12% vs league (green); his share 31%.
    assert shapes(html) == SHOT_ZONE_SHAPES
    assert labels(html) == SHOT_ZONE_LABELS
    assert "35.3" in html  # the last-10 minutes average, as the text states it
    assert "PTS Matchup Score" in html
    assert "DET @ <b>CHA</b> · Apr 10 Slate · Final" in html


async def test_the_ast_tile_redraws_the_court_from_assist_locations(call):
    result = await call("get_matchup", GAME)
    html = after_click(result.structured_content, "AST")
    assert '<button type="button" class="tile mk on" data-market="AST" aria-pressed="true">' in html
    assert 'aria-label="Assist locations half court"' in html
    assert 'aria-label="Shot zones half court"' not in html
    assert shapes(html) == ASSIST_SHAPES
    assert labels(html) == ASSIST_LABELS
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
    # Pull-ups: 47% of his Diet against the league's 40% (tick at 40/47 of the bar); CHA 4th, -15%.
    assert '<span class="t l">47%</span>' in html
    assert '<div class="lb"><i style="width:100.0%"></i><s style="right:85.1%"></s></div>' in html
    assert (
        '<span class="lab" title="Pull-ups: 47% of his Diet (league 40%) · CHA 4th (-15% vs league)">Pull-ups</span>'
        in html
    )
    assert '<span class="t r"><span>−15%</span><span>4th</span></span>' in html
    assert html.count('class="bf"') == 2  # Shot types and Play types; Shot zones is the court


async def test_rank_pill_runs_green_at_30_and_red_at_1(call):
    result = await call("get_matchup", GAME)
    html = after_click(result.structured_content, "REB")
    # REB: CHA ranks 9th in allowing rebounds; Traditional has no Diet, so a rank pill and no court.
    assert '<span class="rpill" style="background:hsl(33,62%,42%)">9</span>' in html
    assert "court" not in html.replace("courtbox", "")
    assert "CHA allows rebounds" in html
    # The backend rank passes through: 30 (allows the most) is green; 1 (allows the fewest) is red.
    for backend_rank, pill in ((30, 'hsl(119,62%,42%)">30<'), (1, 'hsl(0,62%,42%)">1<')):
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
    assert "Last 15 <b>−3%</b><em>low conf.</em>" in html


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


async def test_a_market_call_keeps_every_tile_and_opens_on_the_asked_market(call):
    """crf04/statsplus#143: `market` trims the text, never the card."""

    html = render_card("matchup", (await call("get_matchup", {**GAME, "market": "REB"})).structured_content)
    assert '<button type="button" class="tile mk on" data-market="REB" aria-pressed="true">' in html
    assert 'data-market="PTS"' in html and 'data-market="AST"' in html
    assert "REB Matchup Score" in html


async def test_the_card_leaves_the_limits_to_the_tool_text(call):
    result = await call("get_matchup", GAME)
    limits = result.structured_content["limits"]
    assert any("hindsight" in limit for limit in limits)
    html = render_card("matchup", result.structured_content)
    for limit in limits:
        assert limit not in html
    assert "hindsight" not in html


async def test_a_low_confidence_blend_is_labelled_low_confidence_not_thin(call):
    """crf04/statsplus#143: thin Diet evidence reads as low confidence, never as a small sample."""

    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["PTS"]["season"]["blend"]["thin"] = True
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    html = render_card("matchup", (await call("get_matchup", GAME, via=transport)).structured_content)
    assert "PTS Matchup Score · low confidence" in html
    assert '<div class="key"><i></i>low confidence</div>' in html
    assert "thin" not in re.sub(r'class="[^"]*"', "", html)


def _rebound_rows(html):
    """(label, share cell, bar present) for each Rebound types row of the butterfly."""

    section = html.split("Rebound types · REB")[1].split("bfkey")[0]
    return [
        (label, share, "<i " in bar)
        for share, bar, label in re.findall(
            r'<span class="t l">([^<]*)</span>\s*<div class="lb">(.*?)</div>\s*<span class="lab" title="[^"]*">([^<]*)</span>',
            section,
        )
    ]


async def test_rebound_rows_without_a_diet_draw_without_share_bars_and_say_why(call):
    matchup = load("matchup-rebound-types-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    del cade["diet_shares"]["rebound_types"]
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", {**GAME, "market": "REB"}, via=transport)
    html = render_card("matchup", result.structured_content)
    assert "undefined" not in html
    assert _rebound_rows(html) == [
        (label, "–", False)
        for label in (
            "DREB off 2PT misses",
            "DREB off 3PT misses",
            "DREB off FT misses",
            "OREB off 2PT misses",
            "OREB off 3PT misses",
            "OREB off FT misses",
        )
    ]
    assert '<p class="sub">his Rebound types Diet is unavailable.</p>' in html


async def test_rebound_rows_with_a_diet_still_draw_their_share_bars(call):
    matchup = load("matchup-rebound-types-0022501151.json")
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", {**GAME, "market": "REB"}, via=transport)
    html = render_card("matchup", result.structured_content)
    assert "undefined" not in html
    rows = _rebound_rows(html)
    assert rows[0] == ("DREB off 3PT misses", "38%", True)
    assert all(bar for _, _, bar in rows)
    assert "his Rebound types Diet is unavailable" not in html


async def test_an_unscored_category_draws_no_tile_and_the_card_opens_on_pts(call):
    """FTA, FTM, FGM and FG2M carry posted lines but no score (crf04/statsplus#370), so asking for one draws the
    scored markets only and selects PTS."""

    result = await call("get_matchup", {**GAME, "market": "FTA"}, via=matchup_with_dabble())
    html = render_card("matchup", result.structured_content)
    assert '<button type="button" class="tile mk on" data-market="PTS" aria-pressed="true">' in html
    assert not {"FTA", "FTM", "FGM", "FG2M"} & set(re.findall(r'data-market="([^"]+)"', html))
    assert "PTS Matchup Score" in html


async def test_a_market_courtai_has_no_line_for_reads_no_line_on_its_tile(call):
    transport = FixtureTransport()
    transport.matchups["0022501151"] = load("matchup-injuries-0022501151.json")
    html = render_card("matchup", (await call("get_matchup", GAME, via=transport)).structured_content)
    tiles = dict(re.findall(r'data-market="([^"]+)"[^>]*>(.*?)</button>', html, re.S))
    assert [m for m, tile in tiles.items() if '<span class="nl">no line</span>' in tile] == ["AST", "TOV"]
    assert len(tiles) == 6
