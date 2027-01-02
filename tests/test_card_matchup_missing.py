"""The Matchup card's header names the opponent's missing players, and leaves out what its game and default
season already say (crf04/statsplus#670)."""

from __future__ import annotations

import re

import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load

pytestmark = [pytest.mark.anyio, needs_node]

GAME = {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}


async def answer(call):
    via = FixtureTransport()
    via.matchups["0022501151"] = load("matchup-injuries-0022501151.json")
    return (await call("get_matchup", GAME, via=via)).structured_content


def metas(data):
    return re.findall(r'<div class="meta( missing)?">(.*?)</div>', render_card("matchup", data))


def missing(data):
    return [line for kind, line in metas(data) if kind]


async def test_the_header_names_the_opponents_missing_players_under_the_game(call):
    html = render_card("matchup", await answer(call))
    assert (
        'Apr 10 Slate · Final</div><div class="meta missing"><b>CHA out:</b> Miller · not in the score</div>'
    ) in html


async def test_shared_surnames_doubtful_players_and_a_stale_report_are_told_apart(call):
    data = await answer(call)
    data["opponent_missing"]["players"] = [
        {"player": "Jalen Williams", "status": "Out"},
        {"player": "Jaylin Williams", "status": "Out"},
        {"player": "Dereck Lively II", "status": "Doubtful"},
    ]
    data["injury_report"]["stale"] = True
    assert missing(data) == [
        "<b>CHA out:</b> Jalen Williams, Jaylin Williams; <b>CHA doubtful:</b> Lively · not in the score"
        " · stale report"
    ]


async def test_nobody_missing_adds_no_line(call):
    data = await answer(call)
    del data["opponent_missing"]
    assert missing(data) == []


@pytest.mark.parametrize(
    "state, shown", [("started, not known if over", ""), ("live", " · Live"), ("final", " · Final")]
)
async def test_a_started_game_has_no_state_note(call, state, shown):
    data = await answer(call)
    data["game"]["state"] = state
    assert metas(data)[0][1] == f"DET @ <b>CHA</b> · Apr 10 Slate{shown}"


TRAILS = "Diets are still 2025-26."


@pytest.mark.parametrize(
    "selected, shown", [("2026-27", [TRAILS]), ("2025-26", ["Season 2025-26 was chosen.", TRAILS])]
)
async def test_the_default_season_is_not_announced_but_a_chosen_one_and_trailing_inputs_are(
    call, selected, shown
):
    data = await answer(call)
    first = f"Season {selected} was chosen." if selected == "2025-26" else "Season 2026-27 is the default."
    data["season_choice"] = {
        "selected_season": selected,
        "default_season": "2026-27",
        "published_season": "2025-26",
        "trailing": [],
        "words": [first, TRAILS],
    }
    assert re.findall(r'<p class="season-choice">(.*?)</p>', render_card("matchup", data)) == shown
