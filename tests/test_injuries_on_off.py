"""get_injuries, get_on_off and the Slate's injury counts (crf04/statsplus-mcp#70, crf04/statsplus#220).

Run against the fixture /api: the 2026-04-10 report (CHA's Brandon Miller and DET's Jalen Duren Out, Cade
Cunningham Questionable, Ron Holland II Available) and Denver's Jokic-off splits (Murray 946 minutes,
Gordon 355).
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy

import httpx
import pytest

from fixture_api import FixtureTransport, full_season, load, strip_opening, with_two_season_minutes
from parity import missing_from_text
from test_default_season import IN_OCTOBER, offering

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
CAIN = "1641000"  # Jamal Cain's NBA person id in the DEN roster fixture
NOMIN = "; no regular-season minutes on record"
REPORT = "report time 2026-04-10T17:00:00-04:00, retrieved 2026-04-10T21:30:00+00:00"


def text_of(result) -> str:
    return result.content[0].text


def lines_of(result) -> list[str]:
    return strip_opening(text_of(result)).splitlines()


def error(code: str, status: int = 503) -> FixtureTransport:
    body = {"error": {"code": code, "message": "The upstream is not available."}}
    return FixtureTransport(
        {
            "/injuries": lambda r: httpx.Response(status, json=body),
            "/on_off": lambda r: httpx.Response(status, json=body),
        }
    )


def injuries_with(mutate) -> FixtureTransport:
    body = load("injuries-2026-04-10.json")
    mutate(body)
    return FixtureTransport({"/injuries": lambda r: httpx.Response(200, json=deepcopy(body))})


def on_off_with(mutate, *, compare=None) -> FixtureTransport:
    """The fixture /on_off with the asked response (Jokić on the floor for an `on[]` read, else Jokić off)
    passed through `mutate`, and the full-season comparison (the read with no players,
    crf04/statsplus#460) through `compare` (a mutation, or an httpx.Response to answer with instead)."""

    off, on, other = (load(f"on-off-den-{n}.json") for n in ("jokic-off", "jokic-on", "season"))
    if mutate:
        mutate(off)
        mutate(on)
    if callable(compare):
        compare(other)

    def respond(request: httpx.Request) -> httpx.Response:
        if full_season(request):
            return (
                compare if isinstance(compare, httpx.Response) else httpx.Response(200, json=deepcopy(other))
            )
        return httpx.Response(200, json=deepcopy(on if request.url.params.get_list("on[]") else off))

    return FixtureTransport({"/on_off": respond})


# --- Slate injury counts ----------------------------------------------------


async def test_slate_states_each_games_injury_counts_or_that_none_is_stored(call):
    result = await call("get_slate", {"date": DATE})

    first = lines_of(result)[0]
    assert first == (
        "2026-04-10 Slate: 2 games (DET @ CHA (final; injury report Out 2, Doubtful 0, Questionable 1, "
        "Probable 0, Available 1), BOS @ WAS (final; no injury report stored))."
    )
    assert [g["injury_counts"] for g in result.structured_content["games"]] == [
        {"Out": 2, "Doubtful": 0, "Questionable": 1, "Probable": 0, "Available": 1},
        None,
    ]
    assert (
        "Limit: No injury report is stored for 1 of 2 games (BOS @ WAS); that does not mean no one is hurt."
        in text_of(result)
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_slate_from_a_backend_without_counts_says_nothing_about_injuries(call):
    slate = load("slate-2026-04-10.json")
    for game in slate["games"]:
        del game["injury_counts"]
    transport = FixtureTransport({"/games/slate": lambda r: httpx.Response(200, json=slate)})

    result = await call("get_slate", {"date": DATE}, via=transport)

    assert "injury" not in text_of(result).lower().replace("injuries or", "")
    assert all("injury_counts" not in g for g in result.structured_content["games"])


async def test_slate_description_no_longer_says_injuries_are_missing(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_slate")

    assert "injuries or posted lines the backend lacks" not in tool.description
    assert "Each game also carries its injury counts" in tool.description


# --- get_injuries -----------------------------------------------------------


async def test_injuries_lists_the_days_report_in_the_backends_order(call, transport):
    result = await call("get_injuries", {"date": DATE})

    assert lines_of(result) == [
        "2026-04-10 official NBA injury report: 4 players listed across 1 game.",
        f"Brandon Miller (CHA): Out (Right knee soreness){NOMIN}; {REPORT}.",
        f"Jalen Duren (DET): Out (Left ankle sprain){NOMIN}; {REPORT}.",
        f"Cade Cunningham (DET): Questionable (Left knee soreness){NOMIN}; {REPORT}.",
        f"Ron Holland II (DET): Available{NOMIN}; {REPORT}.",
        "Limit: Statuses are the official NBA report's own words, not a prediction of who plays.",
        "Limit: No regular-season minutes are on record for 4 of 4 entries; do not estimate them.",
    ]
    assert result.structured_content["injuries"][2] == {
        "player": "Cade Cunningham",
        "team": "DET",
        "status": "Questionable",
        "reason": "Left knee soreness",
        "report_time": "2026-04-10T17:00:00-04:00",
        "retrieved_at": "2026-04-10T21:30:00+00:00",
        "stale": False,
        "average_minutes": None,
        "games_played": None,
        "minutes_season": None,
    }
    assert transport.injuries_params() == [{"date": DATE}]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_injuries_for_a_team_resolves_a_nickname_and_filters(call, transport):
    result = await call("get_injuries", {"date": DATE, "team": "Pistons"})

    assert [line.split(":")[0] for line in lines_of(result)[1:4]] == [
        "Jalen Duren (DET)",
        "Cade Cunningham (DET)",
        "Ron Holland II (DET)",
    ]
    assert (
        lines_of(result)[0]
        == "2026-04-10 official NBA injury report for DET: 3 players listed across 1 game."
    )
    assert transport.injuries_params() == [{"date": DATE, "team": "DET"}]


async def test_injuries_without_a_date_asks_for_todays_eastern_date(call, transport):
    await call("get_injuries", {})

    assert transport.injuries_params() == [{"date": "2026-09-24"}]


async def test_injuries_never_show_ids(call):
    result = await call("get_injuries", {"date": DATE})

    blob = text_of(result) + json.dumps(result.structured_content)
    assert "game_id" not in blob and "player_id" not in blob and "0022501151" not in blob


# --- get_injuries: minutes per game (crf04/statsplus-mcp#84, backend crf04/statsplus-backend#441) -------

SLATE_DATE = "2026-10-22"
SLATE_REPORT = "report time 2026-10-22T17:00:00-04:00, retrieved 2026-10-22T21:12:00+00:00"


async def test_each_entry_states_its_minutes_games_and_season_by_team_then_minutes(call):
    result = await call("get_injuries", {"date": SLATE_DATE})

    lines = lines_of(result)
    assert lines[0] == (
        "2026-10-22 official NBA injury report: 21 players listed across 4 games; minutes are the 2026-27 "
        "season's unless a line says otherwise."
    )
    # Teams alphabetically; within a team minutes high to low, and a player with none (Irving) last.
    assert [line.split(":")[0] for line in lines[1:21]] == [
        "Jayson Tatum (BOS)",
        "Sam Hauser (BOS)",
        "Brandon Miller (CHA)",
        "Kon Knueppel (CHA)",
        "Tidjane Salaün (CHA)",
        "Cooper Flagg (DAL)",
        "Dereck Lively II (DAL)",
        "Kyrie Irving (DAL)",
        "Cade Cunningham (DET)",
        "Jalen Duren (DET)",
        "Ron Holland II (DET)",
        "LeBron James (LAL)",
        "Gabe Vincent (LAL)",
        "Bronny James (LAL)",
        "Ja Morant (MEM)",
        "Santi Aldama (MEM)",
        "Zach Edey (MEM)",
        "OG Anunoby (NYK)",
        "Mitchell Robinson (NYK)",
        "Devin Booker (PHX)",
    ]
    assert lines[1] == (
        f"Jayson Tatum (BOS): Doubtful (Right Achilles; injury recovery); 28.4 min per game over 16 games in "
        f"2025-26; {SLATE_REPORT}."
    )
    assert lines[8] == (
        f"Kyrie Irving (DAL): Out (Left knee ACL recovery); no regular-season minutes on record; {SLATE_REPORT}."
    )
    assert lines[13] == (
        f"Gabe Vincent (LAL): Out (G League assignment); 9.8 min per game over 22 games in 2026-27; "
        f"{SLATE_REPORT}."
    )
    assert result.structured_content["injuries"][7] == {
        "player": "Kyrie Irving",
        "team": "DAL",
        "status": "Out",
        "reason": "Left knee ACL recovery",
        "report_time": "2026-10-22T17:00:00-04:00",
        "retrieved_at": "2026-10-22T21:12:00+00:00",
        "stale": False,
        "average_minutes": None,
        "games_played": 0,
        "minutes_season": None,
    }
    assert result.structured_content["games"] == 4
    assert result.structured_content["minutes_published_season"] == "2026-27"


async def test_prior_season_and_missing_minutes_are_limits_with_their_counts(call):
    result = await call("get_injuries", {"date": SLATE_DATE})

    assert result.structured_content["limits"] == [
        "Statuses are the official NBA report's own words, not a prediction of who plays.",
        "2 of 21 entries' minutes are 2025-26 averages, not 2026-27 (under 5 games in 2026-27 so far); state "
        "the season with those minutes.",
        "No regular-season minutes are on record for 1 of 21 entries; do not estimate them.",
    ]
    assert lines_of(result)[-2:] == [
        "Limit: 2 of 21 entries' minutes are 2025-26 averages, not 2026-27 (under 5 games in 2026-27 so far); "
        "state the season with those minutes.",
        "Limit: No regular-season minutes are on record for 1 of 21 entries; do not estimate them.",
    ]


async def test_the_minutes_text_states_every_structured_value(call):
    result = await call("get_injuries", {"date": SLATE_DATE})

    assert missing_from_text(result.structured_content, text_of(result)) == []
    for team in ("BOS", "DAL", "LAL"):
        scoped = await call("get_injuries", {"date": SLATE_DATE, "team": team})
        assert missing_from_text(scoped.structured_content, text_of(scoped)) == []


async def test_minutes_round_to_one_decimal_and_one_game_is_singular(call):
    def mutate(body):
        body["injuries"][0].update(average_minutes=30.46, games_played=1, minutes_season="2025-26")

    result = await call("get_injuries", {"date": DATE}, via=injuries_with(mutate))

    assert result.structured_content["injuries"][0]["average_minutes"] == 30.5
    assert (
        f"Brandon Miller (CHA): Out (Right knee soreness); 30.5 min per game over 1 game in 2025-26; {REPORT}."
        in lines_of(result)
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_backend_without_the_minutes_fields_reads_as_null_and_says_so(call):
    result = await call("get_injuries", {"date": DATE})

    assert [
        (i["average_minutes"], i["games_played"], i["minutes_season"])
        for i in result.structured_content["injuries"]
    ] == [(None, None, None)] * 4
    assert "Limit: No regular-season minutes are on record for 4 of 4 entries; do not estimate them." in (
        lines_of(result)
    )
    assert not any("averages, not" in line for line in lines_of(result))


async def test_minutes_from_the_published_season_add_no_prior_season_limit(call):
    def mutate(body):
        body["minutes_published_season"] = "2025-26"
        for row in body["injuries"]:
            row.update(average_minutes=20.0, games_played=40, minutes_season="2025-26")

    result = await call("get_injuries", {"date": DATE}, via=injuries_with(mutate))

    assert result.structured_content["limits"] == [
        "Statuses are the official NBA report's own words, not a prediction of who plays."
    ]


async def test_without_the_published_season_each_season_is_stated_but_nothing_is_called_a_fallback(call):
    def mutate(body):
        body["injuries"][0].update(average_minutes=20.0, games_played=40, minutes_season="2024-25")
        body["minutes_published_season"] = None

    result = await call("get_injuries", {"date": DATE}, via=injuries_with(mutate))

    assert result.structured_content["minutes_published_season"] is None
    assert (
        f"Brandon Miller (CHA): Out (Right knee soreness); 20.0 min per game over 40 games in 2024-25; {REPORT}."
        in lines_of(result)
    )
    assert not any("averages, not" in line for line in lines_of(result))
    assert missing_from_text(result.structured_content, text_of(result)) == []


def test_parity_accepts_the_no_minutes_phrase_for_zero_games_only():
    entry = {"player": "A B", "team": "DAL", "average_minutes": None, "games_played": 57}
    line = "A B (DAL): Out; no regular-season minutes on record; report time x."

    assert missing_from_text({"injuries": [{**entry, "games_played": 0}]}, line) == []
    assert missing_from_text({"injuries": [entry]}, line) != []  # 57 games is not stated


async def test_an_empty_team_report_still_states_the_published_season(call):
    result = await call("get_injuries", {"date": SLATE_DATE, "team": "WAS"})

    assert lines_of(result)[0] == (
        "2026-10-22 official NBA injury report for WAS: no players listed; minutes are the 2026-27 season's "
        "unless a line says otherwise."
    )
    assert result.structured_content["minutes_published_season"] == "2026-27"
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_fallback_limit_follows_the_published_season_field_not_the_report_date(call):
    def mutate(body):  # a 2026-04-10 report (2025-26 by its date) whose backend published 2026-27
        body["minutes_published_season"] = "2026-27"
        body["injuries"][0].update(average_minutes=20.0, games_played=3, minutes_season="2025-26")
        body["injuries"][1].update(average_minutes=21.0, games_played=9, minutes_season="2026-27")

    result = await call("get_injuries", {"date": DATE}, via=injuries_with(mutate))

    assert (
        "Limit: 1 of 4 entries' minutes are 2025-26 averages, not 2026-27 (under 5 games in 2026-27 so far); "
        "state the season with those minutes." in lines_of(result)
    )


# --- get_injuries: this season's minutes, then last season's (crf04/statsplus#488) ------------------------


def two_seasons(mutate=None) -> FixtureTransport:
    body = with_two_season_minutes(load("injuries-2026-10-22.json"))
    if mutate:
        mutate(body)

    def respond(request: httpx.Request) -> httpx.Response:
        team = request.url.params.get("team")
        rows = [r for r in body["injuries"] if team is None or r["team"] == team]
        return httpx.Response(200, json={**deepcopy(body), "team": team, "injuries": deepcopy(rows)})

    return FixtureTransport({"/injuries": respond})


async def test_a_line_reads_this_seasons_minutes_then_last_seasons(call):
    result = await call("get_injuries", {"date": SLATE_DATE}, via=two_seasons())

    lines = lines_of(result)
    assert lines[0] == (
        "2026-10-22 official NBA injury report: 21 players listed across 4 games; minutes are the 2026-27 "
        "season's, then the 2025-26 season's."
    )
    assert (
        f"Brandon Miller (CHA): Out (Right knee soreness); 32.8 min per game over 9 games in 2026-27; 28.9 over "
        f"36 in 2025-26; {SLATE_REPORT}." in lines
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_player_with_one_season_shows_that_one_labelled_and_none_says_so(call):
    lines = lines_of(await call("get_injuries", {"date": SLATE_DATE}, via=two_seasons()))

    assert (
        f"Jayson Tatum (BOS): Doubtful (Right Achilles; injury recovery); 28.4 min per game over 16 games in "
        f"2025-26; {SLATE_REPORT}." in lines
    )
    assert (
        f"Sam Hauser (BOS): Questionable (Low back spasms); 22.9 min per game over 76 games in 2026-27; "
        f"{SLATE_REPORT}." in lines
    )
    assert (
        f"Kyrie Irving (DAL): Out (Left knee ACL recovery); no regular-season minutes on record; {SLATE_REPORT}."
        in lines
    )


async def test_rows_run_by_team_then_this_seasons_minutes_then_last_seasons_none_last(call):
    lines = lines_of(await call("get_injuries", {"date": SLATE_DATE}, via=two_seasons()))

    # BOS: Hauser's 2026-27 minutes lead Tatum's higher 2025-26 ones; CHA: Knueppel and Miller tie on 32.8 and
    # Knueppel's 35.0 the season before breaks it; DAL: Irving, with neither, is last.
    assert [line.split(":")[0] for line in lines[1:9]] == [
        "Sam Hauser (BOS)",
        "Jayson Tatum (BOS)",
        "Kon Knueppel (CHA)",
        "Brandon Miller (CHA)",
        "Tidjane Salaün (CHA)",
        "Cooper Flagg (DAL)",
        "Dereck Lively II (DAL)",
        "Kyrie Irving (DAL)",
    ]


async def test_two_season_limits_count_only_players_with_neither_season(call):
    result = await call("get_injuries", {"date": SLATE_DATE}, via=two_seasons())

    assert result.structured_content["limits"] == [
        "Statuses are the official NBA report's own words, not a prediction of who plays.",
        "No regular-season minutes are on record for 1 of 21 entries; do not estimate them.",
    ]
    assert result.structured_content["minutes_season"] == "2026-27"
    assert result.structured_content["minutes_published_season"] == "2025-26"
    assert result.structured_content["injuries"][1] == {
        "player": "Jayson Tatum",
        "team": "BOS",
        "status": "Doubtful",
        "reason": "Right Achilles; injury recovery",
        "report_time": "2026-10-22T17:00:00-04:00",
        "retrieved_at": "2026-10-22T21:12:00+00:00",
        "stale": False,
        "average_minutes": None,
        "games_played": 0,
        "minutes_season": None,
        "prior_average_minutes": 28.4,
        "prior_games_played": 16,
        "prior_minutes_season": "2025-26",
    }


async def test_two_season_text_states_every_structured_value_for_each_team(call):
    # (player, this season's average, last season's) in order, and one line that labels a figure's season.
    expected = {
        "BOS": (
            [("Sam Hauser", 22.9, None), ("Jayson Tatum", None, 28.4)],
            "Jayson Tatum (BOS): Doubtful (Right Achilles; injury recovery); 28.4 min per game over 16 games in "
            "2025-26;",
        ),
        "CHA": (
            [("Kon Knueppel", 32.8, 35.0), ("Brandon Miller", 32.8, 28.9), ("Tidjane Salaün", 14.6, None)],
            "Kon Knueppel (CHA): Questionable (Illness); 32.8 min per game over 7 games in 2026-27; "
            "35.0 over 70 in 2025-26;",
        ),
        "DAL": (
            [("Cooper Flagg", 33.9, None), ("Dereck Lively II", 21.7, None), ("Kyrie Irving", None, None)],
            "Kyrie Irving (DAL): Out (Left knee ACL recovery); no regular-season minutes on record;",
        ),
        "MEM": (
            [("Ja Morant", 30.5, None), ("Santi Aldama", 26.1, None), ("Zach Edey", None, 25.3)],
            "Zach Edey (MEM): Out (Left ankle surgery recovery); 25.3 min per game over 11 games in 2025-26;",
        ),
    }
    for team, (players, line) in expected.items():
        result = await call("get_injuries", {"date": SLATE_DATE, "team": team}, via=two_seasons())
        injuries = result.structured_content["injuries"]
        assert [(i["player"], i["average_minutes"], i["prior_average_minutes"]) for i in injuries] == players
        assert line in text_of(result)
        assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_this_seasons_minutes_count_from_one_game_and_from_zero_and_prior_ones_are_rounded(call):
    def lal(body):
        for row in body["injuries"]:
            if row["player"] == "Bronny James":
                row.update(average_minutes=0.0, games_played=2)
            if row["player"] == "Gabe Vincent":
                row.update(
                    average_minutes=11.5,
                    games_played=1,
                    prior_average_minutes=28.96,
                    prior_games_played=60,
                    prior_minutes_season="2025-26",
                )

    result = await call("get_injuries", {"date": SLATE_DATE, "team": "LAL"}, via=two_seasons(lal))

    assert lines_of(result)[1:4] == [
        f"LeBron James (LAL): Questionable (Left foot arthritis); 33.2 min per game over 55 games in 2026-27; "
        f"{SLATE_REPORT}.",
        f"Gabe Vincent (LAL): Out (G League assignment); 11.5 min per game over 1 game in 2026-27; 29.0 over 60 "
        f"in 2025-26; {SLATE_REPORT}.",
        f"Bronny James (LAL): Out (G League assignment); 0.0 min per game over 2 games in 2026-27; {SLATE_REPORT}.",
    ]
    injuries = result.structured_content["injuries"]
    assert [
        (
            i["player"],
            i["average_minutes"],
            i["games_played"],
            i["minutes_season"],
            i["prior_average_minutes"],
        )
        for i in injuries
    ] == [
        ("LeBron James", 33.2, 55, "2026-27", None),
        ("Gabe Vincent", 11.5, 1, "2026-27", 29.0),
        ("Bronny James", 0.0, 2, "2026-27", None),
    ]
    assert result.structured_content["limits"] == [
        "Statuses are the official NBA report's own words, not a prediction of who plays."
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_null_default_season_says_no_seasons_minutes_are_available(call):
    def no_minutes(body):
        body.update(minutes_season=None, minutes_published_season=None)
        for row in body["injuries"]:
            row.update(
                average_minutes=None,
                games_played=0,
                minutes_season=None,
                prior_average_minutes=None,
                prior_games_played=0,
                prior_minutes_season=None,
            )

    result = await call("get_injuries", {"date": SLATE_DATE}, via=two_seasons(no_minutes))

    assert lines_of(result)[0] == (
        "2026-10-22 official NBA injury report: 21 players listed across 4 games; no season's minutes are "
        "available."
    )
    assert result.structured_content["minutes_season"] is None
    assert result.structured_content["minutes_published_season"] is None
    assert result.structured_content["limits"][-1] == (
        "No regular-season minutes are on record for 21 of 21 entries; do not estimate them."
    )


async def test_an_empty_two_season_report_names_the_default_season(call):
    result = await call("get_injuries", {"date": SLATE_DATE, "team": "WAS"}, via=two_seasons())

    assert lines_of(result)[0] == (
        "2026-10-22 official NBA injury report for WAS: no players listed; minutes are the 2026-27 season's (the "
        "published season is 2025-26)."
    )


async def test_the_description_and_reading_lead_with_the_players_who_average_the_most_minutes(
    server_for, transport
):
    from statsplus_mcp.tools import injuries

    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_injuries")

    assert "regular-season minutes per game" in tool.description
    assert injuries.READING.startswith(
        "Reading: lead with the Out, Doubtful and Questionable players who average the most minutes, each "
        "with his minutes per game, status, reason and report time;"
    )


async def test_stale_entries_are_counted_in_the_limit_and_marked(call):
    def stale(body):
        body["injuries"][2]["stale"] = True
        body["injuries"][3]["stale"] = True

    result = await call("get_injuries", {"date": DATE}, via=injuries_with(stale))

    lines = lines_of(result)
    assert lines[3] == f"Cade Cunningham (DET): Questionable (Left knee soreness){NOMIN}; {REPORT}, stale."
    assert lines[2] == f"Jalen Duren (DET): Out (Left ankle sprain){NOMIN}; {REPORT}."
    assert (
        "Limit: 2 of 4 entries are stale (stale means the game had not started and the stored report was last "
        "retrieved more than 45 minutes ago (one missed 30-minute refresh)); state the retrieved time with "
        "those statuses." in lines
    )
    assert [i["stale"] for i in result.structured_content["injuries"]] == [False, False, True, True]


async def test_a_day_with_no_stored_report_is_an_empty_limit_not_a_clean_bill(call):
    result = await call("get_injuries", {"date": "2026-04-11", "team": "DET"})

    assert lines_of(result) == [
        "2026-04-11 official NBA injury report for DET: no players listed.",
        "Limit: Statuses are the official NBA report's own words, not a prediction of who plays.",
        "Limit: No injury-report entries returned for 2026-04-11 and DET (no games, no report stored yet, or no "
        "listed player); that does not mean no one is hurt.",
    ]
    assert result.structured_content["injuries"] == []


async def test_a_team_with_no_entries_on_a_stored_day_is_not_called_a_missing_report(call):
    # 2026-04-10 has a stored report (four entries) but none for BOS: the response cannot tell the two apart.
    result = await call("get_injuries", {"date": DATE, "team": "BOS"})

    assert lines_of(result)[0] == "2026-04-10 official NBA injury report for BOS: no players listed."
    assert (
        "Limit: No injury-report entries returned for 2026-04-10 and BOS (no games, no report stored yet, or "
        "no listed player); that does not mean no one is hurt." in lines_of(result)
    )
    assert "No injury report is stored" not in text_of(result)


@pytest.mark.parametrize("code", ["provider_unavailable", "query_timeout"])
async def test_an_unavailable_report_is_data_to_state_not_an_error(call, code):
    result = await call("get_injuries", {"date": DATE}, via=error(code))

    assert not result.is_error
    assert lines_of(result) == [
        "2026-04-10 injury report: unavailable.",
        f"Limit: The injury report is unavailable ({code}); say so, and do not infer that no one is injured.",
    ]
    assert result.structured_content["unavailable"] == code


async def test_another_backend_error_is_a_tool_error(call):
    result = await call("get_injuries", {"date": DATE}, via=error("invalid_token", 401))

    assert result.is_error
    assert "invalid_token" in text_of(result)


async def test_an_unknown_team_is_refused_before_any_request(call, transport):
    result = await call("get_injuries", {"date": DATE, "team": "Gotham"})

    assert result.is_error
    assert text_of(result).startswith('"Gotham" names no single NBA team. Pass one of: Atlanta Hawks (ATL)')
    assert transport.requests == []


# --- get_on_off -------------------------------------------------------------


async def test_on_off_translates_names_to_ids_and_renders_every_teammate(call, transport):
    result = await call("get_on_off", {"team": "Nuggets", "off": ["Nikola Jokic"]})

    assert transport.paths() == [
        "/api/games/seasons",
        "/api/teams/DEN/season-minutes",
        "/api/on_off",
        "/api/on_off",
    ]
    # The asked state, then its comparison: the team's full season, no players (crf04/statsplus#460).
    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2025-26")],
    ]
    assert lines_of(result) == [
        "Denver Nuggets (DEN) 2025-26 with Nikola Jokić off the floor (status ok, source pbpstats, cached "
        "2026-04-10T18:00:00+00:00), compared with each player's full season (status ok, cached "
        "2026-04-10T18:10:00+00:00): 2 players with minutes.",
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09 | full season: minutes 2648, usage 26.7%; per 36 "
        "PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, 3PA 7.65, TOV 2.62, FTA 4.76.",
        "Aaron Gordon: minutes 355, possessions 700, usage 18.4%; per 36 PTS 21.3, REB 9.63, AST 4.56, "
        "3PM 2.03, FGA 15.21, 3PA 5.68, TOV 3.04, FTA 6.08 | full season: minutes 1743, usage 17.3%; per 36 "
        "PTS 17.76, REB 7.54, AST 3.82, 3PM 1.66, FGA 12.81, 3PA 4.25, TOV 1.86, FTA 3.51.",
        "Limit: Per-36 rates are the backend's totals * 36 / minutes from PBPStats' whole-number minutes; no "
        "minimum-minutes threshold is applied, so state each rate with its minutes.",
    ]
    murray = result.structured_content["players"][0]
    assert murray == {
        "name": "Jamal Murray",
        "minutes": 946,
        "possessions": 1856,
        "usage": 29.62,
        "per36": {
            "PTS": 25.76,
            "REB": 4.26,
            "AST": 8.45,
            "3PM": 2.85,
            "FGA": 18.76,
            "3PA": 6.74,
            "TOV": 3.35,
            "FTA": 6.09,
        },
        "compare": {
            "minutes": 2648,
            "usage": 26.7,
            "per36": {
                "PTS": 22.84,
                "REB": 4.09,
                "AST": 7.13,
                "3PM": 2.92,
                "FGA": 17.44,
                "3PA": 7.65,
                "TOV": 2.62,
                "FTA": 4.76,
            },
        },
    }
    assert result.structured_content["compare"] == {
        "status": "ok",
        "cached_at": "2026-04-10T18:10:00+00:00",
        "stale": False,
    }
    blob = text_of(result) + json.dumps(result.structured_content)
    assert "player_id" not in blob and "203999" not in blob and "1627750" not in blob
    # Raw totals are not passed on: a total only restates minutes x rate (crf04/statsplus#229).
    assert '"totals"' not in blob and "totals PTS" not in blob and "677" not in blob
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_on_off_for_an_unserved_season_says_so_without_calling_it_a_backtest(call):
    details = {"season": "2026-27", "published_season": "2025-26", "stream": "player_game_logs"}
    refusal = {"error": {"code": "season_unavailable", "message": "unavailable", "details": details}}
    via = FixtureTransport({"/teams/DEN/season-minutes": lambda r: httpx.Response(503, json=refusal)})

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"], "season": "2026-27"}, via=via)

    assert result.is_error
    assert lines_of(result) == [
        "That season's data is unavailable: CourtAI cannot read the 2026-27 player_game_logs data. "
        "CourtAI's published season, 2025-26, is available by omitting `season`."
    ]


async def test_on_off_sends_on_and_off_players_and_the_requested_season(call, transport):
    result = await call(
        "get_on_off",
        {"team": "DEN", "on": ["Murray"], "off": ["Jokic", "Aaron Gordon"], "season": "2024-25"},
    )

    assert transport.paths() == ["/api/teams/DEN/season-minutes", "/api/on_off", "/api/on_off"]
    # The roster read serves only the Backtest seasons, so it takes the default; the split keeps 2024-25.
    assert dict(transport.requests[0].url.params) == {}
    # The comparison is the full season whatever the lineup (crf04/statsplus#460).
    assert transport.on_off_params() == [
        [
            ("team", "DEN"),
            ("season", "2024-25"),
            ("on[]", "1627750"),
            ("off[]", "203999"),
            ("off[]", "203932"),
        ],
        [("team", "DEN"), ("season", "2024-25")],
    ]
    assert lines_of(result)[0] == (
        "Denver Nuggets (DEN) 2024-25 with Jamal Murray on the floor and Nikola Jokić and Aaron Gordon off the floor "
        "(status ok, source pbpstats, cached 2026-04-10T18:00:00+00:00), compared with each player's full "
        "season (status ok, cached 2026-04-10T18:10:00+00:00): no player with minutes."
    )
    assert "Limit: No teammate has minutes in this lineup state." in lines_of(result)


async def test_a_backtest_season_also_picks_that_seasons_roster(call, transport):
    await call("get_on_off", {"team": "DEN", "off": ["Jokic"], "season": "2026-27"})

    assert dict(transport.requests[0].url.params) == {"season": "2026-27"}
    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2026-27"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2026-27")],
    ]


async def test_no_season_reads_courtais_default_season_for_the_roster_and_both_splits(call, transport):
    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=offering(transport), **IN_OCTOBER
    )

    roster = next(r for r in transport.requests if r.url.path == "/api/teams/DEN/season-minutes")
    assert dict(roster.url.params) == {"season": "2026-27"}
    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2026-27"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2026-27")],
    ]
    assert lines_of(result)[0].startswith("Denver Nuggets (DEN) 2026-27 with Nikola Jokić off the floor")


