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
# Resolve's fresh Targets block merged with the CHA Backtest's stale reads (see the as-of test below).
FOOTER = [
    "Data as of the 2026-09-23 per-36 rates, play-type Diets, shot-zone Diets, shot-type Diets, assist-location "
    "Diets, team defense and assist-location defense, the 2026-09-22 play-type defense, shot-zone defense and "
    "shot-type defense, and the 2026-09-09 game logs. Sources outside Publications: schedule retrieved 4 hours "
    "ago, player pool retrieved 2 hours ago, injuries retrieved 1 hour ago.",
    "Stale: game logs (15 days old), play-type Diets (9 days old). State this once, in a closing line of any "
    "answer that uses them.",
]


def text_of(result) -> str:
    return result.content[0].text


def _error(status: int, code: str, message: str):
    return lambda request: httpx.Response(status, json={"error": {"code": code, "message": message}})


async def test_each_target_carries_its_backtest_in_the_web_apps_figures(call, transport):
    await call("get_targets", {"date": DATE})
    # The batch read once; the single read only for the Target the batch reported uncached.
    assert transport.paths() == [
        "/api/games/seasons",
        "/api/user/targets/resolve",
        "/api/teams/CHA/season-minutes",
        "/api/user/targets/backtests",
        "/api/user/targets/8/backtest",
    ]
    result = await call("get_targets", {"date": DATE, "opponent": "CHA"})
    idle = await call("get_targets", {"date": DATE, "opponent": "MIA"})
    (cha,), (mia,) = result.structured_content["targets"], idle.structured_content["targets"]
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
                "change": "per-36",
                "baseline": "his own season PTS per 36 minutes, weighted by minutes",
                "mean_difference": "+6.5",
                "relative_difference": "+26.5%",
                "hit_rate": "87%",
            },
            {
                "column": "TS%",
                "change": "percentage-point",
                "baseline": "his own season TS%, weighted by true shooting attempts",
                "mean_difference": "+2.1",
                "relative_difference": "+3.5%",
                "hit_rate": "47%",
            },
        ],
    }
    # No stat preferences: the backend's default columns, graded by the first.
    assert mia["backtest"]["columns"] == ["PTS", "FGA", "PTS/36", "FGA/36"]
    assert mia["backtest"]["graded_by"] == "PTS"
    assert mia["backtest"]["summary"] == [
        {
            "column": "PTS",
            "change": "raw",
            "baseline": "his own season PTS a game",
            "mean_difference": "-2.4",
            "relative_difference": "-18.8%",
            "hit_rate": "33%",
        },
        {
            "column": "FGA",
            "change": "raw",
            "baseline": "his own season FGA a game",
            "mean_difference": "-0.6",
            "relative_difference": "-6.6%",
            "hit_rate": "42%",
        },
        {
            "column": "PTS/36",
            "change": "per-36",
            "baseline": "his own season PTS per 36 minutes, weighted by minutes",
            "mean_difference": "-2.3",
            "relative_difference": "-13.5%",
            "hit_rate": "50%",
        },
        {
            "column": "FGA/36",
            "change": "per-36",
            "baseline": "his own season FGA per 36 minutes, weighted by minutes",
            "mean_difference": "-0.1",
            "relative_difference": "-0.9%",
            "hit_rate": "67%",
        },
    ]
    text = text_of(result)
    assert (
        "2025-26 Backtest (season reason: default): 15 player-games; CHA games played 82, kept 29; graded by "
        f"PTS/36; proxy: {PROXY}"
    ) in text
    # Each column names its change and baseline (crf04/statsplus#464).
    assert (
        "  Backtest PTS/36 per-36 change +6.5 vs his own season PTS per 36 minutes, weighted by minutes (+26.5% vs "
        "that baseline; hit rate 87%)."
    ) in text.splitlines()
    assert (
        "  Backtest PTS raw change -2.4 vs his own season PTS a game (-18.8% vs that baseline; hit rate 33%)."
    ) in text_of(idle).splitlines()
    assert missing_from_text(result.structured_content, text) == []
    assert missing_from_text(idle.structured_content, text_of(idle)) == []
    # Fits, conditions and context are unchanged by the Backtest.
    assert cha["fits"][0]["name"] == "Cade Cunningham" and cha["context"] and mia["fits"] == []


