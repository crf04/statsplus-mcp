"""get_targets' per-Target Backtests (crf04/statsplus#154): the batch read, the single read for each
`uncached` Target, failure isolation, the web app's figures and the card-only per-game record.

Expected figures are literal. Where the comment does not derive them by hand, they come from running
the prototype's JavaScript port of statsplus-frontend `statValues.js` / `TargetRecord.js`
(`prototype/targets-card/index.html` on branch `prototype/targets-card`: `recordGames`, `aggregate`
and the strip's hit rate) on the same fixture body, never from the code under test.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from fixture_api import FixtureTransport, load, make_api, target_backtests
from parity import missing_from_text
from statsplus_mcp.tools import targets

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
PROXY = load("targets-backtest-7.json")["proxy"]


def text_of(result) -> str:
    return result.content[0].text


def _error(status: int, code: str, message: str):
    return lambda request: httpx.Response(status, json={"error": {"code": code, "message": message}})


async def test_each_target_carries_its_backtest_in_the_web_apps_figures(call, transport):
    result = await call("get_targets", {"date": DATE})
    cha, mia = result.structured_content["targets"]

    # The batch read once; the single read only for the Target the batch reported uncached.
    assert transport.paths() == [
        "/api/user/targets/resolve",
        "/api/teams/CHA/season-minutes",
        "/api/user/targets/backtests",
        "/api/user/targets/8/backtest",
    ]
    # The CHA Target's own stat preferences (PTS/36, TS%), not the backend's default columns.
    assert cha["backtest"] == {
        "season": "2025-26",
        "season_reason": "default",
        "games_considered": {"played": 82, "kept": 29},
        "proxy": PROXY,
        "columns": ["PTS/36", "TS%"],
        "graded_by": "PTS/36",
        "player_games": 15,
        "summary": [
            {
                "column": "PTS/36",
                "mean_difference": "+6.5",
                "relative_difference": "+26.5%",
                "hit_rate": "87%",
                "used": None,
            },
            {
                "column": "TS%",
                "mean_difference": "+2.1",
                "relative_difference": "+3.5%",
                "hit_rate": "47%",
                "used": None,
            },
        ],
    }
    # No stat preferences: the backend's default columns, graded by the first.
    assert mia["backtest"]["columns"] == ["PTS", "FGA", "PTS/36", "FGA/36"]
    assert mia["backtest"]["graded_by"] == "PTS"
    assert mia["backtest"]["summary"] == [
        {
            "column": "PTS",
            "mean_difference": "-2.4",
            "relative_difference": "-18.8%",
            "hit_rate": "33%",
            "used": None,
        },
        {
            "column": "FGA",
            "mean_difference": "-0.6",
            "relative_difference": "-6.6%",
            "hit_rate": "42%",
            "used": None,
        },
        {
            "column": "PTS/36",
            "mean_difference": "-2.3",
            "relative_difference": "-13.5%",
            "hit_rate": "50%",
            "used": None,
        },
        {
            "column": "FGA/36",
            "mean_difference": "-0.1",
            "relative_difference": "-0.9%",
            "hit_rate": "67%",
            "used": None,
        },
    ]
    text = text_of(result)
    assert (
        "2025-26 Backtest (season reason: default): 15 player-games; CHA games played 82, kept 29; graded by "
        f"PTS/36; proxy: {PROXY}"
    ) in text
    assert "  Backtest PTS/36 +6.5 vs own average (+26.5% vs baseline; hit rate 87%)." in text.splitlines()
    assert "  Backtest PTS -2.4 vs own average (-18.8% vs baseline; hit rate 33%)." in text.splitlines()
    assert missing_from_text(result.structured_content, text) == []
    # Fits, conditions and context are unchanged by the Backtest.
    assert cha["fits"][0]["name"] == "Cade Cunningham" and cha["context"] and mia["fits"] == []


async def test_the_backtest_figures_are_the_web_apps_not_the_backends_unweighted_means(call):
    # The MIA body's backend summary is the unweighted per-game mean; the web weights PTS/36 by minutes.
    assert load("targets-backtest-8.json")["summary"]["columns"]["PTS/36"]["mean_difference"] == -2.552675
    result = await call("get_targets", {"date": DATE})
    mia = result.structured_content["targets"][1]["backtest"]["summary"]
    assert next(c for c in mia if c["column"] == "PTS/36")["mean_difference"] == "-2.3"


async def test_every_uncached_target_is_read_alone_at_most_four_at_a_time():
    body = load("targets-resolve-2026-04-10.json")
    cha = body["targets"][0]
    body["targets"] = [
        {**cha, "target": {**cha["target"], "id": 100 + n, "title": f"CHA {n}"}} for n in range(9)
    ]
    single = load("targets-backtest-7.json")
    in_flight, peak, served = 0, 0, []

    class Counting(FixtureTransport):
        async def _handle(self, request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, peak
            if not request.url.path.endswith("/backtest"):
                return await super()._handle(request)
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            served.append(request.url.path)
            self.requests.append(request)
            return httpx.Response(200, json=single)

    transport = Counting(
        {
            "/user/targets/resolve": lambda request: httpx.Response(200, json=body),
            "/user/targets/backtests": lambda request: httpx.Response(
                200,
                json={
                    **target_backtests((), ()),
                    "backtests": [{"target_id": 100 + n, "status": "uncached"} for n in range(9)],
                },
            ),
        }
    )
    output = await targets.run(make_api(transport), DATE)

    assert peak == 4
    assert sorted(served) == sorted(f"/api/user/targets/{100 + n}/backtest" for n in range(9))
    assert all(t["backtest"]["player_games"] == 15 for t in output.data["targets"])


async def test_a_backend_without_the_batch_route_reads_every_target_alone(call):
    transport = FixtureTransport(
        {
            "/user/targets/backtests": _error(404, "resource_not_found", "Not found."),
            "/user/targets/7/backtest": lambda request: httpx.Response(
                200, json=load("targets-backtest-7.json")
            ),
        }
    )
    result = await call("get_targets", {"date": DATE}, via=transport)

    assert sorted(p for p in transport.paths() if "backtest" in p) == [
        "/api/user/targets/7/backtest",
        "/api/user/targets/8/backtest",
        "/api/user/targets/backtests",
    ]
    cha, mia = result.structured_content["targets"]
    assert cha["backtest"]["player_games"] == 15 and mia["backtest"]["player_games"] == 12


async def test_a_failed_backtest_blanks_only_its_own_target(call):
    batch = target_backtests()
    batch["backtests"][0] = {
        "target_id": 7,
        "status": "error",
        "error": {"code": "operation_failed", "message": "Failed to backtest the target."},
    }
    transport = FixtureTransport({"/user/targets/backtests": lambda request: httpx.Response(200, json=batch)})
    result = await call("get_targets", {"date": DATE}, via=transport)

    assert not result.is_error
    cha, mia = result.structured_content["targets"]
    assert cha["backtest"] == {"unavailable": "Failed to backtest the target."}
    assert mia["backtest"]["player_games"] == 12
    # An `error` item is never re-read through the single route.
    assert "/api/user/targets/7/backtest" not in transport.paths()
    text = text_of(result)
    assert "evidence available. Backtest unavailable: Failed to backtest the target." in text
    assert missing_from_text(result.structured_content, text) == []
    # The card's record list keeps each Target's place: none for the unavailable one.
    record = result.meta["courtai/record"]
    assert record[0] is None and len(record[1]["games"]) == 12


async def test_a_failing_single_read_says_the_backends_message(call):
    transport = FixtureTransport(
        {"/user/targets/8/backtest": _error(503, "season_unavailable", "The 2025-26 season is unavailable.")}
    )
    result = await call("get_targets", {"date": DATE}, via=transport)

    cha, mia = result.structured_content["targets"]
    assert mia["backtest"] == {"unavailable": "The 2025-26 season is unavailable."}
    assert cha["backtest"]["player_games"] == 15


async def test_the_per_game_record_is_card_only(call):
    result = await call("get_targets", {"date": DATE})
    record = result.meta["courtai/record"]

    cha = record[0]
    assert cha["columns"] == ["PTS/36", "TS%"]
    # Oldest first: Cade Cunningham's Jan 17 game.
    first = cha["games"][0]
    assert first["date"] == "2026-01-17"
    assert cha["players"][first["player"]]["name"] == "Cade Cunningham"
    assert [g["date"] for g in cha["games"]] == sorted(g["date"] for g in cha["games"])
    assert len(cha["games"]) == 15 and len(record[1]["games"]) == 12
    # Never in the text or the structured content, and never an id.
    blob = text_of(result) + json.dumps(result.structured_content)
    for value in ("2026-01-17", "margins", "courtai/record"):
        assert value not in blob
    ids = [
        str(value)
        for name in ("targets-backtest-7.json", "targets-backtest-8.json")
        for player in load(name)["players"]
        for value in (player["canonical_id"], player["team_id"], *(g["game_id"] for g in player["games"]))
    ]
    assert not [i for i in ids if i in json.dumps(result.meta)]
    assert "drawn on the card" in text_of(result) and "query_game_logs" in text_of(result)


async def test_a_client_without_apps_gets_no_record(call):
    result = await call("get_targets", {"date": DATE}, apps=False)
    assert result.structured_content is None
    assert not result.meta or "courtai/record" not in result.meta
