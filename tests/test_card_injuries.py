"""The injury report card (crf04/statsplus#230, crf04/statsplus-mcp#84): real get_injuries results rendered by the
served card under Node. The 2026-10-22 fixture is a four-game slate's report with minutes per game; 2026-04-10 is
a backend that sends no minutes fields."""

from __future__ import annotations

import re
from copy import deepcopy

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, load, with_two_season_minutes
from statsplus_mcp.server import build_card

pytestmark = [pytest.mark.anyio, needs_node]

SLATE = "2026-10-22"
OLD_BACKEND = "2026-04-10"


def report_with(mutate) -> FixtureTransport:
    """The 2026-10-22 fixture report, passed through `mutate`, as the backend's answer."""

    body = load("injuries-2026-10-22.json")
    mutate(body)
    return FixtureTransport({"/injuries": lambda r: httpx.Response(200, json=deepcopy(body))})


async def structured(call, arguments=None, *, via=None) -> dict:
    result = await call("get_injuries", arguments or {"date": SLATE}, via=via)
    return result.structured_content


def teams(html: str) -> list[str]:
    return re.findall(r'<span class="abbr">([A-Z]+)</span>', html)


def block(html: str, team: str) -> str:
    """One team's row: its bar, total and chips."""

    return next(b for b in html.split('<div class="team">')[1:] if f'<span class="abbr">{team}</span>' in b)


def widths(html: str, team: str) -> list[float]:
    """The Out, Doubtful and Questionable segments of a team's bar, as percentages of the shared scale."""

    return [
        round(float(w), 2)
        for w in re.findall(r'<span class="(?:o|d|qq)" style="width:([\d.]+)%">', block(html, team))
    ]


def chips(html: str, team: str) -> list[tuple[str, str, str]]:
    """(status pill, player, minutes) for each chip, left to right."""

    return re.findall(
        r'<span class="st \w+">(\w+)</span>([^<]+?) <span class="num">([^<]+)</span>', block(html, team)
    )


async def test_teams_run_by_summed_out_doubtful_and_questionable_minutes(call):
    html = render_card("injuries", await structured(call))

    assert '<div class="title">Minutes on the injury report, by team</div>' in html
    # MEM 55.8 + 26.1 = 81.9, DET 29.1 + 35.4 = 64.5, CHA 62.999.. = 63.0, PHX 59.1, BOS 28.4 + 22.9 = 51.3,
    # LAL 15.9 + 33.2 = 49.1, DAL 21.7 (Irving counts 0), NYK 19.6 (Anunoby is Probable, so not counted).
    assert teams(html) == ["MEM", "DET", "CHA", "PHX", "BOS", "LAL", "DAL", "NYK"]


async def test_every_bar_shares_the_largest_team_total_as_its_scale(call):
    html = render_card("injuries", await structured(call))

    # The scale is MEM's 81.9: its three segments fill the bar (Out 55.8, no Doubtful, Q 26.1); the others are
    # fractions of the same 81.9, not of their own totals.
    assert widths(html, "MEM") == [68.13, 0.0, 31.87]
    assert widths(html, "DET") == [35.53, 0.0, 43.22]
    assert widths(html, "BOS") == [0.0, 34.68, 27.96]
    assert widths(html, "NYK") == [23.93, 0.0, 0.0]


def test_the_total_column_has_one_width_so_every_bar_track_is_equally_long():
    html = build_card("injuries")

    # A total column sized by its text ("21.7 out" vs "55.8 out · 26.1 Q") would give DAL a longer track than MEM,
    # so the same minutes would draw different widths.
    assert ".team .top { display: grid; grid-template-columns: 44px 1fr 11em;" in html


async def test_each_total_is_out_plus_doubtful_then_questionable(call):
    html = render_card("injuries", await structured(call))

    assert '<span class="tot"><b>55.8</b> out · 26.1 Q</span>' in block(html, "MEM")
    assert '<span class="tot"><b>28.4</b> out · 22.9 Q</span>' in block(html, "BOS")  # Doubtful counts as out
    assert '<span class="tot"><b>19.6</b> out</span>' in block(html, "NYK")  # no Q minutes, no Q part
    assert '<span class="tot"><b>21.7</b> out</span>' in block(html, "DAL")


