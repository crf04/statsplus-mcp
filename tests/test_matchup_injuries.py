"""get_matchup states the NBA official injury report (crf04/statsplus#219).

The fixture is DET @ CHA in current mode: Cade Cunningham is Questionable and badged, Jalen Duren is
Out and matched (so he has no row), Ron Holland II is printed `Available` (no badge, not an injury), and
CHA's Brandon Miller is Out with no canonical player.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load, text_of
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
GAME = {"game": "DET @ CHA", "date": DATE}
IDS = ("nba_official:2026-04-10", "1630595", "1631105", "Injury-Report_2026-04-10")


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


# --- 1b. the opponent's missing players (crf04/statsplus#670) -----------------------


def missing_lines(result):
    return [line for line in text_of(result).splitlines() if " players Out or Doubtful (" in line]


async def test_the_player_view_names_the_opponents_missing_players_and_the_reports_time(call):
    result = await read(call, served(), player="Cade Cunningham")
    assert result.structured_content["opponent_missing"] == {
        "team": "CHA",
        "report_time": "2026-04-10 19:45 ET",
        "players": [{"player": "Brandon Miller", "status": "Out"}],
    }
    assert missing_lines(result) == [
        "CHA players Out or Doubtful (injury report, 2026-04-10 19:45 ET): Out: Brandon Miller. The Matchup Scores are "
        "not adjusted for them."
    ]


@pytest.mark.parametrize("apps, line", [(False, 0), (True, 1)])
async def test_the_answer_is_told_to_name_them_with_and_without_a_card(call, apps, line):
    told = (
        "With the score, name the opponent's players listed Out or Doubtful and the report's time, and say the "
        "score is not adjusted for them."
    )
    for mutate, said in ((None, True), (nobody_out, False)):
        result = await call(
            "get_matchup", {**GAME, "player": "Cade Cunningham"}, via=served(mutate), apps=apps
        )
        assert text_of(result).splitlines()[line].endswith(told) is said


async def test_only_out_and_doubtful_opponents_are_missing(call):
    def more(matchup):
        entries = matchup["injuries"]["teams"][1]["entries"]
        for name, status in (("Doubtful Guy", "Doubtful"), ("Maybe Guy", "Questionable"), ("Fine Guy", None)):
            extra = {**entries[0], "source_player_name": name, "canonical_status": status, "reason": None}
            extra["raw_status"] = status or "Available"
            entries.append(extra)

    result = await read(call, served(more), player="Cade Cunningham")
    assert [(p["player"], p["status"]) for p in result.structured_content["opponent_missing"]["players"]] == [
        ("Brandon Miller", "Out"),
        ("Doubtful Guy", "Doubtful"),
    ]
    assert ": Out: Brandon Miller; Doubtful: Doubtful Guy. The Matchup Scores" in missing_lines(result)[0]


@pytest.mark.parametrize(
    "mutate, label", [(stale, "injury report, stale"), (historical, "pregame injury report")]
)
async def test_a_stale_or_pregame_report_is_labelled_beside_the_missing_players(call, mutate, label):
    result = await read(call, served(mutate), player="Cade Cunningham")
    assert f"CHA players Out or Doubtful ({label}, 2026-04-10 19:45 ET): " in missing_lines(result)[0]


async def test_an_hourly_reports_file_name_gives_its_time(call):
    def hourly(matchup):
        entry = matchup["injuries"]["teams"][1]["entries"][0]
        entry["source_url"] = entry["source_url"].replace("07_45PM", "12PM")

    result = await read(call, served(hourly), player="Cade Cunningham")
    assert result.structured_content["opponent_missing"]["report_time"] == "2026-04-10 12:00 ET"


def nobody_out(matchup):
    matchup["injuries"]["teams"][1]["entries"] = []


@pytest.mark.parametrize("mutate", [nobody_out, disabled])
async def test_with_no_opponent_listed_or_no_report_nothing_is_said_of_them(call, mutate):
    result = await read(call, served(mutate), player="Cade Cunningham")
    assert "opponent_missing" not in result.structured_content
    assert "not adjusted" not in text_of(result)
    assert missing_lines(result) == []


async def test_missing_opponents_change_no_score(call):
    with_him = await read(call, served(), player="Cade Cunningham")
    without = await read(call, served(nobody_out), player="Cade Cunningham")
    assert with_him.structured_content["markets"]
    assert with_him.structured_content["markets"] == without.structured_content["markets"]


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


async def test_a_report_too_old_for_the_matchup_points_to_the_stored_one(call):
    def aged(body):
        disabled(body)
        body["experience"]["sections"]["injuries"]["unavailable_reason"] = "fetch_failed"

    assert (
        "Limit: Injuries unavailable (no report from the last two hours; get_injuries lists the latest stored one)."
    ) in text_of(await read(call, served(aged)))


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


# --- review round 1 --------------------------------------------------------------


def with_player(name, team="DET"):
    """A mutation adding a participant named `name` (a copy of Ron Holland II) to `team`."""

    def add(matchup):
        extra = deepcopy(next(p for p in matchup["players"] if p["name"] == "Ron Holland II"))
        extra.update(name=name, tricode=team, canonical_id=999001 + len(matchup["players"]))
        matchup["players"].append(extra)

    return add


async def test_an_exact_out_name_beats_a_prefix_match_on_another_player(call):
    result = await read(call, served(with_player("Jalen Duren Jr.")), player="Jalen Duren")
    assert result.structured_content["player_out"]["name"] == "Jalen Duren"
    assert "player" not in result.structured_content


async def test_an_exact_out_name_beats_a_needs_choice(call):
    def two_more(matchup):
        with_player("Jalen Durenson")(matchup)
        with_player("Jalen Durenne", "CHA")(matchup)

    result = await read(call, served(two_more), player="Jalen Duren")
    assert result.structured_content["player_out"]["name"] == "Jalen Duren"
    assert "needs_choice" not in result.structured_content


async def test_an_exact_participant_name_is_still_his_own_row(call):
    result = await read(call, served(with_player("Jalen Duren")), player="Jalen Duren")
    assert result.structured_content["player"]["name"] == "Jalen Duren"
    assert "player_out" not in result.structured_content


async def test_an_unfamiliar_raw_status_is_listed_as_printed(call):
    def suspended(matchup):
        entry = matchup["injuries"]["teams"][1]["entries"][0]
        entry.update(canonical_status=None, raw_status="Suspended", reason="League suspension")

    result = await read(call, served(suspended))
    assert result.structured_content["teams"][1]["injuries"] == [
        {"player": "Brandon Miller", "status": "Suspended", "reason": "League suspension"}
    ]
    assert "CHA injury report: Brandon Miller (Suspended, League suspension)." in text_of(result).splitlines()


async def test_a_stale_report_says_so_on_the_out_line(call):
    result = await read(call, served(stale), player="Jalen Duren")
    assert (
        text_of(result).splitlines()[-1].endswith("so the Matchup has no row for him. The report is stale.")
    )


async def test_an_out_names_team_suffix_must_match(call):
    result = await read(call, served(), player="Jalen Duren (CHA)", parity=False)
    assert "player_out" not in result.structured_content
    result = await read(call, served(), player="Jalen Duren (DET)")
    assert result.structured_content["player_out"]["team"] == "DET"


async def test_a_team_view_lists_only_that_teams_players(call):
    result = await call("get_matchup", {"team": "Pistons", "opponent": "Hornets"})
    data = result.structured_content
    assert [t["team"] for t in data["teams"]] == ["DET"]
    assert "CHA top Season Matchup Scores" not in text_of(result)