async def test_a_published_default_season_is_named_rather_than_left_to_the_roster(call, transport):
    """After the Season Cutover CourtAI's default is the Published Season, which the roster read does not
    follow: the fixture's, like the backend's, answers 2025-26 with none named."""

    seasons = {**load("seasons-next-offered.json"), "default_season": "2026-27"}
    transport.overrides["/games/seasons"] = lambda request: httpx.Response(200, json=seasons)

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, **IN_OCTOBER)

    roster = next(r for r in transport.requests if r.url.path == "/api/teams/DEN/season-minutes")
    assert dict(roster.url.params) == {"season": "2026-27"}
    assert lines_of(result)[0].startswith("Denver Nuggets (DEN) 2026-27 with Nikola Jokić off the floor")
    assert [dict(params)["season"] for params in transport.on_off_params()] == ["2026-27", "2026-27"]


async def test_a_named_season_wins_over_courtais_default(call, transport):
    arguments = {"team": "DEN", "off": ["Jokic"], "season": "2025-26"}
    await call("get_on_off", arguments, via=offering(transport), **IN_OCTOBER)

    assert [dict(params)["season"] for params in transport.on_off_params()] == ["2025-26", "2025-26"]


async def test_the_description_states_courtais_default_season(server_for, transport):
    on_off = {tool.name: tool for tool in await server_for(transport).list_tools()}["get_on_off"]

    assert "omit it for CourtAI's default season" in on_off.description
    assert "CourtAI's default season" in on_off.input_schema["properties"]["season"]["description"]


