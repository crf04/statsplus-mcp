"""Every card shows the tool text's as-of footer (crf04/statsplus#107): a real tool call's
structuredContent rendered by the served card, in each of its branches, under Node."""

from __future__ import annotations

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load

pytestmark = [pytest.mark.anyio, needs_node]

DATE = "2026-04-10"
LOGS = {"player": "Cade Cunningham", "date": DATE}
EMPTY_SLATE = {"slate_date": "2026-10-28", "games": []}
NO_LOGS = {**load("game-logs-cade-cunningham.json"), "game_logs": [], "averages": []}


def empty(path: str, body: dict) -> dict:
    return {path: lambda request: httpx.Response(200, json=body)}


SLATE_ONLY = (
    '<div class="as-of rule">'
    "<p>Data as of: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries retrieved 1 hour "
    "ago.</p>"
    "</div>"
)
MATCHUP_FRESH = (
    '<div class="as-of rule">'
    "<p>Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the 2026-09-22 "
    "play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: schedule retrieved 4 "
    "hours ago, player pool retrieved 2 hours ago, injuries retrieved 1 hour ago.</p>"
    "</div>"
)

CASES = [
    pytest.param(
        "slate",
        "get_slate",
        {"date": DATE},
        FixtureTransport(provenance="unavailable"),
        '<div class="as-of rule">'
        "<p>Data as of the 2026-09-23 per-36 rates, Diets and assist-location defense, and the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: schedule "
        "retrieved 4 hours ago, player pool retrieved 2 hours ago.</p>"
        '<p class="warn">Unavailable: team defense, injuries.</p>'
        "</div>",
        id="slate-unavailable",
    ),
    pytest.param(
        "slate",
        "get_slate",
        {"date": "2026-10-28"},
        FixtureTransport(empty("/games/slate", EMPTY_SLATE), provenance="fresh"),
        '<div class="as-of rule">'
        "<p>Data as of: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries retrieved "
        "1 hour ago.</p>"
        "</div>",
        id="slate-empty-fresh",
    ),
    pytest.param(
        "matchup",
        "get_matchup",
        {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"},
        FixtureTransport(provenance="stale"),
        '<div class="as-of rule">'
        "<p>Data as of the 2026-09-23 per-36 rates, team defense and assist-location defense, the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense, and the 2026-09-15 Diets. Sources outside "
        "Publications: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries retrieved 1 "
        "hour ago.</p>"
        '<p class="warn">Stale: Diets (9 days old). State this once, in a closing line of any answer that uses '
        "them.</p>"
        "</div>",
        id="matchup-stale",
    ),
    pytest.param(
        "matchup",
        "get_matchup",
        {"game": "CHA @ DET", "date": "2026-10-28", "player": "Cade Cunningham"},
        FixtureTransport(empty("/games/slate", EMPTY_SLATE), provenance="fresh"),
        f"No matchup data.{SLATE_ONLY}",
        id="matchup-empty-slate",
    ),
    pytest.param(
        "matchup",
        "get_matchup",
        {"game": "ZZZ @ YYY", "date": DATE, "player": "Cade Cunningham"},
        FixtureTransport(provenance="fresh"),
        f"No matchup data.{SLATE_ONLY}",
        id="matchup-unmatched-game",
    ),
    pytest.param(
        "matchup",
        "get_matchup",
        {"game": "DET @ CHA", "date": DATE},
        FixtureTransport(provenance="fresh"),
        f"No matchup data.{MATCHUP_FRESH}",
        id="matchup-no-player",
    ),
    pytest.param(
        "game-logs",
        "query_game_logs",
        LOGS,
        FixtureTransport(provenance="stale"),
        '<div class="as-of rule">'
        "<p>Data as of the 2026-09-23 Diets, the 2026-09-22 play-type defense, and the 2026-09-09 game logs.</p>"
        '<p class="warn">Stale: game logs (15 days old). State this once, in a closing line of any answer that uses '
        "them.</p>"
        "</div>",
        id="game-logs-stale",
    ),
    pytest.param(
        "game-logs",
        "query_game_logs",
        LOGS,
        FixtureTransport(empty("/games/game_logs", NO_LOGS), provenance="fresh"),
        '<div class="as-of rule">'
        "<p>Data as of the 2026-09-23 game logs and Diets, and the 2026-09-22 play-type defense.</p>"
        "</div>",
        id="game-logs-empty-fresh",
    ),
]


@pytest.mark.parametrize(("card", "tool", "arguments", "transport", "expected"), CASES)
async def test_the_card_shows_the_tool_texts_as_of_footer(call, card, tool, arguments, transport, expected):
    result = await call(tool, arguments, via=transport)
    html = render_card(card, result.structured_content)
    assert html.count('class="as-of') == 1
    assert expected in html


@pytest.mark.parametrize("card", ["slate", "matchup", "game-logs"])
async def test_a_card_shown_an_answer_without_its_data_still_shows_the_footer(call, card):
    # An empty-Slate get_matchup answer has neither a Slate's games, a Matchup's markets nor game logs.
    arguments = {"game": "CHA @ DET", "date": "2026-10-28", "player": "Cade Cunningham"}
    transport = FixtureTransport(empty("/games/slate", EMPTY_SLATE), provenance="fresh")
    result = await call("get_matchup", arguments, via=transport)
    html = render_card(card, result.structured_content)
    assert html.endswith(SLATE_ONLY)
    assert html.count('class="as-of') == 1


@pytest.mark.parametrize(
    ("card", "tool", "arguments", "title", "fact"),
    [
        (
            "slate",
            "get_slate",
            {"date": DATE},
            '<div class="title">Apr 10 Slate <span class="sub">2 games</span></div>',
            'title="+8% vs league (favourable)">+8%</span>',
        ),
        (
            "matchup",
            "get_matchup",
            {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"},
            '<div class="nm">Cade Cunningham</div>',
            'data-market="PTS"',
        ),
        (
            "game-logs",
            "query_game_logs",
            LOGS,
            '<div class="title">Cade Cunningham <span class="sub">PTS game logs</span></div>',
            '<div class="k">Raw</div><div class="v">29.4</div>',
        ),
    ],
    ids=["slate", "matchup", "game-logs"],
)
async def test_a_card_shows_no_footer_for_an_older_backend(call, card, tool, arguments, title, fact):
    result = await call(tool, arguments, via=FixtureTransport())
    html = render_card(card, result.structured_content)
    # The card itself still renders, title and data, with no footer under it.
    assert title in html
    assert fact in html
    assert "as-of" not in html
    assert "Data as of" not in html


async def test_the_card_escapes_the_footer_it_is_given(call):
    body = {
        **load("slate-2026-04-10.json"),
        "provenance": {
            "generation": [],
            "sources": {"<b>feed</b>&co": {"status": "unavailable", "retrieved_at": None}},
        },
    }
    transport = FixtureTransport(empty("/games/slate", body))
    result = await call(
        "get_matchup", {"game": "ZZZ @ YYY", "date": DATE, "player": "Cade Cunningham"}, via=transport
    )
    html = render_card("matchup", result.structured_content)
    assert html.endswith(
        '<div class="as-of rule"><p class="warn">Unavailable: &lt;b&gt;feed&lt;/b&gt;&amp;co.</p></div>'
    )
