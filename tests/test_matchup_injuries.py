"""get_matchup states the NBA official injury report (crf04/statsplus#219).

The fixture is DET @ CHA in current mode: Cade Cunningham is Questionable and badged, Jalen Duren is
Out and matched (so he has no row), Ron Holland II is printed `Available` (no badge, not an injury), and
CHA's Brandon Miller is Out with no canonical player.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
GAME = {"game": "DET @ CHA", "date": DATE}
IDS = ("nba_official:2026-04-10", "1630595", "1631105", "Injury-Report_2026-04-10")


def text_of(result) -> str:
    return result.content[0].text


def served(mutate=None) -> FixtureTransport:
    """A transport serving the injuries fixture for DET @ CHA, optionally changed by `mutate`."""

    matchup = load("matchup-injuries-0022501151.json")
    if mutate:
        mutate(matchup)
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


def stale(matchup):
    matchup["injuries"]["status"] = "stale"


def historical(matchup):
    matchup["experience"]["mode"] = "historical"
    matchup["experience"]["player_source"] = "game_logs"
    matchup["experience"]["sections"]["injuries"]["context"] = "pregame"


def disabled(matchup):
    matchup["experience"]["sections"]["injuries"] = {
        "status": "unavailable",
        "source": None,
        "context": None,
        "unavailable_reason": "disabled",
    }
    matchup["injuries"] = {
        "status": "unavailable",
        "unavailable_reason": "disabled",
        "retrieved_at": None,
        "source": "nba_official",
        "source_url": "https://official.nba.com/nba-injury-report-2025-26-season/",
        "teams": [],
    }
    for player in matchup["players"]:
        player["injury_badge_ref"] = None


async def read(call, transport, *, parity=True, **arguments):
    result = await call("get_matchup", {**GAME, **arguments}, via=transport)
    assert not result.is_error, text_of(result)
    # The existing player-not-found answer never stated its date, so those reads skip the parity check.
    if parity:
        assert missing_from_text(result.structured_content, text_of(result)) == []
    for fragment in IDS:  # ids and PDF names stay server-side
        assert fragment not in text_of(result) + json.dumps(result.structured_content)
    return result


# --- 1. a listed player ----------------------------------------------------------


async def test_a_badged_player_states_his_status_near_the_top(call):
    result = await read(call, served(), player="Cade Cunningham")
    assert result.structured_content["player"]["injury"] == {
        "status": "Questionable",
        "reason": "Left ankle soreness",
    }
    lines = text_of(result).splitlines()
    assert lines.index("Injury report: Questionable (Left ankle soreness), NBA official report.") <= 3


async def test_a_stale_report_says_it_is_stale(call):
    result = await read(call, served(stale), player="Cade Cunningham")
    assert "Injury report: Questionable (Left ankle soreness), NBA official report; the report is stale." in (
        text_of(result)
    )
    assert result.structured_content["player"]["injury"]["status"] == "Questionable"


async def test_a_player_printed_available_has_no_injury(call):
    result = await read(call, served(), player="Ron Holland II")
    assert "injury" not in result.structured_content["player"]
    assert "Injury report" not in text_of(result)


# --- 2. a player listed Out ------------------------------------------------------


async def test_a_player_listed_out_is_explained_not_denied(call):
    result = await read(call, served(), player="Jalen Duren")
    assert result.structured_content["player_out"] == {
        "name": "Jalen Duren",
        "team": "DET",
        "status": "Out",
        "reason": "Right knee sprain",
    }
    assert "player_not_found" not in result.structured_content
    assert (
        "Jalen Duren (DET) is listed Out on the official NBA injury report (Right knee sprain) for "
        "DET @ CHA (2026-04-10 Slate), so the Matchup has no row for him." in text_of(result).splitlines()
    )
    assert "No player named" not in text_of(result)


async def test_an_out_entry_with_no_canonical_player_still_matches_by_name(call):
    result = await read(call, served(), player="brandon  MILLER")
    assert result.structured_content["player_out"] == {
        "name": "Brandon Miller",
        "team": "CHA",
        "status": "Out",
        "reason": "Left wrist surgery recovery",
    }


async def test_the_out_match_ignores_accents_and_is_exact(call):
    def accented(matchup):
        matchup["injuries"]["teams"][1]["entries"][0]["source_player_name"] = "Brandön Miller"

    result = await read(call, served(accented), player="Brandon Miller")
    assert result.structured_content["player_out"]["name"] == "Brandön Miller"
    # A partial name is not a match: the report is not guessed at.
    result = await read(call, served(), player="Miller", parity=False)
    assert "player_out" not in result.structured_content
    assert result.structured_content["player_not_found"] == "Miller"


async def test_a_name_on_no_row_and_not_on_the_report_is_still_not_found(call):
    result = await read(call, served(), player="Nobody Real", parity=False)
    assert result.structured_content["player_not_found"] == "Nobody Real"
    assert 'No player named "Nobody Real" in the DET @ CHA Matchup.' in text_of(result)


async def test_only_an_out_entry_explains_a_missing_row(call):
    def doubtful(matchup):
        matchup["injuries"]["teams"][0]["entries"][1]["canonical_status"] = "Doubtful"

    result = await read(call, served(doubtful), player="Jalen Duren", parity=False)
    assert "player_out" not in result.structured_content
    assert result.structured_content["player_not_found"] == "Jalen Duren"


# --- 3. game view ----------------------------------------------------------------


async def test_the_game_view_lists_each_teams_report_without_available_rows(call):
    result = await read(call, served())
    teams = result.structured_content["teams"]
    assert teams[0]["injuries"] == [
        {"player": "Cade Cunningham", "status": "Questionable", "reason": "Left ankle soreness"},
        {"player": "Jalen Duren", "status": "Out", "reason": "Right knee sprain"},
    ]
    assert teams[1]["injuries"] == [
        {"player": "Brandon Miller", "status": "Out", "reason": "Left wrist surgery recovery"}
    ]
    lines = text_of(result).splitlines()
    assert (
        "DET injury report: Cade Cunningham (Questionable, Left ankle soreness); "
        "Jalen Duren (Out, Right knee sprain)." in lines
    )
    assert "CHA injury report: Brandon Miller (Out, Left wrist surgery recovery)." in lines
    assert "Ron Holland II" not in "".join(line for line in lines if "injury report" in line)


async def test_a_team_with_nothing_listed_says_none_listed(call):
    def quiet(matchup):
        matchup["injuries"]["teams"][1]["entries"] = []

    result = await read(call, served(quiet))
    assert result.structured_content["teams"][1]["injuries"] == []
    assert "CHA injury report: none listed." in text_of(result).splitlines()


async def test_a_stale_report_is_labelled_in_the_game_view(call):
    result = await read(call, served(stale))
    assert "CHA injury report, stale: Brandon Miller (Out, Left wrist surgery recovery)." in text_of(result)


# --- 4. a past game --------------------------------------------------------------


async def test_a_past_game_never_badges_or_removes_a_participant(call):
    transport = served(historical)
    result = await read(call, transport, player="Cade Cunningham")
    assert "injury" not in result.structured_content["player"]
    assert "Injury report" not in text_of(result)
    result = await read(call, transport, player="Jalen Duren", parity=False)
    assert "player_out" not in result.structured_content
    assert result.structured_content["player_not_found"] == "Jalen Duren"


async def test_a_past_games_report_is_labelled_pregame(call):
    result = await read(call, served(historical))
    lines = text_of(result).splitlines()
    assert "CHA pregame injury report: Brandon Miller (Out, Left wrist surgery recovery)." in lines
    assert not any(line.startswith("CHA injury report") for line in lines)
    assert result.structured_content["teams"][1]["injuries"][0]["player"] == "Brandon Miller"


# --- 5. unavailable --------------------------------------------------------------


@pytest.mark.parametrize("arguments", [{}, {"player": "Cade Cunningham"}])
async def test_an_unavailable_report_emits_no_injury_fields_and_keeps_the_limit(call, arguments):
    result = await read(
        call,
        served(disabled),
        **arguments,
    )
    data = result.structured_content
    assert "player_out" not in data and "injury" not in data.get("player", {})
    assert all("injuries" not in team for team in data.get("teams", []))
    # The one injury sentence is the existing limit; no report line or player status is added.
    assert [line for line in text_of(result).splitlines() if "injur" in line.lower()] == [
        "Limit: Injuries unavailable (injury collection is disabled)."
    ]
    assert "Injuries unavailable (injury collection is disabled)." in data["limits"]


async def test_a_player_the_disabled_report_would_have_removed_is_simply_not_found(call):
    result = await read(call, served(disabled), player="Jalen Duren", parity=False)
    assert result.structured_content["player_not_found"] == "Jalen Duren"
    assert "player_out" not in result.structured_content
    assert "listed Out" not in text_of(result)


async def test_the_historical_fixtures_unavailable_report_is_unchanged(call):
    result = await call("get_matchup", {**GAME, "player": "Cade Cunningham"})
    assert "injury" not in result.structured_content["player"]
    assert "Injuries unavailable (no pregame snapshot was kept)." in text_of(result)


# --- 6. descriptions -------------------------------------------------------------


async def test_descriptions_stop_calling_injuries_unanswerable(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_matchup")
    assert "injuries or lines the backend lacks" not in tool.description
    assert (
        "A scheduled game's Matchup carries each player's status on the official NBA injury report (the "
        "Slate does not): when one is given, state it in your opening sentence." in tool.description
    )
    from statsplus_mcp.server import instructions

    text = instructions(False)
    assert (
        "get_matchup carries each player's status on the official NBA injury report for a scheduled game "
        "(the Slate does not); when a player has one, state it in your opening sentence." in text
    )