async def test_an_ambiguous_name_asks_which_player_and_fetches_nothing(call, transport):
    result = await call("get_on_off", {"team": "DEN", "on": ["Jamal"], "off": ["Jokic"]})

    assert lines_of(result) == [
        '"Jamal" matches 2 players. Ask the user which one they mean:',
        "- Jamal Cain (DEN)",
        "- Jamal Murray (DEN)",
    ]
    assert result.structured_content["needs_choice"] == [
        {"name": "Jamal Cain", "team": "DEN"},
        {"name": "Jamal Murray", "team": "DEN"},
    ]
    assert transport.paths() == ["/api/games/seasons", "/api/teams/DEN/season-minutes"]


async def test_a_name_off_the_roster_is_a_limit_with_close_names(call, transport):
    result = await call("get_on_off", {"team": "DEN", "off": ["Aaron Gordan"]})

    assert lines_of(result) == [
        "Limit: Couldn't resolve Aaron Gordan to a player on DEN's 2025-26 roster (players appear once "
        "they've logged a game); nothing was fetched.",
        "DEN players with close names in 2025-26: Aaron Gordon.",
    ]
    assert transport.paths() == ["/api/games/seasons", "/api/teams/DEN/season-minutes"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"team": "DEN"}, "Name at least one player in `on` or `off`."),
        (
            {"team": "DEN", "on": ["Murray"], "off": ["Jamal Murray"]},
            "A player cannot be both on and off the floor.",
        ),
        ({"team": "Gotham", "off": ["Murray"]}, '"Gotham" names no single NBA team.'),
    ],
)
async def test_an_invalid_lineup_is_refused_with_a_reason(call, transport, arguments, message):
    result = await call("get_on_off", arguments)

    assert result.is_error
    assert text_of(result).startswith(message)
    assert "/api/on_off" not in transport.paths()


