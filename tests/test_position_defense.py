"""One stat against each position, ranked by the backend's minutes-adjusted comparison."""

import httpx
import pytest

from fixture_api import FixtureTransport, load, text_of
from test_default_season import IN_OCTOBER, offering

pytestmark = pytest.mark.anyio
PATH = "/teams/position-defense"


async def test_one_historical_read_preserves_the_four_adjusted_league_rankings(call, transport):
    result = await call("get_position_defense", {"stat": "REB", "season": "2025-26"})
    assert not result.is_error, text_of(result)
    assert [(r.method, dict(r.url.params)) for r in transport.requests if r.url.path == "/api" + PATH] == [
        ("GET", {"stat": "REB", "season": "2025-26"})
    ]
    data = result.structured_content
    assert (data["season"], data["stat"], data["as_of"]) == ("2025-26", "REB", "2026-04-12")
    assert [(row["position"], len(row["teams"])) for row in data["rows"]] == [
        ("Guard", 30),
        ("Wing", 30),
        ("Big", 30),
        ("All", 30),
    ]
    assert data["rows"][2]["teams"][0] == {
        "team": "WAS",
        "rank": 30,
        "games": 82,
        "allowed_per_game": 14.29,
        "vs_expected": "+16.08%",
    }
    text = text_of(result)
    assert "WAS rank 30, +16.08% vs expected, 14.29 per game (82 games)" in text
    assert "Rank 30 is the highest % vs expected, rank 1 the lowest." in text
    assert "100 minutes" in text
    assert "other opponents" in text
    assert "stale" in text.lower()


async def test_tied_ranks_null_expectations_and_zero_are_distinct(call):
    body = load("position-defense-reb.json")
    body["rows"][0]["teams"] = [
        {"tricode": "DEN", "rank": 29, "games": 2, "allowed_per_game": 2, "vs_expected": 0},
        {"tricode": "OKC", "rank": 29, "games": 1, "allowed_per_game": 4, "vs_expected": 0},
        {"tricode": "DAL", "rank": None, "games": 1, "allowed_per_game": 0, "vs_expected": None},
        {"tricode": "SAS", "rank": None, "games": 0, "allowed_per_game": None, "vs_expected": None},
    ]
    via = FixtureTransport({PATH: lambda _: httpx.Response(200, json=body)})
    result = await call("get_position_defense", {"stat": "REB"}, via=via)
    teams = result.structured_content["rows"][0]["teams"]
    assert [(t["team"], t["rank"], t["vs_expected"], t["allowed_per_game"]) for t in teams] == [
        ("DEN", 29, "+0.00%", 2),
        ("OKC", 29, "+0.00%", 4),
        ("DAL", None, None, 0),
        ("SAS", None, None, None),
    ]
    assert "DAL unranked, n/a vs expected, 0 per game (1 game)" in text_of(result)
    assert "SAS unranked, n/a vs expected, n/a per game (0 games)" in text_of(result)


async def test_no_labels_reports_the_reason_and_no_ranks(call):
    body = {
        "season": "2025-26",
        "split": "group",
        "status": "unavailable",
        "reason": "labels_incomplete",
        "rows": [],
        "as_of": None,
    }
    via = FixtureTransport({PATH: lambda _: httpx.Response(200, json=body)})
    result = await call("get_position_defense", {"stat": "FG3A"}, via=via)
    assert [dict(r.url.params) for r in via.requests if r.url.path == "/api" + PATH] == [{"stat": "3PA"}]
    assert not result.is_error
    data = result.structured_content
    assert (data["stat"], data["status"], data["reason"]) == ("3PA", "unavailable", "labels_incomplete")
    assert not data.get("rows")
    assert "labels_incomplete" in text_of(result)


@pytest.mark.parametrize("selection", [{}, {"season": "2026-27"}], ids=["default", "named"])
async def test_a_refused_season_does_not_fall_back_to_another(call, selection):
    error = {"error": {"code": "invalid_input", "message": "Season is unavailable."}}
    via = offering(FixtureTransport({PATH: lambda _: httpx.Response(400, json=error)}))
    result = await call("get_position_defense", {"stat": "PTS", **selection}, via=via, **IN_OCTOBER)
    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (400 invalid_input): Season is unavailable."
    assert [dict(r.url.params) for r in via.requests if r.url.path == "/api" + PATH] == [
        {"stat": "PTS", "season": "2026-27"}
    ]


@pytest.mark.parametrize("args", [{}, {"stat": "PF"}])
async def test_requires_one_supported_stat(call, transport, args):
    result = await call("get_position_defense", args)
    assert result.is_error
    assert not any(r.url.path == "/api" + PATH for r in transport.requests)
