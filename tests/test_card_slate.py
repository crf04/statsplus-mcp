"""The Slate card's Diet strips (crf04/statsplus-mcp#27): a real tool call's structuredContent rendered
by the served card under Node."""

from __future__ import annotations

import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load

pytestmark = [pytest.mark.anyio, needs_node]

DATE = "2026-04-10"


async def test_a_strip_cuts_the_diet_by_share_and_colours_it_by_what_the_opponent_allows(call):
    result = await call("get_slate", {"date": DATE})
    html = render_card("slate", result.structured_content)
    assert html.count('<li class="item">') == 6
    assert html.count('<div class="strip">') == 18
    # Width = his share; colour = the opponent's % vs league (red = allows less); a wide segment names its slice.
    assert (
        '<span style="flex:47;background:rgba(var(--down-rgb), 0.66)" '
        'title="Pull-ups: 47% of his Diet · CHA 4th (-15% vs league)"><i>Pull-up 47%</i></span>'
    ) in html
    assert (
        '<span style="flex:5;background:rgba(var(--up-rgb), 0.80)" '
        'title="Handoff: 5% of his Diet · CHA 30th (+19% vs league)"></span>'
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
        'title="PnR ball handler: 37% of his Diet · no opponent row"><i>PnR BH 37%</i></span>'
    ) in html