async def test_more_than_the_backends_caps_is_refused(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_on_off")

    properties = tool.input_schema["properties"]
    assert (properties["on"]["anyOf"][0]["maxItems"], properties["off"]["anyOf"][0]["maxItems"]) == (5, 15)


async def test_a_stale_split_says_which_cached_copy_it_is(call):
    def stale(body):
        body["stale"] = True
        body["cached_at"] = "2026-04-09T18:00:00+00:00"

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(stale))

    assert "(status ok, source pbpstats, cached 2026-04-09T18:00:00+00:00, stale)" in lines_of(result)[0]
    assert (
        "Limit: Stale: PBPStats could not be refreshed, so this is the copy cached at "
        "2026-04-09T18:00:00+00:00; state that date next to these numbers." in lines_of(result)
    )
    assert result.structured_content["stale"] is True


async def test_an_unavailable_split_returns_no_numbers_and_says_so(call):
    def unavailable(body):
        body.update(status="unavailable", cached_at=None, players=[])

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(unavailable))

    assert not result.is_error
    assert lines_of(result)[0] == (
        "Denver Nuggets (DEN) 2025-26 with Nikola Jokić off the floor: unavailable (source pbpstats), compared "
        "with each player's full season (status ok, cached 2026-04-10T18:10:00+00:00)."
    )
    assert (
        "Limit: On/off splits are unavailable (PBPStats could not be reached and no cached copy exists); say "
        "so and do not estimate them." in lines_of(result)
    )
    assert result.structured_content["players"] == []
    assert result.structured_content["status"] == "unavailable"
    # The comparison is still read and stated, so the answer says what each state holds.
    assert result.structured_content["compare"]["status"] == "ok"
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_only_on_players_compare_with_each_full_season(call, transport):
    result = await call("get_on_off", {"team": "DEN", "on": ["Jokic"]})

    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), ("on[]", "203999")],
        [("team", "DEN"), ("season", "2025-26")],
    ]
    assert lines_of(result)[0].startswith(
        "Denver Nuggets (DEN) 2025-26 with Nikola Jokić on the floor (status ok, source pbpstats, cached "
        "2026-04-10T18:05:00+00:00), compared with each player's full season (status ok, cached "
        "2026-04-10T18:10:00+00:00): 3 players with minutes."
    )
    # The full season includes the named player's own minutes, so he is compared too.
    assert lines_of(result)[1] == (
        "Nikola Jokić: minutes 2210, possessions 4450, usage 30.11%; per 36 PTS 26.24, REB 12.51, AST 9.61, "
        "3PM 1.95, FGA 18.73, 3PA 3.34, TOV 2.61, FTA 5.38 | full season: minutes 2210, usage 30.11%; per 36 "
        "PTS 26.24, REB 12.51, AST 9.61, 3PM 1.95, FGA 18.73, 3PA 3.34, TOV 2.61, FTA 5.38."
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_teammate_the_full_season_lacks_has_no_minutes_there(call):
    def without_gordon(body):
        body["players"] = [p for p in body["players"] if p["name"] != "Aaron Gordon"]

    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(None, compare=without_gordon)
    )

    assert lines_of(result)[2] == (
        "Aaron Gordon: minutes 355, possessions 700, usage 18.4%; per 36 PTS 21.3, REB 9.63, AST 4.56, "
        "3PM 2.03, FGA 15.21, 3PA 5.68, TOV 3.04, FTA 6.08 | full season: no minutes."
    )
    assert result.structured_content["players"][1]["compare"] is None
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize(
    ("on", "off", "asked"),
    [
        ([], ["Jokic"], [("off[]", "203999")]),
        (["Jokic"], [], [("on[]", "203999")]),
        (["Murray"], ["Jokic"], [("on[]", "1627750"), ("off[]", "203999")]),
        # Six players: the flipped lineup would have put all six on the floor, so #229 had no comparison.
        (
            ["Murray", "Peyton Watson", "Christian Braun"],
            ["Jokic", "Aaron Gordon", "Jamal Cain"],
            [
                ("on[]", "1627750"),
                ("on[]", "900"),
                ("on[]", "901"),
                ("off[]", "203999"),
                ("off[]", "203932"),
                ("off[]", CAIN),
            ],
        ),
    ],
    ids=["off only", "on only", "on and off", "six named"],
)
async def test_every_lineup_reads_the_asked_split_then_the_full_season(call, on, off, asked):
    """crf04/statsplus#460 AC2: exactly two /on_off reads, the second with no players."""

    via = den_roster_of("Peyton Watson", "Christian Braun")

    result = await call("get_on_off", {"team": "DEN", "on": on, "off": off}, via=via)

    assert via.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), *asked],
        [("team", "DEN"), ("season", "2025-26")],
    ]
    assert result.structured_content["compare"] == {
        "status": "ok",
        "cached_at": "2026-04-10T18:10:00+00:00",
        "stale": False,
    }
    assert "No comparison" not in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


