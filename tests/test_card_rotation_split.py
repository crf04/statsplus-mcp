"""The Rotation card's split view (crf04/statsplus#550): a real get_rotation team `without` or `with` answer
rendered by the served card under Node. One row per player, largest minute gain first, players under 10 minutes
on both sides folded, and an amber warning when the split is insufficient."""

from __future__ import annotations

import re

import pytest

from card_js import card_scripts, needs_node, render_card, render_root, run_js
from test_rotation_with import serving, side, stats, team_split

pytestmark = [pytest.mark.anyio, needs_node]

ABSENT = ["Cade Cunningham", "Jalen Duren"]
WITHOUT = {"team": "Pistons", "without": ABSENT}
UNFOLD = (
    '(window.renderCard(input), document.getElementById("root").onclick('
    '{target: {closest: (s) => (s === "[data-split-fold]" ? {} : null)}}), document.getElementById("root").innerHTML)'
)


def box(played, minutes, pts, fga):
    return {**stats(played, minutes, pts, 0.0, 0.0), "FGA": fga}


def player(name, without, with_, change):
    return {"name": name, "without": without, "with": with_, "minutes_change": change}


def without_team(games_without: int = 4) -> dict:
    """A DET `without` split in the backend's shape (crf04/statsplus#252 stats), in its order: largest change first."""

    n = games_without
    return {
        "season": "2025-26",
        "team": "DET",
        "without": {
            "absent": ABSENT,
            "games_without": n,
            "games_with": 20,
            "insufficient": n < 3,
            "starters": [{"name": "Ausar Thompson", "starts_without": n, "starts_with": 18}],
            "players": [
                # Back from nothing: no games with, so no change; drawn last.
                player(
                    "Chaz Lanier", side(n, n, 0, 12.0, 0, box(n, 12.0, 4.0, 3.5)), side(0, 0, 0, 0.0, 0), None
                ),
                player(
                    "Marcus Sasser",
                    side(n, n, 3, 22.4, 1, box(n, 22.4, 11.5, 9.0)),
                    side(20, 12, 1, 12.0, 2, box(12, 20.0, 5.1, 4.6)),
                    10.4,
                ),
                player(
                    "Ausar Thompson",
                    side(n, n, n, 41.0, 3, box(n, 41.0, 15.0, 13.0)),
                    side(20, 20, 18, 34.0, 9, box(20, 34.0, 11.2, 9.5)),
                    7.0,
                ),
                player(
                    "Tobias Harris",
                    side(n, n, n, 24.0, 1, box(n, 24.0, 9.0, 8.0)),
                    side(20, 20, 20, 30.0, 8, box(20, 30.0, 13.0, 11.0)),
                    -6.0,
                ),
                player(
                    "Bobi Klintman",
                    side(n, 0, 0, 0.0, 0, None),
                    side(20, 6, 0, 3.0, 0, box(6, 10.0, 1.5, 2.0)),
                    -3.0,
                ),
                player(
                    "Wendell Moore Jr.",
                    side(n, 2, 0, 6.0, 0, box(2, 12.0, 3.0, 2.5)),
                    side(20, 10, 0, 4.1, 0, box(10, 8.2, 2.0, 2.0)),
                    1.9,
                ),
            ],
        },
    }


async def split_card(call, body: dict, arguments: dict = WITHOUT, *, unfold: bool = False) -> str:
    result = await call("get_rotation", arguments, via=serving(body))
    assert not result.is_error, result.content[0].text
    if unfold:
        return run_js(card_scripts("rotation"), UNFOLD, result.structured_content)
    return render_card("rotation", result.structured_content)


def rows(html: str) -> list[tuple[str, str, str]]:
    """(name, minute change, the line under the bar) of each drawn player, in order."""

    return [
        (name, delta, re.sub(r"<[^>]+>", "", line))
        for name, delta, line in re.findall(
            r'<div class="sname" title="([^"]*)">.*?<div class="sdelta num[^"]*">([^<]*)</div>\s*'
            r'<div class="sline num">(.*?)</div></div>',
            html,
            re.S,
        )
    ]


def bars(html: str, name: str) -> tuple[str, str]:
    """(other, asked) bar widths of one player's row."""

    row = html.split(f'title="{name}"')[1]
    return re.search(
        r'<i class="other" style="width:([^"]*)"></i><i class="asked" style="width:([^"]*)"></i>', row
    ).groups()