async def test_chips_run_by_minutes_with_none_last_as_a_dash(call):
    html = render_card("injuries", await structured(call))

    assert chips(html, "MEM") == [
        ("Out", "Ja Morant", "30.5"),
        ("Q", "Santi Aldama", "26.1"),
        ("Out", "Zach Edey", "25.3"),
    ]
    assert chips(html, "DAL") == [("Doubt", "Dereck Lively II", "21.7"), ("Out", "Kyrie Irving", "—")]
    assert chips(html, "LAL") == [
        ("Q", "LeBron James", "33.2"),
        ("Out", "Gabe Vincent", "9.8"),
        ("Out", "Bronny James", "6.1"),
    ]
    assert 'title="Left knee ACL recovery"' in block(html, "DAL")


async def test_a_player_with_no_minutes_counts_as_zero_in_the_bar(call):
    html = render_card("injuries", await structured(call))

    # DAL is Lively's 21.7 Doubtful alone (Irving, Out with none, adds 0): no Out segment.
    assert widths(html, "DAL") == [0.0, 26.5, 0.0]


async def test_probable_and_available_are_counted_not_listed(call):
    html = render_card("injuries", await structured(call))

    assert "<p>Probable and Available are left out (4 players).</p>" in html
    for name in ("Ron Holland II", "Tidjane Salaün", "OG Anunoby", "Cooper Flagg"):
        assert name not in html


async def test_no_left_out_line_when_nobody_was_left_out(call):
    html = render_card("injuries", await structured(call, {"date": SLATE, "team": "LAL"}))

    assert teams(html) == ["LAL"]
    assert "left out" not in html


async def test_the_legend_and_footer_notes(call):
    html = render_card("injuries", await structured(call))

    assert "bar = summed minutes per game" in html
    for word in ("Out</span>", "Doubtful</span>", "Questionable</span>"):
        assert word in html
    assert "Statuses are the official report's own words, not a prediction of who plays." in html
    assert (
        "Official NBA injury report · Oct 22 · 4 games · minutes per game from 2026-27 and 2025-26</div>"
        in html
    )
    assert (
        "<p>2 players on the report have 2025-26 minutes: fewer than 5 games so far in 2026-27.</p>" in html
    )
    assert (
        "<p>1 player on the report has no regular-season minutes on record: chips show —, and the bar counts "
        "0.</p>" in html
    )


async def test_the_minutes_notes_count_every_entry_and_say_who_has_no_chip(call):
    def mutate(body):
        for row in body["injuries"]:
            if row["player"] == "Ron Holland II":  # Available: no chip
                row.update(minutes_season="2025-26")
            if row["player"] == "Cooper Flagg":  # Available, no minutes
                row.update(average_minutes=None, games_played=0, minutes_season=None)

    html = render_card("injuries", await structured(call, via=report_with(mutate)))

    assert (
        "<p>3 players on the report have 2025-26 minutes: fewer than 5 games so far in 2026-27 "
        "(1 Probable or Available, so without a chip).</p>" in html
    )
    assert (
        "<p>2 players on the report have no regular-season minutes on record: chips show —, and the bar counts "
        "0 (1 Probable or Available, so without a chip).</p>" in html
    )


async def test_an_old_backend_without_the_published_season_gives_no_fallback_note(call):
    def mutate(body):
        del body["minutes_published_season"]

    html = render_card("injuries", await structured(call, via=report_with(mutate)))

    assert "fewer than 5 games" not in html
    assert "minutes per game from 2026-27 and 2025-26</div>" in html  # each entry's season is still stated


async def test_the_footer_is_the_reports_own_time_and_when_it_was_retrieved(call):
    html = render_card("injuries", await structured(call))

    # No provenance comes with /injuries, so the as-of line is built from the entries' own times (ET).
    assert '<div class="as-of rule">Report 5:00 PM ET · retrieved 5:12 PM ET</div>' in html


async def test_a_backend_without_minutes_shows_every_flagged_player_with_a_dash(call):
    html = render_card("injuries", await structured(call, {"date": OLD_BACKEND}))

    assert teams(html) == ["CHA", "DET"]  # no minutes to rank by: the tie keeps alphabetical order
    assert chips(html, "DET") == [("Out", "Jalen Duren", "—"), ("Q", "Cade Cunningham", "—")]
    assert widths(html, "DET") == [0.0, 0.0, 0.0]
    assert "<p>Probable and Available are left out (1 player).</p>" in html
    assert "minutes per game from" not in html
    assert (
        "<p>4 players on the report have no regular-season minutes on record: chips show —, and the bar counts "
        "0 (1 Probable or Available, so without a chip).</p>" in html
    )


