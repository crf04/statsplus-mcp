"""query_game_logs links its answer in the web app's Log Workspace: the filters it queried, the charted
stat as `line_type` and a named line as `line` (statsplus-frontend `src/filterUtils.js`,
crf04/statsplus#285)."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.anyio

CADE = "https://courtai.app/?player_name=Cade+Cunningham&season_filter=2025-26"


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content)


async def link(call, arguments: dict, **kw) -> tuple[str, list[str], str]:
    result = await call("query_game_logs", {"player": "Cade Cunningham", **arguments}, **kw)
    assert not result.is_error
    data = result.structured_content
    return data["url"], data["url_limits"], text_of(result)


async def test_a_named_line_on_a_market_opens_on_that_stat_and_line(call):
    url, limits, text = await link(call, {"season": "2025-26", "market": "PRA", "line": 30.5})

    assert url == f"{CADE}&line_type=PRA&line=30.5"
    assert limits == []
    assert (
        "Log Workspace link (share it to open these game logs in the CourtAI web app): "
        f"{CADE}&line_type=PRA&line=30.5"
    ) in text.splitlines()


async def test_points_is_the_web_apps_default_stat_so_the_link_omits_it(call):
    url, _, _ = await link(call, {"season": "2025-26", "line": 24.50})

    assert url == f"{CADE}&line=24.5"


async def test_a_whole_line_is_written_as_the_web_app_shows_it(call):
    url, _, _ = await link(call, {"season": "2025-26", "market": "REB", "line": 8.0})

    assert url == f"{CADE}&line_type=REB&line=8"


async def test_a_line_is_never_rounded_onto_another_threshold(call):
    url, limits, _ = await link(call, {"season": "2025-26", "market": "AST", "line": 7.999999})

    assert url == f"{CADE}&line_type=AST"
    assert limits == [
        "The link cannot carry the line 7.999999 (it takes above 0, up to 999.99 with 2 decimals), so it "
        "opens on the web app's default line."
    ]


async def test_an_omitted_season_the_answer_cannot_name_is_said(call):
    url, limits, _ = await link(call, {"market": "AST", "line": 8.5})

    assert url == "https://courtai.app/?player_name=Cade+Cunningham&line_type=AST&line=8.5"
    assert limits == ["The link names no season, so it opens on the web app's default season."]


async def test_3pm_is_charted_as_the_web_apps_fg3m(call):
    url, _, _ = await link(call, {"season": "2025-26", "market": "3PM", "line": 2.5})

    assert url == f"{CADE}&line_type=FG3M&line=2.5"


async def test_a_market_the_web_app_cannot_chart_carries_neither_stat_nor_line(call):
    url, limits, text = await link(call, {"season": "2025-26", "market": "POTENTIAL_AST", "line": 14.5})

    assert url == CADE
    assert limits == [
        "The web app cannot chart POTENTIAL_AST, so the link opens on PTS with the web app's default line."
    ]
    assert limits[0] in text


async def test_a_line_the_url_cannot_carry_is_left_out_and_said(call):
    url, limits, _ = await link(call, {"season": "2025-26", "market": "AST", "line": 9.125})

    assert url == f"{CADE}&line_type=AST"
    assert limits == [
        "The link cannot carry the line 9.125 (it takes above 0, up to 999.99 with 2 decimals), so it "
        "opens on the web app's default line."
    ]


async def test_without_a_named_line_the_link_leaves_the_line_to_the_web_app(call):
    url, limits, _ = await link(call, {"season": "2025-26", "market": "AST"})

    assert url == f"{CADE}&line_type=AST"
    assert limits == []


async def test_a_line_day_the_url_cannot_carry_is_said(call):
    url, limits, _ = await link(call, {"season": "2025-26", "line_date": "2026-04-10"})

    assert url == CADE
    assert limits == [
        "The link cannot carry the line day 2026-04-10, so it opens on the web app's default line."
    ]


async def test_the_link_carries_every_filter_and_the_slate_cutoff_in_the_web_apps_order(call):
    url, _, _ = await link(
        call,
        {
            "season": "2025-26",
            "date": "2026-04-01",
            "market": "PA",
            "line": 40,
            "vs": [{"filter": "Traditional: Rebounds allowed", "ranks": [23, 30]}],
            "minutes": [20, 40],
            "location": "home",
            "stats": [{"stat": "PTS", "min": 20}, {"stat": "PTS", "max": 60}],
            "with": ["Jalen Duren"],
        },
        send_date_to=True,
    )

    # The Slate cutoff is `date_to`, a repeated stat range is one intersected range, and the line named
    # beats the Slate day's posted line, so no line-day limit applies.
    assert url == (
        f"{CADE}&minutes_filter=20%2C40&date_to=2026-03-31&location_filter=Home"
        "&players_on%5B%5D=Jalen+Duren&teams_against%5B%5D=OPP_REB&rank_filter%5B%5D=1%2C8"
        "&self_filters%5BPTS%5D=20%2C60&line_type=PA&line=40"
    )


async def test_an_error_or_a_choice_carries_no_link(call):
    for arguments in (
        {"player": "Cade Cunningham", "line": -1},
        {"player": "Cade Cunningham", "from_date": "2026-03-01", "to_date": "2026-02-01"},
        {"player": "Ball"},
    ):
        result = await call("query_game_logs", arguments)

        assert "url" not in (result.structured_content or {})
        assert "courtai.app/?" not in text_of(result)