async def test_a_team_without_split_sorts_by_minute_change_and_folds_players_under_ten_minutes(call):
    html = await split_card(call, without_team())

    assert (
        '<div class="title" title="Cade Cunningham, Jalen Duren">DET without Cunningham &amp; Duren</div>'
        in html
    )
    assert '<div class="sub">4 games without vs 20 with · 2025-26</div>' in html
    assert rows(html) == [
        ("Marcus Sasser", "+10.4", "12 → 22 min · 5.1 → 11.5 pts · 4.6 → 9 FGA · started"),
        ("Ausar Thompson", "+7.0", "34 → 41 min · 11.2 → 15 pts · 9.5 → 13 FGA"),
        ("Tobias Harris", "−6.0", "30 → 24 min · 13 → 9 pts · 11 → 8 FGA"),
        ("Chaz Lanier", "–", "0 → 12 min · – → 4 pts · – → 3.5 FGA"),
    ]
    assert '<button class="fold" data-split-fold>+ 2 under 10 min</button>' in html
    assert "warnline" not in html


async def test_the_fold_opens_to_every_player_in_minute_change_order(call):
    html = await split_card(call, without_team(), unfold=True)

    assert [(name, delta) for name, delta, _ in rows(html)] == [
        ("Marcus Sasser", "+10.4"),
        ("Ausar Thompson", "+7.0"),
        ("Wendell Moore Jr.", "+1.9"),
        ("Bobi Klintman", "−3.0"),
        ("Tobias Harris", "−6.0"),
        ("Chaz Lanier", "–"),
    ]
    assert rows(html)[3] == ("Bobi Klintman", "−3.0", "3 → 0 min · 1.5 → – pts · 2 → – FGA")
    assert '<button class="fold" data-split-fold>Hide under 10 min</button>' in html


async def test_a_change_of_three_minutes_or_more_is_coloured_and_a_smaller_one_is_not(call):
    html = await split_card(call, without_team(), unfold=True)
    tone = dict(
        re.findall(r'<div class="sname" title="([^"]*)">.*?<div class="sdelta num ?([^"]*)">', html, re.S)
    )

    assert tone == {
        "Marcus Sasser": "up",
        "Ausar Thompson": "up",
        "Wendell Moore Jr.": "",
        "Bobi Klintman": "down",
        "Tobias Harris": "down",
        "Chaz Lanier": "",
    }


async def test_bars_share_a_forty_minute_axis_and_stop_at_its_end(call):
    html = await split_card(call, without_team())

    assert bars(html, "Marcus Sasser") == ("30.0%", "56.0%")
    assert bars(html, "Ausar Thompson") == ("85.0%", "100.0%")


async def test_an_insufficient_split_draws_the_amber_warning_and_still_draws_the_players(call):
    html = await split_card(call, without_team(games_without=1))

    assert '<p class="warnline">Only 1 game without both. Too few to read as a pattern.</p>' in html
    assert [name for name, _, _ in rows(html)][:2] == ["Marcus Sasser", "Ausar Thompson"]


async def test_one_absent_player_is_named_in_the_warning(call):
    body = without_team(games_without=2)
    body["without"]["absent"] = ["Cade Cunningham"]
    html = await split_card(call, body, {"team": "Pistons", "without": ["Cade Cunningham"]})

    assert '<div class="title" title="Cade Cunningham">DET without Cunningham</div>' in html
    assert '<p class="warnline">Only 2 games without Cunningham. Too few to read as a pattern.</p>' in html


async def test_a_with_split_reads_its_asked_games_against_the_other_games(call):
    arguments = {"team": "Pistons", "with": ["Jalen Duren"], "without": ["Cade Cunningham"]}
    html = await split_card(call, team_split(), arguments)

    assert (
        '>DET with Duren and without Cunningham</div><div class="sub">2 games asked vs 4 other · 2025-26</div>'
        in html
    )
    assert (
        '<p class="warnline">Only 2 games with Duren and without Cunningham. Too few to read as a pattern.</p>'
        in html
    )
    assert (
        '<i class="other"></i>Every other game</span><span><i class="asked"></i>With Duren and without Cunningham'
        in html
    )
    assert rows(html) == [
        ("Ausar Thompson", "+1.0", "21 → 22 min · 9 → 11 pts · – → – FGA"),
        ("Isaiah Stewart", "−1.5", "20 → 18 min · 8 → 6 pts · – → – FGA"),
    ]


async def test_a_split_drawn_by_an_older_backend_without_stats_shows_minutes_only(call):
    body = without_team()
    for p in body["without"]["players"]:
        del p["without"]["stats"], p["with"]["stats"]
    html = await split_card(call, body)

    assert rows(html)[0] == ("Marcus Sasser", "+10.4", "12 → 22 min · started")
    assert "Minutes per game, a DNP counted as 0.</div>" in html


@pytest.mark.parametrize(
    "arguments",
    [
        {"player": "Ausar Thompson"},
        {"team": "Pistons"},
        {"player": "Ausar Thompson", "without": ["Cade Cunningham"]},
    ],
    ids=["player-recent", "team-recent", "player-without"],
)
async def test_a_rotation_answer_with_no_card_view_draws_nothing_at_all(call, arguments):
    result = await call("get_rotation", arguments)
    assert not result.is_error

    assert render_root("rotation", result.structured_content) == ("", "")
