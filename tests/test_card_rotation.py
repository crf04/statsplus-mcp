"""The rotation card (crf04/statsplus#233, crf04/statsplus-mcp#87): real get_rotation game results rendered by
the served card under Node. The small game of test_rotation_game.py pins literal positions; the recorded
DET @ CHA and DET @ OKC (overtime) fixtures are the realistic ones."""

from __future__ import annotations

import re
from copy import deepcopy

import pytest

from card_js import card_scripts, needs_node, render_card, run_js
from statsplus_mcp.server import build_card
from test_rotation_game import GAME, serving, small_game, stint

pytestmark = [pytest.mark.anyio, needs_node]

PHONE = '<div class="only-phone">'


async def structured(call, body: dict | None = None, arguments: dict | None = None) -> dict:
    via = serving(body) if body is not None else None
    result = await call("get_rotation", arguments or GAME, via=via)
    return result.structured_content


def halves(html: str) -> tuple[str, str]:
    """The wide layout's markup and the narrow one's: the card draws both and its CSS shows one."""

    wide, narrow = html.split(PHONE)
    return wide, narrow


def sections(half: str) -> list[str]:
    return half.split("<section ")[1:]


def names(section: str) -> list[str]:
    return re.findall(r'<div class="name" title="([^"]*)">', section)


def bars(section: str, name: str) -> list[tuple[str, str]]:
    """(left, width) of each of a player's stints, by the tooltip's name."""

    return re.findall(
        rf'<i class="stint" style="left:([\d.]+%);width:([\d.]+%)" data-tip="{re.escape(name)}: ', section
    )


def row_of(section: str, name: str) -> str:
    return next(r for r in section.split('<div class="row ')[1:] if f'title="{name}"' in r)


def tips(section: str) -> list[str]:
    return re.findall(r'data-tip="([^"]*)"', section)


def gridlines(section: str) -> list[str]:
    track = section.split('<div class="track">')[1].split("</div>")[0]  # the first row's
    return re.findall(r'<i class="grid" style="left:([\d.]+%)"></i>', track)


def axis_labels(section: str) -> list[str]:
    return re.findall(r"<span style=\"left:[\d.]+%\">([^<]+)</span>", section)


def body_with(*players_by_team: list[dict], periods: int = 4) -> dict:
    """The small game with each team's players replaced (away first)."""

    body = small_game(periods)
    for team, players in zip(body["teams"], players_by_team, strict=True):
        team["players"] = players
    return body


def p(name, started, minutes, stints=(), closed=False):
    return {
        "name": name,
        "started": started,
        "minutes": minutes,
        "closed": closed,
        "minutes_by_period": {"Q1": 0.0, "Q2": 0.0, "Q3": 0.0, "Q4": 0.0, "OT": 0.0},
        "stints": list(stints),
    }


async def test_a_stint_sits_where_its_clock_puts_it_on_the_whole_game(call):
    wide, narrow = halves(render_card("rotation", await structured(call, small_game())))

    for half in (wide, narrow):
        # Q1 12:00 -> 2:36 is 564 of 2880 seconds: left 0%, width 19.58%. Q2 7:12 -> 2:00 starts at 1008 s
        # (35%) and runs 312 s (10.83%).
        assert bars(sections(half)[0], "Cade Cunningham") == [("0%", "19.58%"), ("35%", "10.83%")]
    # Q4 3:00 -> 0:00 is the last 180 s: left 93.75% (he plays 3.0 min, so only the wide layout draws him).
    assert bars(sections(wide)[0], "Ronald Holland II") == [("93.75%", "6.25%")]


async def test_a_bars_tooltip_reads_its_in_and_out_clock_and_length(call):
    wide, _ = halves(render_card("rotation", await structured(call, small_game())))

    assert tips(sections(wide)[0])[:2] == [
        "Cade Cunningham: in Q1 12:00 → out Q1 2:36 · 9.4 min",
        "Cade Cunningham: in Q2 7:12 → out Q2 2:00 · 5.2 min",
    ]


async def test_gridlines_mark_each_period_start_after_the_first(call):
    html = render_card("rotation", await structured(call, small_game()))

    for half in halves(html):
        assert gridlines(sections(half)[0]) == ["25%", "50%", "75%"]


async def test_overtime_adds_a_five_minute_column_after_the_fourth_quarter(call):
    body = body_with(
        [
            p(
                "Cade Cunningham",
                True,
                17.0,
                [stint(1, "12:00", 1, "0:00", 12.0), stint(5, "5:00", 5, "0:00", 5.0)],
            )
        ],
        [],
        periods=5,
    )

    wide, narrow = halves(render_card("rotation", await structured(call, body)))

    # 2880 + 300 = 3180 s: each quarter is 22.64% wide and the OT column starts at 90.57% and is 9.43% wide.
    for half in (wide, narrow):
        det = sections(half)[0]
        assert gridlines(det) == ["22.64%", "45.28%", "67.92%", "90.57%"]
        assert bars(det, "Cade Cunningham")[1] == ("90.57%", "9.43%")
    assert axis_labels(sections(wide)[0]) == ["1", "2", "3", "4", "OT"]
    assert axis_labels(sections(narrow)[0]) == ["Q1", "Q2", "Q3", "Q4", "OT"]


