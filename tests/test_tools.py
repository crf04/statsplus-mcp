"""The four tools over an in-process MCP client, against the fixture /api."""

from __future__ import annotations

import json
from urllib.parse import parse_qsl

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
CALLS = {
    "get_slate": {"date": DATE},
    "get_matchup": {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"},
    "get_matchup_game": {"game": "DET @ CHA", "date": DATE},
    "query_game_logs": {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}],
        "date": DATE,
    },
    "get_targets": {"date": DATE},
}


def tool_name(key: str) -> str:
    return "get_matchup" if key.startswith("get_matchup") else key


def text_of(result) -> str:
    return result.content[0].text


# --- every tool -------------------------------------------------------------


@pytest.mark.parametrize("key", list(CALLS))
async def test_every_structured_value_appears_in_the_text(call, key):
    result = await call(tool_name(key), CALLS[key])
    assert not result.is_error, text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize("key", list(CALLS))
async def test_structured_content_only_for_an_apps_client(call, key):
    with_apps = await call(tool_name(key), CALLS[key], apps=True)
    plain = await call(tool_name(key), CALLS[key], apps=False)
    assert with_apps.structured_content is not None
    assert plain.structured_content is None
    assert text_of(plain) == text_of(with_apps)


@pytest.mark.parametrize("key", list(CALLS))
async def test_results_stay_well_under_the_size_limit(call, key):
    result = await call(tool_name(key), CALLS[key])
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS / 10


@pytest.mark.parametrize("key", list(CALLS))
async def test_game_ids_never_reach_the_model(call, key):
    result = await call(tool_name(key), CALLS[key])
    blob = text_of(result) + json.dumps(result.structured_content)
    assert "0022501151" not in blob and "game_id" not in blob
    assert "1630595" not in blob  # canonical player ids stay server-side


async def test_an_invalid_date_is_refused_before_any_call(call, transport):
    result = await call("get_slate", {"date": "April 10"})
    assert result.is_error
    assert transport.requests == []


async def test_backend_errors_come_back_as_tool_errors(call):
    failing = FixtureTransport(
        {
            "/user/targets/resolve": lambda r: httpx.Response(
                401, json={"error": {"code": "invalid_token", "message": "x"}}
            )
        }
    )
    result = await call("get_targets", {}, via=failing)
    assert result.is_error
    assert "invalid_token" in text_of(result)


async def test_tools_are_read_only_and_describe_what_they_cannot_answer(server_for, transport):
    tools = await server_for(transport).list_tools()
    assert {t.name for t in tools} == {"get_slate", "get_matchup", "query_game_logs", "get_targets"}
    for tool in tools:
        assert "Cannot answer" in tool.description
        assert "picks" in tool.description and "probabilities" in tool.description
        assert tool.annotations.read_only_hint is True
        assert "date" in tool.input_schema["properties"]


# --- get_slate --------------------------------------------------------------


async def test_slate_shape_and_parallel_matchups(call, transport):
    result = await call("get_slate", {"date": DATE})
    data = result.structured_content
    assert set(data) >= {"date", "games", "game_count", "top", "excluded_thin", "limits", "score_window"}
    assert data["games"] == [
        {"label": "DET @ CHA", "tip": "Final", "state": "final"},
        {"label": "BOS @ WAS", "tip": "Final", "state": "final"},
    ]
    assert transport.paths().count("/api/games/matchup") == 2
    first = data["top"][0]
    assert set(first) == {"player", "team", "game", "market", "base", "component", "driver", "rank_in_base"}
    assert first == {
        "player": "Cade Cunningham",
        "team": "DET",
        "game": "DET @ CHA",
        "market": "PTS",
        "base": "Play types",
        "component": {"value": 0.12, "label": "+12% vs league (favourable)"},
        # CHA ranks 26th (1 = allows the fewest) on PnR ball handler points: 31 - 26 = 5.
        "driver": {"slice": "PnR ball handler", "opponent_rank": 5, "filter": "Play type: PnR ball handler"},
        "rank_in_base": 1,
    }


async def test_slate_ranks_each_base_on_its_own_and_excludes_thin(call):
    data = (await call("get_slate", {"date": DATE})).structured_content
    top = data["top"]
    # Each Base keeps its own top three, so a player appears once per strong Base.
    by_base: dict[str, list] = {}
    for entry in top:
        by_base.setdefault(entry["base"], []).append(entry)
    assert all(len(entries) <= 3 for entries in by_base.values())
    assert [e["rank_in_base"] for e in by_base["Shot zones"]] == [1, 2, 3]
    cade = {(e["market"], e["base"]) for e in top if e["player"] == "Cade Cunningham"}
    assert {("PTS", "Play types"), ("PTS", "Shot zones"), ("AST", "Assist locations")} <= cade
    # Sorted by component value across Bases.
    values = [e["component"]["value"] for e in top]
    assert values == sorted(values, reverse=True)
    # Ron Holland II's components are all thin: excluded, counted, never listed.
    assert data["excluded_thin"] == 4
    assert all(e["player"] != "Ron Holland II" for e in top)
    assert "Thin components are excluded from the ranking." in data["limits"]
    # Combos are not ranked.
    assert all(e["market"] not in {"PRA", "PA", "PR", "RA", "STKS"} for e in top)


