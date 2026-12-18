"""query_game_logs' 20 play-by-play metrics (crf04/statsplus#562): `stats` ranges, `columns`, coverage and units.

`game-logs-pbp.json` is the backend's documented shape (statsplus-backend docs/API_DOCUMENTATION.md, `PBP_*` keys
and `PBP_COVERAGE`): the oldest game (2025-11-21) has no play-by-play at all, 2026-03-27 has every metric but the
and-one frequency, so the filtered summary covers 10 of 11 games for each metric and 9 for that one.
"""

from __future__ import annotations

import json
from typing import get_args

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from statsplus_mcp.filter_set import query_game_logs_args
from statsplus_mcp.tools.game_logs import PbpMetric

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
ASKED = ["PBP_SHOT_QUALITY", "PBP_AVG_3PT_DISTANCE", "PBP_LIVE_TOV", "PBP_AND_ONE_PCT"]
# The backend's 20 keys (statsplus-backend app/domain/pbp_metrics.py: PBP_MEANS and PBP_RATIOS).
BACKEND_KEYS = {
    "PBP_SHOT_QUALITY", "PBP_AST_POINTS", "PBP_SHOOTING_FOULS_DRAWN", "PBP_PUTBACK_PTS", "PBP_SECOND_CHANCE_PTS",
    "PBP_SELF_OREB", "PBP_LIVE_TOV", "PBP_DEAD_TOV", "PBP_BAD_PASS_TOV", "PBP_LOST_BALL_TOV",
    "PBP_2PT_FOULS_DRAWN", "PBP_3PT_FOULS_DRAWN", "PBP_PENALTY_PTS", "PBP_BAD_PASS_STL", "PBP_LOST_BALL_STL",
    "PBP_RECOVERED_BLK", "PBP_AVG_2PT_DISTANCE", "PBP_AVG_3PT_DISTANCE", "PBP_SELF_FG_PCT", "PBP_AND_ONE_PCT",
}  # fmt: skip


def text_of(result) -> str:
    return result.content[0].text


def pbp() -> FixtureTransport:
    body = load("game-logs-pbp.json")
    return FixtureTransport({"/games/game_logs": lambda request: httpx.Response(200, json=body)})


def test_every_backend_metric_is_offered():
    assert set(get_args(PbpMetric)) == BACKEND_KEYS


