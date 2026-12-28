"""get_defense_ranks' position Bases (crf04/statsplus#638, crf04/statsplus-mcp#427): every team's rank, percent
against those players' own averages and amount allowed a game, read from `GET /teams/position-defense`. The
fixtures are trimmed production responses (2025-26, four teams a row)."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, lines_of, load, strip_opening, text_of
from parity import missing_from_text
from test_default_season import IN_OCTOBER, offering

pytestmark = pytest.mark.anyio

GROUPS = {"base": "Position groups"}
LIMIT = (
    "Limit: only part of a position's gap from the All row carries over to later games, so read it beside "
    "the All row."
)


def position_params(transport: FixtureTransport) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == "/api/teams/position-defense"]


def row_of(result, position: str, stat: str) -> dict:
    return next(
        r for r in result.structured_content["rows"] if (r["position"], r["stat"]) == (position, stat)
    )


async def test_one_stat_answers_every_position_with_was_rebounds(call, transport):
    result = await call("get_defense_ranks", {**GROUPS, "metric": "REB"})

    assert not result.is_error, text_of(result)
    assert position_params(transport) == [{"split": "group", "stat": "REB"}]
    data = result.structured_content
    assert (data["base"], data["season"], data["as_of"]) == ("Position groups", "2025-26", "2026-04-12")
    assert [(r["position"], r["stat"]) for r in data["rows"]] == [
        ("Guard", "REB"),
        ("Wing", "REB"),
        ("Big", "REB"),
        ("All", "REB"),
    ]
    assert row_of(result, "Big", "REB")["teams"] == [
        {"team": "WAS", "rank": 30, "vs_own_average": "+16%", "allowed_per_game": 14.3, "games": 82},
        {"team": "NOP", "rank": 29, "vs_own_average": "+10%", "allowed_per_game": 15.1, "games": 82},
        {"team": "CHA", "rank": 1, "vs_own_average": "-14%", "allowed_per_game": 11.4, "games": 82},
    ]
    # No position row is a game-log filter, and its percent is never the league's.
    assert all(set(r) == {"position", "stat", "teams"} for r in data["rows"])
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[:5] == [
        "Position groups defense ranks, every team: 2025-26 season, every regular-season game.",
        "Defense data as of 2026-04-12.",
        "Ranks: 1-30, 30 = allows the most of the metric (1 = allows the fewest). Ranked on the percent, teams "
        "in each row most allowed first.",
        "Percent is against those players' own per-minute averages in their other games, not the league "
        "average the other Bases use; allowed a game is the raw amount. All is every player at every position.",
        "- Guard REB: rank, vs own average, allowed a game: DAL rank 30 +14% 13.9 in 82 games, UTA rank 29 +9% "
        "13.8 in 82 games, WAS rank 26 +7% 14.1 in 82 games, NYK rank 1 -12% 11.3 in 82 games.",
    ]
    assert (
        "- Big REB: rank, vs own average, allowed a game: WAS rank 30 +16% 14.3 in 82 games, NOP rank 29 +10% "
        "15.1 in 82 games, CHA rank 1 -14% 11.4 in 82 games."
    ) in lines
    assert LIMIT in lines
    assert "% vs those players' own averages" in text_of(result).splitlines()[0]
    # The endpoint's player labels, keyed by id, stay server-side.
    assert "players" not in data
    assert "filter" not in text_of(result)
    assert missing_from_text(data, text_of(result)) == []


async def test_a_team_with_no_expected_amount_is_unranked_and_says_so(call):
    body = load("position-defense-group.json")
    big = next(r for r in body["rows"] if (r["position"], r["stat"]) == ("Big", "REB"))
    big["teams"][0] = {**big["teams"][0], "vs_expected": None, "rank": None}
    big["teams"][1] = {
        **big["teams"][1], "vs_expected": None, "rank": None, "allowed_per_game": None, "games": 0
    }  # fmt: skip
    via = FixtureTransport({"/teams/position-defense": lambda request: httpx.Response(200, json=body)})

    result = await call("get_defense_ranks", {**GROUPS, "metric": "REB"}, via=via)

    assert row_of(result, "Big", "REB")["teams"][0] == {
        "team": "WAS",
        "rank": None,
        "vs_own_average": None,
        "allowed_per_game": 14.3,
        "games": 82,
    }
    assert row_of(result, "Big", "REB")["teams"][1]["allowed_per_game"] is None
    assert (
        "- Big REB: rank, vs own average, allowed a game: WAS unranked (no own-average figure) 14.3 in 82 "
        "games, NOP unranked, no games, CHA rank 1 -14% 11.4 in 82 games."
    ) in lines_of(result)


async def test_an_unknown_stat_answers_with_the_splits_stats(call, transport):
    result = await call("get_defense_ranks", {**GROUPS, "metric": "rebounds"})

    assert not result.is_error
    assert position_params(transport) == [{"split": "group", "stat": "REBOUNDS"}, {"split": "group"}]
    stats = [
        "PTS", "REB", "AST", "3PM", "3PA", "FTA", "STL", "BLK", "TOV", "PRA", "PR", "PA", "RA", "SB", "FGA",
        "FGM", "FG2A", "FG2M", "FTM", "OREB", "DREB",
    ]  # fmt: skip
    assert result.structured_content["metrics"] == stats
    assert result.structured_content["metric_not_found"] == "rebounds"
    assert lines_of(result)[0] == (
        f"Position groups has no stat 'rebounds' (2025-26 season). Its stats: {', '.join(stats)}. Call again "
        "with one of them, or no `metric` for the main stats."
    )


@pytest.mark.parametrize(("asked", "stat"), [("FG3M", "3PM"), ("STKS", "SB"), ("opp_reb", "REB")])
async def test_this_servers_other_spellings_read_as_the_endpoints_stat(call, transport, asked, stat):
    result = await call("get_defense_ranks", {**GROUPS, "metric": asked})

    assert position_params(transport) == [{"split": "group", "stat": stat}]
    data = result.structured_content
    assert data["metric"] == {"asked": asked, "read_as": stat}
    assert {r["stat"] for r in data["rows"]} == {stat}
    assert f"Metric '{asked}' is read as {stat}." in lines_of(result)
    assert missing_from_text(data, text_of(result)) == []


async def test_no_metric_answers_the_main_stats_and_names_the_rest(call, transport):
    result = await call("get_defense_ranks", GROUPS)

    assert position_params(transport) == [{"split": "group"}]
    data = result.structured_content
    assert [(r["position"], r["stat"]) for r in data["rows"]] == [
        (position, stat)
        for position in ("Guard", "Wing", "Big", "All")
        for stat in ("PTS", "REB", "AST", "3PM", "PRA")
    ]
    others = [
        "3PA", "FTA", "STL", "BLK", "TOV", "PR", "PA", "RA", "SB", "FGA", "FGM", "FG2A", "FG2M", "FTM", "OREB",
        "DREB",
    ]  # fmt: skip
    assert data["stats_left_out"] == others
    assert f"Main stats only. Other stats, each read with `metric`: {', '.join(others)}." in lines_of(result)
    assert "rows_left_out" not in data
    assert missing_from_text(data, text_of(result)) == []


async def test_five_positions_before_2026_27_points_to_position_groups(call, transport):
    result = await call("get_defense_ranks", {"base": "Five positions", "metric": "REB"})

    assert not result.is_error
    assert position_params(transport) == [{"split": "depth", "stat": "REB"}]
    data = result.structured_content
    assert (data["status"], data["reason"], "rows" in data) == ("unavailable", "labels_not_collected", False)
    assert lines_of(result)[:2] == [
        "Five positions defense ranks, every team: 2025-26 season, every regular-season game.",
        "Unavailable (status unavailable, labels_not_collected): five positions start in 2026-27; for 2025-26 "
        "use 'Position groups' (Guard, Wing, Big). No team's figures are shown.",
    ]
    assert missing_from_text(data, text_of(result)) == []


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        (
            "labels_not_collected",
            "no position labels are collected for this season; for 2026-27 use 'Position groups' (Guard, Wing, Big)",
        ),
        (
            "labels_incomplete",
            "players without a position label hold more than 10% of the season's minutes; for 2026-27 use "
            "'Position groups' (Guard, Wing, Big)",
        ),
        ("game_logs_unavailable", "the season's game logs cannot be read right now"),
    ],
)
async def test_an_unavailable_2026_27_answer_says_why_in_words(call, reason, words):
    body = {**load("position-defense-depth.json"), "season": "2026-27", "reason": reason}
    via = FixtureTransport({"/teams/position-defense": lambda request: httpx.Response(200, json=body)})

    result = await call("get_defense_ranks", {"base": "Five positions"}, via=via)

    assert f"Unavailable (status unavailable, {reason}): {words}. No team's figures are shown." in lines_of(
        result
    )


async def test_a_named_season_is_sent_and_stated(call, transport):
    result = await call("get_defense_ranks", {**GROUPS, "metric": "PTS", "season": "2025-26"})

    assert position_params(transport) == [{"split": "group", "season": "2025-26", "stat": "PTS"}]
    assert "Position groups defense ranks, every team: 2025-26 season, every regular-season game." in (
        lines_of(result)
    )


async def test_no_season_reads_courtais_default_season(call, transport):
    await call("get_defense_ranks", {**GROUPS, "metric": "REB"}, via=offering(transport), **IN_OCTOBER)

    assert position_params(transport) == [{"split": "group", "season": "2026-27", "stat": "REB"}]


async def test_brief_still_says_what_the_percent_is_against(call):
    result = await call("get_defense_ranks", {**GROUPS, "metric": "REB", "brief": True})

    assert "Percent is against those players' own per-minute averages" in text_of(result)