async def test_slate_names_the_nearest_filter_for_a_shot_zone(call):
    top = (await call("get_slate", {"date": DATE})).structured_content["top"]
    zone = next(e for e in top if e["player"] == "Cade Cunningham" and e["base"] == "Shot zones")
    assert zone["driver"] == {
        "slice": "Restricted area",
        "opponent_rank": 6,
        "filter": "Shot type: Less Than 10 ft",
        "shot_zone": "Restricted area",
    }


async def test_slate_reports_a_failed_matchup_as_a_limit(call):
    failing = FixtureTransport(
        {
            "/games/matchup?game_id=0022501152": lambda r: httpx.Response(
                503, json={"error": {"code": "provider_unavailable", "message": "down"}}
            )
        }
    )
    data = (await call("get_slate", {"date": DATE}, via=failing)).structured_content
    assert "Matchup for BOS @ WAS unavailable (provider_unavailable)." in data["limits"]
    assert all(e["game"] == "DET @ CHA" for e in data["top"])


# --- get_matchup --------------------------------------------------------------


async def test_matchup_player_shape(call):
    data = (await call("get_matchup", CALLS["get_matchup"])).structured_content
    assert data["game"] == {"label": "DET @ CHA", "date": DATE}
    assert data["player"] == {"name": "Cade Cunningham", "team": "DET", "opponent": "CHA"}
    assert data["bases"] == ["Shot types", "Shot zones", "Play types", "Assist locations", "Traditional"]
    assert [m["market"] for m in data["markets"]] == ["PTS", "REB", "AST", "3PM", "PRA", "TOV"]
    pts = data["markets"][0]
    assert pts["season"] == {"value": 0.08, "label": "+8% vs league (favourable)", "thin": False}
    assert pts["last15"] is None
    assert pts["components"] == {
        "Shot types": {"value": 0.05, "thin": False},
        "Shot zones": {"value": 0.07, "thin": False},
        "Play types": {"value": 0.12, "thin": False},
        "Assist locations": None,
        "Traditional": None,
    }
    assert pts["drivers"][0] == {
        "filter": "Play type: PnR ball handler",
        "base": "Play types",
        "slice": "PnR ball handler",
        "opponent_rank": 5,
        "vs_league": "+14%",
        "diet_share": "37%",
    }
    assert 1 <= len(pts["drivers"]) <= 2
    tov = next(m for m in data["markets"] if m["market"] == "TOV")
    # A defensive market's one Traditional component is its score (no Blend is sent).
    assert tov["season"]["value"] == 0.04
    assert any("hindsight" in limit for limit in data["limits"])