async def test_one_team_is_one_row(call):
    html = render_card("injuries", await structured(call, {"date": SLATE, "team": "Pistons"}))

    assert teams(html) == ["DET"]
    assert "Official NBA injury report · DET · Oct 22 · 1 game · minutes per game from 2026-27</div>" in html
    assert widths(html, "DET") == [45.12, 0.0, 54.88]  # alone, DET's 35.4 + 29.1 is the whole scale
    assert "<p>Probable and Available are left out (1 player).</p>" in html


async def test_an_empty_report_shows_the_tools_limit_not_bars(call):
    html = render_card("injuries", await structured(call, {"date": "2026-04-11"}))

    assert (
        '<p class="warn">No injury-report entries returned for 2026-04-11 (no games, no report stored yet, or no listed player); that does not mean no one is hurt.</p>'
        in html
    )
    assert "bar = summed" not in html and "abbr" not in html


async def test_an_unavailable_report_shows_the_tools_limit_not_bars(call):
    body = {"error": {"code": "provider_unavailable", "message": "The upstream is not available."}}
    via = FixtureTransport({"/injuries": lambda r: httpx.Response(503, json=body)})

    html = render_card("injuries", await structured(call, via=via))

    assert (
        '<p class="warn">The injury report is unavailable (provider_unavailable); say so, and do not infer that '
        "no one is injured.</p>" in html
    )
    assert "bar = summed" not in html and "abbr" not in html


async def test_the_footer_names_the_latest_report_and_the_oldest_retrieval(call):
    def mutate(body):
        body["injuries"][0].update(
            report_time="2026-10-22T15:30:00-04:00", retrieved_at="2026-10-22T20:05:00+00:00"
        )
        body["injuries"][1].update(
            report_time="2026-10-22T18:45:00-04:00", retrieved_at="2026-10-22T22:40:00+00:00"
        )

    html = render_card("injuries", await structured(call, via=report_with(mutate)))

    # Report times 3:30, 5:00 (the rest) and 6:45 PM: the latest. Retrievals 4:05, 5:12 and 6:40 PM: the oldest.
    assert '<div class="as-of rule">Report 6:45 PM ET · retrieved 4:05 PM ET</div>' in html


async def test_the_fallback_note_follows_the_published_season_field_not_the_report_date(call):
    def mutate(body):
        body["minutes_published_season"] = "2027-28"  # the 2026-10-22 report date falls in 2026-27

    html = render_card("injuries", await structured(call, via=report_with(mutate)))

    assert (
        "<p>20 players on the report have 2025-26 and 2026-27 minutes: fewer than 5 games so far in 2027-28 "
        "(4 Probable or Available, so without a chip).</p>" in html
    )


async def test_stale_entries_are_flagged_in_the_note_and_the_footer(call):
    def mutate(body):
        for row in body["injuries"][:3]:
            row["stale"] = True

    data = await structured(call, via=report_with(mutate))
    assert "data_as_of" not in data  # the backend sent no provenance: nothing for sp.asOf to show

    html = render_card("injuries", data)

    assert (
        '<p class="warn">Stale: 3 of 21 entries were last retrieved over 45 minutes before tip-off.</p>'
        in html
    )
    assert (
        '<div class="as-of rule">Report 5:00 PM ET · retrieved 5:12 PM ET <span class="stale">· stale</span></div>'
        in html
    )
    assert teams(html)[0] == "MEM"  # a stale report is still drawn


async def test_a_name_and_reason_are_escaped_in_the_chip_and_its_tooltip(call):
    hostile = "<img src=x onerror=1>"

    def mutate(body):
        body["injuries"][0].update(player=f"{hostile} \"Q\" 'x'", reason=f'{hostile} "q"')

    html = render_card("injuries", await structured(call, via=report_with(mutate)))

    assert "<img" not in html
    assert (
        'title="&lt;img src=x onerror=1&gt; &quot;q&quot;"><span class="st doubt">Doubt</span>'
        "&lt;img src=x onerror=1&gt; &quot;Q&quot; &#39;x&#39; " in html
    )


async def test_no_card_data_is_an_empty_state_not_a_crash():
    assert render_card("injuries", {}) == "No injury report."


# --- this season's minutes, then last season's (crf04/statsplus#488) ----------------------------------------


def two_seasons() -> FixtureTransport:
    return report_with(lambda body: body.update(with_two_season_minutes(body)))