def den_roster_of(*extra: str) -> FixtureTransport:
    roster = load("teams-season-minutes-den.json")
    roster["players"] += [
        {**roster["players"][0], "name": name, "player_id": 900 + i} for i, name in enumerate(extra)
    ]
    return FixtureTransport({"/teams/DEN/season-minutes": lambda r: httpx.Response(200, json=roster)})


async def test_a_player_named_twice_counts_once(call, transport):
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic", "Nikola Jokic", "jokic"]})

    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2025-26")],
    ]
    assert result.structured_content["off"] == ["Nikola Jokić"]


async def test_a_rate_an_older_backend_copy_lacks_reads_n_a_never_zero(call):
    def before_fg3a_tov_fta(body):
        for p in body["players"]:
            for key in ("fg3a", "tov", "fta"):
                p["per36"].pop(key)

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(before_fg3a_tov_fta))

    assert lines_of(result)[1].startswith(
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA n/a, TOV n/a, FTA n/a | full season:"
    )
    assert result.structured_content["players"][0]["per36"]["TOV"] is None


async def test_a_stale_comparison_is_stated_next_to_its_numbers(call):
    def stale(body):
        body.update(stale=True, cached_at="2026-04-08T18:00:00+00:00")

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(None, compare=stale))

    assert (
        ", compared with each player's full season (status ok, cached 2026-04-08T18:00:00+00:00, stale)"
        in (lines_of(result)[0])
    )
    assert (
        "Limit: Stale: the comparison with each player's full season is the copy cached at "
        "2026-04-08T18:00:00+00:00; state that date next to its numbers." in lines_of(result)
    )


@pytest.mark.parametrize(
    "compare",
    [
        lambda body: body.update(status="unavailable", cached_at=None, players=[]),
        httpx.Response(503, json={"error": {"code": "upstream_unavailable", "message": "PBPStats is down."}}),
        httpx.Response(429, json={"error": {"code": "rate_limited", "message": "Slow down."}}),
        # A backend before crf04/statsplus#460 refuses the read with no players.
        httpx.Response(
            400,
            json={
                "error": {"code": "invalid_input", "message": "Give at least one player in on[] or off[]."}
            },
        ),
    ],
    ids=["unavailable", "backend error", "account refusal", "backend before the full season"],
)
async def test_a_failed_comparison_still_answers_with_the_asked_state(call, compare):
    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(None, compare=compare)
    )

    assert not result.is_error
    assert lines_of(result)[1] == (
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09."
    )
    assert (
        "Limit: The comparison with each player's full season is unavailable; give the asked state's numbers "
        "alone." in lines_of(result)
    )
    assert result.structured_content["players"][0]["compare"] is None
    assert missing_from_text(result.structured_content, text_of(result)) == []


DOWN = {"error": {"code": "upstream_unavailable", "message": "PBPStats is down."}}


@pytest.mark.parametrize("compare", ["answers", "fails", "raises"])
async def test_a_failed_asked_split_is_a_tool_error_whatever_the_comparison_does(call, compare):
    def respond(request: httpx.Request) -> httpx.Response:
        if not full_season(request):
            return httpx.Response(503, json=DOWN)
        if compare == "answers":
            return httpx.Response(200, json=load("on-off-den-season.json"))
        if compare == "raises":
            raise RuntimeError("comparison broke")
        return httpx.Response(429, json={"error": {"code": "rate_limited", "message": "Slow down."}})

    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=FixtureTransport({"/on_off": respond})
    )

    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (503 upstream_unavailable): PBPStats is down."


class ComparisonHeld(FixtureTransport):
    """Fails the asked Jokić-off split at once and holds the full-season comparison for 2 s."""

    def __init__(self) -> None:
        super().__init__()
        self.comparison_cancelled = False

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/on_off" and not full_season(request):
            return httpx.Response(503, json=DOWN)
        if request.url.path == "/api/on_off":
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                self.comparison_cancelled = True
                raise
        return await super()._handle(request)


async def test_a_failed_asked_split_returns_at_once_and_cancels_a_held_comparison(call):
    via = ComparisonHeld()
    started = asyncio.get_running_loop().time()

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert asyncio.get_running_loop().time() - started < 1
    assert text_of(result) == "CourtAI returned an error (503 upstream_unavailable): PBPStats is down."
    assert via.comparison_cancelled


async def test_a_comparison_exception_other_than_an_api_error_still_surfaces(call):
    def respond(request: httpx.Request) -> httpx.Response | None:
        if full_season(request):
            raise RuntimeError("comparison broke")
        return None

    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=FixtureTransport({"/on_off": respond})
    )

    assert result.is_error
    assert text_of(result) == "Error executing tool get_on_off"


class SplitsHeldUntilBothAsked(FixtureTransport):
    """Answers no /on_off request until two are in flight; one left alone for 2 s fails instead."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = 0
        self.both = asyncio.Event()

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/on_off":
            self.waiting += 1
            if self.waiting == 2:
                self.both.set()
            try:
                await asyncio.wait_for(self.both.wait(), 2)
            except TimeoutError:
                return httpx.Response(503, json=DOWN)
        return await super()._handle(request)


async def test_the_asked_and_comparison_splits_are_fetched_at_once(call):
    via = SplitsHeldUntilBothAsked()

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert not result.is_error, text_of(result)
    assert lines_of(result)[1] == (
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09 | full season: minutes 2648, usage 26.7%; per 36 "
        "PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, 3PA 7.65, TOV 2.62, FTA 4.76."
    )


async def test_the_new_tools_are_read_only_and_say_what_they_cannot_answer(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    for name in ("get_injuries", "get_on_off"):
        assert tools[name].annotations.read_only_hint is True
        assert "Cannot answer: picks, predictions or probabilities" in tools[name].description


# --- The split's source (crf04/statsplus#410) -----------------------------------


def ours(body):
    """A split served from StatsPlus's own play-by-play: never stale."""

    body.update(source="statsplus", stale=False)


def ours_missing(*games):
    def mutate(body):
        ours(body)
        body["games_missing"] = list(games)

    return mutate


# Both lineup directions: the asked read is the Jokić-off fixture for `off`, the Jokić-on one for `on`; both
# compare with the full season.
JOKIC = {"off": {"team": "DEN", "off": ["Jokic"]}, "on": {"team": "DEN", "on": ["Jokic"]}}
CACHED = {"off": "2026-04-10T18:00:00+00:00", "on": "2026-04-10T18:05:00+00:00"}
OTHER = {"off": "each player's full season", "on": "each player's full season"}


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_statsplus_split_names_its_minutes_and_usage_and_no_pbpstats(call, side):
    result = await call("get_on_off", JOKIC[side], via=on_off_with(ours, compare=ours))

    lines = lines_of(result)
    assert "(status ok, source statsplus)" in lines[0]
    assert [line for line in lines if line.startswith("Limit:")] == [
        "Limit: Per-36 rates are the backend's totals * 36 / minutes from StatsPlus whole-number minutes; no "
        "minimum-minutes threshold is applied, so state each rate with its minutes.",
        "Limit: Usage is StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor plays.",
    ]
    assert "PBPStats" not in text_of(result)
    assert "games_missing" not in result.structured_content
    assert missing_from_text(result.structured_content, text_of(result)) == []


