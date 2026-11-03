"""The on/off card (crf04/statsplus#229): a real get_on_off result rendered by the served card under Node,
then sorted the way a tap on a header or the Change / Per 36 toggle sorts it."""

from __future__ import annotations

import re
from copy import deepcopy

import pytest

from card_js import card_scripts, needs_node, run_js
from test_injuries_on_off import (
    DET_HOU,
    JOKIC,
    LAL_DEN,
    OTHER,
    asked_and_compare,
    on_off_with,
    ours,
    ours_missing,
)

pytestmark = [pytest.mark.anyio, needs_node]

JOKIC_OFF = {"team": "Nuggets", "off": ["Nikola Jokic"]}


def render(structured: dict, *steps: str) -> str:
    """The card's HTML after rendering `structured`, then running each `window.onOff` step in order."""

    then = "".join(f"window.onOff.{step}, " for step in steps)
    expression = f'(window.renderCard(input), {then}document.getElementById("root").innerHTML)'
    return run_js(card_scripts("on-off"), expression, structured)


def names(html: str) -> list[str]:
    return re.findall(r'<td class="nm" title="[^"]*"><span class="full">([^<]+)</span>', html)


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
    # The stat columns: 3PA replaced 3PM, and TOV and FTA were added (crf04/statsplus#229 follow-up).
    assert [h for h in re.findall(r'data-sort="([^"]+)"', html)][:9] == [
        "name",
        "minutes",
        "usage",
        "PTS",
        "REB",
        "AST",
        "3PA",
        "TOV",
        "FTA",
    ]
    # Murray TOV: 3.35 against 2.22, +1.13 over the 2.22 comparison, shaded green (more is favourable for TOV).
    assert (
        '<td class="c" style="background:rgba(var(--up-rgb), 0.238)"><b>3.4</b><i class="up">+1.1</i></td>'
        in html
    )
    # Murray 3PA: 6.74 against 8.16, fewer attempts with Jokić off.
    assert (
        '<td class="c" style="background:rgba(var(--down-rgb), 0.081)"><b>6.7</b><i class="down">−1.4</i></td>'
        in html
    )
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
    # 3PA by change: Gordon +1.79 beats Murray -1.42; by rate Murray's 6.74 beats Gordon's 5.68.
    assert names(render(data, 'sortBy("3PA")')) == ["Aaron Gordon", "Jamal Murray"]
    assert "change in 3PA, high to low" in render(data, 'sortBy("3PA")')
    assert names(render(data, 'sortBy("3PA")', 'rankBy("rate")')) == ["Jamal Murray", "Aaron Gordon"]
    flipped = render(data, 'sortBy("3PA")', 'sortBy("3PA")')
    assert names(flipped) == ["Jamal Murray", "Aaron Gordon"]
    assert "change in 3PA, low to high" in flipped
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


async def test_a_phone_shows_surnames_and_initials_only_when_two_share_one(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)

    assert '<span class="short">Murray</span>' in render(data)
    data["players"][1]["name"] = "Aaron Murray"
    html = render(data)
    assert '<span class="short">J. Murray</span>' in html and '<span class="short">A. Murray</span>' in html


