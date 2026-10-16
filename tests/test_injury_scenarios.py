"""get_injury_scenarios (crf04/statsplus-mcp#71, crf04/statsplus#220), run against the fixture /api.

The fixture is the 2026-04-10 report's three scenarios, all for DET @ CHA: Brandon Miller (Out, the report's
name matched no player), Jalen Duren (Out) and Cade Cunningham (Questionable). The numbers are invented; the
shapes follow crf04/statsplus-backend#429's docs/API_DOCUMENTATION.md.
"""

from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest

from fixture_api import TODAY, FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
CADE = "Cade Cunningham (DET, Questionable, report time 2026-04-10T17:00:00-04:00)"
DUREN = "Jalen Duren (DET, Out, report time 2026-04-10T17:00:00-04:00)"
MILLER = "Brandon Miller (CHA, Out, report time 2026-04-10T17:00:00-04:00)"
HARRIS_PTS = (
    "Tobias Harris PTS, if Cade Cunningham (Questionable) sits: avg 19.2 in 5 games without him (2025-26) vs "
    "15.1 in 30 games with him (2025-26), +27%; per 36 21.4 in 420 off-floor minutes (2025-26) vs 17 in 1200 "
    "on-floor minutes (2025-26), +26%; beat 17.5 (prizepicks) in 4 of 5 games without him; context MIN 27.9 "
    "with him vs 31.4 without, FGA 11.2 with him vs 13.8 without, usage 21.5% on floor vs 24.8% off floor."
)
THOMPSON_REB = (
    "Ausar Thompson REB, if Cade Cunningham (Questionable) sits: avg 5.9 in 4 games without him (2025-26) vs "
    "7.4 in 28 games with him (2025-26), -20%; per 36 7.7 in 310 off-floor minutes (2025-26) vs 9.2 in 900 "
    "on-floor minutes (2025-26), -16%; beat 6.5 (prizepicks) in 1 of 4 games without him; context MIN 25 "
    "with him vs 25.4 without, FGA 9 with him vs 9.5 without, usage 17% on floor vs 17.4% off floor; the "
    "on/off split is a stale cached copy."
)
HARRIS_PRA = (
    "Tobias Harris PRA, if Cade Cunningham (Questionable) sits: avg 29.9 in 5 games without him (2025-26) vs "
    "24.6 in 30 games with him (2025-26), +22%; per 36 33.2 in 420 off-floor minutes (2025-26) vs 27 in 1200 "
    "on-floor minutes (2025-26), +23%; beat 28.5 (prizepicks) in 3 of 5 games without him; context MIN 27.9 "
    "with him vs 31.4 without, FGA 11.2 with him vs 13.8 without, usage 21.5% on floor vs 24.8% off floor."
)
STEWART_REB = (
    "Isaiah Stewart REB, with Jalen Duren (Out): avg 6.4 in 6 games without him (2025-26) vs 4.1 in 25 games "
    "with him (2025-26), +56%; per 36 10.2 in 260 off-floor minutes (2025-26) vs 7.9 in 600 on-floor minutes "
    "(2025-26), +29%; beat 5.5 (prizepicks) in 4 of 6 games without him; context MIN 22 with him vs 29.5 "
    "without, FGA 6.5 with him vs 7.4 without, usage 14.5% on floor vs 17.2% off floor."
)


def text_of(result) -> str:
    return result.content[0].text


def lines_of(result) -> list[str]:
    return strip_opening(text_of(result)).splitlines()


def scenarios_with(mutate, *, slate=None) -> FixtureTransport:
    body = load("injury-scenarios-2026-04-10.json")
    mutate(body)
    routes = {"/injury_scenarios": lambda r: httpx.Response(200, json=deepcopy(body))}
    if slate is not None:
        routes["/games/slate"] = lambda r: httpx.Response(200, json=slate)
    return FixtureTransport(routes)


def error(code: str, status: int = 503, path: str = "/injury_scenarios") -> FixtureTransport:
    body = {"error": {"code": code, "message": "The upstream is not available."}}
    return FixtureTransport({path: lambda r: httpx.Response(status, json=body)})


def rows_of(body, player: str, branch: str = "sits"):
    scenario = next(s for s in body["scenarios"] if s["injured"]["player"] == player)
    return next(b for b in scenario["branches"] if b["branch"] == branch)["rows"]


# --- the answer ---------------------------------------------------------------


