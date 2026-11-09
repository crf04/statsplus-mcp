"""backtest_draft_target over an in-process MCP client, against the fixture /api (crf04/statsplus-mcp#10)."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from test_default_season import failing_seasons

pytestmark = pytest.mark.anyio

CORNER_3 = {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
DRAFT = {
    "opponent": "OKC",
    "qualifiers": [CORNER_3],
    "defender": {"name": "Chet Holmgren", "comparator": "under", "minutes": 20},
}


def text_of(result) -> str:
    return result.content[0].text


def _preview_with(**changes) -> FixtureTransport:
    body = {**load("targets-preview-okc.json"), **changes}
    return FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})


async def test_a_draft_with_one_qualifier_and_a_defender_reads_as_its_backtest(call, transport):
    result = await call("backtest_draft_target", DRAFT)

    assert not result.is_error
    assert text_of(result).splitlines() == [
        "2025-26 Backtest of the Draft Target 'OKC vs Corner 3 ≥ 40%' (opponent OKC; Qualifiers: Shot zones "
        "Corner 3 ≥ 40% (league average 20%); Conditions: OKC games where Chet Holmgren played under 20 minutes). "
        "Nothing was saved.",
        "2025-26 default season record: 2 players fit, over 3 games against OKC; OKC games: played 12, kept 3 "
        "by the Conditions.",
        # The web app's figures (crf04/statsplus#154). PTS by hand: LeBron 30 and 22 against 1500 / 60 = 25,
        # Bane 16 against 900 / 50 = 18: (+5 - 3 - 2) / 3 = 0.0, 0 over 68 expected = 0%, 1 of 3 above = 33%.
        # 3PA/36 by hand: (8 + 5 + 9) attempts against 360 / 2040 x 68 + 330 / 1600 x 30 = 18.19 expected over
        # 98 minutes: +3.81 / 98 x 36 = +1.4 (the backend's unweighted per-game mean says +1.5), +21% of 18.19.
        # Each column names its change and the baseline it is measured against (crf04/statsplus#464).
        "2025-26 summary (graded by PTS; columns PTS, PTS/36, 3PA, 3PA/36; hit rate = the share of player-games "
        "above his own season average): PTS raw change 0.0 vs his own season PTS a game (0% vs that baseline; "
        "hit rate 33%); PTS/36 per-36 change +0.4 vs his own season PTS per 36 minutes, weighted by minutes "
        "(+1.7% vs that baseline; hit rate 33%); 3PA raw change +1.1 vs his own season 3PA a game (+18.3% vs "
        "that baseline; hit rate 67%); 3PA/36 per-36 change +1.4 vs his own season 3PA per 36 minutes, weighted "
        "by minutes (+21% vs that baseline; hit rate 67%).",
        # Minutes by hand: LeBron 34 + 34 = 68 against 2040 / 60 = 34.0 a game; Bane 30 against 1600 / 50 = 32.0.
        "  LeBron James (LAL): 2 games, 68.0 minutes (34.0 a game; season 34.0 a game) vs OKC in 2025-26; "
        "Corner 3 42% (league 20%); change vs his own 2025-26 season: PTS raw +1.0, PTS/36 per-36 +1.1, 3PA raw "
        "+0.5, 3PA/36 per-36 +0.5.",
        "  Desmond Bane (MEM): 1 game, 30.0 minutes (30.0 a game; season 32.0 a game) vs OKC in 2025-26; "
        "Corner 3 40% (league 20%); change vs his own 2025-26 season: PTS raw -2.0, PTS/36 per-36 -1.1, 3PA raw "
        "+2.4, 3PA/36 per-36 +3.4.",
        "Today: OKC plays in LAL @ OKC (scheduled, 7:30 PM ET); 1 opposing player fitting every Qualifier.",
        "Proxy: Outcomes are box-score proxies for the Qualifier slices, not slice-level results. Base columns are "
        "whole-game box-score stats, and /36 columns are derived from minutes. A Corner 3 Qualifier therefore "
        "reads as points and three-point attempts rather than as corner threes.",
        "The per-game record (each player-game's value and margin) is drawn on the card, not listed here: use "
        "query_game_logs for a player's game rows.",
        "Limit: Players fit on their season Diet shares; players whose Diet is thin are left out, as in the Lab.",
    ]
    # The defender name became the opponent's canonical id, and the write-free preview is the only POST.
    assert [(r.method, r.url.path) for r in transport.requests] == [
        ("GET", "/api/games/seasons"),
        ("GET", "/api/teams/OKC/season-minutes"),
        ("POST", "/api/user/targets/preview"),
    ]
    assert transport.preview_bodies() == [
        {
            "opponent": "OKC",
            "qualifiers": [CORNER_3],
            "conditions": {
                "from": None,
                "to": None,
                "player_minutes": None,
                "defender": {"player_id": 1631096, "comparator": "under", "minutes": 20},
            },
            # The defender was resolved in the roster's season, so the Backtest reads that season.
            "season": "2025-26",
        }
    ]
    blob = text_of(result) + json.dumps(result.structured_content)
    for player_id in ("1631096", "2544", "1628991", "0022500584"):
        assert player_id not in blob


async def test_a_draft_without_conditions_sends_none_and_reads_no_roster(call, transport):
    result = await call("backtest_draft_target", {"opponent": "Thunder", "qualifiers": [CORNER_3]})

    assert not result.is_error
    assert transport.preview_bodies() == [{"opponent": "OKC", "qualifiers": [CORNER_3], "season": "2025-26"}]
    assert transport.paths() == ["/api/games/seasons", "/api/user/targets/preview"]


async def test_date_and_player_minute_conditions_pass_through_and_read_in_words(call, transport):
    arguments = {**DRAFT, "from_date": "2026-01-01", "to_date": "2026-03-31", "player_minutes": 10}
    body = load("targets-preview-okc.json")
    body["target"]["conditions"].update({"from": "2026-01-01", "to": "2026-03-31", "player_minutes": 10})
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", arguments, via=via)

    assert via.preview_bodies()[0]["conditions"] == {
        "from": "2026-01-01",
        "to": "2026-03-31",
        "player_minutes": 10,
        "defender": {"player_id": 1631096, "comparator": "under", "minutes": 20},
    }
    assert result.structured_content["draft"]["conditions"] == [
        "OKC games from 2026-01-01 to 2026-03-31",
        "OKC games where Chet Holmgren played under 20 minutes",
        "only appearances of more than 10 minutes",
    ]
    assert (
        "Conditions: OKC games from 2026-01-01 to 2026-03-31; OKC games where Chet Holmgren played under 20 "
        "minutes; only appearances of more than 10 minutes). Nothing was saved."
    ) in text_of(result).splitlines()[0]


@pytest.mark.parametrize(
    "qualifier",
    [
        {**CORNER_3, "slice_key": "Transition"},  # a play type under shot_zones
        {**CORNER_3, "slice_key": "Misc"},  # published but never a Qualifier
        {**CORNER_3, "base": "traditional", "slice_key": "OPP_REB"},
        {**CORNER_3, "threshold": 40},
    ],
)
async def test_a_bad_qualifier_is_refused_by_the_input_schema(call, transport, qualifier):
    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": [qualifier]})

    assert result.is_error
    assert transport.requests == []


async def test_the_input_schema_enumerates_each_bases_slices(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}
    defs = tools["backtest_draft_target"].input_schema["$defs"]
    slices = {
        definition["properties"]["base"]["const"]: definition["properties"]["slice_key"]["enum"]
        for definition in defs.values()
        if "slice_key" in definition.get("properties", {})
    }
    # statsplus-backend PLAYER_DIET_QUALIFIER_SLICES, Misc excluded: 23 slices.
    assert slices == {
        "shot_zones": [
            "Restricted Area",
            "In The Paint (Non-RA)",
            "Mid-Range",
            "Corner 3",
            "Above the Break 3",
        ],
        "play_types": [
            "Transition",
            "Isolation",
            "PRBallHandler",
            "PRRollMan",
            "OffRebound",
            "Spotup",
            "Cut",
            "Handoff",
            "OffScreen",
            "Postup",
        ],
        "shot_types": ["Catch and Shoot", "Pullups", "Less Than 10 ft"],
        "assist_locations": [
            "Arc3Assists",
            "Corner3Assists",
            "AtRimAssists",
            "ShortMidRangeAssists",
            "LongMidRangeAssists",
        ],
    }


async def test_an_ambiguous_defender_returns_needs_choice_and_backtests_nothing(call, transport):
    result = await call(
        "backtest_draft_target", {**DRAFT, "defender": {**DRAFT["defender"], "name": "Williams"}}
    )

    assert not result.is_error
    assert result.structured_content == {
        "needs_choice": [
            {"name": "Jalen Williams", "team": "OKC"},
            {"name": "Jaylin Williams", "team": "OKC"},
        ],
        "reason": "ambiguous",
    }
    assert text_of(result).startswith('"Williams" matches 2 players. Ask the user which one they mean')
    assert transport.preview_bodies() == []


async def test_a_defender_named_with_his_team_resolves(call, transport):
    result = await call(
        "backtest_draft_target", {**DRAFT, "defender": {**DRAFT["defender"], "name": "Chet Holmgren (OKC)"}}
    )

    assert not result.is_error
    assert transport.preview_bodies()[0]["conditions"]["defender"]["player_id"] == 1631096


async def test_a_defender_without_logs_for_the_opponent_is_a_limit(call, transport):
    result = await call(
        "backtest_draft_target", {**DRAFT, "defender": {**DRAFT["defender"], "name": "Chet Holmgrem"}}
    )
    assert result.structured_content["defender_not_found"] == "Chet Holmgrem"
    stranger = await call(
        "backtest_draft_target", {**DRAFT, "defender": {**DRAFT["defender"], "name": "Ja Morant"}}
    )

    assert text_of(result).splitlines() == [
        "Limit: Chet Holmgrem has no Regular Season game logs for OKC in 2025-26, so a defender Condition on him "
        "cannot be applied; nothing was backtested.",
        "OKC players with close names in 2025-26: Chet Holmgren.",
    ]
    assert text_of(stranger).splitlines() == [
        "Limit: Ja Morant has no Regular Season game logs for OKC in 2025-26, so a defender Condition on him "
        "cannot be applied; nothing was backtested."
    ]
    assert transport.preview_bodies() == []


@pytest.mark.parametrize(
    ("considered", "players", "limit"),
    [
        (
            {"kept": 0, "played": 0},
            [],
            # 2025-26 has no earlier season to point to.
            "Limit: OKC has played no Regular Season games in 2025-26 yet, so the Backtest is empty.",
        ),
        (
            {"kept": 0, "played": 12},
            [],
            "Limit: The Conditions keep none of OKC's 2025-26 games, so the Backtest is empty.",
        ),
        (
            {"kept": 3, "played": 12},
            [],
            "Limit: No player who faced OKC in 2025-26 fits every Qualifier in the games kept, so the Backtest "
            "is empty.",
        ),
    ],
)
async def test_an_empty_backtest_is_a_limit_never_a_silent_empty_table(call, considered, players, limit):
    # The backend's empty summary: every column present, with no mean and no share.
    empty = {"mean_difference": None, "over_average_share": None}
    summary = {"players": 0, "games": 0, "columns": dict.fromkeys(["PTS", "PTS/36", "3PA", "3PA/36"], empty)}
    via = _preview_with(games_considered=considered, players=players, summary=summary)

    result = await call("backtest_draft_target", DRAFT, via=via)

    lines = text_of(result).splitlines()
    assert limit in lines
    assert result.structured_content["limits"][0] == limit.removeprefix("Limit: ")
    assert lines[1].startswith(
        f"2025-26 default season record: 0 players fit, over 0 games against OKC; OKC games: played "
        f"{considered['played']}"
    )
    assert lines[2] == (
        "2025-26 summary (graded by PTS; columns PTS, PTS/36, 3PA, 3PA/36; hit rate = the share of player-games "
        "above his own season average): no games to compare with own averages."
    )
    assert result.structured_content["summary"]["columns"][0] == {
        "column": "PTS",
        "change": "raw",
        "baseline": "his own season PTS a game",
        "mean_difference": None,
        "relative_difference": None,
        "hit_rate": None,
    }
    assert result.meta["courtai/record"] == {
        "columns": ["PTS", "PTS/36", "3PA", "3PA/36"],
        "players": [],
        "games": [],
    }


async def test_requested_columns_are_sent_and_read_the_labs_way(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["REB", "PTS"], "graded_by": "REB"})

    assert transport.preview_bodies()[0]["stat_preferences"] == {
        "columns": ["REB", "REB/36", "PTS", "PTS/36"],
        "graded_by": "REB",
    }
    data = result.structured_content
    raw = ("REB", "PTS")
    # REB is not a backend default column: game rebounds minus season totals / season games, as the Lab does.
    # LeBron 8 and 6 against 450/60 = 7.5 -> -0.5; Bane 4 against 220/50 = 4.4 -> -0.4; graded by REB.
    assert [(p["name"], [m for m in p["vs_own_average"] if m["column"] in raw]) for p in data["players"]] == [
        (
            "Desmond Bane",
            [
                {"column": "REB", "change": "raw", "mean_difference": "-0.4"},
                {"column": "PTS", "change": "raw", "mean_difference": "-2.0"},
            ],
        ),
        (
            "LeBron James",
            [
                {"column": "REB", "change": "raw", "mean_difference": "-0.5"},
                {"column": "PTS", "change": "raw", "mean_difference": "+1.0"},
            ],
        ),
    ]
    # Over all three games (+0.5, -1.5, -0.4): mean -0.47, -1.4 over 7.5 + 7.5 + 4.4 = 19.4 expected
    # (-7.2%), one above; PTS likewise from the box lines and season totals.
    assert [c for c in data["summary"]["columns"] if c["column"] in raw] == [
        {
            "column": "REB",
            "change": "raw",
            "baseline": "his own season REB a game",
            "mean_difference": "-0.5",
            "relative_difference": "-7.2%",
            "hit_rate": "33%",
        },
        {
            "column": "PTS",
            "change": "raw",
            "baseline": "his own season PTS a game",
            "mean_difference": "0.0",
            "relative_difference": "0%",
            "hit_rate": "33%",
        },
    ]


@pytest.mark.parametrize(
    ("column", "change", "expected"),
    [
        # LeBron: 11 + 8 = 19 makes on 20 + 18 = 38 attempts, and his 570/1140 = 50% expects 19: 0.0
        # (the unweighted per-game mean of +5.0 and -5.6 would say -0.3).
        ("FG%", "percentage-point", "0.0"),
        # 30 + 22 = 52 points on 2 x (38 + 0.44 x 10) = 84.8 true-shot attempts, against 1500 / (2 x (1140 +
        # 0.44 x 300)) = 0.5896 per attempt, which expects 50.0: +2.0 / 84.8 x 100 = +2.4.
        ("TS%", "percentage-point", "+2.4"),
        # PRA 47 and 35 against (1500 + 450 + 480) / 60 = 40.5.
        ("PRA", "raw", "+0.5"),
        # FGA - 3PA: 12 and 13 against (1140 - 360) / 60 = 13.
        ("FG2A", "raw", "-0.5"),
        # FGM - 3PM: 8 and 6 against (570 - 140) / 60 = 7.17 (crf04/statsplus#370).
        ("FG2M", "raw", "-0.2"),
        # REB per 36: 8 and 6 over 34 minutes against 450 / 2040 x 36 = 7.94.
        ("REB/36", "per-36", "-0.5"),
    ],
)
async def test_derived_columns_follow_the_labs_arithmetic(call, column, change, expected):
    result = await call("backtest_draft_target", {**DRAFT, "columns": [column]})

    lebron = next(p for p in result.structured_content["players"] if p["name"] == "LeBron James")
    assert [m for m in lebron["vs_own_average"] if m["column"] == column] == [
        {"column": column, "change": change, "mean_difference": expected}
    ]


async def test_graded_by_must_be_one_of_the_columns(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS"], "graded_by": "REB"})
    alone = await call("backtest_draft_target", {**DRAFT, "graded_by": "REB"})

    assert result.is_error and alone.is_error
    assert text_of(result) == "graded_by must be one of the `columns` given with it."
    assert transport.requests == []


async def test_an_invalid_date_condition_is_refused_before_any_call(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "from_date": "Jan 1"})

    assert result.is_error
    assert text_of(result) == "from_date must be YYYY-MM-DD, got 'Jan 1'."
    assert transport.requests == []


async def test_a_column_without_games_says_so_beside_columns_with_values(call):
    body = load("targets-preview-okc.json")
    for player in body["players"]:
        for game in player["games"]:
            del game["line"]["threes_attempted"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", DRAFT, via=via)

    assert text_of(result).splitlines()[2] == (
        "2025-26 summary (graded by PTS; columns PTS, PTS/36, 3PA, 3PA/36; hit rate = the share of player-games "
        "above his own season average): PTS raw change 0.0 vs his own season PTS a game (0% vs that baseline; "
        "hit rate 33%); PTS/36 per-36 change +0.4 vs his own season PTS per 36 minutes, weighted by minutes "
        "(+1.7% vs that baseline; hit rate 33%); 3PA raw change: no games to compare with his own season 3PA a "
        "game; 3PA/36 per-36 change: no games to compare with his own season 3PA per 36 minutes, weighted by "
        "minutes."
    )
    assert result.structured_content["summary"]["columns"][2] == {
        "column": "3PA",
        "change": "raw",
        "baseline": "his own season 3PA a game",
        "mean_difference": None,
        "relative_difference": None,
        "hit_rate": None,
    }


async def test_an_opponent_tricode_is_never_read_as_the_start_of_a_team_name(call, transport):
    # "ORL" is also the start of "New Orleans"; the exact tricode names Orlando.
    result = await call("backtest_draft_target", {"opponent": "ORL", "qualifiers": [CORNER_3]})

    assert not result.is_error
    assert transport.preview_bodies() == [{"opponent": "ORL", "qualifiers": [CORNER_3], "season": "2025-26"}]


async def test_an_opponent_naming_no_team_lists_the_teams(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "opponent": "Sonics"})

    assert result.structured_content["team_not_found"] == "Sonics"
    assert transport.requests == []


async def test_the_backends_invalid_input_comes_back_as_a_tool_error(call):
    refusing = FixtureTransport(
        {
            "/user/targets/preview": lambda request: httpx.Response(
                400, json={"error": {"code": "invalid_input", "message": "Unknown slice."}}
            )
        }
    )
    result = await call("backtest_draft_target", DRAFT, via=refusing)

    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (400 invalid_input): Unknown slice."


async def test_the_vocabulary_lists_every_qualifier_slice_with_its_label(server_for, transport):
    server = server_for(transport)
    from mcp import Client

    async with Client(server) as client:
        resource = await client.read_resource("statsplus://vocabulary")
    text = resource.contents[0].text
    assert [line for line in text.splitlines() if line.startswith("- `") and "_" in line.split("`")[1]] == [
        "- `shot_zones`: `Restricted Area` (Restricted area), `In The Paint (Non-RA)` (Paint (non-RA)), "
        "`Mid-Range` (Mid-range), `Corner 3` (Corner 3), `Above the Break 3` (Above-break 3)",
        "- `play_types`: `Transition` (Transition), `Isolation` (Isolation), `PRBallHandler` (PnR ball handler), "
        "`PRRollMan` (PnR roll man), `OffRebound` (Putback), `Spotup` (Spot up), `Cut` (Cut), `Handoff` "
        "(Handoff), `OffScreen` (Off screen), `Postup` (Post up)",
        "- `shot_types`: `Catch and Shoot` (Catch & shoot), `Pullups` (Pull-ups), `Less Than 10 ft` (Less Than "
        "10 ft)",
        "- `assist_locations`: `Arc3Assists` (Arc 3), `Corner3Assists` (Corner 3), `AtRimAssists` (Rim), "
        "`ShortMidRangeAssists` (Short mid-range), `LongMidRangeAssists` (Long mid-range)",
    ]


def _one_game_preview(margin_points: float) -> FixtureTransport:
    """LeBron alone, one game of 30 PTS against a season average that leaves `margin_points`."""

    body = load("targets-preview-okc.json")
    lebron = body["players"][0]
    lebron["games"] = lebron["games"][:1]
    # Without season totals, the web reads the backend's season average (statValues.seasonStat).
    del lebron["season_totals"]
    lebron["season_averages"]["PTS"] = 30.0 - margin_points
    body["players"] = [lebron]
    return FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})


@pytest.mark.parametrize(
    ("margin", "shown"), [(1.25, "+1.3"), (-1.25, "-1.3"), (0.04, "0.0"), (-0.04, "0.0")]
)
async def test_margins_round_like_the_labs_to_fixed(call, margin, shown):
    # 1.25 is exact in binary: JavaScript's toFixed(1) gives 1.3 where Python's round gives 1.2.
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS"]}, via=_one_game_preview(margin))

    assert result.structured_content["players"][0]["vs_own_average"][0] == {
        "column": "PTS",
        "change": "raw",
        "mean_difference": shown,
    }


@pytest.mark.parametrize(
    ("requested", "graded_by", "sent"),
    [
        # A raw column brings its /36 twin, raw first, as the Qualifiers' defaults pair them.
        (["PTS"], "PTS", ["PTS", "PTS/36"]),
        # A /36 column brings its raw twin; graded_by stays the column asked for first.
        (["REB/36"], "REB/36", ["REB", "REB/36"]),
        # No twin in the catalogue (FGM/36, TS%/36 do not exist): the column stands alone.
        (["FGM", "TS%"], "FGM", ["FGM", "TS%"]),
    ],
)
async def test_requested_columns_always_show_raw_and_per_36(call, transport, requested, graded_by, sent):
    result = await call("backtest_draft_target", {**DRAFT, "columns": requested})

    assert transport.preview_bodies()[0]["stat_preferences"] == {"columns": sent, "graded_by": graded_by}
    assert result.structured_content["columns"] == sent
    assert result.meta["courtai/record"]["columns"] == sent


async def test_duplicate_columns_read_once_as_the_backend_normalizes_them(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["REB", "PTS", "REB"]})

    assert result.structured_content["columns"] == ["REB", "REB/36", "PTS", "PTS/36"]


async def test_the_backends_echoed_preferences_win(call):
    body = load("targets-preview-okc.json")
    body["target"]["stat_preferences"] = {"columns": ["PTS", "REB"], "graded_by": "PTS"}
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call(
        "backtest_draft_target", {**DRAFT, "columns": ["REB", "PTS"], "graded_by": "REB"}, via=via
    )

    assert (result.structured_content["columns"], result.structured_content["graded_by"]) == (
        ["PTS", "REB"],
        "PTS",
    )


# --- seasons (crf04/statsplus-mcp#11) ------------------------------------------------------------

NO_DEFENDER = {"opponent": "OKC", "qualifiers": [CORNER_3]}
PAST = "Today: no fit count, because a 2025-26 Backtest says nothing about today's players."
IDLE = "Today: CourtAI sent no fit count (OKC may have no game on the current Slate)."


def _roster_with(**changes) -> dict:
    return {**load("teams-season-minutes-okc.json"), **changes}


def _transport(preview: dict, roster: dict | None = None) -> FixtureTransport:
    overrides = {"/user/targets/preview": lambda request: httpx.Response(200, json=preview)}
    if roster is not None:
        overrides["/teams/OKC/season-minutes"] = lambda request: httpx.Response(200, json=roster)
    return FixtureTransport(overrides)


def _preview(**changes) -> dict:
    return {**load("targets-preview-okc.json"), **changes}


@pytest.mark.parametrize(
    ("changes", "basis", "today_line"),
    [
        (
            {"season_reason": "default", "published_season": "2025-26"},
            "2025-26 default season record: 2 players fit, over 3 games against OKC",
            "Today: OKC plays in LAL @ OKC (scheduled, 7:30 PM ET); 1 opposing player fitting every Qualifier.",
        ),
        # The default stays 2025-26 once 2026-27 is published; it never claims 2026-27 has no games.
        (
            {"season_reason": "default", "published_season": "2026-27", "today": None},
            "2025-26 (the past season) default season record: 2 players fit, over 3 games against OKC",
            PAST,
        ),
        # A backend from before the fixed season pair still sends `published` and `fallback_no_games`.
        (
            {"season_reason": "published", "published_season": "2025-26"},
            "2025-26 record (the published season): 2 players fit, over 3 games against OKC",
            "Today: OKC plays in LAL @ OKC (scheduled, 7:30 PM ET); 1 opposing player fitting every Qualifier.",
        ),
        (
            {"season_reason": "fallback_no_games", "published_season": "2026-27", "today": None},
            "2025-26 (the past season) record, because 2026-27 has no games yet: 2 players fit, over 3 games "
            "against OKC",
            PAST,
        ),
        (
            {"season_reason": "requested", "published_season": "2026-27", "today": None},
            "2025-26 (the past season) record, as requested: 2 players fit, over 3 games against OKC",
            PAST,
        ),
        (
            # The published season's only cause for a missing fit count is an idle opponent.
            {"season_reason": "requested", "published_season": "2025-26", "today": None},
            "2025-26 record, as requested: 2 players fit, over 3 games against OKC",
            IDLE,
        ),
    ],
)
async def test_each_season_reason_is_worded_with_the_numbers(call, changes, basis, today_line):
    # With no `/games/seasons` read, no season is named and the backend's reason is worded.
    via = failing_seasons(_transport(_preview(**changes)))

    result = await call("backtest_draft_target", NO_DEFENDER, via=via)

    lines = text_of(result).splitlines()
    assert lines[1] == basis + "; OKC games: played 12, kept 3 by the Conditions."
    assert today_line in lines


async def test_an_explicit_season_is_passed_through(call, transport):
    await call("backtest_draft_target", {**NO_DEFENDER, "season": "2025-26"})

    assert transport.preview_bodies() == [{**NO_DEFENDER, "season": "2025-26"}]
    assert transport.paths() == ["/api/games/seasons", "/api/user/targets/preview"]


async def test_a_requested_season_also_selects_the_defender_roster(call, transport):
    await call("backtest_draft_target", {**DRAFT, "season": "2025-26"})

    rosters = [r for r in transport.requests if r.url.path == "/api/teams/OKC/season-minutes"]
    assert [dict(r.url.params) for r in rosters] == [{"season": "2025-26"}]
    assert transport.preview_bodies()[0]["season"] == "2025-26"


@pytest.mark.parametrize(
    ("reason", "basis"),
    [
        ("default", "2025-26 (the past season) default season record: 2 players fit"),
        # A backend from before the fixed season pair.
        (
            "fallback_no_games",
            "2025-26 (the past season) record, because 2026-27 has no games yet: 2 players fit",
        ),
    ],
)
async def test_a_default_defender_backtest_reads_the_rosters_season_and_reason(call, reason, basis):
    # With 2026-27 published, the roster's omitted season is 2025-26, where the defender played; the
    # Backtest is pinned to that season and keeps the roster's reason for it, not "requested".
    roster = _roster_with(season="2025-26", season_reason=reason, published_season="2026-27")
    preview = _preview(season_reason="requested", published_season="2026-27", today=None)
    via = failing_seasons(_transport(preview, roster))

    result = await call("backtest_draft_target", DRAFT, via=via)

    rosters = [r for r in via.requests if r.url.path == "/api/teams/OKC/season-minutes"]
    assert [dict(r.url.params) for r in rosters] == [{}]
    assert via.preview_bodies()[0]["season"] == "2025-26"
    assert via.preview_bodies()[0]["conditions"]["defender"]["player_id"] == 1631096
    lines = text_of(result).splitlines()
    assert lines[1].startswith(basis)
    assert PAST in lines


def _unavailable(season: str, published: str, stream: str = "grouped_shot_types") -> httpx.Response:
    message = f"The {season} season is unavailable: no retained {stream} Publication can be read."
    details = {"season": season, "published_season": published, "stream": stream}
    return httpx.Response(
        503, json={"error": {"code": "season_unavailable", "message": message, "details": details}}
    )


@pytest.mark.parametrize(
    ("path", "stream"),
    # The roster reads only player_game_logs, so that is the stream its refusal names.
    [("/user/targets/preview", "grouped_shot_types"), ("/teams/OKC/season-minutes", "player_game_logs")],
)
async def test_season_unavailable_is_an_error_never_an_empty_backtest(call, path, stream):
    via = FixtureTransport({path: lambda request: _unavailable("2025-26", "2026-27", stream)})

    result = await call("backtest_draft_target", {**DRAFT, "season": "2025-26"}, via=via)

    assert result.is_error
    assert text_of(result) == (
        "That season's data is unavailable, so there is no Backtest to report: CourtAI cannot read the "
        f"2025-26 {stream} data. This is not a finding that nobody fits."
    )


@pytest.mark.parametrize("published", ["2025-26", "2026-27"])
async def test_an_unavailable_2026_27_points_to_the_2025_26_backtest(call, published):
    via = FixtureTransport({"/user/targets/preview": lambda request: _unavailable("2026-27", published)})

    result = await call("backtest_draft_target", {**NO_DEFENDER, "season": "2026-27"}, via=via)

    assert result.is_error
    assert text_of(result) == (
        "That season's data is unavailable, so there is no Backtest to report: CourtAI cannot read the "
        "2026-27 grouped_shot_types data. Its 2025-26 Backtest is available with `season` '2025-26'. This is "
        "not a finding that nobody fits."
    )


async def test_an_unavailable_default_season_points_nowhere(call):
    # Even with 2025-26 published, 2024-25 is never offered.
    via = FixtureTransport({"/user/targets/preview": lambda request: _unavailable("2025-26", "2025-26")})

    result = await call("backtest_draft_target", NO_DEFENDER, via=via)

    assert text_of(result) == (
        "That season's data is unavailable, so there is no Backtest to report: CourtAI cannot read the "
        "2025-26 grouped_shot_types data. This is not a finding that nobody fits."
    )


async def test_season_unavailable_without_details_still_names_the_backend_message(call):
    message = "The 2025-26 season is unavailable: no retained exact_shot_zones Publication can be read."
    bare = httpx.Response(503, json={"error": {"code": "season_unavailable", "message": message}})

    result = await call(
        "backtest_draft_target", NO_DEFENDER, via=FixtureTransport({"/user/targets/preview": lambda r: bare})
    )

    assert text_of(result) == (
        f"That season's data is unavailable, so there is no Backtest to report: {message} This is not a "
        "finding that nobody fits."
    )


@pytest.mark.parametrize("season", ["2025", "2024-25", "2027-28", "25-26"])
async def test_a_season_outside_the_pair_is_refused_before_any_call(call, transport, season):
    result = await call("backtest_draft_target", {**DRAFT, "season": season})

    assert result.is_error
    assert transport.requests == []


async def test_the_tool_offers_only_the_fixed_season_pair(server_for, transport):
    tool = {t.name: t for t in await server_for(transport).list_tools()}["backtest_draft_target"]
    season = tool.input_schema["properties"]["season"]

    assert [option.get("enum") for option in season["anyOf"] if "enum" in option] == [["2025-26", "2026-27"]]
    assert "CourtAI's default season, the newest season it offers" in tool.description
    assert "2024-25" not in json.dumps(tool.input_schema) + tool.description


@pytest.mark.parametrize(
    ("season", "played", "thin"),
    [
        ("2026-27", 0, True),
        ("2026-27", 2, True),
        ("2026-27", 9, True),
        ("2026-27", 10, False),
        # 2025-26 has no earlier season to point to, however thin.
        ("2025-26", 0, False),
        ("2025-26", 2, False),
        ("2025-26", 9, False),
    ],
)
async def test_a_thin_2026_27_points_to_the_2025_26_backtest(call, season, played, thin):
    preview = _preview(
        season=season,
        season_reason="requested",
        published_season="2026-27",
        games_considered={"kept": played, "played": played},
    )

    result = await call("backtest_draft_target", {**NO_DEFENDER, "season": season}, via=_transport(preview))

    hint = "its 2025-26 Backtest is available with `season` '2025-26'."
    text = text_of(result)
    lines = text.splitlines()
    assert (f"Limit: OKC has played {played} games in {season}; {hint}" in lines) is (thin and played > 0)
    if played == 0:
        empty = f"Limit: OKC has played no Regular Season games in {season} yet, so the Backtest is empty"
        assert (empty + (f"; {hint}" if thin else ".")) in lines
    assert ("2025-26 Backtest is available" in text) is thin
    assert "2024-25" not in text


async def test_a_defender_off_the_selected_seasons_roster_is_a_limit_in_that_season(call):
    roster = _roster_with(season="2026-27", season_reason="requested", published_season="2026-27")
    via = _transport(_preview(), roster)
    arguments = {**DRAFT, "season": "2026-27", "defender": {**DRAFT["defender"], "name": "Ja Morant"}}

    result = await call("backtest_draft_target", arguments, via=via)

    assert text_of(result).splitlines() == [
        "Limit: Ja Morant has no Regular Season game logs for OKC in 2026-27, so a defender Condition on him "
        "cannot be applied; nothing was backtested."
    ]
    assert via.preview_bodies() == []


# --- The web app's figures and the card-only record (crf04/statsplus#154) --------------------------
# Figures the comments do not derive by hand come from running the prototype's JavaScript port of
# statsplus-frontend `statValues.js` / `TargetRecord.js` (`prototype/targets-card/index.html` on branch
# `prototype/targets-card`) on the same fixture body, never from the code under test.


def _saved_body_as_preview() -> FixtureTransport:
    """The CHA Target's real-derived saved Backtest (15 player-games), served as the Draft's preview."""

    body = load("targets-backtest-7.json")
    body["target"]["stat_preferences"] = None
    return FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})


async def test_box_combo_per_36_and_percent_columns_match_the_web_app(call):
    # PRA brings PRA/36 beside it; the other three are already one pair and a % column.
    columns = ["PTS", "PRA", "PTS/36", "TS%"]
    result = await call(
        "backtest_draft_target",
        {"opponent": "CHA", "qualifiers": [CORNER_3], "columns": columns},
        via=_saved_body_as_preview(),
    )
    data = result.structured_content

    assert data["columns"] == ["PTS", "PTS/36", "PRA", "PRA/36", "TS%"]
    assert [c for c in data["summary"]["columns"] if c["column"] != "PRA/36"] == [
        {
            "column": "PTS",
            "change": "raw",
            "baseline": "his own season PTS a game",
            "mean_difference": "+5.7",
            "relative_difference": "+25.7%",
            "hit_rate": "80%",
        },
        {
            "column": "PTS/36",
            "change": "per-36",
            "baseline": "his own season PTS per 36 minutes, weighted by minutes",
            "mean_difference": "+6.5",
            "relative_difference": "+26.5%",
            "hit_rate": "87%",
        },
        {
            "column": "PRA",
            "change": "raw",
            "baseline": "his own season PRA a game",
            "mean_difference": "+5.3",
            "relative_difference": "+15.7%",
            "hit_rate": "73%",
        },
        {
            "column": "TS%",
            "change": "percentage-point",
            "baseline": "his own season TS%, weighted by true shooting attempts",
            "mean_difference": "+2.1",
            "relative_difference": "+3.5%",
            "hit_rate": "47%",
        },
    ]
    by_name = {p["name"]: p["vs_own_average"] for p in data["players"]}
    assert [m for m in by_name["Cade Cunningham"] if m["column"] != "PRA/36"] == [
        {"column": "PTS", "change": "raw", "mean_difference": "-7.9"},
        {"column": "PTS/36", "change": "per-36", "mean_difference": "+1.7"},
        {"column": "PRA", "change": "raw", "mean_difference": "-15.4"},
        {"column": "TS%", "change": "percentage-point", "mean_difference": "-2.6"},
    ]
    assert [m for m in by_name["Jalen Brunson"] if m["column"] != "PRA/36"] == [
        {"column": "PTS", "change": "raw", "mean_difference": "+8.5"},
        {"column": "PTS/36", "change": "per-36", "mean_difference": "+4.9"},
        {"column": "PRA", "change": "raw", "mean_difference": "+11.8"},
        {"column": "TS%", "change": "percentage-point", "mean_difference": "-3.3"},
    ]
    # Players are ordered by their own graded (PTS) aggregate, best first.
    assert [p["name"] for p in data["players"]][:3] == [
        "Devin Booker",
        "Shai Gilgeous-Alexander",
        "Donovan Mitchell",
    ]
    assert missing_from_text(data, text_of(result)) == []


async def test_a_column_the_aggregate_cannot_use_every_game_for_says_how_many_it_used(call):
    # Bane's game without a box line: PTS still reads his `stats` (3 games), but PTS/36 needs the line's
    # minutes, so it rests on LeBron's two 34-minute games: 52 points against 1500 / 2040 x 68 = 50 expected,
    # +2 / 68 x 36 = +1.1, +4% of 50. The hit rate still counts all three margins (one above).
    body = load("targets-preview-okc.json")
    del body["players"][1]["games"][0]["line"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS", "PTS/36"]}, via=via)

    assert result.structured_content["summary"]["columns"] == [
        {
            "column": "PTS",
            "change": "raw",
            "baseline": "his own season PTS a game",
            "mean_difference": "0.0",
            "relative_difference": "0%",
            "hit_rate": "33%",
        },
        {
            "column": "PTS/36",
            "change": "per-36",
            "baseline": "his own season PTS per 36 minutes, weighted by minutes",
            "mean_difference": "+1.1",
            "relative_difference": "+4%",
            "hit_rate": "33%",
        },
    ]
    assert (
        "PTS/36 per-36 change +1.1 vs his own season PTS per 36 minutes, weighted by minutes (+4% vs that "
        "baseline; hit rate 33%)" in text_of(result)
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_game_without_minutes_leaves_his_minutes_unreported_never_short(call):
    # Bane's one game has no box line, so its minutes are unknown: his sample says so rather than 0 or a
    # guess, and keeps his season minutes (1600 / 50 = 32.0 a game). LeBron's two lines still count.
    body = load("targets-preview-okc.json")
    del body["players"][1]["games"][0]["line"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS"]}, via=via)

    minutes = {p["name"]: p["minutes"] for p in result.structured_content["players"]}
    assert minutes == {
        "LeBron James": {"total": "68.0", "per_game": "34.0", "season_per_game": "34.0"},
        "Desmond Bane": {"total": None, "per_game": None, "season_per_game": "32.0"},
    }
    assert (
        "  Desmond Bane (MEM): 1 game, minutes not reported (season 32.0 a game) vs OKC in 2025-26; "
        "Corner 3 40% (league 20%); change vs his own 2025-26 season: PTS raw -2.0, PTS/36 per-36 no value."
    ) in text_of(result).splitlines()
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize(
    ("column", "words"),
    [
        # LeBron 52 points on 38 FGA against 1500 / 1140 expects 50.0: +2.0 / 38 = +0.1 a shot.
        ("PTS/FGA", "PTS/FGA per-shot change +0.1 vs his own season PTS/FGA, weighted by FGA"),
        # LeBron's 19 makes on 38 attempts are exactly what his 50% expects.
        ("FG%", "FG% percentage-point change 0.0 vs his own season FG%, weighted by attempts"),
    ],
)
async def test_a_ratio_column_names_its_change_and_weighting(call, column, words):
    lebron_only = load("targets-preview-okc.json")
    lebron_only["players"] = lebron_only["players"][:1]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=lebron_only)})

    result = await call("backtest_draft_target", {**DRAFT, "columns": [column]}, via=via)

    assert f"): {words} (" in text_of(result)


async def test_the_per_game_record_rides_in_meta_only(call):
    result = await call("backtest_draft_target", DRAFT)

    # Oldest first, each player once with his season value per column, at full precision (the card
    # rounds only for display): per 36 = a box line's points or attempts / minutes x 36; season values
    # from totals (LeBron 1500 points, 360 3PA in 60 games and 2040 minutes; Bane 900, 330, 50, 1600).
    lebron = {"PTS": 1500 / 60, "PTS/36": 1500 / 2040 * 36, "3PA": 360 / 60, "3PA/36": 360 / 2040 * 36}
    bane = {"PTS": 900 / 50, "PTS/36": 900 / 1600 * 36, "3PA": 330 / 50, "3PA/36": 330 / 1600 * 36}

    def game(date, player, season, pts, threes, minutes):
        values = {"PTS": pts, "PTS/36": pts / minutes * 36, "3PA": threes, "3PA/36": threes / minutes * 36}
        return {
            "date": date,
            "player": player,
            "values": values,
            "margins": {c: values[c] - season[c] for c in values},
        }

    assert result.meta["courtai/record"] == {
        "columns": ["PTS", "PTS/36", "3PA", "3PA/36"],
        "players": [
            {"name": "LeBron James", "team": "LAL", "season": lebron},
            {"name": "Desmond Bane", "team": "MEM", "season": bane},
        ],
        "games": [
            game("2025-11-03", 0, lebron, 22.0, 5.0, 34.0),
            game("2025-12-08", 1, bane, 16.0, 9.0, 30.0),
            game("2026-01-16", 0, lebron, 30.0, 8.0, 34.0),
        ],
    }
    assert (
        result.meta["courtai/record"]["games"][1]["margins"]["3PA"] == 2.4000000000000004
    )  # 9 - 6.6, unrounded
    blob = text_of(result) + json.dumps(result.structured_content)
    assert "courtai/record" not in blob and "2025-12-08" not in blob and "31.7647" not in blob
    without_apps = await call("backtest_draft_target", DRAFT, apps=False)
    assert without_apps.structured_content is None
    assert not without_apps.meta or "courtai/record" not in without_apps.meta
    assert text_of(without_apps) == text_of(result)


async def test_each_qualifier_carries_the_league_average_share_of_its_slice(call):
    result = await call("backtest_draft_target", DRAFT)
    assert result.structured_content["draft"]["qualifiers"] == [
        {"base": "Shot zones", "slice": "Corner 3", "rule": "≥ 40%", "league_share": "20%"}
    ]
    empty = await call("backtest_draft_target", DRAFT, via=_preview_with(players=[]))
    assert empty.structured_content["draft"]["qualifiers"][0]["league_share"] is None
    assert "Qualifiers: Shot zones Corner 3 ≥ 40%; Conditions" in text_of(empty)


async def test_a_needs_choice_or_unknown_team_carries_no_record(call):
    ambiguous = await call(
        "backtest_draft_target", {**DRAFT, "defender": {**DRAFT["defender"], "name": "Williams"}}
    )
    unknown = await call("backtest_draft_target", {**DRAFT, "opponent": "Gotham"})
    for result in (ambiguous, unknown):
        assert not result.meta or "courtai/record" not in result.meta
    assert "needs_choice" in ambiguous.structured_content and "team_not_found" in unknown.structured_content


async def test_a_game_exactly_on_his_average_is_not_a_hit(call):
    # The web's hit rate counts margins > 0; the backend's at-or-above share would count this game.
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS"]}, via=_one_game_preview(0.0))

    assert result.structured_content["summary"]["columns"][0] == {
        "column": "PTS",
        "change": "raw",
        "baseline": "his own season PTS a game",
        "mean_difference": "0.0",
        "relative_difference": "0%",
        "hit_rate": "0%",
    }


async def test_legacy_games_without_box_lines_still_state_hit_rate_in_the_lab(call):
    # Without box lines no game can join a /36 aggregate, but each game's margin from the backend's
    # `stats` against his season totals still counts: LeBron 31.76 and 23.29 against 26.47, Bane 19.2
    # against 20.25, so one of three above.
    body = load("targets-preview-okc.json")
    for player in body["players"]:
        for game in player["games"]:
            del game["line"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS/36"]}, via=via)

    assert result.structured_content["summary"]["columns"][1] == {
        "column": "PTS/36",
        "change": "per-36",
        "baseline": "his own season PTS per 36 minutes, weighted by minutes",
        "mean_difference": None,
        "relative_difference": None,
        "hit_rate": "33%",
    }
    assert text_of(result).splitlines()[2] == (
        "2025-26 summary (graded by PTS/36; columns PTS, PTS/36; hit rate = the share of player-games above his "
        "own season average): PTS raw change 0.0 vs his own season PTS a game (0% vs that baseline; hit rate "
        "33%); PTS/36 per-36 change: no games to compare with his own season PTS per 36 minutes, weighted by "
        "minutes (hit rate 33%)."
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_league_share_is_read_from_the_qualifiers_own_slice(call):
    # Each player lists another slice first, with a different league share; the Qualifier's own slice
    # (Corner 3, league 20%) comes later in his shares.
    body = load("targets-preview-okc.json")
    for player in body["players"]:
        player["shares"] = [
            {
                "base": "shot_zones",
                "slice_key": "Above the Break 3",
                "share": 0.3,
                "league_average_share": 0.31,
            },
            {"base": "play_types", "slice_key": "Corner 3", "share": 0.1, "league_average_share": 0.05},
            *player["shares"],
        ]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", DRAFT, via=via)

    assert result.structured_content["draft"]["qualifiers"][0]["league_share"] == "20%"
    assert "Corner 3 ≥ 40% (league average 20%)" in text_of(result)


# --- Position and season-average Qualifiers (crf04/statsplus#351) -----------------------------------

BIG_AVERAGE_DRAFT = {
    "opponent": "OKC",
    "qualifiers": [
        {"base": "position", "groups": ["Wing", "Big"]},
        {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": 0.3},
    ],
}


def _position_preview(without_position: int | None = 2) -> FixtureTransport:
    """The backend's contract for a Position + Average Draft: no Diet shares on the rows, each row's
    `position`, and `players_without_position` on the summary."""

    body = load("targets-preview-okc.json")
    body["target"]["qualifiers"] = BIG_AVERAGE_DRAFT["qualifiers"]
    body["target"]["title"] = "Wing/Big · 3PA avg ≥ 0.3 vs OKC"
    body["target"]["conditions"] = {"from": None, "to": None, "player_minutes": None}
    for player, position in zip(body["players"], ("Wing", None), strict=True):
        # The backend sends one entry per Qualifier; a Position or Average entry is all nulls.
        player["shares"] = [
            {"base": base, "slice_key": None, "share": None, "league_average_share": None}
            for base in ("position", "season_average")
        ]
        player["position"] = position
    if without_position is not None:
        body["summary"]["players_without_position"] = without_position
    return FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})


async def test_a_position_and_an_average_qualifier_are_sent_as_given_and_read_in_words(call):
    via = _position_preview()

    result = await call("backtest_draft_target", BIG_AVERAGE_DRAFT, via=via)

    assert not result.is_error
    assert via.preview_bodies() == [
        {"opponent": "OKC", "qualifiers": BIG_AVERAGE_DRAFT["qualifiers"], "season": "2025-26"}
    ]
    lines = text_of(result).splitlines()
    assert lines[0] == (
        "2025-26 Backtest of the Draft Target 'Wing/Big · 3PA avg ≥ 0.3 vs OKC' (opponent OKC; Qualifiers: "
        "Position Wing/Big; Season average 3PA ≥ 0.3; Conditions: none). Nothing was saved."
    )
    # The no-Position count is a limit stated in the same sentence as the number of players who fit.
    assert lines[1] == (
        "2025-26 default season record: 2 players fit, over 3 games against OKC (2 players were left out "
        "because NBA.com lists no Position for them); OKC games: played 12, kept 3 by the Conditions."
    )
    assert (
        "  LeBron James (LAL, Wing): 2 games, 68.0 minutes (34.0 a game; season 34.0 a game) vs OKC in 2025-26; "
        "change vs his own 2025-26 season: "
    ) in " ".join(lines)
    assert (
        "  Desmond Bane (MEM): 1 game, 30.0 minutes (30.0 a game; season 32.0 a game) vs OKC in 2025-26; "
        "change vs his own 2025-26 season: "
    ) in " ".join(lines)
    assert "None" not in text_of(result)
    assert "Limit: 2 players were left out because NBA.com lists no Position for them." in lines
    assert missing_from_text(result.structured_content, text_of(result)) == []
    data = result.structured_content
    assert data["draft"]["qualifiers"] == [
        {"base": "Position", "slice": "Position", "rule": "Wing/Big", "league_share": None},
        {"base": "Season average", "slice": "3PA", "rule": "≥ 0.3", "league_share": None},
    ]
    assert [p["position"] for p in data["players"]] == ["Wing", None]
    assert data["summary"]["players_without_position"] == 2


async def test_one_player_without_a_position_is_said_in_the_singular(call):
    via = FixtureTransport(
        {
            "/user/targets/preview": lambda request: httpx.Response(
                200, json=_position_body(without_position=1)
            )
        }
    )

    result = await call("backtest_draft_target", BIG_AVERAGE_DRAFT, via=via)

    assert ("(1 player was left out because NBA.com lists no Position for them)") in text_of(
        result
    ).splitlines()[1]


def _position_body(without_position: int) -> dict:
    body = load("targets-preview-okc.json")
    body["target"]["qualifiers"] = BIG_AVERAGE_DRAFT["qualifiers"]
    body["summary"]["players_without_position"] = without_position
    return body


async def test_a_backtest_without_a_position_qualifier_states_no_position_limit(call, transport):
    result = await call("backtest_draft_target", DRAFT)

    assert "players_without_position" not in result.structured_content["summary"]
    assert "NBA.com lists no Position" not in text_of(result)
    assert "position" not in result.structured_content["players"][0]


@pytest.mark.parametrize(
    "qualifier",
    [
        {"base": "position", "groups": []},
        {"base": "position", "groups": ["Center"]},
        {"base": "position", "groups": ["Big", "Big"]},
        {"base": "position", "groups": ["Guard", "Wing", "Big", "Guard"]},
        {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": -0.1},
        {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": float("nan")},
        {"base": "season_average", "stat": "Misc", "comparator": "at_or_above", "threshold": 1},
        {"base": "season_average", "stat": "3PA", "comparator": "above", "threshold": 1},
        {"base": "season_average", "stat": "3PA", "comparator": "at_or_above"},
        {"base": "height", "groups": ["Big"]},
    ],
)
async def test_a_bad_position_or_average_qualifier_is_refused_by_the_input_schema(call, transport, qualifier):
    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": [qualifier]})

    assert result.is_error
    assert transport.requests == []


async def test_a_second_position_qualifier_is_refused_before_any_request(call, transport):
    qualifiers = [{"base": "position", "groups": ["Big"]}, {"base": "position", "groups": ["Wing"]}]

    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": qualifiers})

    assert result.is_error
    assert text_of(result) == "A Target holds at most one Position Qualifier; name every group in it."
    assert transport.requests == []


async def test_a_per_36_average_with_a_whole_number_threshold_reads_without_decimals(call):
    qualifiers = [{"base": "season_average", "stat": "3PA/36", "comparator": "at_or_below", "threshold": 2}]
    body = _position_body(without_position=0)
    body["target"]["qualifiers"] = qualifiers
    del body["summary"]["players_without_position"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": qualifiers}, via=via)

    assert via.preview_bodies() == [{"opponent": "OKC", "qualifiers": qualifiers, "season": "2025-26"}]
    assert result.structured_content["draft"]["qualifiers"][0]["rule"] == "≤ 2"
    assert "Qualifiers: Season average 3PA/36 ≤ 2;" in text_of(result)


async def test_the_descriptions_and_schema_name_a_qualifier_as_a_rule_a_player_must_meet(
    server_for, transport
):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    for name in ("backtest_draft_target", "save_target"):
        description = tools[name].description
        assert "a rule a player must meet" in description
        assert "Position of Guard, Wing or Big" in description or "a Position (`position`" in description
    bases = {
        d["properties"]["base"]["const"]
        for d in tools["backtest_draft_target"].input_schema["$defs"].values()
        if "const" in d.get("properties", {}).get("base", {})
    }
    assert bases == {
        "shot_zones",
        "play_types",
        "shot_types",
        "assist_locations",
        "position",
        "season_average",
    }


@pytest.mark.parametrize(
    ("threshold", "shown"), [(0.004, "0.004"), (1e-11, "0.00000000001"), (0.123456789012, "0.123456789012")]
)
async def test_a_small_average_threshold_is_sent_and_shown_at_its_own_precision(call, threshold, shown):
    qualifiers = [
        {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": threshold}
    ]
    body = _position_body(without_position=0)
    body["target"]["qualifiers"] = qualifiers
    del body["summary"]["players_without_position"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": qualifiers}, via=via)

    assert via.preview_bodies() == [{"opponent": "OKC", "qualifiers": qualifiers, "season": "2025-26"}]
    assert result.structured_content["draft"]["qualifiers"][0]["rule"] == f"≥ {shown}"
    assert f"Qualifiers: Season average 3PA ≥ {shown};" in text_of(result)


async def test_a_zero_average_threshold_is_accepted_and_sent(call):
    qualifiers = [{"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": 0}]
    body = _position_body(without_position=0)
    body["target"]["qualifiers"] = qualifiers
    del body["summary"]["players_without_position"]
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})

    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": qualifiers}, via=via)

    assert not result.is_error
    assert via.preview_bodies() == [{"opponent": "OKC", "qualifiers": qualifiers, "season": "2025-26"}]
    assert "Qualifiers: Season average 3PA ≥ 0;" in text_of(result)


@pytest.mark.parametrize("threshold", [float("nan"), float("inf"), float("-inf")])
def test_the_schema_refuses_a_nonfinite_average_threshold_as_not_a_finite_number(threshold):
    # JSON cannot carry NaN or inf (the client sends null), so the finite check is exercised on the
    # model the tool schema is built from: the refusal is the schema's own `finite_number`.
    from pydantic import ValidationError

    from statsplus_mcp.tools.backtest import SeasonAverageQualifier

    with pytest.raises(ValidationError) as refusal:
        SeasonAverageQualifier(
            base="season_average", stat="3PA", comparator="at_or_above", threshold=threshold
        )

    assert [(e["type"], e["loc"]) for e in refusal.value.errors()] == [("finite_number", ("threshold",))]


async def test_a_null_average_threshold_is_refused_at_the_threshold_before_any_request(call, transport):
    qualifier = {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": None}

    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": [qualifier]})

    assert result.is_error
    assert "qualifiers.0.season_average.threshold" in text_of(result)
    assert transport.requests == []


# --- Last season's Diet decides a thin Base (crf04/statsplus#417) ------------------------------------

FALLBACK_LIMIT = (
    "Limit: Players fit on their own Diet shares for the Backtest season; where that Diet is thin, the "
    "2025-26 shares decide, and each such share is labelled."
)
OLD_LIMIT = (
    "Limit: Players fit on their season Diet shares; players whose Diet is thin are left out, as in the Lab."
)


def _diet_seasons_preview(season: str, *diet_seasons: str | None) -> dict:
    """A Backtest whose players' Corner 3 shares came from these seasons, in fixture order (LeBron, Bane)."""
    body = _preview(season=season, season_reason="requested", published_season="2026-27", today=None)
    for player, diet_season in zip(body["players"], diet_seasons, strict=True):
        player["shares"] = [{**share, "diet_season": diet_season} for share in player["shares"]]
    return body