async def test_columns_ride_every_row_and_both_averages_with_units_and_coverage(call):
    result = await call("query_game_logs", {**PLAYER, "columns": ASKED}, via=pbp())

    assert not result.is_error, text_of(result)
    lines = strip_opening(text_of(result)).splitlines()
    start = lines.index(next(line for line in lines if line.startswith("Play-by-play columns")))
    assert lines[start : start + 7] == [
        "Play-by-play columns (PBPStats; a game without play-by-play for a metric reads no play-by-play, never 0): "
        "PBP_SHOT_QUALITY = Shot quality: PBPStats expected eFG%, a 0-1.5 fraction shown as a percent; "
        "PBP_AVG_3PT_DISTANCE = 3PT distance: average 3PT attempt distance in feet; "
        "PBP_LIVE_TOV = Live ball turnovers, per game; "
        "PBP_AND_ONE_PCT = And-one frequency: and-one trips over made field goals, a 0-1 fraction shown as a "
        "percent.",
        "11 games. Filtered averages (CourtAI): MIN 35.73; PTS 29.36; REB 5.91; AST 9.55; PBP_SHOT_QUALITY 55.5%; "
        "PBP_AVG_3PT_DISTANCE 25.45 ft; PBP_LIVE_TOV 0.9; PBP_AND_ONE_PCT 4.7%.",
        "Play-by-play coverage, filtered games: 10 of 11 games have play-by-play for PBP_SHOT_QUALITY, "
        "PBP_AVG_3PT_DISTANCE and PBP_LIVE_TOV.",
        "Play-by-play coverage, filtered games: 9 of 11 games have play-by-play for PBP_AND_ONE_PCT.",
        "Season averages (CourtAI, 64 games): MIN 35.1; PTS 25.8; REB 6.2; AST 9.1; PBP_SHOT_QUALITY 53.9%; "
        "PBP_AVG_3PT_DISTANCE 24.69 ft; PBP_LIVE_TOV 0.87; PBP_AND_ONE_PCT 4.5%.",
        "Play-by-play coverage, season games: 60 of 64 games have play-by-play for PBP_SHOT_QUALITY, "
        "PBP_AVG_3PT_DISTANCE and PBP_LIVE_TOV.",
        "Play-by-play coverage, season games: 59 of 64 games have play-by-play for PBP_AND_ONE_PCT.",
    ]
    games = lines[lines.index("Games, oldest first:") + 1 :]
    assert games[0] == (
        "2025-11-21 @ WAS: MIN 38, PTS 31, REB 6, AST 10, PBP_SHOT_QUALITY no play-by-play, "
        "PBP_AVG_3PT_DISTANCE no play-by-play, PBP_LIVE_TOV no play-by-play, PBP_AND_ONE_PCT no play-by-play"
    )
    assert games[1] == (
        "2025-12-12 vs UTA: MIN 35, PTS 29, REB 5, AST 8, PBP_SHOT_QUALITY 61.1%, PBP_AVG_3PT_DISTANCE 25.9 ft, "
        "PBP_LIVE_TOV 0, PBP_AND_ONE_PCT 10%"
    )
    assert games[9] == (
        "2026-03-27 vs CHA: MIN 36, PTS 28, REB 7, AST 9, PBP_SHOT_QUALITY 51.2%, PBP_AVG_3PT_DISTANCE 25.1 ft, "
        "PBP_LIVE_TOV 1, PBP_AND_ONE_PCT no play-by-play"
    )
    assert games[10] == (
        "2026-04-12 @ UTA: MIN 34, PTS 33, REB 5, AST 11, PBP_SHOT_QUALITY 50%, PBP_AVG_3PT_DISTANCE 25 ft, "
        "PBP_LIVE_TOV 0, PBP_AND_ONE_PCT 0%"
    )

    data = result.structured_content
    assert data["columns"] == ASKED
    # Values exactly as the backend sent them: a null is no play-by-play, an observed zero stays 0.
    and_ones = [g["PBP_AND_ONE_PCT"] for g in data["games"]]
    assert (and_ones[0], and_ones[1], and_ones[-2], and_ones[-1]) == (None, 0.1, None, 0.0)
    assert data["games"][0]["PBP_SHOT_QUALITY"] is None
    assert data["averages"]["PBP_SHOT_QUALITY"] == 0.55535
    assert data["averages"]["pbp_coverage"] == [
        {
            "metrics": ["PBP_SHOT_QUALITY", "PBP_AVG_3PT_DISTANCE", "PBP_LIVE_TOV"],
            "games_covered": 10,
            "games_total": 11,
        },
        {"metrics": ["PBP_AND_ONE_PCT"], "games_covered": 9, "games_total": 11},
    ]
    assert data["season_averages"]["pbp_coverage"][1] == {
        "metrics": ["PBP_AND_ONE_PCT"],
        "games_covered": 59,
        "games_total": 64,
    }
    assert missing_from_text(data, text_of(result)) == []


async def test_coverage_is_one_line_when_every_asked_metric_shares_it(call):
    result = await call(
        "query_game_logs", {**PLAYER, "columns": ["PBP_SELF_FG_PCT", "PBP_RECOVERED_BLK"]}, via=pbp()
    )

    coverage = [line for line in text_of(result).splitlines() if line.startswith("Play-by-play coverage")]
    assert coverage == [
        "Play-by-play coverage, filtered games: 10 of 11 games have play-by-play for PBP_SELF_FG_PCT and "
        "PBP_RECOVERED_BLK.",
        "Play-by-play coverage, season games: 60 of 64 games have play-by-play for PBP_SELF_FG_PCT and "
        "PBP_RECOVERED_BLK.",
    ]