async def test_flagged_spots_lead_grouped_by_game_then_each_player_is_summarised(call, transport):
    result = await call("get_injury_scenarios", {"date": DATE})

    assert lines_of(result) == [
        "2026-04-10 Injury Scenarios: 3 players listed Questionable, Doubtful or Out, 4 flagged spots.",
        "DET @ CHA, 2026-04-10: 4 flagged spots.",
        STEWART_REB,
        HARRIS_PTS,
        HARRIS_PRA,
        THOMPSON_REB,
        f"{MILLER}: no branches; the report's name matched no player in the Athlete Catalog, so there are no rows.",
        f"{DUREN}: branch sits only; 1 rotation teammate; 5 scored rows: 1 flagged, 0 insufficient, 0 without "
        "complete on/off evidence, 4 not flagged.",
        f"{CADE}: branches plays and sits (if he plays, a teammate's baseline is his with-him figure); "
        "3 rotation teammates; 15 scored rows: 3 flagged, 6 insufficient, 1 without complete on/off evidence, "
        "5 not flagged.",
        "Limit: A flag means the full-game split and the on/off per-36 split both moved at least 10% the same "
        "way against the teammate's baseline with the injured player; it reports two past samples, not a "
        "forecast.",
        "Limit: Off-floor minutes skew toward bench lineups, so read the on/off split beside the full-game "
        "split, never alone. A split under 3 games without him or under 150 off-floor minutes is "
        "insufficient and never flagged.",
        "Limit: Some rows: the on/off split is a stale cached copy.",
        "Limit: Some rows: the on/off split is not cached yet; the scheduled warm fills it, so ask again later.",
    ]
    assert transport.injury_scenarios_params() == [{"date": DATE}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_questionable_player_has_both_branches_and_an_out_player_only_sits(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    branches = {s["player"]: s["branches"] for s in result.structured_content["games"][0]["scenarios"]}
    assert branches == {
        "Brandon Miller": [],
        "Jalen Duren": ["sits"],
        "Cade Cunningham": ["plays", "sits"],
    }


async def test_a_spot_keeps_both_shifts_with_samples_spans_and_the_line_record(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    spot = result.structured_content["games"][0]["spots"][1]
    assert spot == {
        "teammate": "Tobias Harris",
        "market": "PTS",
        "injured": "Cade Cunningham",
        "status": "Questionable",
        "with_him": {
            "avg": 15.1,
            "games": 30,
            "season_span": "2025-26",
            "per36": 17.0,
            "on_floor_minutes": 1200,
            "on_floor_season_span": "2025-26",
        },
        "without": {"avg": 19.2, "games": 5, "season_span": "2025-26"},
        "off_floor": {"per36": 21.4, "off_floor_minutes": 420, "season_span": "2025-26"},
        "shift": {"full_game": 0.2715, "on_off_per36": 0.2588},
        "line": {"value": 17.5, "source": "prizepicks", "beat": 4, "of": 5},
        "context": {
            "MIN": {"with_him": 27.9, "without": 31.4},
            "FGA": {"with_him": 11.2, "without": 13.8},
            "USG": {"on_floor": 21.5, "off_floor": 24.8},
        },
        "limits": [],
    }


async def test_unflagged_and_insufficient_rows_are_counts_never_spots(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    spots = result.structured_content["games"][0]["spots"]
    assert [(s["teammate"], s["market"]) for s in spots] == [
        ("Isaiah Stewart", "REB"),
        ("Tobias Harris", "PTS"),
        ("Tobias Harris", "PRA"),
        ("Ausar Thompson", "REB"),
    ]
    assert result.structured_content["games"][0]["scenarios"][2]["tally"] == {
        "scored_rows": 15,
        "flagged_rows": 3,
        "insufficient_rows": 6,
        "incomplete_rows": 1,
        "unflagged_rows": 5,
    }


async def test_only_flagged_games_lead_the_slate_order(call):
    def mutate(body):
        # Miller (no flagged spots) stays on DET @ CHA; the flagged players move to BOS @ WAS.
        for scenario in body["scenarios"][1:]:
            scenario["injured"]["game_id"] = "0022501152"

    result = await call("get_injury_scenarios", {"date": DATE}, via=scenarios_with(mutate))

    headers = [line for line in lines_of(result) if ", 2026-04-10: " in line]
    assert headers == ["BOS @ WAS, 2026-04-10: 4 flagged spots.", "DET @ CHA, 2026-04-10: 0 flagged spots."]


# --- limits stated with the number they qualify -------------------------------


async def test_a_stale_report_and_a_missing_line_are_stated_on_the_spot_line(call):
    def mutate(body):
        for row in rows_of(body, "Cade Cunningham"):
            if row["player"] == "Tobias Harris" and row["market"] == "PTS":
                row["line"] = None
                row["limits"] = ["no_line", "stale_report"]
        body["scenarios"][2]["limits"] = ["stale_report"]

    result = await call("get_injury_scenarios", {"date": DATE}, via=scenarios_with(mutate))

    lines = lines_of(result)
    assert (
        "Tobias Harris PTS, if Cade Cunningham (Questionable) sits: avg 19.2 in 5 games without him (2025-26) "
        "vs 15.1 in 30 games with him (2025-26), +27%; per 36 21.4 in 420 off-floor minutes (2025-26) vs 17 "
        "in 1200 on-floor minutes (2025-26), +26%; context MIN 27.9 with him vs 31.4 without, FGA 11.2 with "
        "him vs 13.8 without, usage 21.5% on floor vs 24.8% off floor; no posted line for this market today; "
        "the injury report is stale (not refreshed for over 45 minutes before tip-off)." in lines
    )
    cade = next(line for line in lines if line.startswith("Cade Cunningham ("))
    assert cade.endswith(
        "5 not flagged; the injury report is stale (not refreshed for over 45 minutes before tip-off); say "
        "its report time with his status."
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_stale_on_off_split_stays_flagged_and_says_so_beside_its_numbers(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    assert THOMPSON_REB in lines_of(result)
    assert result.structured_content["games"][0]["spots"][3]["limits"] == [
        "the on/off split is a stale cached copy"
    ]


async def test_an_on_off_split_that_is_not_warmed_is_counted_not_flagged_and_explained(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    assert (
        "Limit: Some rows: the on/off split is not cached yet; the scheduled warm fills it, so ask again later."
        in lines_of(result)
    )
    assert "Ausar Thompson PTS" not in text_of(result)


# --- empty day, filters, errors -----------------------------------------------


async def test_a_day_with_no_scenarios_says_nobody_is_listed_not_that_nobody_is_hurt(call):
    result = await call("get_injury_scenarios", {"date": "2026-04-11"})

    assert not result.is_error
    assert lines_of(result)[0] == "2026-04-11 Injury Scenarios: no scenarios."
    assert lines_of(result)[-1] == (
        "Limit: No Injury Scenario for 2026-04-11: nobody matching is listed Questionable, Doubtful or Out, or "
        "no report is stored yet. That does not mean no one is hurt."
    )
    assert result.structured_content["games"] == []


async def test_a_game_filter_sends_the_games_id_and_names_the_game(call, transport):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "Pistons at Hornets"})

    assert transport.injury_scenarios_params() == [{"date": DATE, "game_id": "0022501151"}]
    assert lines_of(result)[0] == (
        "2026-04-10 Injury Scenarios for DET @ CHA: 3 players listed Questionable, Doubtful or Out, "
        "4 flagged spots."
    )
    assert result.structured_content["game"] == "DET @ CHA"


async def test_a_game_that_is_not_on_the_slate_lists_the_slates_games_and_asks_for_no_scenarios(
    call, transport
):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "Lakers at Celtics"})

    assert lines_of(result) == [
        '"Lakers at Celtics" does not name exactly one game on the 2026-04-10 Slate. Games: DET @ CHA, BOS @ WAS.'
    ]
    assert transport.injury_scenarios_params() == []


async def test_a_player_filter_sends_the_name_and_keeps_one_scenario(call, transport):
    result = await call("get_injury_scenarios", {"date": DATE, "player": "jalen duren"})

    assert transport.injury_scenarios_params() == [{"date": DATE, "player": "jalen duren"}]
    assert lines_of(result)[:3] == [
        "2026-04-10 Injury Scenarios for jalen duren: 1 players listed Questionable, Doubtful or Out, "
        "1 flagged spot.",
        "DET @ CHA, 2026-04-10: 1 flagged spot.",
        STEWART_REB,
    ]


async def test_an_unmatched_player_says_the_name_must_be_the_reports_full_name(call):
    result = await call("get_injury_scenarios", {"date": DATE, "player": "Cade"})

    assert lines_of(result)[-1] == (
        "Limit: No Injury Scenario for 2026-04-10 and Cade: nobody matching is listed Questionable, Doubtful "
        "or Out, or no report is stored yet; a player is matched by his full name as the report spells it. "
        "That does not mean no one is hurt."
    )


@pytest.mark.parametrize("code", ["provider_unavailable", "query_timeout"])
async def test_unavailable_scenarios_are_data_to_state_not_an_error(call, code):
    result = await call("get_injury_scenarios", {"date": DATE}, via=error(code))

    assert not result.is_error
    assert lines_of(result) == [
        "2026-04-10 Injury Scenarios: unavailable.",
        f"Limit: Injury Scenarios are unavailable ({code}); say so, and do not infer that no one is injured or "
        "that no teammate's role changes.",
    ]
    assert result.structured_content["unavailable"] == code


async def test_another_backend_error_is_a_tool_error(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=error("invalid_token", 401))

    assert result.is_error
    assert "invalid_token" in text_of(result)


async def test_games_are_named_by_team_when_the_slate_cannot_be_read(call):
    transport = FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(
                503, json={"error": {"code": "query_timeout", "message": "x"}}
            )
        }
    )

    result = await call("get_injury_scenarios", {"date": DATE}, via=transport)

    lines = lines_of(result)
    assert lines[1] == "DET game, 2026-04-10: 4 flagged spots."
    assert "CHA game, 2026-04-10: 0 flagged spots." in lines
    assert "Limit: The Slate could not be read, so games are named by the injured player's team." in lines


async def test_no_game_or_player_id_reaches_the_result(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    blob = json.dumps(result.structured_content) + text_of(result)
    for hidden in ("0022501151", "1630595", "202699", "player_id", "game_id"):
        assert hidden not in blob


async def test_omitting_the_date_asks_for_todays_slate(call, transport):
    await call("get_injury_scenarios", {})

    assert transport.injury_scenarios_params() == [{"date": TODAY.isoformat()}]