async def test_the_backtest_figures_are_the_web_apps_not_the_backends_unweighted_means(call):
    # The MIA body's backend summary is the unweighted per-game mean; the web weights PTS/36 by minutes.
    assert load("targets-backtest-8.json")["summary"]["columns"]["PTS/36"]["mean_difference"] == -2.552675
    result = await call("get_targets", {"date": DATE, "opponent": "MIA"})
    mia = result.structured_content["targets"][0]["backtest"]["summary"]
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
    assert "live, DET @ CHA (final). Backtest unavailable: Failed to backtest the target." in text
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
    full = text_of(await call("get_targets", {"date": DATE, "opponent": "CHA"}))
    assert "drawn on the card" in full and "query_game_logs" in full


async def test_a_client_without_apps_gets_no_record(call):
    result = await call("get_targets", {"date": DATE}, apps=False)
    assert result.structured_content is None
    assert not result.meta or "courtai/record" not in result.meta


def _read(like: str, **changes) -> dict:
    """A Publication read shaped like the fresh Targets block's read of `like`, with `changes`."""

    base = next(r for r in load("provenance-fresh.json")["targets"]["generation"] if r["stream_key"] == like)
    return {**base, **changes}


async def test_the_as_of_footer_covers_every_backtest_read(call):
    # Resolve is fresh. The CHA Backtest read its own game-log Publication, stale since 2026-09-09, and
    # the same play-type Diet Publication Resolve read, but its read was stale: the least fresh read wins.
    batch = target_backtests()
    batch["backtests"][0]["backtest"]["provenance"] = {
        "generation": [
            _read(
                "player_per36",
                stream_key="player_game_logs",
                publication_id="pub-game-logs-0909",
                payload_checksum="sha256-player_game_logs-0909",
                coverage_cutoff="2026-09-09T09:00:00+00:00",
                freshness="stale",
                age_seconds=15 * 86400 + 25200,
            ),
            _read("synergy_play_types", freshness="stale", age_seconds=9 * 86400),
        ],
        "sources": {},
    }
    transport = FixtureTransport(
        {"/user/targets/backtests": lambda request: httpx.Response(200, json=batch)}, provenance="fresh"
    )
    fresh_only = await call("get_targets", {"date": DATE}, via=FixtureTransport(provenance="fresh"))
    result = await call("get_targets", {"date": DATE}, via=transport)

    assert not any(line.startswith("Stale:") for line in fresh_only.structured_content["data_as_of"])
    footer = result.structured_content["data_as_of"]
    assert footer == FOOTER
    assert text_of(result).splitlines()[-len(footer) :] == footer
    # The structured `provenance` stays Resolve's block exactly as received.
    assert result.structured_content["provenance"] == fresh_only.structured_content["provenance"]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_legacy_games_without_box_lines_still_state_hit_rate_and_usage(call):
    # A /36 column needs each game's box line; without one the aggregate uses no game, but each game's
    # margin (the backend's `stats` against the season totals) still has a hit rate.
    body = load("targets-backtest-8.json")
    for player in body["players"]:
        for game in player["games"]:
            del game["line"]
    transport = FixtureTransport({"/user/targets/8/backtest": lambda request: httpx.Response(200, json=body)})
    result = await call("get_targets", {"date": DATE, "opponent": "MIA"}, via=transport)

    mia = result.structured_content["targets"][0]["backtest"]["summary"]
    per36 = next(c for c in mia if c["column"] == "PTS/36")
    assert per36["mean_difference"] is None and per36["hit_rate"] is not None
    assert (
        "  Backtest PTS/36 per-36 change: no games to compare with his own season PTS per 36 minutes, weighted by "
        f"minutes (hit rate {per36['hit_rate']})."
    ) in text_of(result).splitlines()
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- Position and season-average Qualifiers (crf04/statsplus#351) -----------------------------------

POSITION_QUALIFIERS = [
    {"base": "position", "groups": ["Big", "Wing"]},
    {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": 0.3},
]


def position_transport(without_position: int | None = 3) -> FixtureTransport:
    """The CHA Target saved with a Position and an Average Qualifier, as the backend resolves it: its fit
    carries `position` and no Diet shares, and its Backtest summary the no-Position count."""

    resolve = load("targets-resolve-2026-04-10.json")
    target = resolve["targets"][0]
    target["target"]["qualifiers"] = POSITION_QUALIFIERS
    target["target"]["title"] = "Wing/Big · 3PA avg ≥ 0.3 vs CHA"
    # The backend sends one shares entry per Qualifier; a Position or Average entry is all nulls.
    nulls = [
        {"base": base, "slice_key": None, "share": None, "league_average_share": None}
        for base in ("position", "season_average")
    ]
    target["players"] = [
        {**target["players"][0], "name": "Jalen Duren", "shares": nulls, "position": "Big"},
        {**target["players"][0], "name": "Ausar Thompson", "shares": nulls, "position": "Wing", "thin": True},
    ]
    batch = target_backtests()
    for player in batch["backtests"][0]["backtest"]["players"]:
        player["position"] = "Big"
    if without_position is not None:
        batch["backtests"][0]["backtest"]["summary"]["players_without_position"] = without_position
    return FixtureTransport(
        {
            "/user/targets/resolve": lambda request: httpx.Response(200, json=resolve),
            "/user/targets/backtests": lambda request: httpx.Response(200, json=batch),
        }
    )


async def test_saved_targets_with_position_and_average_qualifiers_read_in_words_with_each_fits_position(
    call,
):
    result = await call("get_targets", {"date": DATE, "opponent": "CHA"}, via=position_transport())

    cha = result.structured_content["targets"][0]
    assert cha["qualifiers"] == [
        {"base": "Position", "slice": "Position", "rule": "Wing/Big"},
        {"base": "Season average", "slice": "3PA", "rule": "≥ 0.3"},
    ]
    assert [(f["name"], f["position"], f["shares"]) for f in cha["fits"]] == [
        ("Jalen Duren", "Big", []),
        ("Ausar Thompson", "Wing", []),
    ]
    lines = text_of(result).splitlines()
    # Groups read in Guard, Wing, Big order whatever order the Target stored them in.
    assert (
        "Target 'Wing/Big · 3PA avg ≥ 0.3 vs CHA' (https://courtai.app/targets/7; opponent CHA; Qualifiers: Position Wing/Big; "
        "Season average 3PA ≥ 0.3), note: Leaks PnR;"
    ) in lines[1]
    assert "  Fit: Jalen Duren (DET, Big): no line in CourtAI's books." in lines
    assert "  Fit: Ausar Thompson (DET, Wing) [low confidence]: no line in CourtAI's books." in lines
    assert "None" not in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_saved_targets_backtest_states_the_players_left_out_for_no_position(call):
    result = await call("get_targets", {"date": DATE, "opponent": "CHA"}, via=position_transport())

    cha = result.structured_content["targets"][0]
    assert cha["backtest"]["players_without_position"] == 3
    assert (
        "2025-26 Backtest (season reason: default): 15 player-games (3 players were left out because "
        "NBA.com lists no Position for them); CHA games played 82, kept 29;"
    ) in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_backtest_without_the_count_states_no_position_limit(call):
    result = await call(
        "get_targets", {"date": DATE, "opponent": "CHA"}, via=position_transport(without_position=None)
    )

    assert "players_without_position" not in result.structured_content["targets"][0]["backtest"]
    assert "NBA.com lists no Position" not in text_of(result)


async def test_a_small_average_threshold_is_shown_at_its_own_precision_in_saved_targets(call):
    via = position_transport()
    resolve = load("targets-resolve-2026-04-10.json")
    resolve["targets"][0]["target"]["qualifiers"] = [{**POSITION_QUALIFIERS[1], "threshold": 0.004}]
    via.overrides["/user/targets/resolve"] = lambda request: httpx.Response(200, json=resolve)

    result = await call("get_targets", {"date": DATE, "opponent": "CHA"}, via=via)

    assert result.structured_content["targets"][0]["qualifiers"] == [
        {"base": "Season average", "slice": "3PA", "rule": "≥ 0.004"}
    ]
    assert "Qualifiers: Season average 3PA ≥ 0.004)" in text_of(result)
