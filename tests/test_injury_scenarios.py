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

    lines = lines_of(result)
    assert lines[:6] + lines[-5:] == [
        "2026-04-10 Injury Scenarios: 3 players listed Questionable, Doubtful or Out, 4 flagged spots.",
        "DET @ CHA, 2026-04-10: 4 flagged spots.",
        STEWART_REB,
        HARRIS_PTS,
        HARRIS_PRA,
        THOMPSON_REB,
        "Limit: A flag means the full-game split and the on/off per-36 split both moved at least 10% the same "
        "way against the teammate's baseline with the injured player; it reports two past samples, not a "
        "forecast.",
        "Limit: Off-floor minutes skew toward bench lineups, so read the on/off split beside the full-game "
        "split, never alone. A split under 3 games without him or under 150 off-floor minutes is "
        "insufficient and never flagged.",
        "Limit: Rows that are not flagged are named without figures; call again with `player=` for their "
        "figures.",
        "Limit: Some rows: the on/off split is a stale cached copy.",
        "Limit: Some rows: the on/off split is not fetched for a whole Slate or game; call again with "
        "`player=` for Cade Cunningham to fetch it.",
    ]
    assert lines[6:8] == [
        f"{MILLER}: no branches; the report's name matched no player in the Athlete Catalog, so there are no rows.",
        f"{DUREN}: branch sits only; 1 rotation teammate; 5 scored rows: 1 flagged, 0 insufficient, 0 without "
        "complete on/off evidence, 4 not flagged.",
    ]
    # The Slate's two games are read one by one (tests/test_injury_scenarios_per_game.py).
    assert sorted(transport.injury_scenarios_params(), key=lambda p: p["game_id"]) == [
        {"date": DATE, "game_id": "0022501151"},
        {"date": DATE, "game_id": "0022501152"},
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_every_unflagged_scored_row_keeps_its_evidence_and_limits(call):
    result = await call("get_injury_scenarios", {"date": DATE, "player": "Cade Cunningham"})

    lines = lines_of(result)
    cade = lines.index(next(line for line in lines if line.startswith("Cade Cunningham (")))
    assert lines[cade] == (
        f"{CADE}: branches plays and sits (if he plays, a teammate's baseline is his with-him figure); "
        "3 rotation teammates; 15 scored rows: 3 flagged, 6 insufficient, 1 without complete on/off evidence, "
        "5 not flagged."
    )
    rows = lines[cade + 1 : cade + 13]
    assert len(rows) == 12  # 15 scored - 3 flagged
    assert rows[0] == (
        "Tobias Harris REB, not flagged: avg 5.1 in 5 games without him (2025-26) vs 5 in 30 games with him "
        "(2025-26); per 36 5.5 in 420 off-floor minutes (2025-26) vs 5.6 in 1200 on-floor minutes (2025-26); "
        "shifts: full-game +2%, on/off -2%; beat 5.5 (prizepicks) in 2 of 5 games without him."
    )
    assert rows[1] == (
        "Tobias Harris AST, not flagged: avg 3.5 in 2 games without him (2025-26) vs 3.4 in 30 games with him "
        "(2025-26); per 36 3.9 in 420 off-floor minutes (2025-26) vs 3.8 in 1200 on-floor minutes (2025-26); "
        "beat 2.5 (prizepicks) in 1 of 2 games without him; insufficient (under 3 games without him or under "
        "150 off-floor minutes, so never flagged)."
    )
    assert rows[3] == (
        "Ausar Thompson PTS, not flagged: avg 11.4 in 4 games without him (2025-26) vs 11 in 28 games with him "
        "(2025-26); per 36 n/a in 0 off-floor minutes vs 13.8 in 900 on-floor minutes (2025-26); CourtAI has no line "
        "for this market today (it does not carry every book); the on/off split is not fetched for a whole Slate or game."
    )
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
        "him vs 13.8 without, usage 21.5% on floor vs 24.8% off floor; CourtAI has no line for this market today (it does not carry every book); "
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
        "Limit: Some rows: the on/off split is not fetched for a whole Slate or game; call again with "
        "`player=` for Cade Cunningham to fetch it." in lines_of(result)
    )
    assert "Ausar Thompson PTS, if" not in text_of(result)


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

    assert transport.injury_scenarios_params() == [{"date": DATE, "player": "Jalen Duren"}]
    assert lines_of(result)[:3] == [
        "2026-04-10 Injury Scenarios for Jalen Duren: 1 players listed Questionable, Doubtful or Out, "
        "1 flagged spot.",
        "DET @ CHA, 2026-04-10: 1 flagged spot.",
        STEWART_REB,
    ]