async def test_a_second_overtime_is_another_five_minutes_and_reads_2ot(call):
    body = body_with(
        [
            p(
                "Cade Cunningham",
                True,
                14.0,
                [stint(1, "12:00", 1, "0:00", 12.0), stint(6, "2:00", 6, "0:00", 2.0)],
            )
        ],
        [],
        periods=6,
    )

    _, narrow = halves(render_card("rotation", await structured(call, body)))

    det = sections(narrow)[0]
    assert axis_labels(det) == ["Q1", "Q2", "Q3", "Q4", "OT", "2OT"]
    # 3480 s in all: the 2OT column starts at 3180 s (91.38%); the stint is its last 120 s.
    assert bars(det, "Cade Cunningham")[1] == ("96.55%", "3.45%")
    assert tips(det)[1] == "Cade Cunningham: in 2OT 2:00 \u2192 out 2OT 0:00 \u00b7 2.0 min"


async def test_the_recorded_overtime_game_draws_its_ot_column(call):
    html = render_card("rotation", await structured(call, None, {"game": "DET @ OKC", "date": "2026-03-30"}))

    wide, narrow = halves(html)
    assert axis_labels(sections(wide)[0]) == ["1", "2", "3", "4", "OT"]
    assert gridlines(sections(narrow)[0])[-1] == "90.57%"
    assert "· OT</div>" in html


async def test_a_starter_carries_a_faint_s_and_a_bench_player_does_not(call):
    wide, narrow = halves(render_card("rotation", await structured(call, small_game())))

    for half in (wide, narrow):
        assert '<b title="Starter">s</b>' in row_of(sections(half)[0], "Cade Cunningham")
    # Holland plays 3.0 min, so only the wide layout draws him.
    assert "Starter" not in row_of(sections(wide)[0], "Ronald Holland II")
    # Surnames, with the suffix dropped.
    assert names(sections(wide)[0]) == ["Cade Cunningham", "Ronald Holland II"]
    assert "Holland <b" not in wide and ">Holland</div>" in row_of(sections(wide)[0], "Ronald Holland II")


async def test_each_team_header_counts_who_played_and_who_did_not(call):
    wide, narrow = halves(render_card("rotation", await structured(call, small_game())))

    for half in (wide, narrow):
        det, cha = sections(half)
        assert "<h3>DET <span>2 played, 1 DNP</span></h3>" in det
        assert "<h3>CHA <span>1 played, 0 DNP</span></h3>" in cha
        # A DNP is counted, not drawn.
        assert "Tolu Smith" not in half


async def test_the_recorded_game_header_counts_match_the_acceptance_criteria(call):
    wide, _ = halves(render_card("rotation", await structured(call)))

    det, cha = sections(wide)
    assert "<h3>DET <span>14 played, 3 DNP</span></h3>" in det
    assert "<h3>CHA <span>13 played, 5 DNP</span></h3>" in cha
    assert len(names(det)) == 14 and len(names(cha)) == 13


async def test_away_is_drawn_first_and_the_away_and_home_sections_are_told_apart(call):
    wide, _ = halves(render_card("rotation", await structured(call, small_game())))

    assert re.findall(r'<section class="team (away|home)">', wide) == ["away", "home"]
    assert "DET @ CHA" in wide


async def test_the_card_keeps_the_servers_order_and_never_re_sorts(call):
    # Not starters-then-minutes: the card must still draw them as sent.
    body = body_with(
        [p("Bench Guy", False, 20.0), p("Starter Guy", True, 12.0), p("Mid Guy", False, 30.0)],
        [p("Zed Last", False, 1.0), p("Amy First", True, 40.0)],
    )

    wide, narrow = halves(render_card("rotation", await structured(call, body)))

    assert [names(s) for s in sections(wide)] == [
        ["Bench Guy", "Starter Guy", "Mid Guy"],
        ["Zed Last", "Amy First"],
    ]
    assert names(sections(narrow)[0]) == ["Bench Guy", "Starter Guy", "Mid Guy"]


async def test_the_wide_layout_shows_every_player_who_played_with_no_fold(call):
    wide, _ = halves(render_card("rotation", await structured(call, small_game())))

    assert names(sections(wide)[1]) == ["LaMelo Ball"]
    assert "data-fold" not in wide
    assert "1 more" not in wide