DET_HOU = {"game_id": "0022500123", "game_date": "2025-11-08", "matchup": "DET @ HOU"}
LAL_DEN = {"game_id": "0022500456", "game_date": "2025-11-10", "matchup": "LAL @ DEN"}


async def test_a_statsplus_split_names_each_missing_game_by_teams_and_date(call):
    via = on_off_with(ours_missing(DET_HOU, LAL_DEN), compare=ours)
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert (
        "Limit: 2 games are missing from these splits (no StatsPlus play-by-play): DET @ HOU, 2025-11-08; "
        "LAL @ DEN, 2025-11-10. Say so next to the numbers." in lines_of(result)
    )
    assert result.structured_content["games_missing"] == ["DET @ HOU, 2025-11-08", "LAL @ DEN, 2025-11-10"]
    assert "00225" not in text_of(result)
    assert "00225" not in json.dumps(result.structured_content)
    assert missing_from_text(result.structured_content, text_of(result)) == []

    one = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(ours_missing(DET_HOU)))
    assert (
        "Limit: 1 game is missing from these splits (no StatsPlus play-by-play): DET @ HOU, 2025-11-08. Say "
        "so next to the numbers." in lines_of(one)
    )


async def test_a_missing_game_without_its_matchup_or_date_is_a_game_never_its_id(call):
    no_matchup = {"game_id": "0022500789", "game_date": "2025-11-12"}
    no_date = {"game_id": "0022500790", "matchup": "BOS @ NYK"}
    via = on_off_with(ours_missing(DET_HOU, no_matchup, no_date, "0022500791"))
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert (
        "Limit: 4 games are missing from these splits (no StatsPlus play-by-play): DET @ HOU, 2025-11-08; "
        "a game; a game; a game. Say so next to the numbers." in lines_of(result)
    )
    assert "00225" not in text_of(result)
    assert "00225" not in json.dumps(result.structured_content)


async def test_an_empty_games_missing_adds_no_limit(call):
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(ours_missing()))

    assert not any("missing from these splits" in line for line in lines_of(result))


async def test_an_unavailable_statsplus_split_blames_no_pbpstats_outage(call):
    def unavailable(body):
        ours(body)
        body.update(status="unavailable", cached_at=None, players=[])

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(unavailable))

    assert "Limit: On/off splits are unavailable; say so and do not estimate them." in lines_of(result)
    assert "PBPStats" not in text_of(result)


async def test_the_descriptions_no_longer_claim_pbpstats_for_every_season(server_for, transport):
    tools = {t.name: t.description for t in await server_for(transport).list_tools()}

    assert (
        "splits for one season (StatsPlus play-by-play or PBPStats; the result names its source)"
        in tools["get_on_off"]
    )
    assert "from PBPStats for one season" not in tools["get_on_off"]
    assert "(StatsPlus or PBPStats on/off)" in tools["get_injury_scenarios"]
    assert "(PBPStats on/off)" not in tools["get_injury_scenarios"]


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_stale_statsplus_split_states_its_copy_and_blames_no_pbpstats(call, side):
    def stale(body):
        body.update(source="statsplus", stale=True, cached_at="2026-04-09T18:00:00+00:00")

    result = await call("get_on_off", JOKIC[side], via=on_off_with(stale, compare=stale))

    lines = lines_of(result)
    assert "(status ok, source statsplus, cached 2026-04-09T18:00:00+00:00, stale)" in lines[0]
    assert (
        "Limit: Stale: this is the copy cached at 2026-04-09T18:00:00+00:00; state that date next to these "
        "numbers." in lines
    )
    assert (
        f"Limit: Stale: the comparison with {OTHER[side]} is the copy cached at 2026-04-09T18:00:00+00:00; "
        "state that date next to its numbers." in lines
    )
    assert "PBPStats" not in text_of(result)
    assert result.structured_content["stale"] is True
    assert result.structured_content["compare"]["stale"] is True


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_statsplus_comparison_beside_a_pbpstats_split_qualifies_each_side(call, side):
    """Across a coverage transition the comparison can come from StatsPlus while the asked split is PBPStats'."""

    result = await call("get_on_off", JOKIC[side], via=on_off_with(None, compare=ours_missing(DET_HOU)))

    lines = lines_of(result)
    assert f", compared with {OTHER[side]} (status ok, source statsplus)" in lines[0]
    assert [line for line in lines if line.startswith("Limit:")] == [
        "Limit: Per-36 rates are the backend's totals * 36 / minutes from PBPStats' whole-number minutes in "
        f"the asked state and StatsPlus whole-number minutes in the comparison with {OTHER[side]}; no "
        "minimum-minutes threshold is applied, so state each rate with its minutes.",
        f"Limit: Usage is PBPStats usage in the asked state and StatsPlus usage in the comparison with "
        f"{OTHER[side]} (StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor plays); "
        "they are different measures, so give each side's usage with its source.",
        f"Limit: 1 game is missing from the comparison with {OTHER[side]} (no StatsPlus play-by-play): "
        "DET @ HOU, 2025-11-08. Say so next to its numbers.",
    ]
    compare = result.structured_content["compare"]
    assert compare["source"] == "statsplus"
    assert compare["games_missing"] == ["DET @ HOU, 2025-11-08"]
    assert "games_missing" not in result.structured_content
    assert "00225" not in text_of(result)
    assert "00225" not in json.dumps(result.structured_content)
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_pbpstats_comparison_beside_a_statsplus_split_qualifies_each_side(call, side):
    result = await call("get_on_off", JOKIC[side], via=on_off_with(ours))

    lines = lines_of(result)
    assert "(status ok, source statsplus)" in lines[0]
    assert f", compared with {OTHER[side]} (status ok, source pbpstats, cached " in lines[0]
    assert [line for line in lines if line.startswith("Limit:")] == [
        "Limit: Per-36 rates are the backend's totals * 36 / minutes from StatsPlus whole-number minutes in "
        f"the asked state and PBPStats' whole-number minutes in the comparison with {OTHER[side]}; no "
        "minimum-minutes threshold is applied, so state each rate with its minutes.",
        f"Limit: Usage is StatsPlus usage in the asked state and PBPStats usage in the comparison with "
        f"{OTHER[side]} (StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor plays); "
        "they are different measures, so give each side's usage with its source.",
    ]
    assert result.structured_content["compare"]["source"] == "pbpstats"


async def test_missing_games_both_sides_share_are_stated_once_and_others_per_side(call):
    same = await call(
        "get_on_off", JOKIC["off"], via=on_off_with(ours_missing(DET_HOU), compare=ours_missing(DET_HOU))
    )
    stated = [line for line in lines_of(same) if "missing from" in line]
    assert stated == [
        "Limit: 1 game is missing from these splits (no StatsPlus play-by-play): DET @ HOU, 2025-11-08. Say "
        "so next to the numbers."
    ]
    assert same.structured_content["compare"]["games_missing"] == ["DET @ HOU, 2025-11-08"]

    differ = await call(
        "get_on_off", JOKIC["off"], via=on_off_with(ours_missing(DET_HOU), compare=ours_missing(LAL_DEN))
    )
    assert [line for line in lines_of(differ) if "missing from" in line] == [
        "Limit: 1 game is missing from these splits (no StatsPlus play-by-play): DET @ HOU, 2025-11-08. Say "
        "so next to the numbers.",
        "Limit: 1 game is missing from the comparison with each player's full season (no StatsPlus "
        "play-by-play): LAL @ DEN, 2025-11-10. Say so next to its numbers.",
    ]


@pytest.mark.parametrize(
    ("asked", "compare", "expected"),
    [
        # Asked [A], comparison [A, B]: A is stated once, B as the comparison's alone.
        (
            [DET_HOU],
            [DET_HOU, LAL_DEN],
            [
                "Limit: 1 game is missing from these splits (no StatsPlus play-by-play): DET @ HOU, 2025-11-08. "
                "Say so next to the numbers.",
                "Limit: 1 game is missing from the comparison with each player's full season (no StatsPlus "
                "play-by-play): LAL @ DEN, 2025-11-10. Say so next to its numbers.",
            ],
        ),
        # The same games in another order are the same games.
        (
            [DET_HOU, LAL_DEN],
            [LAL_DEN, DET_HOU],
            [
                "Limit: 2 games are missing from these splits (no StatsPlus play-by-play): DET @ HOU, "
                "2025-11-08; LAL @ DEN, 2025-11-10. Say so next to the numbers."
            ],
        ),
    ],
    ids=["partial overlap", "reordered"],
)
async def test_a_missing_game_both_sides_share_is_stated_once(call, asked, compare, expected):
    via = on_off_with(ours_missing(*asked), compare=ours_missing(*compare))
    result = await call("get_on_off", JOKIC["off"], via=via)

    assert [line for line in lines_of(result) if "missing from" in line] == expected
    assert result.structured_content["compare"]["games_missing"] == [
        f"{g['matchup']}, {g['game_date']}" for g in compare
    ]


def unavailable(body):
    body.update(status="unavailable", cached_at=None, players=[])


def ours_unavailable(body):
    ours(body)
    unavailable(body)