async def test_a_partial_name_resolves_against_the_report_and_the_full_name_is_sent(call, transport):
    result = await call("get_injury_scenarios", {"date": DATE, "player": "  cade "})

    assert transport.injury_scenarios_params() == [{"date": DATE, "player": "Cade Cunningham"}]
    assert lines_of(result)[0] == (
        "2026-04-10 Injury Scenarios for Cade Cunningham: 1 players listed Questionable, Doubtful or Out, "
        "3 flagged spots."
    )


async def test_a_player_the_report_does_not_list_is_named_with_who_is_listed(call, transport):
    result = await call("get_injury_scenarios", {"date": DATE, "player": "Ron Holland"})

    assert not result.is_error
    assert lines_of(result) == [
        "2026-04-10 Injury Scenarios: no scenario for Ron Holland.",
        'Limit: No player matching "Ron Holland" is listed Questionable, Doubtful or Out on 2026-04-10; that '
        "does not mean he is healthy.",
        "Listed with a scenario: Brandon Miller, Cade Cunningham, Jalen Duren.",
    ]
    assert transport.injury_scenarios_params() == []


async def test_namesakes_come_back_as_needs_choice_before_any_scenario_request(call, transport):
    report = load("injuries-2026-04-10.json")
    report["injuries"].append({**report["injuries"][1], "player": "Jalen Smith", "team": "CHA"})
    via = FixtureTransport({"/injuries": lambda r: httpx.Response(200, json=report)})

    result = await call("get_injury_scenarios", {"date": DATE, "player": "Jalen"}, via=via)

    assert result.structured_content == {
        "needs_choice": [{"name": "Jalen Duren", "team": "DET"}, {"name": "Jalen Smith", "team": "CHA"}],
        "reason": "ambiguous",
    }
    assert text_of(result).startswith('"Jalen" matches 2 players. Ask the user which one they mean:')
    assert "/api/injury_scenarios" not in via.paths()


async def test_a_listed_id_is_what_the_backend_is_sent(call):
    report = load("injuries-2026-04-10.json")
    report["injuries"][2]["player_id"] = 1630595
    via = FixtureTransport({"/injuries": lambda r: httpx.Response(200, json=report)})

    result = await call("get_injury_scenarios", {"date": DATE, "player": "Cade Cunningham (DET)"}, via=via)

    assert [dict(r.url.params) for r in via.requests if r.url.path.endswith("scenarios")] == [
        {"date": DATE, "player": "1630595"}
    ]
    assert lines_of(result)[1] == "DET @ CHA, 2026-04-10: 3 flagged spots."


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
    assert [line for line in lines if ", 2026-04-10: " in line] == [
        "CHA / DET game, 2026-04-10: 4 flagged spots."
    ]
    assert "Limit: The Slate could not be read, so games are named by the injured players' teams." in lines


async def test_no_game_or_player_id_reaches_the_result(call):
    result = await call("get_injury_scenarios", {"date": DATE})

    blob = json.dumps(result.structured_content) + text_of(result)
    for hidden in ("0022501151", "1630595", "202699", "player_id", "game_id"):
        assert hidden not in blob


async def test_omitting_the_date_asks_for_todays_slate(call, transport):
    await call("get_injury_scenarios", {})

    assert transport.injury_scenarios_params() == [{"date": TODAY.isoformat()}]


# --- the result size cap -----------------------------------------------------

PAIRS = [
    ("ATL", "BKN"), ("BOS", "CHI"), ("CLE", "DAL"), ("DEN", "DET"), ("GSW", "HOU"),
    ("IND", "LAC"), ("LAL", "MEM"), ("MIA", "MIL"), ("MIN", "NOP"), ("NYK", "OKC"),
    ("ORL", "PHI"), ("PHX", "POR"), ("SAC", "SAS"), ("TOR", "UTA"), ("WAS", "CHA"),
]  # fmt: skip