async def test_matchup_ranks_are_flipped_onto_the_shared_scale(call):
    data = (await call("get_matchup", CALLS["get_matchup"])).structured_content
    matchup = load("matchup-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    raw = {row["key"]: row["season"]["rank"] for rows in cha["defense_sheet"].values() for row in rows}
    reb = next(m for m in data["markets"] if m["market"] == "REB")
    assert reb["drivers"][0]["opponent_rank"] == 31 - raw["OPP_REB"]
    assert data["markets"][0]["drivers"][0]["opponent_rank"] == 31 - raw["PRBallHandler:PTS"]


async def test_last15_only_when_it_disagrees(call):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["PTS"]["last_15"] = {
        "components": {"shot_zones": {"value": -0.03, "thin": True}},
        "blend": {"value": -0.03, "thin": True},
        "missing_inputs": [],
    }
    cade["scores"]["AST"]["last_15"] = {
        "components": {"assist_locations": {"value": 0.02, "thin": False}},
        "blend": {"value": 0.02, "thin": False},
        "missing_inputs": [],
    }
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", CALLS["get_matchup"], via=transport)
    markets = {m["market"]: m for m in result.structured_content["markets"]}
    assert markets["PTS"]["last15"] == {"value": -0.03, "label": "-3% vs league (unfavourable)", "thin": True}
    assert markets["AST"]["last15"] is None  # agrees with Season, so it is left out
    assert "Last 15 disagrees: -3% vs league (unfavourable) [thin sample]" in text_of(result)


async def test_matchup_ambiguous_player_returns_needs_choice(call):
    result = await call("get_matchup", {"game": "BOS @ WAS", "date": DATE, "player": "Jay"})
    assert not result.is_error
    assert result.structured_content["needs_choice"] == [
        {"name": "Jaylen Brown", "team": "BOS"},
        {"name": "Jayson Tatum", "team": "BOS"},
    ]
    assert "markets" not in result.structured_content
    assert "Ask the user" in text_of(result)


async def test_matchup_unknown_game_lists_the_slate(call):
    result = await call("get_matchup", {"game": "LAL @ SAS", "date": DATE})
    assert result.structured_content["game_candidates"] == ["DET @ CHA", "BOS @ WAS"]


async def test_matchup_without_player_shape(call):
    data = (await call("get_matchup", CALLS["get_matchup_game"])).structured_content
    assert [t["team"] for t in data["teams"]] == ["DET", "CHA"]
    det = data["teams"][0]
    assert det["opponent"] == "CHA"
    assert len(det["top_scores"]) == 5
    assert det["top_scores"][0] == {
        "player": "Cade Cunningham",
        "market": "AST",
        "season": {"value": 0.1, "label": "+10% vs league (favourable)", "thin": False},
    }
    assert det["excluded_thin"] == 2
    assert len(det["opponent_softest"]) == 3 and len(det["opponent_toughest"]) == 3
    soft = [s["opponent_rank"] for s in det["opponent_softest"]]
    tough = [s["opponent_rank"] for s in det["opponent_toughest"]]
    assert max(soft) < min(tough)  # softest allow the most, so they sit at the low end of 1-30
    assert set(det["opponent_softest"][0]) >= {"base", "slice", "opponent_rank", "vs_league", "filter"}


# --- query_game_logs -----------------------------------------------------------


def sent_params(transport: FixtureTransport) -> list[tuple[str, str]]:
    request = next(r for r in transport.requests if r.url.path == "/api/games/game_logs")
    return parse_qsl(request.url.query.decode())


async def test_game_logs_shape_and_oldest_first(call):
    data = (await call("query_game_logs", CALLS["query_game_logs"])).structured_content
    assert data["player"] == {"name": "Cade Cunningham", "team": "DET"}
    assert data["markets"] == ["PTS", "REB", "AST"] and data["chart_stat"] == "PTS"
    dates = [g["date"] for g in data["games"]]
    assert dates == sorted(dates)
    assert set(data["games"][0]) == {"date", "opp", "home", "opp_rank", "wl", "MIN", "PTS", "REB", "AST"}
    assert data["games"][0] == {
        "date": "2025-11-21",
        "opp": "WAS",
        "home": False,
        "opp_rank": None,
        "wl": "W",
        "MIN": 38,
        "PTS": 31,
        "REB": 6,
        "AST": 10,
    }
    backend = load("game-logs-cade-cunningham.json")
    # Averages pass through from the backend; nothing is recomputed.
    assert data["averages"] == {
        "games": 11,
        **{k: backend["averages"][0][k] for k in ("MIN", "PTS", "REB", "AST")},
    }
    assert data["season_averages"] == {
        k: backend["season_averages"][0][k] for k in ("MIN", "PTS", "REB", "AST")
    }
    applied = data["applied"]
    assert applied["filters"] == [
        {
            "filter": "Play type: PnR ball handler",
            "ranks": [1, 8],
            "words": "ranked 1–8 of 30 in allowing PnR ball handler (the 8 that allow the most)",
        }
    ]
    assert applied["season"] == "2025-26"
    assert applied["rankings_as_of"] == "2026-09-24"
    assert "CHA" in applied["teams_matched"]


@pytest.mark.parametrize(
    ("ranks", "encoded"), [([1, 8], "8"), ([23, 30], "-8"), ([11, 20], "11,20"), ([1, 30], "30")]
)
async def test_game_logs_encode_ranks_like_the_frontend(call, transport, ranks, encoded):
    arguments = {
        **CALLS["query_game_logs"],
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": ranks}],
    }
    await call("query_game_logs", arguments)
    params = sent_params(transport)
    assert ("teams_against[]", "PRBallHandler") in params
    assert ("rank_filter[]", encoded) in params


async def test_game_logs_send_several_filters_in_order(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [
            {"filter": "Play type: PnR ball handler", "ranks": [1, 8]},
            {"filter": "Shot type: Less Than 10 ft", "ranks": [23, 30]},
        ],
        "last_n": 20,
    }
    await call("query_game_logs", arguments)
    params = sent_params(transport)
    assert [v for k, v in params if k == "teams_against[]"] == ["PRBallHandler", "Less Than 10 ft"]
    assert [v for k, v in params if k == "rank_filter[]"] == ["8", "-8"]
    assert ("game_filter", "20") in params


@pytest.mark.parametrize("ranks", [[8, 1], [0, 5], [1, 31]])
async def test_game_logs_reject_ranks_off_the_scale(call, transport, ranks):
    arguments = {"player": "Cade Cunningham", "vs": [{"filter": "Play type: Cut", "ranks": ranks}]}
    result = await call("query_game_logs", arguments)
    assert result.is_error
    assert "/api/games/game_logs" not in transport.paths()


async def test_game_logs_reject_filters_outside_the_enum(call):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Shot zone: Restricted area", "ranks": [1, 8]}],
    }
    assert (await call("query_game_logs", arguments)).is_error