@pytest.mark.parametrize("side", ["off", "on"])
@pytest.mark.parametrize(
    ("asked", "compare", "expected"),
    [
        (
            ours,
            unavailable,
            [
                "Limit: Per-36 rates are the backend's totals * 36 / minutes from StatsPlus whole-number "
                "minutes; no minimum-minutes threshold is applied, so state each rate with its minutes.",
                "Limit: Usage is StatsPlus usage: his FGA + 0.44·FTA + TOV as a share of the team's on-floor "
                "plays.",
                "Limit: The comparison with {other} is unavailable; give the asked state's numbers alone.",
            ],
        ),
        (
            None,
            ours_unavailable,
            [
                "Limit: Per-36 rates are the backend's totals * 36 / minutes from PBPStats' whole-number "
                "minutes; no minimum-minutes threshold is applied, so state each rate with its minutes.",
                "Limit: The comparison with {other} is unavailable; give the asked state's numbers alone.",
            ],
        ),
    ],
    ids=["statsplus beside unavailable pbpstats", "pbpstats beside unavailable statsplus"],
)
async def test_an_unavailable_comparison_from_the_other_source_mixes_no_measures(
    call, side, asked, compare, expected
):
    """No comparison numbers are shown, so neither its minutes nor its usage is described."""

    result = await call("get_on_off", JOKIC[side], via=on_off_with(asked, compare=compare))

    lines = [line for line in lines_of(result) if line.startswith("Limit:")]
    assert lines == [line.replace("{other}", OTHER[side]) for line in expected]
    assert "in the comparison with" not in text_of(result)
    assert "different measures" not in text_of(result)


# --- Game coverage of a StatsPlus split (crf04/statsplus-mcp#251) ---------------

OKC_DAL = {"game_id": "0022600142", "game_date": "2026-10-28", "matchup": "OKC @ DAL"}
BOS_NYK = {"game_id": "0022600150", "game_date": "2026-10-30", "matchup": "BOS @ NYK"}


def covered(*missing, split_games=7, last="2026-10-23"):
    """A StatsPlus split with backend#764's coverage fields: 10 team games, `missing` not stored."""

    def mutate(body):
        ours(body)
        body.update(
            team_games=10,
            games_included=10 - len(missing),
            games_through="2026-11-08",
            split_games=split_games,
            last_split_game_date=last,
            games_missing=list(missing),
        )

    return mutate


@pytest.mark.parametrize("side", ["off", "on"])
async def test_a_covered_statsplus_split_states_its_games_not_a_cache(call, side):
    result = await call("get_on_off", JOKIC[side], via=on_off_with(covered(), compare=covered()))

    lines = lines_of(result)
    assert (
        "(status ok, source statsplus, covers 10 of 10 DEN games through 2026-11-08; this lineup last "
        "occurred 2026-10-23, in 7 games), compared with each player's full season (status ok, source "
        "statsplus, covers 10 of 10 DEN games through 2026-11-08): "
    ) in lines[0]
    assert "cached" not in text_of(result)
    data = result.structured_content
    assert {k: data[k] for k in ("team_games", "games_included", "games_through", "split_games")} == {
        "team_games": 10,
        "games_included": 10,
        "games_through": "2026-11-08",
        "split_games": 7,
    }
    assert data["last_split_game_date"] == "2026-10-23"
    assert data["compare"]["games_through"] == "2026-11-08"
    assert missing_from_text(data, text_of(result)) == []


async def test_a_covered_split_names_the_games_it_is_behind(call):
    one = await call("get_on_off", JOKIC["off"], via=on_off_with(covered(OKC_DAL), compare=covered()))
    assert (
        "covers 9 of 10 DEN games through 2026-11-08, 1 game behind: OKC @ DAL 2026-10-28; this lineup last "
        "occurred 2026-10-23, in 7 games)" in lines_of(one)[0]
    )
    assert missing_from_text(one.structured_content, text_of(one)) == []

    two = await call(
        "get_on_off", JOKIC["off"], via=on_off_with(covered(OKC_DAL, BOS_NYK), compare=covered(OKC_DAL))
    )
    assert (
        "covers 8 of 10 DEN games through 2026-11-08, 2 games behind: OKC @ DAL 2026-10-28; BOS @ NYK "
        "2026-10-30; this lineup" in lines_of(two)[0]
    )
    assert (
        "(status ok, source statsplus, covers 9 of 10 DEN games through 2026-11-08, 1 game behind: OKC @ "
        "DAL 2026-10-28):" in lines_of(two)[0]
    )
    assert "00226" not in text_of(two)
    compare = two.structured_content["compare"]
    assert (two.structured_content["games_included"], compare["games_included"]) == (8, 9)
    assert (compare["team_games"], compare["games_through"]) == (10, "2026-11-08")


async def test_a_lineup_that_never_occurred_says_so(call):
    via = on_off_with(covered(split_games=0, last=None), compare=covered())
    result = await call("get_on_off", JOKIC["off"], via=via)

    assert (
        "covers 10 of 10 DEN games through 2026-11-08; this lineup occurred in 0 games)"
        in lines_of(result)[0]
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_statsplus_split_from_a_backend_without_coverage_states_no_cache_time(call):
    result = await call("get_on_off", JOKIC["off"], via=on_off_with(ours, compare=ours))

    assert "(status ok, source statsplus), compared with" in lines_of(result)[0]
    assert "cached" not in text_of(result)
    assert (result.structured_content["cached_at"], result.structured_content["compare"]["cached_at"]) == (
        None,
        None,
    )
    assert "team_games" not in result.structured_content
    assert "covers" not in text_of(result)


async def test_the_description_says_what_the_coverage_line_means(server_for, transport):
    tools = {t.name: t.description for t in await server_for(transport).list_tools()}

    assert (
        "a StatsPlus split instead says which games it covers ('covers 9 of 10 SAC games through 2026-11-08' "
        "counts the team's finished regular-season games with stored play-by-play, the newest one's date; "
        "'1 game behind' names each finished game not yet stored) and when the asked lineup last occurred"
        in tools["get_on_off"]
    )


# --- Two-point attempts (crf04/statsplus#500) -----------------------------------


def ours_with_fg2a(fg2a):
    """A StatsPlus split whose per-36 rates carry `fg2a` (crf04/statsplus-backend#775), by player name."""

    def mutate(body):
        ours(body)
        for p in body["players"]:
            if p["name"] in fg2a:
                p["per36"]["fg2a"] = fg2a[p["name"]]

    return mutate


async def test_a_split_with_two_point_attempts_prints_2pa_after_fta_on_both_sides(call):
    via = on_off_with(
        ours_with_fg2a({"Jamal Murray": 12.02, "Aaron Gordon": 0.0}),
        compare=ours_with_fg2a({"Jamal Murray": 9.79, "Aaron Gordon": 8.56}),
    )
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert lines_of(result)[1:3] == [
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09, 2PA 12.02 | full season: minutes 2648, usage "
        "26.7%; per 36 PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, 3PA 7.65, TOV 2.62, FTA 4.76, "
        "2PA 9.79.",
        "Aaron Gordon: minutes 355, possessions 700, usage 18.4%; per 36 PTS 21.3, REB 9.63, AST 4.56, "
        "3PM 2.03, FGA 15.21, 3PA 5.68, TOV 3.04, FTA 6.08, 2PA 0 | full season: minutes 1743, usage 17.3%; "
        "per 36 PTS 17.76, REB 7.54, AST 3.82, 3PM 1.66, FGA 12.81, 3PA 4.25, TOV 1.86, FTA 3.51, 2PA 8.56.",
    ]
    murray, gordon = result.structured_content["players"]
    assert list(murray["per36"].items())[-2:] == [("FTA", 6.09), ("2PA", 12.02)]
    assert list(murray["compare"]["per36"].items())[-2:] == [("FTA", 4.76), ("2PA", 9.79)]
    assert gordon["per36"]["2PA"] == 0.0
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_2pa_shows_only_on_the_side_that_carries_it(call):
    via = on_off_with(ours_with_fg2a({"Jamal Murray": 12.02, "Aaron Gordon": 6.17}))
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert lines_of(result)[1] == (
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09, 2PA 12.02 | full season: minutes 2648, usage "
        "26.7%; per 36 PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, 3PA 7.65, TOV 2.62, FTA 4.76."
    )
    murray = result.structured_content["players"][0]
    assert murray["per36"]["2PA"] == 12.02
    assert "2PA" not in murray["compare"]["per36"]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_2pa_shows_on_a_comparison_that_carries_it_beside_an_asked_state_without(call):
    via = on_off_with(None, compare=ours_with_fg2a({"Jamal Murray": 9.79, "Aaron Gordon": 0.0}))
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert lines_of(result)[1:3] == [
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09 | full season: minutes 2648, usage 26.7%; per 36 "
        "PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, 3PA 7.65, TOV 2.62, FTA 4.76, 2PA 9.79.",
        "Aaron Gordon: minutes 355, possessions 700, usage 18.4%; per 36 PTS 21.3, REB 9.63, AST 4.56, "
        "3PM 2.03, FGA 15.21, 3PA 5.68, TOV 3.04, FTA 6.08 | full season: minutes 1743, usage 17.3%; per 36 "
        "PTS 17.76, REB 7.54, AST 3.82, 3PM 1.66, FGA 12.81, 3PA 4.25, TOV 1.86, FTA 3.51, 2PA 0.",
    ]
    murray, gordon = result.structured_content["players"]
    assert "2PA" not in murray["per36"]
    assert murray["compare"]["per36"]["2PA"] == 9.79
    assert gordon["compare"]["per36"]["2PA"] == 0.0
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_statsplus_split_without_two_point_attempts_prints_no_2pa(call):
    """A backend before crf04/statsplus-backend#775: no 2PA, and none derived from FGA and 3PA."""

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(ours, compare=ours))

    assert "2PA" not in text_of(result)
    murray = result.structured_content["players"][0]
    assert list(murray["per36"]) == ["PTS", "REB", "AST", "3PM", "FGA", "3PA", "TOV", "FTA"]
    assert list(murray["compare"]["per36"]) == ["PTS", "REB", "AST", "3PM", "FGA", "3PA", "TOV", "FTA"]