async def test_a_share_read_from_last_seasons_diet_is_labelled_with_its_season(call):
    preview = _diet_seasons_preview("2026-27", "2025-26", "2026-27")

    result = await call(
        "backtest_draft_target", {**NO_DEFENDER, "season": "2026-27"}, via=_transport(preview)
    )

    lines = text_of(result).splitlines()
    assert (
        "  LeBron James (LAL): 2 games, 68.0 minutes (34.0 a game; season 34.0 a game) vs OKC in 2026-27; "
        "Corner 3 42% (league 20%) (2025-26 Diet); change vs his own 2026-27 season: PTS raw +1.0, PTS/36 per-36 "
        "+1.1, 3PA raw +0.5, 3PA/36 per-36 +0.5."
    ) in lines
    assert (
        "  Desmond Bane (MEM): 1 game, 30.0 minutes (30.0 a game; season 32.0 a game) vs OKC in 2026-27; "
        "Corner 3 40% (league 20%); change vs his own 2026-27 season: PTS raw -2.0, PTS/36 per-36 -1.1, 3PA raw "
        "+2.4, 3PA/36 per-36 +3.4."
    ) in lines
    assert lines[-1] == FALLBACK_LIMIT
    assert OLD_LIMIT not in lines
    shares = [p["shares"] for p in result.structured_content["players"]]
    assert shares == [
        [{"slice": "Corner 3", "share": "42%", "league_average": "20%", "diet_season": "2025-26"}],
        [{"slice": "Corner 3", "share": "40%", "league_average": "20%"}],
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_fallback_label_names_the_shares_own_season(call):
    preview = _diet_seasons_preview("2026-27", "2024-25", "2026-27")

    result = await call(
        "backtest_draft_target", {**NO_DEFENDER, "season": "2026-27"}, via=_transport(preview)
    )

    assert "Corner 3 42% (league 20%) (2024-25 Diet); change vs his own 2026-27 season" in text_of(result)


async def test_the_qualifiers_league_average_is_the_backtest_seasons_when_a_player_has_it(call):
    preview = _diet_seasons_preview("2026-27", "2025-26", "2026-27")
    preview["players"][0]["shares"][0]["league_average_share"] = 0.25

    result = await call(
        "backtest_draft_target", {**NO_DEFENDER, "season": "2026-27"}, via=_transport(preview)
    )

    assert result.structured_content["draft"]["qualifiers"][0]["league_share"] == "20%"
    assert "Corner 3 42% (league 25%) (2025-26 Diet)" in text_of(result)


async def test_a_league_average_only_last_seasons_shares_carry_names_that_season(call):
    preview = _diet_seasons_preview("2026-27", "2025-26", "2025-26")

    result = await call(
        "backtest_draft_target", {**NO_DEFENDER, "season": "2026-27"}, via=_transport(preview)
    )

    assert "Shot zones Corner 3 ≥ 40% (league average 20%, 2025-26 Diet)" in text_of(result)


@pytest.mark.parametrize(
    ("season", "diet_seasons", "limit"),
    [
        # Every share is this season's: the new rule still applies to a 2026-27 Backtest.
        ("2026-27", ("2026-27", "2026-27"), FALLBACK_LIMIT),
        # A 2025-26 Backtest has no earlier season to fall back to.
        ("2025-26", ("2025-26", "2025-26"), OLD_LIMIT),
    ],
)
async def test_a_share_from_the_backtest_season_reads_unlabelled(call, season, diet_seasons, limit):
    preview = _diet_seasons_preview(season, *diet_seasons)

    result = await call("backtest_draft_target", {**NO_DEFENDER, "season": season}, via=_transport(preview))

    text = text_of(result)
    assert "Diet)" not in text
    assert f"Corner 3 42% (league 20%); change vs his own {season} season" in text
    assert text.splitlines()[-1] == limit
    assert all("diet_season" not in s for p in result.structured_content["players"] for s in p["shares"])


@pytest.mark.parametrize("season", ["2025-26", "2026-27"])
async def test_a_backtest_without_diet_seasons_reads_as_before(call, season):
    preview = _preview(season=season, season_reason="requested", published_season="2026-27", today=None)

    result = await call("backtest_draft_target", {**NO_DEFENDER, "season": season}, via=_transport(preview))

    text = text_of(result)
    assert text.splitlines()[-1] == OLD_LIMIT
    assert "Diet)" not in text
    assert result.structured_content["players"][0]["shares"] == [
        {"slice": "Corner 3", "share": "42%", "league_average": "20%"}
    ]
