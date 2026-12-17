"""The Matchup card's game-wide view (crf04/statsplus#550): a real get_matchup game answer (no player) rendered
by the served card under Node. Each offense faces the other team's Defense Sheet by Base, only slices at ±8% or
more until `Every slice`; every other answer without a player draws nothing."""

from __future__ import annotations

import re

import httpx
import pytest

from card_js import card_scripts, needs_node, render_card, render_root, run_js
from fixture_api import FixtureTransport

pytestmark = [pytest.mark.anyio, needs_node]

DATE = "2026-04-10"
GAME = {"game": "DET @ CHA", "date": DATE}
CLICK_EVERY = (
    'document.getElementById("root").onclick({target: {closest: (s) => (s === "[data-every]" ? {} : null)}})'
)


def after_clicks(data: dict, clicks: int) -> str:
    """The card's HTML after `Every slice` is clicked `clicks` times."""

    expression = f'(window.renderCard(input), {"".join(f"{CLICK_EVERY}, " * clicks)}document.getElementById("root").innerHTML)'
    return run_js(card_scripts("matchup"), expression, data)


async def game_wide(call) -> dict:
    result = await call("get_matchup", GAME)
    assert not result.is_error
    return result.structured_content


def columns(html: str) -> list[str]:
    return html.split('<div class="colh">')[1:]


def heading(column: str) -> str:
    return column.split("</div>")[0]


def slices(column: str) -> dict[str, list[tuple[str, str]]]:
    """Each Base group's (slice, % vs league) rows, in drawing order."""

    groups = {}
    for group in column.split('<div class="grp">')[1:]:
        label = group.split("</div>")[0]
        groups[label] = re.findall(
            r'<div class="sl" [^>]*><span>([^<]*)</span>.*?<span class="pc[^"]*">([^<]*)</span>', group
        )
    return groups


def chips(column: str) -> list[str]:
    return [
        re.sub(r"<[^>]+>", "", c)
        for c in re.findall(r'<span class="chip" title="[^"]*">(.*?</b>)</span>', column)
    ]


async def test_a_game_wide_matchup_draws_each_offense_against_the_other_defense_by_base(call):
    html = render_card("matchup", await game_wide(call))

    assert '<div class="title">DET @ CHA</div>' in html
    det, cha = columns(html)
    assert heading(det) == "DET attacking CHA"
    assert heading(cha) == "CHA attacking DET"
    # Only slices at ±8% or more, by Base in the sheet's order (Assist locations is not one of the four).
    assert slices(det) == {
        "Shot types": [("Less Than 10 ft", "+15%"), ("Catch &amp; shoot", "+11%"), ("Pull-ups", "−16%")],
        "Shot zones": [("Above-break 3", "+18%"), ("Restricted area", "+12%"), ("Corner 3", "−18%")],
        "Play types": [
            ("Handoff", "+19%"),
            ("PnR ball handler", "+14%"),
            ("Isolation", "+12%"),
            ("Cut", "+8%"),
            ("PnR roll man", "−8%"),
            ("Off screen", "−10%"),
            ("Transition", "−12%"),
        ],
        "Box score": [("Rebounds", "−8%")],
    }
    assert slices(cha) == {
        "Shot types": [("Catch &amp; shoot", "−16%"), ("Less Than 10 ft", "−16%"), ("Pull-ups", "−19%")],
        "Shot zones": [
            ("Mid-range", "+18%"),
            ("Above-break 3", "+12%"),
            ("Paint (non-RA)", "+10%"),
            ("Restricted area", "−15%"),
        ],
        "Play types": [
            ("PnR ball handler", "+15%"),
            ("Isolation", "+8%"),
            ("Misc", "+8%"),
            ("Spot up", "−8%"),
            ("Handoff", "−12%"),
            ("Putback", "−12%"),
            ("Transition", "−12%"),
        ],
        "Box score": [("Rebounds", "+18%")],
    }
    # Each team's top Season Matchup Scores from the answer, labelled with their market.
    assert chips(det) == [
        "Cunningham AST +10%",
        "Duren REB +9%",
        "Cunningham PTS +8%",
        "Duren PTS +6%",
        "Cunningham TOV +4%",
    ]
    assert chips(cha) == [
        "Ball 3PM +3%",
        "Ball AST +3%",
        "Bridges REB +2%",
        "Ball PTS +1%",
        "Bridges PTS −0.3%",
    ]