async def test_two_season_chips_show_both_figures_by_this_seasons_then_last_seasons(call):
    html = render_card("injuries", await structured(call, via=two_seasons()))

    assert chips(html, "BOS") == [("Q", "Sam Hauser", "22.9 / —"), ("Doubt", "Jayson Tatum", "— / 28.4")]
    assert chips(html, "CHA") == [
        ("Q", "Kon Knueppel", "32.8 / 35.0"),
        ("Out", "Brandon Miller", "32.8 / 28.9"),
    ]
    assert chips(html, "DAL") == [("Doubt", "Dereck Lively II", "21.7 / —"), ("Out", "Kyrie Irving", "— / —")]
    assert "Official NBA injury report · Oct 22 · 4 games · minutes per game 2026-27 / 2025-26</div>" in html


async def test_two_season_bars_sum_this_seasons_minutes_else_last_seasons(call):
    html = render_card("injuries", await structured(call, via=two_seasons()))

    # CHA 32.8 + 32.8 = 65.6 now passes DET's 64.5; BOS still counts Tatum's 2025-26 28.4 as its Doubtful part.
    assert teams(html) == ["MEM", "CHA", "DET", "PHX", "BOS", "LAL", "DAL", "NYK"]
    assert '<span class="tot"><b>28.4</b> out · 22.9 Q</span>' in block(html, "BOS")
    assert "bar = summed minutes per game, 2026-27 or else 2025-26" in html
    assert (
        "<p>2 players on the report have no 2026-27 minutes: chips show — first, and the bar counts their "
        "2025-26 minutes.</p>" in html
    )
    assert "fewer than 5 games" not in html


def chip_row(player: str, status: str, average: float | None, prior: float | None) -> dict:
    return {
        "player": player,
        "team": "CHA",
        "status": status,
        "reason": "Illness",
        "report_time": "2026-10-22T17:00:00-04:00",
        "retrieved_at": "2026-10-22T21:12:00+00:00",
        "stale": False,
        "average_minutes": average,
        "games_played": 0 if average is None else 3,
        "minutes_season": None if average is None else "2026-27",
        "prior_average_minutes": prior,
        "prior_games_played": 0 if prior is None else 60,
        "prior_minutes_season": None if prior is None else "2025-26",
    }


def two_season_card(rows: list[dict]) -> str:
    return render_card(
        "injuries",
        {"date": SLATE, "minutes_published_season": "2025-26", "minutes_season": "2026-27", "injuries": rows},
    )


async def test_chips_sort_shuffled_rows_by_this_seasons_minutes_then_last_seasons_none_last():
    html = two_season_card(
        [
            chip_row("Prior Low", "Out", None, 20.0),
            chip_row("Tie Low", "Out", 30.0, 25.0),
            chip_row("Neither", "Questionable", None, None),
            chip_row("Prior High", "Questionable", None, 27.0),
            chip_row("Tie High", "Questionable", 30.0, 33.0),
            chip_row("Most", "Doubtful", 31.0, None),
        ]
    )

    assert chips(html, "CHA") == [
        ("Doubt", "Most", "31.0 / —"),
        ("Q", "Tie High", "30.0 / 33.0"),
        ("Out", "Tie Low", "30.0 / 25.0"),
        ("Q", "Prior High", "— / 27.0"),
        ("Out", "Prior Low", "— / 20.0"),
        ("Q", "Neither", "— / —"),
    ]


async def test_a_zero_minute_average_this_season_is_counted_as_zero_not_last_seasons():
    html = two_season_card([chip_row("Zero Now", "Out", 0.0, 20.0), chip_row("Ten Now", "Out", 10.0, None)])

    assert chips(html, "CHA") == [("Out", "Ten Now", "10.0 / —"), ("Out", "Zero Now", "0.0 / 20.0")]
    assert '<span class="tot"><b>10.0</b> out</span>' in block(html, "CHA")


async def test_a_null_default_season_shows_both_figures_missing_not_the_old_single_figure(call):
    def no_minutes(body):
        body.update(with_two_season_minutes(body), minutes_season=None, minutes_published_season=None)
        for row in body["injuries"]:
            row.update(
                average_minutes=None,
                prior_average_minutes=None,
                minutes_season=None,
                prior_minutes_season=None,
            )

    html = render_card("injuries", await structured(call, via=report_with(no_minutes)))

    assert chips(html, "BOS") == [("Doubt", "Jayson Tatum", "— / —"), ("Q", "Sam Hauser", "— / —")]
    assert "Official NBA injury report · Oct 22 · 4 games</div>" in html
