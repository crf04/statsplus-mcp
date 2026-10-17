"""The on/off card (crf04/statsplus#229): a real get_on_off result rendered by the served card under Node,
then sorted the way a tap on a header or the Change / Per 36 toggle sorts it."""

from __future__ import annotations

import re
from copy import deepcopy

import pytest

from card_js import card_scripts, needs_node, run_js

pytestmark = [pytest.mark.anyio, needs_node]

JOKIC_OFF = {"team": "Nuggets", "off": ["Nikola Jokic"]}


def render(structured: dict, *steps: str) -> str:
    """The card's HTML after rendering `structured`, then running each `window.onOff` step in order."""

    then = "".join(f"window.onOff.{step}, " for step in steps)
    expression = f'(window.renderCard(input), {then}document.getElementById("root").innerHTML)'
    return run_js(card_scripts("on-off"), expression, structured)


def names(html: str) -> list[str]:
    return re.findall(r'<span class="full">([^<]+)</span>', html)


async def test_each_cell_is_the_asked_rate_over_its_change_shaded_by_size(call):
    result = await call("get_on_off", JOKIC_OFF)
    html = render(result.structured_content)

    assert '<div class="title">With Nikola Jokić off the floor</div>' in html
    assert (
        "Denver Nuggets · 2025-26 · per 36 minutes · PBPStats on/off · change vs Nikola Jokić on the floor"
        in html
    )
    # Murray PTS: 25.76 with Jokić off, 21.22 with him on: +4.54, shaded by 4.54 / 21.22 of the 0.6 cap.
    assert (
        '<td class="c" style="background:rgba(var(--up-rgb), 0.100)"><b>25.8</b><i class="up">+4.5</i></td>'
        in html
    )
    # Murray 3PM: 2.85 against 2.96, a change under 5% of the comparison: unshaded but still signed.
    assert '<td class="c"><b>2.9</b><i class="down">−0.1</i></td>' in html
    # Usage is a column like the rates: 18.4 against 17.02.
    assert (
        '<td class="c" style="background:rgba(var(--up-rgb), 0.038)"><b>18.4</b><i class="up">+1.4</i></td>'
        in html
    )
    assert "totals" not in html


async def test_headers_sort_by_change_or_by_rate_and_a_second_tap_flips(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = result.structured_content

    assert names(render(data)) == ["Jamal Murray", "Aaron Gordon"]  # default: most minutes first
    assert "minutes off, high to low" in render(data)
    # 3PM by change: Gordon +0.47 beats Murray -0.11; by rate Murray's 2.85 beats Gordon's 2.03.
    assert names(render(data, 'sortBy("3PM")')) == ["Aaron Gordon", "Jamal Murray"]
    assert "change in 3PM, high to low" in render(data, 'sortBy("3PM")')
    assert names(render(data, 'sortBy("3PM")', 'rankBy("rate")')) == ["Jamal Murray", "Aaron Gordon"]
    flipped = render(data, 'sortBy("3PM")', 'sortBy("3PM")')
    assert names(flipped) == ["Jamal Murray", "Aaron Gordon"]
    assert "change in 3PM, low to high" in flipped
    assert names(render(data, 'sortBy("name")')) == ["Aaron Gordon", "Jamal Murray"]


async def test_thin_rows_fold_away_and_thin_comparisons_fade(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["players"][1]["minutes"] = 120  # Gordon: under 150 minutes in the asked state
    data["players"][0]["compare"]["minutes"] = 90  # Murray: under 150 minutes in the comparison

    html = render(data)

    table, fold = html.split('<details class="more">')
    assert names(table) == ["Jamal Murray"] and names(fold) == ["Aaron Gordon"]
    assert "<summary>1 more with under 150 min</summary>" in fold
    assert '<i class="up thin">+4.5</i>' in table


async def test_without_a_comparison_the_rates_stand_alone_and_the_card_says_why(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["compare"] = None
    for p in data["players"]:
        p["compare"] = None

    html = render(data)

    # No comparison at all: the rates stand alone, with no change line under any of them.
    assert '<td class="c"><b>25.8</b></td>' in html
    assert "<i" not in html.split("<tbody>")[1].split("</tbody>")[0]
    assert "would be more than 5 players" in html
    assert "change vs" not in html
    # Sorting by change has nothing to sort by, so the order stays as it was.
    assert names(render(data, 'sortBy("PTS")')) == ["Jamal Murray", "Aaron Gordon"]


async def test_one_teammate_without_comparison_minutes_shows_a_dash(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["players"][1]["compare"] = None

    html = render(data)

    assert '<td class="c"><b>21.3</b><i class="">—</i></td>' in html
    assert '<i class="up">+4.5</i>' in html


async def test_an_unavailable_split_shows_no_table_but_still_states_its_comparison(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data.update(status="unavailable", players=[])
    data["compare"].update(stale=True, cached_at="2026-04-08T18:00:00+00:00")

    html = render(data)

    assert "<table" not in html
    assert "On/off splits are unavailable right now" in html
    assert '<p class="warn">The comparison is a stale copy cached at 2026-04-08T18:00:00+00:00.</p>' in html


async def test_an_unavailable_comparison_is_said_and_shows_no_change(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["compare"]["status"] = "unavailable"
    for p in data["players"]:
        p["compare"] = None

    html = render(data)

    assert (
        '<p class="warn">The comparison with Nikola Jokić on the floor is unavailable, so no change is shown.</p>'
        in html
    )
    assert '<td class="c"><b>25.8</b></td>' in html


async def test_a_change_that_rounds_to_zero_reads_plus_minus_zero_and_is_unshaded(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["players"][0]["compare"]["per36"]["PTS"] = 25.72  # 25.76 - 25.72 = +0.04

    assert '<td class="c"><b>25.8</b><i class="">±0.0</i></td>' in render(data)


async def test_a_teammate_with_nothing_to_sort_by_stays_last_either_way(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["players"][0]["compare"] = None  # Murray: no comparison minutes, so no PTS change

    assert names(render(data, 'sortBy("PTS")')) == ["Aaron Gordon", "Jamal Murray"]
    assert names(render(data, 'sortBy("PTS")', 'sortBy("PTS")')) == ["Aaron Gordon", "Jamal Murray"]
