"""The Slate card's Diet strips (crf04/statsplus-mcp#27): a real tool call's structuredContent rendered
by the served card under Node."""

from __future__ import annotations

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load

pytestmark = [pytest.mark.anyio, needs_node]

DATE = "2026-04-10"


async def test_a_strip_cuts_the_diet_by_share_and_colours_it_by_what_the_opponent_allows(call):
    result = await call("get_slate", {"date": DATE})
    html = render_card("slate", result.structured_content)
    # Six favourable players, then Miles Bridges alone in the least favourable list.
    assert html.count('<li class="item">') == 7
    assert html.count('<div class="strip">') == 21
    top = html.index('<div class="sub section">Most favourable · top 6</div>')
    bottom = html.index('<div class="sub section">Least favourable · bottom 1</div>')
    assert top < html.index("Cade Cunningham") < bottom < html.index("Miles Bridges")
    # Each list is its own column of the side-by-side grid.
    lists = html.index('<div class="lists">')
    assert (
        lists < html.index('<div class="col">', lists) < top < html.index('<div class="col">', top) < bottom
    )
    assert 'title="-0.3% vs league (unfavourable)">' in html
    # Width = his share; colour = the opponent's % vs league (red = allows less); a wide segment names its slice.
    assert (
        '<span style="flex:47;background:rgba(var(--down-rgb), 0.66)" '
        'data-tip="Pull-ups: 47% of his Diet · CHA 4th (-15% vs league)"><i>Pull-up 47%</i></span>'
    ) in html
    assert (
        '<span style="flex:5;background:rgba(var(--up-rgb), 0.80)" '
        'data-tip="Handoff: 5% of his Diet · CHA 30th (+19% vs league)"></span>'
    ) in html
    assert '<div class="ctx">DET @ <span class="opp">CHA</span> · 25.8 ppg</div>' in html
    assert '<div class="ctx">WAS vs <span class="opp">BOS</span> · 20.5 ppg</div>' in html
    assert 'title="+8% vs league (favourable)">+8%</span>' in html


async def test_a_slice_without_an_opponent_row_is_untinted_and_says_so(call):
    matchup = load("matchup-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    cha["defense_sheet"]["play_types"] = [
        r for r in cha["defense_sheet"]["play_types"] if not r["key"].startswith("PRBallHandler:")
    ]
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_slate", {"date": DATE}, via=transport)
    html = render_card("slate", result.structured_content)
    assert (
        '<span style="flex:37;background:var(--tint)" '
        'data-tip="PnR ball handler: 37% of his Diet · no opponent row"><i>PnR BH 37%</i></span>'
    ) in html


@pytest.mark.parametrize("provenance", ["stale", "unavailable"])
async def test_the_footer_gives_only_the_season_and_how_a_score_is_built(call, provenance):
    result = await call("get_slate", {"date": DATE}, via=FixtureTransport(provenance=provenance))
    assert result.structured_content["limits"]
    html = render_card("slate", result.structured_content)
    assert html.endswith(
        '<div class="foot">\n        <p>2025-26 season</p>\n        <p>Matchup Score: in each Base, the sum over '
        "his Diet of his share × (opponent allows per 48 ÷ league average − 1); the PTS score is the average of "
        "his Shot types, Shot zones and Play types scores.</p>\n      </div>"
    )
    # The lists run straight into the footer: no row of the day's games.
    assert '</div>\n      </div>\n      <div class="foot">' in html
    assert "<span>DET @ CHA</span>" not in html
    # No limits, thin-score count or as-of footer: the tool text still carries them for Claude.
    for gone in ("as-of", "Data as of", "Stale:", "Unavailable:", "low-confidence score", "Top 10 players"):
        assert gone not in html


async def test_an_empty_slate_shows_no_as_of_footer(call):
    transport = FixtureTransport(
        {"/games/slate": lambda request: httpx.Response(200, json={"slate_date": "2026-10-28", "games": []})},
        provenance="fresh",
    )
    result = await call("get_slate", {"date": "2026-10-28"}, via=transport)
    html = render_card("slate", result.structured_content)
    assert "No games on this date." in html
    assert "as-of" not in html


async def test_a_slate_with_only_unfavourable_scores_still_shows_its_bottom_list(call):
    result = await call("get_slate", {"date": DATE})
    data = {**result.structured_content, "top": []}
    html = render_card("slate", data)
    assert '<div class="sub section">Most favourable · none</div>' in html
    assert '<div class="sub section">Least favourable · bottom 1</div>' in html
    assert html.count('<li class="item">') == 1 and "Miles Bridges" in html


async def test_a_slate_with_no_unfavourable_score_says_so_under_its_top_list(call):
    result = await call("get_slate", {"date": DATE})
    data = {**result.structured_content, "bottom": []}
    html = render_card("slate", data)
    assert '<div class="sub section">Most favourable · top 6</div>' in html
    assert '<div class="sub section">Least favourable · none</div>' in html
    assert html.count('<li class="item">') == 6 and "Miles Bridges" not in html