async def test_date_to_off_claims_no_cutoff(call, transport):
    result = await call("query_game_logs", CALLS["query_game_logs"], send_date_to=False)
    data = result.structured_content
    assert "date_to" not in dict(sent_params(transport))
    assert data["applied"]["through"] is None
    assert data["applied"]["through_words"] == "no cutoff"
    assert any("No cutoff: games after 2026-04-10 are included" in limit for limit in data["limits"])
    assert "through 2026-04-10" not in text_of(result)


async def test_date_to_on_sends_the_inclusive_cutoff(call, transport):
    result = await call("query_game_logs", CALLS["query_game_logs"], send_date_to=True)
    data = result.structured_content
    assert ("date_to", DATE) in sent_params(transport)
    assert data["applied"]["through"] == DATE
    assert data["applied"]["through_words"] == "through 2026-04-10 (inclusive)"
    assert not any("No cutoff" in limit for limit in data["limits"])
    assert any("Season averages cover his whole season" in limit for limit in data["limits"])


async def test_game_logs_without_a_date_send_no_cutoff_or_season(call, transport):
    data = (
        await call("query_game_logs", {"player": "Cade Cunningham"}, send_date_to=True)
    ).structured_content
    params = dict(sent_params(transport))
    assert "date_to" not in params and "season_filter" not in params
    assert data["applied"]["through"] is None
    assert data["applied"]["season"] == "current season"


async def test_game_logs_display_arithmetic_matches_the_web_app(call):
    data = (await call("query_game_logs", CALLS["query_game_logs"])).structured_content
    display = data["display"]
    averages, season = data["averages"], data["season_averages"]
    assert display["per36"]["PTS"] == round(averages["PTS"] / averages["MIN"] * 36, 1)
    assert display["season_per36"]["PTS"] == round(season["PTS"] / season["MIN"] * 36, 1)
    over = sum(g["PTS"] > season["PTS"] for g in data["games"])
    assert display["over_line"] == f"{over}/{len(data['games'])}"
    assert data["line"]["source"] == "season_average"


async def test_game_logs_ambiguous_player_returns_needs_choice(call, transport):
    result = await call("query_game_logs", {"player": "Ball"})
    assert result.structured_content == {
        "needs_choice": [{"name": "LaMelo Ball"}, {"name": "Lonzo Ball"}],
        "reason": "ambiguous",
    }
    assert "/api/games/game_logs" not in transport.paths()


async def test_game_logs_flag_identical_active_names(call):
    duplicate = FixtureTransport(
        {"/players": lambda r: httpx.Response(200, json=["Jalen Williams", "Jalen Williams"])}
    )
    result = await call("query_game_logs", {"player": "Jalen Williams"}, via=duplicate)
    assert result.structured_content["reason"] in {"identical_names"}
    assert "/api/games/game_logs" not in duplicate.paths()


# --- get_targets ------------------------------------------------------------------


async def test_targets_shape(call):
    data = (await call("get_targets", {"date": DATE})).structured_content
    assert data["date"] == DATE and data["live_count"] == 1
    live, idle = data["targets"]
    assert live["status"] == "live" and live["game"]["label"] == "DET @ CHA"
    assert live["qualifiers"] == [{"base": "Play types", "slice": "PnR ball handler", "rule": "≥ 30%"}]
    assert live["fits"] == [
        {
            "name": "Cade Cunningham",
            "team": "DET",
            "thin": False,
            "posted_markets": [],
            "shares": [{"slice": "PnR ball handler", "share": "37%", "league_average": "32%"}],
        }
    ]
    pts = next(m for m in live["context"][0]["metrics"] if m["metric"] == "PRBallHandler PTS")
    assert pts["opponent_rank"] == 5  # flipped from the Matchup's 26
    assert idle["status"] == "idle" and idle["game"] is None and idle["fits"] == []
