"""backtest_draft_target over an in-process MCP client, against the fixture /api (crf04/statsplus-mcp#10)."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load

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
        "Corner 3 ≥ 40%; Conditions: OKC games where Chet Holmgren played under 20 minutes). Nothing was saved.",
        "2025-26 default season record: 2 players fit, over 3 games against OKC; OKC games: played 12, kept 3 "
        "by the Conditions.",
        "2025-26 summary (graded by PTS; columns PTS, PTS/36, 3PA, 3PA/36): PTS 0.0 vs own average (33% of games "
        "at or above it); PTS/36 +0.4 vs own average (33% of games at or above it); 3PA +1.1 vs own average (67% "
        "of games at or above it); 3PA/36 +1.5 vs own average (67% of games at or above it).",
        "  LeBron James (LAL): 2 games vs OKC in 2025-26; Corner 3 42% (league 20%); vs own 2025-26 average: "
        "PTS +1.0, PTS/36 +1.1, 3PA +0.5, 3PA/36 +0.5.",
        "  Desmond Bane (MEM): 1 game vs OKC in 2025-26; Corner 3 40% (league 20%); vs own 2025-26 average: "
        "PTS -2.0, PTS/36 -1.1, 3PA +2.4, 3PA/36 +3.4.",
        "Today: OKC plays in LAL @ OKC (scheduled, 7:30 PM ET); 1 opposing player fitting every Qualifier.",
        "Proxy: Outcomes are box-score proxies for the Qualifier slices, not slice-level results. Base columns are "
        "whole-game box-score stats, and /36 columns are derived from minutes. A Corner 3 Qualifier therefore "
        "reads as points and three-point attempts rather than as corner threes.",
        "Per-game rows are not listed: use query_game_logs for a player's games.",
        "Limit: Players fit on their season Diet shares; players whose Diet is thin are left out, as in the Lab.",
    ]
    # The defender name became the opponent's canonical id, and the one write-free POST is the only POST.
    assert [(r.method, r.url.path) for r in transport.requests] == [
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
    assert transport.preview_bodies() == [{"opponent": "OKC", "qualifiers": [CORNER_3]}]
    assert transport.paths() == ["/api/user/targets/preview"]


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
        "2025-26 summary (graded by PTS; columns PTS, PTS/36, 3PA, 3PA/36): no games to compare with own averages."
    )


async def test_requested_columns_are_sent_and_read_the_labs_way(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["REB", "PTS"], "graded_by": "REB"})

    assert transport.preview_bodies()[0]["stat_preferences"] == {
        "columns": ["REB", "PTS"],
        "graded_by": "REB",
    }
    data = result.structured_content
    # REB is not a backend default column: game rebounds minus season totals / season games, as the Lab does.
    # LeBron 8 and 6 against 450/60 = 7.5 -> -0.5; Bane 4 against 220/50 = 4.4 -> -0.4; graded by REB.
    assert [(p["name"], p["vs_own_average"]) for p in data["players"]] == [
        (
            "Desmond Bane",
            [{"column": "REB", "mean_difference": "-0.4"}, {"column": "PTS", "mean_difference": "-2.0"}],
        ),
        (
            "LeBron James",
            [{"column": "REB", "mean_difference": "-0.5"}, {"column": "PTS", "mean_difference": "+1.0"}],
        ),
    ]
    # Over all three games (+0.5, -1.5, -0.4): mean -0.47, one at or above; PTS is the backend's own.
    assert data["summary"]["columns"] == [
        {"column": "REB", "mean_difference": "-0.5", "games_at_or_above": "33%"},
        {"column": "PTS", "mean_difference": "0.0", "games_at_or_above": "33%"},
    ]


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        # LeBron: 11/20 = 55% and 8/18 = 44.4% against 570/1140 = 50%: +5.0 and -5.6.
        ("FG%", "-0.3"),
        # 30 / (2 x (20 + 0.44 x 6)) = 66.3% and 22 / (2 x (18 + 0.44 x 4)) = 55.7% against
        # 1500 / (2 x (1140 + 0.44 x 300)) = 59.0%: +7.3 and -3.3.
        ("TS%", "+2.0"),
        # PRA 47 and 35 against (1500 + 450 + 480) / 60 = 40.5.
        ("PRA", "+0.5"),
        # FGA - 3PA: 12 and 13 against (1140 - 360) / 60 = 13.
        ("FG2A", "-0.5"),
        # REB per 36: 8 and 6 over 34 minutes against 450 / 2040 x 36 = 7.94.
        ("REB/36", "-0.5"),
    ],
)
async def test_derived_columns_follow_the_labs_arithmetic(call, column, expected):
    result = await call("backtest_draft_target", {**DRAFT, "columns": [column]})

    lebron = next(p for p in result.structured_content["players"] if p["name"] == "LeBron James")
    assert lebron["vs_own_average"] == [{"column": column, "mean_difference": expected}]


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
    columns = {
        **load("targets-preview-okc.json")["summary"]["columns"],
        "3PA": {"mean_difference": None, "over_average_share": None},
    }
    via = _preview_with(summary={"players": 2, "games": 3, "columns": columns})

    result = await call("backtest_draft_target", DRAFT, via=via)

    assert text_of(result).splitlines()[2] == (
        "2025-26 summary (graded by PTS; columns PTS, PTS/36, 3PA, 3PA/36): PTS 0.0 vs own average (33% of games "
        "at or above it); PTS/36 +0.4 vs own average (33% of games at or above it); 3PA has no games to compare "
        "with own average; 3PA/36 +1.5 vs own average (67% of games at or above it)."
    )


async def test_an_opponent_tricode_is_never_read_as_the_start_of_a_team_name(call, transport):
    # "ORL" is also the start of "New Orleans"; the exact tricode names Orlando.
    result = await call("backtest_draft_target", {"opponent": "ORL", "qualifiers": [CORNER_3]})

    assert not result.is_error
    assert transport.preview_bodies() == [{"opponent": "ORL", "qualifiers": [CORNER_3]}]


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
    assert text_of(result) == "StatsPlus returned an error (400 invalid_input): Unknown slice."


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
    lebron["season_averages"]["PTS"] = 30.0 - margin_points
    body["players"] = [lebron]
    return FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})


@pytest.mark.parametrize(
    ("margin", "shown"), [(1.25, "+1.3"), (-1.25, "-1.3"), (0.04, "0.0"), (-0.04, "0.0")]
)
async def test_margins_round_like_the_labs_to_fixed(call, margin, shown):
    # 1.25 is exact in binary: JavaScript's toFixed(1) gives 1.3 where Python's round gives 1.2.
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["PTS"]}, via=_one_game_preview(margin))

    assert result.structured_content["players"][0]["vs_own_average"] == [
        {"column": "PTS", "mean_difference": shown}
    ]


async def test_duplicate_columns_read_once_as_the_backend_normalizes_them(call, transport):
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["REB", "PTS", "REB"]})

    assert result.structured_content["columns"] == ["REB", "PTS"]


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
UNSENT = (
    "Today: StatsPlus sent no fit count (OKC may have no game on the current Slate, or this Backtest read "
    "retained data, which says nothing about today's players)."
)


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
            "2025-26 default season record: 2 players fit, over 3 games against OKC",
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
            "2025-26 record, because 2026-27 has no games yet: 2 players fit, over 3 games against OKC",
            PAST,
        ),
        (
            {"season_reason": "requested", "published_season": "2026-27", "today": None},
            "2025-26 record, as requested: 2 players fit, over 3 games against OKC",
            PAST,
        ),
        (
            {"season_reason": "requested", "published_season": "2025-26", "today": None},
            "2025-26 record, as requested: 2 players fit, over 3 games against OKC",
            UNSENT,
        ),
    ],
)
async def test_each_season_reason_is_worded_with_the_numbers(call, changes, basis, today_line):
    result = await call("backtest_draft_target", NO_DEFENDER, via=_transport(_preview(**changes)))

    lines = text_of(result).splitlines()
    assert lines[1] == basis + "; OKC games: played 12, kept 3 by the Conditions."
    assert today_line in lines


async def test_an_explicit_season_is_passed_through(call, transport):
    await call("backtest_draft_target", {**NO_DEFENDER, "season": "2025-26"})

    assert transport.preview_bodies() == [{**NO_DEFENDER, "season": "2025-26"}]
    assert transport.paths() == ["/api/user/targets/preview"]


async def test_a_requested_season_also_selects_the_defender_roster(call, transport):
    await call("backtest_draft_target", {**DRAFT, "season": "2025-26"})

    rosters = [r for r in transport.requests if r.url.path == "/api/teams/OKC/season-minutes"]
    assert [dict(r.url.params) for r in rosters] == [{"season": "2025-26"}]
    assert transport.preview_bodies()[0]["season"] == "2025-26"


@pytest.mark.parametrize(
    ("reason", "basis"),
    [
        ("default", "2025-26 default season record: 2 players fit"),
        # A backend from before the fixed season pair.
        ("fallback_no_games", "2025-26 record, because 2026-27 has no games yet: 2 players fit"),
    ],
)
async def test_a_default_defender_backtest_reads_the_rosters_season_and_reason(call, reason, basis):
    # With 2026-27 published, the roster's omitted season is 2025-26, where the defender played; the
    # Backtest is pinned to that season and keeps the roster's reason for it, not "requested".
    roster = _roster_with(season="2025-26", season_reason=reason, published_season="2026-27")
    preview = _preview(season_reason="requested", published_season="2026-27", today=None)
    via = _transport(preview, roster)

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
        "That season's data is unavailable, so there is no Backtest to report: StatsPlus cannot read the "
        f"2025-26 {stream} data. This is not a finding that nobody fits."
    )


@pytest.mark.parametrize("published", ["2025-26", "2026-27"])
async def test_an_unavailable_2026_27_points_to_the_default_season(call, published):
    via = FixtureTransport({"/user/targets/preview": lambda request: _unavailable("2026-27", published)})

    result = await call("backtest_draft_target", {**NO_DEFENDER, "season": "2026-27"}, via=via)

    assert result.is_error
    assert text_of(result) == (
        "That season's data is unavailable, so there is no Backtest to report: StatsPlus cannot read the "
        "2026-27 grouped_shot_types data. The 2025-26 default season may be read by omitting `season`. This "
        "is not a finding that nobody fits."
    )


async def test_an_unavailable_default_season_points_nowhere(call):
    # Even with 2025-26 published, 2024-25 is never offered.
    via = FixtureTransport({"/user/targets/preview": lambda request: _unavailable("2025-26", "2025-26")})

    result = await call("backtest_draft_target", NO_DEFENDER, via=via)

    assert text_of(result) == (
        "That season's data is unavailable, so there is no Backtest to report: StatsPlus cannot read the "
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
    assert "2025-26 default season" in tool.description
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
async def test_a_thin_2026_27_points_to_the_default_season(call, season, played, thin):
    preview = _preview(
        season=season,
        season_reason="requested",
        published_season="2026-27",
        games_considered={"kept": played, "played": played},
    )

    result = await call("backtest_draft_target", {**NO_DEFENDER, "season": season}, via=_transport(preview))

    hint = "the 2025-26 default season is available by omitting `season`."
    text = text_of(result)
    lines = text.splitlines()
    assert (f"Limit: OKC has played {played} games in {season}; {hint}" in lines) is (thin and played > 0)
    if played == 0:
        empty = f"Limit: OKC has played no Regular Season games in {season} yet, so the Backtest is empty"
        assert (empty + (f"; {hint}" if thin else ".")) in lines
    assert ("default season is available" in text) is thin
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