async def test_every_slice_reveals_the_slices_under_eight_percent_and_toggles_back(call):
    data = await game_wide(call)
    every = after_clicks(data, 1)
    shown = slices(columns(every)[0])

    assert shown["Shot zones"] == [
        ("Above-break 3", "+18%"),
        ("Restricted area", "+12%"),
        ("Mid-range", "+6%"),
        ("Paint (non-RA)", "−3%"),
        ("Corner 3", "−18%"),
    ]
    assert [name for name, _ in shown["Play types"]] == [
        "Handoff", "PnR ball handler", "Isolation", "Cut", "Misc", "Putback", "Spot up", "Post up", "PnR roll man",
        "Off screen", "Transition",
    ]  # fmt: skip
    assert "data-every>Only ±8% or more</button>" in every
    back = after_clicks(data, 2)
    assert [name for name, _ in slices(columns(back)[0])["Shot zones"]] == [
        "Above-break 3",
        "Restricted area",
        "Corner 3",
    ]
    assert "data-every>Every slice</button>" in back


async def test_bars_diverge_from_the_middle_green_for_more_and_red_for_less(call):
    det = columns(render_card("matchup", await game_wide(call)))[0]

    def bar(name: str) -> str:
        return re.search(rf"<span>{re.escape(name)}</span><div class=\"dv\"><i style=\"([^\"]*)\"></i>", det)[
            1
        ]

    assert bar("Handoff") == "left:50.0%;width:27.1%;background:rgba(var(--up-rgb), 0.75)"
    assert bar("Corner 3") == "left:24.3%;width:25.7%;background:rgba(var(--down-rgb), 0.75)"


async def test_the_away_team_is_drawn_first_whatever_order_the_answer_lists_them(call):
    data = await game_wide(call)
    data["teams"] = data["teams"][::-1]

    assert [heading(c) for c in columns(render_card("matchup", data))] == [
        "DET attacking CHA",
        "CHA attacking DET",
    ]


async def test_a_column_with_no_slice_at_eight_percent_says_so(call):
    data = await game_wide(call)
    for base in data["teams"][1]["opponent_sheet"]:
        base["slices"] = [{**s, "vs_league": "+2%"} for s in base["slices"]]

    cha = columns(render_card("matchup", data))[1]
    assert slices(cha) == {}
    assert '<p class="quiet">No slice at ±8% or more.</p>' in cha


EMPTY_SLATE = {"slate_date": "2026-10-28", "games": []}


@pytest.mark.parametrize(
    ("arguments", "via"),
    [
        ({**GAME, "all_players": True}, None),
        ({**GAME, "all_players_diets": True}, None),
        ({"game": "ZZZ @ YYY", "date": DATE}, None),
        ({"game": "ZZZ @ YYY", "date": DATE, "player": "Cade Cunningham"}, None),
        (
            {"game": "CHA @ DET", "date": "2026-10-28", "player": "Cade Cunningham"},
            {"/games/slate": lambda request: httpx.Response(200, json=EMPTY_SLATE)},
        ),
    ],
    ids=["all-players", "all-players-diets", "unmatched-game", "unmatched-game-player", "empty-slate"],
)
async def test_a_matchup_answer_with_no_card_view_draws_nothing_at_all(call, arguments, via):
    result = await call(
        "get_matchup", arguments, via=FixtureTransport(via, provenance="fresh") if via else None
    )

    # An Apps host mounts the card for every get_matchup call: these leave it empty (zero height), no text.
    assert render_root("matchup", result.structured_content) == ("", "")


async def test_a_player_answer_without_markets_draws_nothing_at_all(call):
    result = await call("get_matchup", {**GAME, "player": "Cade Cunningham"})

    assert render_root("matchup", {**result.structured_content, "markets": []}) == ("", "")
    assert render_root("matchup", None) == ("", "")