@pytest.mark.parametrize("metric", sorted(BACKEND_KEYS))
async def test_each_metric_is_a_column_and_a_range(call, metric):
    transport = pbp()
    result = await call(
        "query_game_logs",
        {**PLAYER, "columns": [metric], "stats": [{"stat": metric, "min": 0, "max": 40}]},
        via=transport,
    )

    assert not result.is_error, text_of(result)
    assert (f"self_filters[{metric}]", "0,40") in transport.game_log_params()[0]
    data = result.structured_content
    assert data["columns"] == [metric]
    assert data["games"][0][metric] is None  # the oldest game has no play-by-play
    assert data["games"][-1][metric] == load("game-logs-pbp.json")["game_logs"][0][metric]
    assert f"{metric} no play-by-play" in text_of(result)
    assert missing_from_text(data, text_of(result)) == []


async def test_a_range_sends_backend_units_and_says_a_game_without_play_by_play_fails_it(call):
    transport = pbp()
    stats = [{"stat": "PBP_SHOT_QUALITY", "min": 0.55}, {"stat": "PBP_AND_ONE_PCT", "min": 0, "max": 0.25}]
    result = await call("query_game_logs", {**PLAYER, "stats": stats}, via=transport)

    assert transport.game_log_params()[0][1:] == [
        ("self_filters[PBP_SHOT_QUALITY]", "0.55,999"),
        ("self_filters[PBP_AND_ONE_PCT]", "0,0.25"),
    ]
    lines = text_of(result).splitlines()
    assert (
        "Stat filter (his own line): PBP_SHOT_QUALITY 0.55 or more; a game without play-by-play for it fails "
        "the range."
    ) in lines
    assert (
        "Stat filter (his own line): PBP_AND_ONE_PCT 0 to 0.25 (inclusive); a game without play-by-play for it "
        "fails the range."
    ) in lines
    # The Log Workspace link opens on the same filters, in the web app's parameter names.
    assert (
        "self_filters%5BPBP_AND_ONE_PCT%5D=0%2C0.25&self_filters%5BPBP_SHOT_QUALITY%5D=0.55%2C999"
        in (result.structured_content["url"])
    )


async def test_a_metric_is_not_a_market(call):
    result = await call("query_game_logs", {**PLAYER, "market": "PBP_SHOT_QUALITY"}, via=pbp())

    assert result.is_error
    assert "market" in text_of(result)