async def test_a_tiny_turnover_rate_cannot_paint_a_large_change(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data["players"][0]["per36"]["TOV"] = 0.2
    data["players"][0]["compare"]["per36"]["TOV"] = 0.1  # doubled, but by 0.1: shaded against a floor of 1

    assert (
        '<td class="c" style="background:rgba(var(--up-rgb), 0.047)"><b>0.2</b><i class="up">+0.1</i></td>'
        in render(data)
    )


# --- The split's source (crf04/statsplus#410) -----------------------------------

PBPSTATS_PER36 = (
    "<p>Per 36 from PBPStats' whole-number minutes. Under 150 minutes is too few to lean on: those rows are "
    "folded, and a change resting on under 150 comparison minutes is faded.</p>"
)


async def test_a_pbpstats_card_keeps_its_words(call):
    result = await call("get_on_off", JOKIC_OFF)
    html = render(result.structured_content)

    assert PBPSTATS_PER36 in html
    assert "StatsPlus" not in html


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_statsplus_card_names_its_source_minutes_and_usage(call, side):
    result = await call("get_on_off", JOKIC[side], via=on_off_with(ours, compare=ours))

    html = render(result.structured_content)

    assert f"Denver Nuggets · 2025-26 · per 36 minutes · StatsPlus on/off · change vs {OTHER[side]}" in html
    assert (
        "<p>Per 36 from StatsPlus whole-number minutes. Under 150 minutes is too few to lean on: those rows are "
        "folded, and a change resting on under 150 comparison minutes is faded.</p>" in html
    )
    assert (
        "<p>USG% is StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor plays.</p>"
        in html
    )
    assert "PBPStats" not in html
    assert "missing from these splits" not in html


async def test_a_statsplus_card_lists_the_games_it_is_missing(call):
    result = await call("get_on_off", JOKIC_OFF)
    data = deepcopy(result.structured_content)
    data.update(source="statsplus", games_missing=["DET @ HOU, 2025-11-08", "LAL @ DEN, 2025-11-10"])

    html = render(data)

    assert (
        '<p class="warn">2 games are missing from these splits (no StatsPlus play-by-play): DET @ HOU, '
        "2025-11-08; LAL @ DEN, 2025-11-10.</p>" in html
    )
    data["games_missing"] = ["DET @ HOU, 2025-11-08"]
    assert (
        '<p class="warn">1 game is missing from these splits (no StatsPlus play-by-play): DET @ HOU, '
        "2025-11-08.</p>" in render(data)
    )


async def test_a_statsplus_card_names_missing_games_by_teams_and_date_never_by_id(call):
    via = on_off_with(ours_missing(DET_HOU, {"game_id": "0022500789", "game_date": "2025-11-12"}))
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    html = render(result.structured_content)

    assert (
        '<p class="warn">2 games are missing from these splits (no StatsPlus play-by-play): DET @ HOU, '
        "2025-11-08; a game.</p>" in html
    )
    assert "00225" not in html


@pytest.mark.parametrize("side", ["off", "on"])
async def test_an_unavailable_statsplus_card_blames_no_pbpstats_outage(call, side):
    def unavailable(body):
        ours(body)
        body.update(status="unavailable", cached_at=None, players=[])

    result = await call("get_on_off", JOKIC[side], via=asked_and_compare(side, unavailable, ours))

    html = render(result.structured_content)

    assert '<p class="warn">On/off splits are unavailable right now.</p>' in html
    assert "PBPStats" not in html


PER36 = (
    "<p>Per 36 from {} whole-number minutes. Under 150 minutes is too few to lean on: those rows are "
    "folded, and a change resting on under 150 comparison minutes is faded.</p>"
)
BENCH = "<p>Off-floor minutes are not games he missed; bench units often face the other team's bench.</p>"
USG = "<p>USG% is StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor plays.</p>"


def stale(body):
    body.update(stale=True, cached_at="2026-04-09T18:00:00+00:00")


def unavailable(body):
    body.update(status="unavailable", cached_at=None, players=[])


def notes(html: str) -> str:
    return re.findall(r'<div class="notes rule">(.*?)</div>', html, re.S)[0]


@pytest.mark.parametrize("side", ["off", "on"])
@pytest.mark.parametrize(
    ("asked", "compare", "expected"),
    [
        (None, None, PER36.format("PBPStats'") + BENCH),
        (
            stale,
            None,
            '<p class="warn">Stale: PBPStats could not be refreshed, so this is the copy cached at '
            "2026-04-09T18:00:00+00:00.</p>" + PER36.format("PBPStats'") + BENCH,
        ),
        (
            unavailable,
            None,
            '<p class="warn">On/off splits are unavailable right now: PBPStats could not be reached and no copy '
            "is cached.</p>",
        ),
        (
            None,
            stale,
            '<p class="warn">The comparison is a stale copy cached at 2026-04-09T18:00:00+00:00.</p>'
            + PER36.format("PBPStats'")
            + BENCH,
        ),
        (
            None,
            unavailable,
            '<p class="warn">The comparison with {other} is unavailable, so no change is shown.</p>'
            + PER36.format("PBPStats'")
            + BENCH,
        ),
    ],
    ids=["normal", "stale", "unavailable", "stale comparison", "unavailable comparison"],
)
async def test_a_pbpstats_card_keeps_every_warning_word_for_word(call, side, asked, compare, expected):
    result = await call("get_on_off", JOKIC[side], via=asked_and_compare(side, asked, compare))

    assert notes(render(result.structured_content)) == expected.replace("{other}", OTHER[side])


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_stale_statsplus_card_blames_no_pbpstats(call, side):
    def ours_stale(body):
        ours(body)
        stale(body)

    result = await call("get_on_off", JOKIC[side], via=on_off_with(ours_stale, compare=ours_stale))

    assert notes(render(result.structured_content)) == (
        '<p class="warn">The comparison is a stale copy cached at 2026-04-09T18:00:00+00:00.</p>'
        '<p class="warn">Stale: this is the copy cached at 2026-04-09T18:00:00+00:00.</p>'
        + PER36.format("StatsPlus")
        + USG
        + BENCH
    )


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_card_whose_sides_come_from_different_sources_says_so(call, side):
    pbpstats_asked = await call(
        "get_on_off", JOKIC[side], via=asked_and_compare(side, None, ours_missing(DET_HOU))
    )
    assert notes(render(pbpstats_asked.structured_content)) == (
        '<p class="warn">1 game is missing from the comparison (no StatsPlus play-by-play): DET @ HOU, '
        "2025-11-08.</p>"
        + PER36.format("PBPStats'")
        + '<p class="warn">The comparison is from StatsPlus on/off: its minutes are StatsPlus whole-number '
        "minutes and its USG% is StatsPlus usage (his FGA + 0.44·FTA + TOV as a share of the team's on-floor "
        "plays), so a USG% change compares two measures.</p>" + BENCH
    )

    statsplus_asked = await call("get_on_off", JOKIC[side], via=asked_and_compare(side, ours, None))
    assert notes(render(statsplus_asked.structured_content)) == (
        PER36.format("StatsPlus")
        + USG
        + '<p class="warn">The comparison is from PBPStats on/off: its minutes are PBPStats\' whole-number '
        "minutes and its USG% is PBPStats usage, so a USG% change compares two measures.</p>" + BENCH
    )


async def test_missing_games_both_card_sides_share_are_listed_once(call):
    result = await call(
        "get_on_off", JOKIC["off"], via=on_off_with(ours_missing(DET_HOU), compare=ours_missing(DET_HOU))
    )

    assert notes(render(result.structured_content)).count("missing from") == 1


@pytest.mark.parametrize(
    ("asked", "compare", "expected"),
    [
        ([DET_HOU], [DET_HOU, LAL_DEN], "LAL @ DEN, 2025-11-10"),
        ([DET_HOU, LAL_DEN], [LAL_DEN, DET_HOU], None),
    ],
    ids=["partial overlap", "reordered"],
)
async def test_a_missing_game_both_card_sides_share_is_listed_once(call, asked, compare, expected):
    via = on_off_with(ours_missing(*asked), compare=ours_missing(*compare))
    result = await call("get_on_off", JOKIC["off"], via=via)

    stated = re.findall(
        r"missing from the comparison \(no StatsPlus play-by-play\): ([^<]*)\.</p>",
        render(result.structured_content),
    )
    assert stated == ([expected] if expected else [])
    assert notes(render(result.structured_content)).count("DET @ HOU") == 1


def ours_unavailable(body):
    ours(body)
    unavailable(body)


@pytest.mark.parametrize("side", ["off", "on"])
@pytest.mark.parametrize(
    ("asked", "compare", "expected"),
    [
        (
            ours,
            unavailable,
            '<p class="warn">The comparison with {other} is unavailable, so no change is shown.</p>'
            + PER36.format("StatsPlus")
            + USG
            + BENCH,
        ),
        (
            None,
            ours_unavailable,
            '<p class="warn">The comparison with {other} is unavailable, so no change is shown.</p>'
            + PER36.format("PBPStats'")
            + BENCH,
        ),
    ],
    ids=["statsplus beside unavailable pbpstats", "pbpstats beside unavailable statsplus"],
)
async def test_an_unavailable_card_comparison_from_the_other_source_mixes_no_measures(
    call, side, asked, compare, expected
):
    result = await call("get_on_off", JOKIC[side], via=asked_and_compare(side, asked, compare))

    html = notes(render(result.structured_content))
    assert html == expected.replace("{other}", OTHER[side])
    assert "compares two measures" not in html
