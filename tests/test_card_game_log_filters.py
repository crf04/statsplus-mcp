"""The Game-log card shows the new filters and the teammate explanation, in both of its states."""

from __future__ import annotations

import httpx
import pytest

from card_js import needs_node, render_card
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
    assert f"<p>{BASIS}</p>" in html
    assert bool(structured["games"]) == (via is None)


async def test_the_card_does_not_show_the_chart_line_note(call):
    structured = (await call("query_game_logs", ARGUMENTS)).structured_content
    assert structured["line"]["note"].startswith("No posted line is used")
    assert "No posted line" not in render_card("game-logs", structured)