async def test_the_phone_layout_folds_players_under_ten_minutes_into_one_line(call):
    body = body_with(
        [
            p("Ann Starter", True, 30.0),
            p("Bo Ten", False, 10.0),
            p("Cy Nine", False, 9.9),
            p("Di Small", False, 0.1),
        ],
        [p("Ed Only", True, 12.0)],
    )

    _, narrow = halves(render_card("rotation", await structured(call, body)))

    det, cha = sections(narrow)
    # Exactly 10.0 stays; 9.9 and 0.1 fold, summing to 10.0.
    assert names(det) == ["Ann Starter", "Bo Ten"]
    assert '<button class="fold" data-fold="0">+ 2 more · 10.0 min (Nine, Small)</button>' in det
    assert names(cha) == ["Ed Only"]
    assert "data-fold" not in cha


async def test_a_team_whose_players_all_play_under_ten_minutes_folds_them_all(call):
    _, narrow = halves(render_card("rotation", await structured(call, small_game())))

    cha = sections(narrow)[1]
    assert names(cha) == []
    assert '<button class="fold" data-fold="1">+ 1 more · 2.5 min (Ball)</button>' in cha


def click_fold(index: str, times: int = 1) -> str:
    return (
        "(window.renderCard(input), "
        f"[...Array({times})].forEach(() => document.getElementById('root').onclick("
        f"{{ target: {{ closest: () => ({{ dataset: {{ fold: '{index}' }} }}) }} }})), "
        "document.getElementById('root').innerHTML)"
    )


async def test_the_fold_expands_in_place_and_collapses_again(call):
    data = await structured(call, small_game())
    scripts = card_scripts("rotation")

    opened = run_js(scripts, click_fold("0"), data)
    closed = run_js(scripts, click_fold("0", 2), data)

    _, narrow = halves(opened)
    det = sections(narrow)[0]
    assert names(det) == ["Cade Cunningham", "Ronald Holland II"]
    assert '<button class="fold" data-fold="0">Hide</button>' in det
    assert "more" not in det
    # The other team's fold is untouched.
    assert "+ 1 more" in sections(narrow)[1]
    _, narrow_closed = halves(closed)
    assert names(sections(narrow_closed)[0]) == ["Cade Cunningham"]
    assert "+ 1 more" in sections(narrow_closed)[0]


async def test_an_answer_with_no_game_draws_nothing_at_all(call):
    player = await structured(call, None, {"player": "Ausar Thompson"})
    team = await structured(call, None, {"team": "DET"})
    nothing = await structured(call, None, {"game": "DET @ BOS", "date": "2026-04-10"})

    # An Apps host mounts the card for every get_rotation call: these must leave it empty (zero height).
    for data in (player, team, nothing, None):
        assert render_card("rotation", data) == ""


async def test_the_card_starts_with_no_visible_text():
    assert re.search(r'<div id="root"></div>', build_card("rotation"))


async def test_an_expanded_fold_keeps_the_servers_order(call):
    # A short-minute starter sits above a bench player with more minutes: folded, only the bench player
    # shows; expanded, both must read in the order the server sent.
    body = body_with([p("Low Starter", True, 5.0), p("High Bench", False, 20.0)], [p("Ed Only", True, 12.0)])
    data = await structured(call, body)
    scripts = card_scripts("rotation")

    _, folded = halves(run_js(scripts, click_fold("0", 2), data))
    _, expanded = halves(run_js(scripts, click_fold("0"), data))

    assert names(sections(folded)[0]) == ["High Bench"]
    assert names(sections(expanded)[0]) == ["Low Starter", "High Bench"]


async def test_the_phone_layout_is_the_one_at_520px_or_narrower_and_the_wide_one_is_the_default():
    css = build_card("rotation")

    assert re.search(r"\n  \.only-phone \{ display: none; \}", css)
    media = re.search(r"@media \(max-width: 520px\) \{(.*?)\n  \}", css, re.S).group(1)
    assert ".only-desk { display: none; }" in media and ".only-phone { display: block; }" in media
    assert "min-width: 521px" not in css


async def test_names_are_escaped_in_the_rows_and_the_tooltips(call):
    name = '<b>X</b> & "Y"'
    body = body_with([p(name, True, 12.0, [stint(1, "12:00", 1, "6:00", 6.0)])], [])

    wide, narrow = halves(render_card("rotation", await structured(call, body)))

    for half in (wide, narrow):
        assert "<b>X</b>" not in half
        assert 'title="&lt;b&gt;X&lt;/b&gt; &amp; &quot;Y&quot;"' in half
        assert 'data-tip="&lt;b&gt;X&lt;/b&gt; &amp; &quot;Y&quot;: in Q1 12:00' in half


async def test_a_player_in_the_payload_without_stints_or_dnp_list_still_renders(call):
    data = deepcopy(await structured(call, small_game()))
    del data["teams"][0]["dnp"]
    data["teams"][1]["players"][0]["stints"] = []

    wide, _ = halves(render_card("rotation", data))

    assert "<h3>DET <span>2 played, 0 DNP</span></h3>" in sections(wide)[0]
    assert bars(sections(wide)[1], "LaMelo Ball") == []