async def test_save_filter_set_saves_a_play_by_play_range_the_link_reopens(call):
    def saved(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        return httpx.Response(201, json={"success": True, "saved_filter_set": {"id": 9, **sent}})

    via = FixtureTransport(
        {
            "/games/game_logs": lambda r: httpx.Response(200, json=load("game-logs-pbp.json")),
            "/user/saved-filter-sets": saved,
        }
    )
    stats = [{"stat": "PBP_SHOOTING_FOULS_DRAWN", "min": 4}]
    result = await call("save_filter_set", {"name": "Fouls", **PLAYER, "stats": stats}, via=via)

    assert not result.is_error, text_of(result)
    query = "player_name=Cade+Cunningham&self_filters%5BPBP_SHOOTING_FOULS_DRAWN%5D=4%2C999"
    posted = [json.loads(r.content) for r in via.requests if r.url.path == "/api/user/saved-filter-sets"]
    assert posted == [{"name": "Fouls", "query_string": query}]
    assert f"https://courtai.app/?{query}" in text_of(result)
    # The web app's saved set reads back as the same query_game_logs filter.
    assert query_game_logs_args({"self_filters[PBP_SHOOTING_FOULS_DRAWN]": "4,999"}) == {
        "stats": [{"stat": "PBP_SHOOTING_FOULS_DRAWN", "min": 4, "max": 999}]
    }


def pbp_players() -> FixtureTransport:
    """Cade gets the fixture; Duren's filtered games have no shot-quality play-by-play, so its average is null."""

    def respond(request: httpx.Request) -> httpx.Response:
        body = load("game-logs-pbp.json")
        if request.url.params["player_name"] == "Jalen Duren":
            body["averages"][0]["PBP_SHOT_QUALITY"] = None
            body["averages"][0]["PBP_COVERAGE"]["PBP_SHOT_QUALITY"] = 0
        return httpx.Response(200, json=body)

    return FixtureTransport({"/games/game_logs": respond})


async def test_the_players_path_carries_play_by_play_columns_averages_and_coverage(call):
    columns = ["PBP_SHOT_QUALITY", "PBP_AND_ONE_PCT"]
    result = await call(
        "query_game_logs",
        {"players": ["Cade Cunningham", "Jalen Duren"], "columns": columns},
        via=pbp_players(),
    )

    data, text = result.structured_content, text_of(result)
    assert not result.is_error, text
    cade, duren = data["players"]
    assert cade["rows"][-1] == {
        "date": "2026-04-12",
        "opp": "UTA",
        "home": False,
        "PTS": 33,
        "PBP_SHOT_QUALITY": 0.5,
        "PBP_AND_ONE_PCT": 0.0,
        "MIN": 34,
    }
    assert cade["averages"] == {
        "PBP_SHOT_QUALITY": 0.55535,
        "PBP_AND_ONE_PCT": 0.046512,
        "pbp_coverage": [
            {"metrics": ["PBP_SHOT_QUALITY"], "games_covered": 10, "games_total": 11},
            {"metrics": ["PBP_AND_ONE_PCT"], "games_covered": 9, "games_total": 11},
        ],
    }
    assert cade["season_averages"] == {
        "PBP_SHOT_QUALITY": 0.538689,
        "PBP_AND_ONE_PCT": 0.045117,
        "pbp_coverage": [
            {"metrics": ["PBP_SHOT_QUALITY"], "games_covered": 60, "games_total": 64},
            {"metrics": ["PBP_AND_ONE_PCT"], "games_covered": 59, "games_total": 64},
        ],
    }
    assert duren["averages"]["PBP_SHOT_QUALITY"] is None
    assert duren["averages"]["pbp_coverage"][0] == {
        "metrics": ["PBP_SHOT_QUALITY"],
        "games_covered": 0,
        "games_total": 11,
    }
    lines = text.splitlines()
    cade_at = lines.index(next(line for line in lines if line.startswith("Cade Cunningham")))
    assert lines[cade_at].endswith(
        " Asked columns, filtered averages: PBP_SHOT_QUALITY 55.5% (season 53.9%); PBP_AND_ONE_PCT 4.7% "
        "(season 4.5%)."
    )
    assert lines[cade_at + 1 : cade_at + 5] == [
        "  Play-by-play coverage, filtered games: 10 of 11 games have play-by-play for PBP_SHOT_QUALITY.",
        "  Play-by-play coverage, filtered games: 9 of 11 games have play-by-play for PBP_AND_ONE_PCT.",
        "  Play-by-play coverage, season games: 60 of 64 games have play-by-play for PBP_SHOT_QUALITY.",
        "  Play-by-play coverage, season games: 59 of 64 games have play-by-play for PBP_AND_ONE_PCT.",
    ]
    assert (
        " Asked columns, filtered averages: PBP_SHOT_QUALITY no play-by-play (season 53.9%); PBP_AND_ONE_PCT 4.7% "
        "(season 4.5%)." in text
    )
    assert (
        "  Play-by-play coverage, filtered games: 0 of 11 games have play-by-play for PBP_SHOT_QUALITY."
        in text
    )
    assert (
        "  2025-11-21 @ WAS: PTS 31, PBP_SHOT_QUALITY no play-by-play, PBP_AND_ONE_PCT no play-by-play, MIN 38"
        in text
    )
    assert "  2026-04-12 @ UTA: PTS 33, PBP_SHOT_QUALITY 50%, PBP_AND_ONE_PCT 0%, MIN 34" in text
    assert missing_from_text(data, text) == []


async def test_tool_text_names_the_metrics_and_their_units(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "query_game_logs")

    for metric in BACKEND_KEYS:
        assert metric in tool.description
    for words in ("0-1.5 fraction", "feet", "no play-by-play", "never 0", "not markets"):
        assert words in tool.description
    properties = tool.input_schema["properties"]
    for field in ("stats", "columns"):
        assert "PBP_SELF_FG_PCT" in json.dumps(properties[field])
        assert "never 0" in properties[field]["description"]