def large_slate(players: int = 20):
    """A 15-game Slate with `players` Questionable players (the fixture's Cade Cunningham scenario each), the
    k-th on game k % 15."""

    slate = load("slate-2026-04-10.json")
    template = slate["games"][0]
    slate["games"] = [
        {
            **template,
            "game_id": f"00225013{i:02d}",
            "away_team": {**template["away_team"], "tricode": away},
            "home_team": {**template["home_team"], "tricode": home},
        }
        for i, (away, home) in enumerate(PAIRS)
    ]
    cade = next(s for s in load("injury-scenarios-2026-04-10.json")["scenarios"] if s["branches"][1:])
    scenarios = []
    for k in range(players):
        scenario = deepcopy(cade)
        scenario["injured"]["player"] = f"Player {k:02d}"
        scenario["injured"]["game_id"] = f"00225013{k % 15:02d}"
        scenarios.append(scenario)
    scenarios.sort(key=lambda s: s["injured"]["game_id"])
    body = {"date": DATE, "scenarios": scenarios}
    return FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(200, json=slate),
            "/injury_scenarios": lambda r: httpx.Response(200, json=body),
        }
    )


async def test_a_large_slate_keeps_whole_games_in_order_and_names_the_rest(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=large_slate(players=90))

    assert not result.is_error
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < 150_000
    lines = lines_of(result)
    shown = [line.split(",")[0] for line in lines if ", 2026-04-10: " in line]
    assert shown == [f"{a} @ {h}" for a, h in PAIRS[:5]]
    assert [line for line in lines if line.startswith("Left out")] == [
        f"Left out for size: {a} @ {h}, 18 flagged spots, 6 players; call get_injury_scenarios "
        "again with game or player for it."
        for i, (a, h) in enumerate(PAIRS)
        if i >= 5
    ]
    assert result.structured_content["players"] == 90
    assert result.structured_content["flagged_spots"] == 270
    assert [g["game"] for g in result.structured_content["omitted"]] == [f"{a} @ {h}" for a, h in PAIRS[5:]]
    assert (
        "Limit: 10 of 15 games are left out to keep the result within its size limit; call again with `game=` or "
        "`player=` for them." in lines
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_one_game_over_the_budget_names_the_rows_it_leaves_without_figures(call, monkeypatch):
    from statsplus_mcp.tools import injury_scenarios

    monkeypatch.setattr(injury_scenarios, "BUDGET", 10_000)

    result = await call("get_injury_scenarios", {"date": DATE}, via=large_slate(players=1))

    lines = lines_of(result)
    assert lines[1] == "ATL @ BKN, 2026-04-10: 3 flagged spots."
    assert not any(", not flagged:" in line for line in lines)
    assert any(line.startswith("Player 00 (DET, Questionable") for line in lines)
    assert (
        "Limit: Rows that are not flagged are named without figures; call again with `player=` for their "
        "figures." in lines
    )
    assert [line for line in lines if line.startswith("With Player 00 out")] == [
        "With Player 00 out, not flagged (full-game and per-36 did not both move 10% the same way): "
        "Tobias Harris: REB, 3PM; Ausar Thompson: AST, PRA, 3PM.",
        "With Player 00 out, insufficient sample: Tobias Harris: AST; Isaiah Stewart: PTS, REB, AST, PRA, 3PM.",
        "With Player 00 out, without complete on/off evidence: Ausar Thompson: PTS.",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_names_give_way_before_a_flagged_spot_does(call, monkeypatch):
    """As the budget shrinks, the rows that could not be judged lose their names first, then the rest, and
    every flagged spot is still shown."""

    from statsplus_mcp.tools import injury_scenarios

    counts = ((), "Rows that are not flagged are counts only")
    cuts = injury_scenarios.SIZE_CUTS
    seen = []
    for budget in range(12_000, 5_000, -50):
        monkeypatch.setattr(injury_scenarios, "BUDGET", budget)
        monkeypatch.setattr(injury_scenarios, "SIZE_CUTS", (counts,))
        without_names = await call("get_injury_scenarios", {"date": DATE}, via=large_slate(players=1))
        monkeypatch.setattr(injury_scenarios, "SIZE_CUTS", cuts)
        result = await call("get_injury_scenarios", {"date": DATE}, via=large_slate(players=1))
        assert len(text_of(result)) + len(json.dumps(result.structured_content)) <= budget + 1_000
        spots = result.structured_content["games"][0]["flagged_spots"]
        assert spots >= without_names.structured_content["games"][0]["flagged_spots"], budget
        if spots < 3:
            break
        lines = lines_of(result)
        named = [line.split(", ")[1][:12] for line in lines if line.startswith("With Player 00 out")]
        cut = next((line for line in lines if line.startswith("Limit: Rows that are not flagged")), "")
        state = (named, "counts only" in cut)
        if not seen or seen[-1] != state:
            seen.append(state)

    assert seen == [
        (["not flagged ", "insufficient", "without comp"], False),
        (["not flagged "], True),
        ([], True),
    ]


def shown(result) -> list[tuple[str, list[str], int]]:
    """Each game an answer shows: its players and how many flagged spots."""

    return [
        (g["game"], [s["player"] for s in g["scenarios"]], g["flagged_spots"])
        for g in result.structured_content["games"]
    ]


async def test_names_never_leave_out_a_later_game(call, monkeypatch):
    """The second game is shown from the budget at which it fits beside the first game's counts, and the first
    game's rows are named only once both fit."""

    from statsplus_mcp.tools import injury_scenarios

    first = ("ATL @ BKN", ["Player 00", "Player 15"], 6)
    second = (f"{PAIRS[1][0]} @ {PAIRS[1][1]}", ["Player 01"], 3)
    states = []
    for budget in range(16_500, 19_500, 100):
        monkeypatch.setattr(injury_scenarios, "BUDGET", budget)
        result = await call("get_injury_scenarios", {"date": DATE}, via=large_slate(players=16))
        state = (shown(result), "With Player 00 out, not flagged" in text_of(result))
        if not states or states[-1] != state:
            states.append(state)

    assert states == [([first], True), ([first, second], False), ([first, second], True)]


async def test_an_answer_with_names_that_shows_more_than_the_counts_is_kept(call, monkeypatch):
    from statsplus_mcp.tools import injury_scenarios

    monkeypatch.setattr(injury_scenarios, "BUDGET", 11_600)

    result = await call("get_injury_scenarios", {"date": DATE}, via=large_slate(players=17))

    assert shown(result) == [("ATL @ BKN", ["Player 00"], 3)]


# --- a zero baseline: null shifts ----------------------------------------------


async def test_a_null_shift_with_no_baseline_keeps_the_row_and_its_limit(call):
    def mutate(body):
        row = next(
            r
            for r in rows_of(body, "Cade Cunningham")
            if r["player"] == "Tobias Harris" and r["market"] == "3PM"
        )
        row["baseline"]["avg"] = 0.0
        row["shift"]["full_game"] = None
        row["limits"].append("no_baseline")

    result = await call(
        "get_injury_scenarios", {"date": DATE, "player": "Cade Cunningham"}, via=scenarios_with(mutate)
    )

    assert not result.is_error
    assert (
        "Tobias Harris 3PM, not flagged: avg 1.9 in 5 games without him (2025-26) vs 0 in 30 games with him "
        "(2025-26); per 36 2.1 in 420 off-floor minutes (2025-26) vs 2 in 1200 on-floor minutes (2025-26); "
        "shifts: full-game no shift (no baseline), on/off +5%; CourtAI has no line for this market today (it does not carry every book); no "
        "baseline with him to compare against." in lines_of(result)
    )
    cade = next(
        s for s in result.structured_content["games"][0]["scenarios"] if s["player"] == "Cade Cunningham"
    )
    assert cade["tally"]["incomplete_rows"] == 2
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- one oversized game ---------------------------------------------------------


def oversized(players: int, teammates: int = 7) -> FixtureTransport:
    """One DET @ CHA game with `players` Questionable players, each with `teammates` rotation teammates whose
    five scored markets are all flagged (the fixture's flagged Harris PTS row, scaled)."""

    body = load("injury-scenarios-2026-04-10.json")
    base = next(s for s in body["scenarios"] if s["branches"][1:])
    sits = next(b["rows"] for b in base["branches"] if b["branch"] == "sits")
    flagged = next(r for r in sits if r["flagged"])
    context = [r for r in sits if r["kind"] == "context" and r["player_id"] == flagged["player_id"]]
    body["scenarios"] = []
    for i in range(players):
        scenario = deepcopy(base)
        scenario["injured"].update(player=f"Questionable Player {i}", player_id=8000 + i, team="DET")
        rows = []
        for j in range(teammates):
            for market in ("PTS", "REB", "AST", "PRA", "3PM"):
                rows.append(
                    {
                        **deepcopy(flagged),
                        "player": f"Rotation Teammate {j}",
                        "player_id": 9000 + j,
                        "market": market,
                    }
                )
            rows += [
                {**deepcopy(c), "player": f"Rotation Teammate {j}", "player_id": 9000 + j} for c in context
            ]
        for branch in scenario["branches"]:
            branch["rows"] = deepcopy(rows) if branch["branch"] == "sits" else []
        body["scenarios"].append(scenario)
    return FixtureTransport({"/injury_scenarios": lambda r: httpx.Response(200, json=body)})


async def test_one_game_too_large_for_the_budget_keeps_whole_players_and_names_the_rest(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=oversized(players=4))

    assert not result.is_error
    assert len(text_of(result)) + len(json.dumps(result.structured_content)) < 150_000
    lines = lines_of(result)
    assert (
        lines[0]
        == "2026-04-10 Injury Scenarios: 4 players listed Questionable, Doubtful or Out, 140 flagged spots."
    )
    assert lines[1] == "DET @ CHA, 2026-04-10: 105 flagged spots."
    assert [
        line.split(" (")[0]
        for line in lines
        if "Questionable Player" in line and "sits:" not in line and "Left out" not in line
    ] == [
        "Questionable Player 0",
        "Questionable Player 1",
        "Questionable Player 2",
    ]
    assert (
        "Left out for size: Questionable Player 3 (Questionable), 35 flagged spots; call get_injury_scenarios "
        "again with player= for him." in lines
    )
    assert any(
        line.startswith("Limit: DET @ CHA is too large to show every player or flagged spot")
        for line in lines
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_single_player_too_large_keeps_the_spots_that_fit_and_counts_the_rest(call, monkeypatch):
    from statsplus_mcp.tools import injury_scenarios

    monkeypatch.setattr(injury_scenarios, "BUDGET", 30_000)

    result = await call("get_injury_scenarios", {"date": DATE}, via=oversized(players=1))

    assert not result.is_error
    data = result.structured_content
    shown = data["games"][0]["flagged_spots"]
    left = data["games"][0]["scenarios"][0]["spots_left_out"]
    assert 0 < shown < 35 and shown + left == 35
    assert f"{left} flagged spots left out for size; call again with player= for them" in text_of(result)
    assert len(text_of(result)) + len(json.dumps(data)) < 30_000
    assert missing_from_text(data, text_of(result)) == []


async def test_description_says_a_named_player_fetches_his_on_off(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_injury_scenarios")

    assert "A whole-Slate or game answer uses on/off splits already fetched; one `player` fetches his." in (
        tool.description
    )
    assert "scheduled warm" not in tool.description


# --- the on/off source (crf04/statsplus#410) ------------------------------------

DET_HOU = {"game_id": "0022500123", "game_date": "2025-11-08", "matchup": "DET @ HOU"}
LAL_DEN = {"game_id": "0022500456", "game_date": "2025-11-10", "matchup": "LAL @ DEN"}


def sources(by_teammate, *, scored=True, usage=True):
    """Give the on/off-using rows of each named teammate (scored, USG context or both) the backend's
    `on_off_sources` and `on_off_games_missing`."""

    def mutate(body):
        for entry in body["scenarios"]:
            for branch in entry.get("branches") or []:
                for row in branch["rows"]:
                    if row["player"] in by_teammate and (
                        (scored and row["kind"] == "scored") or (usage and row["market"] == "USG")
                    ):
                        row["on_off_sources"], row["on_off_games_missing"] = deepcopy(
                            by_teammate[row["player"]]
                        )

    return mutate


async def test_a_statsplus_split_names_its_source_usage_and_missing_games(call):
    via = scenarios_with(
        sources(
            {
                "Tobias Harris": (["statsplus"], [DET_HOU, LAL_DEN]),
                "Isaiah Stewart": (["pbpstats", "statsplus"], [{"game_id": "0022500789"}]),
                "Ausar Thompson": (["pbpstats"], []),
            }
        )
    )
    result = await call("get_injury_scenarios", {"date": DATE, "player": "Cade Cunningham"}, via=via)

    lines = lines_of(result)
    assert lines[2:6] == [
        STEWART_REB.replace(
            "(2025-26), +29%;",
            "(2025-26), +29%; on/off from PBPStats and StatsPlus; 1 game is missing from its on/off split (no "
            "StatsPlus play-by-play): a game;",
        ).replace("usage 14.5% on floor", "PBPStats and StatsPlus usage 14.5% on floor"),
        HARRIS_PTS.replace(
            "(2025-26), +26%;",
            "(2025-26), +26%; on/off from StatsPlus; 2 games are missing from its on/off split (no StatsPlus "
            "play-by-play): DET @ HOU, 2025-11-08 and LAL @ DEN, 2025-11-10;",
        ).replace("usage 21.5% on floor", "StatsPlus usage 21.5% on floor"),
        HARRIS_PRA.replace(
            "(2025-26), +23%;",
            "(2025-26), +23%; on/off from StatsPlus; 2 games are missing from its on/off split (no StatsPlus "
            "play-by-play): DET @ HOU, 2025-11-08 and LAL @ DEN, 2025-11-10;",
        ).replace("usage 21.5% on floor", "StatsPlus usage 21.5% on floor"),
        THOMPSON_REB,  # PBPStats seasons only: today's words
    ]
    harris_reb = next(line for line in lines if line.startswith("Tobias Harris REB, not flagged"))
    assert (
        "(2025-26); on/off from StatsPlus; 2 games are missing from its on/off split (no StatsPlus "
        "play-by-play): DET @ HOU, 2025-11-08 and LAL @ DEN, 2025-11-10; shifts:" in harris_reb
    )
    assert (
        "Limit: On/off splits marked StatsPlus come from StatsPlus's own play-by-play. StatsPlus usage is his "
        "FGA + 0.44·FTA + TOV as a share of the team's on-floor plays, a different measure from PBPStats "
        "usage, so give usage with its source." in lines
    )
    spot = result.structured_content["games"][0]["spots"][1]
    assert spot["on_off_source"] == "StatsPlus"
    assert spot["on_off_games_missing"] == ["DET @ HOU, 2025-11-08", "LAL @ DEN, 2025-11-10"]
    assert spot["context"]["USG"] == {
        "on_floor": 21.5,
        "off_floor": 24.8,
        "source": "StatsPlus",
        "games_missing": ["DET @ HOU, 2025-11-08", "LAL @ DEN, 2025-11-10"],
    }
    assert "on_off_source" not in result.structured_content["games"][0]["spots"][3]
    assert "00225" not in text_of(result)
    assert "00225" not in json.dumps(result.structured_content)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_statsplus_split_with_no_missing_games_names_only_its_source(call):
    via = scenarios_with(sources({"Tobias Harris": (["statsplus"], [])}))
    result = await call("get_injury_scenarios", {"date": DATE}, via=via)

    assert lines_of(result)[3] == HARRIS_PTS.replace(
        "(2025-26), +26%;", "(2025-26), +26%; on/off from StatsPlus;"
    ).replace("usage 21.5% on floor", "StatsPlus usage 21.5% on floor")


async def test_pbpstats_only_sources_read_exactly_as_a_backend_without_the_fields(call):
    every = {name: (["pbpstats"], []) for name in ("Tobias Harris", "Isaiah Stewart", "Ausar Thompson")}
    with_fields = await call("get_injury_scenarios", {"date": DATE}, via=scenarios_with(sources(every)))
    without = await call("get_injury_scenarios", {"date": DATE})

    assert text_of(with_fields) == text_of(without)
    assert with_fields.structured_content == without.structured_content


def both(*mutations):
    def mutate(body):
        for m in mutations:
            m(body)

    return mutate


STATSPLUS_USAGE = "StatsPlus usage 21.5% on floor vs 24.8% off floor"


@pytest.mark.parametrize(
    ("scored", "on_off_words"),
    [(None, ""), ((["statsplus"], []), " on/off from StatsPlus;")],
    ids=["pbpstats scored rows", "statsplus scored rows without missing games"],
)
async def test_the_usage_context_names_its_own_missing_games(call, scored, on_off_words):
    """The USG context row can miss a game the scored rows do not list; it is still named, never by id."""

    usage = sources({"Tobias Harris": (["statsplus"], [DET_HOU])}, scored=False)
    rows = sources({"Tobias Harris": scored}, usage=False) if scored else lambda body: None
    result = await call("get_injury_scenarios", {"date": DATE}, via=scenarios_with(both(rows, usage)))

    assert lines_of(result)[3] == HARRIS_PTS.replace(
        "(2025-26), +26%;", f"(2025-26), +26%;{on_off_words}"
    ).replace(
        "usage 21.5% on floor vs 24.8% off floor.",
        f"{STATSPLUS_USAGE}; 1 game is missing from its usage split (no StatsPlus play-by-play): DET @ HOU, "
        "2025-11-08.",
    )
    spot = result.structured_content["games"][0]["spots"][1]
    assert spot["context"]["USG"] == {
        "on_floor": 21.5,
        "off_floor": 24.8,
        "source": "StatsPlus",
        "games_missing": ["DET @ HOU, 2025-11-08"],
    }
    assert "00225" not in text_of(result)
    assert "00225" not in json.dumps(result.structured_content)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_usage_missing_game_the_on_off_split_names_is_stated_once(call):
    scored = sources({"Tobias Harris": (["statsplus"], [DET_HOU])}, usage=False)
    usage = sources({"Tobias Harris": (["statsplus"], [LAL_DEN, DET_HOU])}, scored=False)
    result = await call("get_injury_scenarios", {"date": DATE}, via=scenarios_with(both(scored, usage)))

    assert lines_of(result)[3] == HARRIS_PTS.replace(
        "(2025-26), +26%;",
        "(2025-26), +26%; on/off from StatsPlus; 1 game is missing from its on/off split (no StatsPlus "
        "play-by-play): DET @ HOU, 2025-11-08;",
    ).replace(
        "usage 21.5% on floor vs 24.8% off floor.",
        f"{STATSPLUS_USAGE}; 1 game is missing from its usage split (no StatsPlus play-by-play): LAL @ DEN, "
        "2025-11-10.",
    )
    spot = result.structured_content["games"][0]["spots"][1]
    assert spot["context"]["USG"]["games_missing"] == ["LAL @ DEN, 2025-11-10", "DET @ HOU, 2025-11-08"]


# --- the pair window (crf04/statsplus#467) -------------------------------------


def pair_window(player: str, window: dict) -> callable:
    def mutate(body):
        for scenario in body["scenarios"]:
            for branch in scenario["branches"]:
                for row in branch["rows"]:
                    if row["player"] == player:
                        row["pair_window"] = window

    return mutate


async def test_games_left_out_before_the_pair_were_teammates_are_stated_beside_the_samples(call):
    via = scenarios_with(pair_window("Tobias Harris", {"from": "2026-02-10", "excluded_games": 45}))
    result = await call("get_injury_scenarios", {"date": DATE, "player": "Cade Cunningham"}, via=via)

    lines = lines_of(result)
    assert lines[3] == HARRIS_PTS.replace(
        "(2025-26), +27%;",
        "(2025-26), +27%, games from 2026-02-10 only (45 other DET games of his in these seasons came when the "
        "two were not teammates and are left out);",
    )
    harris_reb = next(line for line in lines if line.startswith("Tobias Harris REB, not flagged"))
    assert harris_reb.startswith(
        "Tobias Harris REB, not flagged: avg 5.1 in 5 games without him (2025-26) vs 5 in 30 games with him "
        "(2025-26), games from 2026-02-10 only (45 other DET games of his in these seasons came when the two "
        "were not teammates and are left out); per 36"
    )
    assert result.structured_content["games"][0]["spots"][1]["pair_window"] == {
        "from": "2026-02-10",
        "team": "DET",
        "excluded_games": 45,
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_pair_window_that_leaves_nothing_out_reads_as_a_backend_without_the_field(call):
    every = both(
        *(
            pair_window(name, {"from": "2025-10-22", "excluded_games": 0})
            for name in ("Tobias Harris", "Isaiah Stewart", "Ausar Thompson")
        )
    )
    with_field = await call("get_injury_scenarios", {"date": DATE}, via=scenarios_with(every))
    without = await call("get_injury_scenarios", {"date": DATE})

    assert text_of(with_field) == text_of(without)
    assert with_field.structured_content == without.structured_content