# --- Makes (crf04/statsplus#500, crf04/statsplus-backend#796) --------------------

MURRAY_MAKES = {"fg2a": 12.02, "fgm": 9.12, "fg2m": 6.66, "ftm": 5.2}
GORDON_MAKES = {"fg2a": 9.53, "fgm": 7.81, "fg2m": 6.08, "ftm": 0.0}
MURRAY_SEASON_MAKES = {"fg2a": 9.79, "fgm": 8.4, "fg2m": 5.48, "ftm": 4.11}
GORDON_SEASON_MAKES = {"fg2a": 8.56, "fgm": 6.73, "fg2m": 5.07, "ftm": 2.66}
MAKES_LIMIT = (
    "Limit: FGM, FG2M and FTM appear only for a split in which every game has its makes stored; {has} has "
    "them and {lacks} does not, so state them for {has} alone and compare them with nothing."
)


def ours_with_per36(rates):
    """A StatsPlus split whose per-36 rates also carry `rates[name]` (backend keys), by player name."""

    def mutate(body):
        ours(body)
        for p in body["players"]:
            p["per36"].update(rates.get(p["name"], {}))

    return mutate


def makes_limits(result) -> list[str]:
    return [line for line in lines_of(result) if line.startswith("Limit: FGM, FG2M and FTM")]


async def test_a_split_with_makes_prints_fgm_fg2m_and_ftm_after_2pa_on_both_sides(call):
    via = on_off_with(
        ours_with_per36({"Jamal Murray": MURRAY_MAKES, "Aaron Gordon": GORDON_MAKES}),
        compare=ours_with_per36({"Jamal Murray": MURRAY_SEASON_MAKES, "Aaron Gordon": GORDON_SEASON_MAKES}),
    )
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert lines_of(result)[1:3] == [
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09, 2PA 12.02, FGM 9.12, FG2M 6.66, FTM 5.2 | full "
        "season: minutes 2648, usage 26.7%; per 36 PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, "
        "3PA 7.65, TOV 2.62, FTA 4.76, 2PA 9.79, FGM 8.4, FG2M 5.48, FTM 4.11.",
        "Aaron Gordon: minutes 355, possessions 700, usage 18.4%; per 36 PTS 21.3, REB 9.63, AST 4.56, "
        "3PM 2.03, FGA 15.21, 3PA 5.68, TOV 3.04, FTA 6.08, 2PA 9.53, FGM 7.81, FG2M 6.08, FTM 0 | full "
        "season: minutes 1743, usage 17.3%; per 36 PTS 17.76, REB 7.54, AST 3.82, 3PM 1.66, FGA 12.81, "
        "3PA 4.25, TOV 1.86, FTA 3.51, 2PA 8.56, FGM 6.73, FG2M 5.07, FTM 2.66.",
    ]
    murray, gordon = result.structured_content["players"]
    assert list(murray["per36"].items())[-4:] == [("2PA", 12.02), ("FGM", 9.12), ("FG2M", 6.66), ("FTM", 5.2)]
    assert list(murray["compare"]["per36"].items())[-4:] == [
        ("2PA", 9.79),
        ("FGM", 8.4),
        ("FG2M", 5.48),
        ("FTM", 4.11),
    ]
    assert gordon["per36"]["FTM"] == 0.0
    assert makes_limits(result) == []
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize("side", ["off", "on"])
async def test_makes_in_the_asked_state_only_print_there_with_one_limit(call, side):
    via = on_off_with(
        ours_with_per36(
            {"Jamal Murray": MURRAY_MAKES, "Aaron Gordon": GORDON_MAKES, "Nikola Jokic": MURRAY_MAKES}
        ),
        compare=ours_with_per36({"Jamal Murray": {"fg2a": 9.79}, "Aaron Gordon": {"fg2a": 8.56}}),
    )
    result = await call("get_on_off", JOKIC[side], via=via)

    assert makes_limits(result) == [
        MAKES_LIMIT.format(has="the asked state", lacks="the comparison with each player's full season")
    ]
    murray = next(p for p in result.structured_content["players"] if p["name"] == "Jamal Murray")
    assert list(murray["per36"])[-4:] == ["2PA", "FGM", "FG2M", "FTM"]
    assert list(murray["compare"]["per36"])[-2:] == ["FTA", "2PA"]
    assert "FTM" not in text_of(result).split(" | full season")[1].split("\n")[0]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_makes_in_the_comparison_only_print_there_with_one_limit(call):
    via = on_off_with(
        ours_with_per36({"Jamal Murray": {"fg2a": 12.02}, "Aaron Gordon": {"fg2a": 9.53}}),
        compare=ours_with_per36({"Jamal Murray": MURRAY_SEASON_MAKES, "Aaron Gordon": GORDON_SEASON_MAKES}),
    )
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert lines_of(result)[1] == (
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09, 2PA 12.02 | full season: minutes 2648, usage "
        "26.7%; per 36 PTS 22.84, REB 4.09, AST 7.13, 3PM 2.92, FGA 17.44, 3PA 7.65, TOV 2.62, FTA 4.76, "
        "2PA 9.79, FGM 8.4, FG2M 5.48, FTM 4.11."
    )
    assert makes_limits(result) == [
        MAKES_LIMIT.format(has="the comparison with each player's full season", lacks="the asked state")
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_no_makes_limit_when_the_comparison_is_unavailable(call):
    unavailable = httpx.Response(503, json={"error": {"code": "upstream_unavailable", "message": "down"}})
    via = on_off_with(ours_with_per36({"Jamal Murray": MURRAY_MAKES}), compare=unavailable)
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    assert result.structured_content["players"][0]["per36"]["FGM"] == 9.12
    assert makes_limits(result) == []


@pytest.mark.parametrize("makes_side", ["asked", "comparison"])
async def test_no_makes_limit_beside_comparison_rows_the_answer_does_not_print(call, makes_side):
    """Only printed rows count: here no asked player has a full-season row, so neither side's makes,
    printed or not, set off the limit."""

    def unmatched(body):
        if makes_side == "comparison":
            ours_with_per36({p["name"]: MURRAY_SEASON_MAKES for p in body["players"]})(body)
        else:
            ours(body)
        for p in body["players"]:
            p["player_id"] += 10_000_000

    asked = ours_with_per36({"Jamal Murray": MURRAY_MAKES}) if makes_side == "asked" else ours
    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(asked, compare=unmatched)
    )

    murray_line = lines_of(result)[1]
    assert murray_line.endswith(" | full season: no minutes.")
    assert ("FTA 6.09, 2PA 12.02, FGM 9.12, FG2M 6.66, FTM 5.2 |" in murray_line) == (makes_side == "asked")
    assert makes_limits(result) == []


async def test_a_split_without_makes_prints_none_and_derives_none(call):
    """A backend before crf04/statsplus-backend#796, or a split with an unfilled game: no FGM, FG2M or FTM,
    and FG2M is never derived from FGM and 3PM."""

    via = on_off_with(
        ours_with_per36({"Jamal Murray": {"fg2a": 12.02}}),
        compare=ours_with_per36({"Jamal Murray": {"fg2a": 9.79}}),
    )
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    for label in ("FGM", "FG2M", "FTM", "n/a"):
        assert label not in text_of(result)
    murray = result.structured_content["players"][0]
    assert list(murray["per36"])[-2:] == ["FTA", "2PA"]
    assert list(murray["compare"]["per36"])[-2:] == ["FTA", "2PA"]


async def test_a_malformed_mix_prints_only_the_makes_the_backend_sent(call):
    """The backend sends all three or none; a split carrying `fgm` alone prints FGM alone, never n/a."""

    via = on_off_with(ours_with_per36({"Jamal Murray": {"fgm": 9.12}}), compare=ours)
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=via)

    murray = result.structured_content["players"][0]
    assert list(murray["per36"])[-2:] == ["FTA", "FGM"]
    murray_line = lines_of(result)[1]
    assert "FTA 6.09, FGM 9.12 | full season" in murray_line
    assert "FG2M" not in murray_line and "FTM" not in murray_line and "n/a" not in text_of(result)
    assert makes_limits(result) == [
        MAKES_LIMIT.format(has="the asked state", lacks="the comparison with each player's full season")
    ]


async def test_brief_keeps_the_makes_and_their_limit(call):
    via = on_off_with(
        ours_with_per36({"Jamal Murray": MURRAY_MAKES, "Aaron Gordon": GORDON_MAKES}), compare=ours
    )
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"], "brief": True}, via=via)

    text = text_of(result)
    assert "FTA 6.09, 2PA 12.02, FGM 9.12, FG2M 6.66, FTM 5.2 | full season" in text
    assert (
        MAKES_LIMIT.format(has="the asked state", lacks="the comparison with each player's full season")
        in text
    )
    assert not text.startswith("Reading: ")


async def test_the_description_names_the_makes_only_where_the_split_reports_them(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    assert (
        "per-36 rates (PTS, REB, AST, 3PM, FGA, 3PA, TOV, FTA, and 2PA, FGM, FG2M and FTM when the split "
        "reports them)" in tools["get_on_off"].description
    )
