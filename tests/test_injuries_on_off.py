"""get_injuries, get_on_off and the Slate's injury counts (crf04/statsplus-mcp#70, crf04/statsplus#220).

Run against the fixture /api: the 2026-04-10 report (CHA's Brandon Miller and DET's Jalen Duren Out, Cade
Cunningham Questionable, Ron Holland II Available) and Denver's Jokic-off splits (Murray 946 minutes,
Gordon 355).
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime

import httpx
import pytest

from fixture_api import FixtureTransport, load, make_api, strip_opening
from parity import missing_from_text
from statsplus_mcp.tools import on_off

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
    """The fixture /on_off with the Jokić-off response passed through `mutate`, and the Jokić-on
    comparison through `compare` (a mutation, or an httpx.Response to answer with instead)."""

    asked, other = load("on-off-den-jokic-off.json"), load("on-off-den-jokic-on.json")
    if mutate:
        mutate(asked)
    if callable(compare):
        compare(other)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get_list("on[]"):
            return (
                compare if isinstance(compare, httpx.Response) else httpx.Response(200, json=deepcopy(other))
            )
        return httpx.Response(200, json=deepcopy(asked))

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

    assert transport.paths() == ["/api/teams/DEN/season-minutes", "/api/on_off", "/api/on_off"]
    # The asked state, then its comparison: Jokić on the floor instead.
    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2025-26"), ("on[]", "203999")],
    ]
    assert lines_of(result) == [
        "Denver Nuggets (DEN) 2025-26 with Nikola Jokić off the floor (status ok, source pbpstats, cached "
        "2026-04-10T18:00:00+00:00), compared with Nikola Jokić on the floor (status ok, cached "
        "2026-04-10T18:05:00+00:00): 2 players with minutes.",
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09 | with Nikola Jokić on the floor: minutes 1702, usage "
        "25.08%; per 36 PTS 21.22, REB 4, AST 6.39, 3PM 2.96, FGA 16.71, 3PA 8.16, TOV 2.22, FTA 4.02.",
        "Aaron Gordon: minutes 355, possessions 700, usage 18.4%; per 36 PTS 21.3, REB 9.63, AST 4.56, "
        "3PM 2.03, FGA 15.21, 3PA 5.68, TOV 3.04, FTA 6.08 | with Nikola Jokić on the floor: minutes 1388, usage "
        "17.02%; per 36 PTS 16.86, REB 7, AST 3.63, 3PM 1.56, FGA 12.19, 3PA 3.89, TOV 1.56, FTA 2.85.",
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
            "minutes": 1702,
            "usage": 25.08,
            "per36": {
                "PTS": 21.22,
                "REB": 4.0,
                "AST": 6.39,
                "3PM": 2.96,
                "FGA": 16.71,
                "3PA": 8.16,
                "TOV": 2.22,
                "FTA": 4.02,
            },
        },
    }
    assert result.structured_content["compare"] == {
        "on": ["Nikola Jokić"],
        "off": [],
        "status": "ok",
        "cached_at": "2026-04-10T18:05:00+00:00",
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
        "That season's data is unavailable: CourtAI cannot read the 2026-27 player_game_logs data. The "
        "2025-26 default season may be read by omitting `season`."
    ]


async def test_on_off_sends_on_and_off_players_and_the_requested_season(call, transport):
    result = await call(
        "get_on_off",
        {"team": "DEN", "on": ["Murray"], "off": ["Jokic", "Aaron Gordon"], "season": "2024-25"},
    )

    assert transport.paths() == ["/api/teams/DEN/season-minutes", "/api/on_off", "/api/on_off"]
    # The roster read serves only the Backtest seasons, so it takes the default; the split keeps 2024-25.
    assert dict(transport.requests[0].url.params) == {}
    # The comparison puts the `off` players on the floor with the `on` ones.
    assert transport.on_off_params() == [
        [
            ("team", "DEN"),
            ("season", "2024-25"),
            ("on[]", "1627750"),
            ("off[]", "203999"),
            ("off[]", "203932"),
        ],
        [("team", "DEN"), ("season", "2024-25"), ("on[]", "1627750"), ("on[]", "203999"), ("on[]", "203932")],
    ]
    assert lines_of(result)[0] == (
        "Denver Nuggets (DEN) 2024-25 with Jamal Murray on the floor and Nikola Jokić and Aaron Gordon off the floor "
        "(status ok, source pbpstats, cached 2026-04-10T18:00:00+00:00), compared with Jamal Murray and "
        "Nikola Jokić and Aaron Gordon on the floor (status ok, cached 2026-04-10T18:00:00+00:00): no player "
        "with minutes."
    )
    assert "Limit: No teammate has minutes in this lineup state." in lines_of(result)


async def test_a_backtest_season_also_picks_that_seasons_roster(call, transport):
    await call("get_on_off", {"team": "DEN", "off": ["Jokic"], "season": "2026-27"})

    assert dict(transport.requests[0].url.params) == {"season": "2026-27"}
    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2026-27"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2026-27"), ("on[]", "203999")],
    ]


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
    assert transport.paths() == ["/api/teams/DEN/season-minutes"]


async def test_a_name_off_the_roster_is_a_limit_with_close_names(call, transport):
    result = await call("get_on_off", {"team": "DEN", "off": ["Aaron Gordan"]})

    assert lines_of(result) == [
        "Limit: Couldn't resolve Aaron Gordan to a player on DEN's 2025-26 roster (players appear once "
        "they've logged a game); nothing was fetched.",
        "DEN players with close names in 2025-26: Aaron Gordon.",
    ]
    assert transport.paths() == ["/api/teams/DEN/season-minutes"]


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
        "Denver Nuggets (DEN) 2025-26 with Nikola Jokić off the floor: unavailable (source pbpstats), compared with Nikola "
        "Jokić "
        "on the floor (status ok, cached 2026-04-10T18:05:00+00:00)."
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


async def test_only_on_players_compare_with_those_players_off_the_floor(call, transport):
    result = await call("get_on_off", {"team": "DEN", "on": ["Jokic"]})

    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), ("on[]", "203999")],
        [("team", "DEN"), ("season", "2025-26"), ("off[]", "203999")],
    ]
    assert lines_of(result)[0].startswith(
        "Denver Nuggets (DEN) 2025-26 with Nikola Jokić on the floor (status ok, source pbpstats, cached "
        "2026-04-10T18:05:00+00:00), compared with Nikola Jokić off the floor (status ok, cached "
        "2026-04-10T18:00:00+00:00): 3 players with minutes."
    )
    # Jokić himself has no minutes with himself off the floor.
    assert lines_of(result)[1] == (
        "Nikola Jokić: minutes 2210, possessions 4450, usage 30.11%; per 36 PTS 26.24, REB 12.51, AST 9.61, "
        "3PM 1.95, FGA 18.73, 3PA 3.34, TOV 2.61, FTA 5.38 | with Nikola Jokić off the floor: no minutes."
    )
    assert result.structured_content["players"][0]["compare"] is None
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_more_than_five_on_the_floor_has_no_comparison_and_says_so(call):
    via = den_roster_of("Peyton Watson", "Christian Braun")

    result = await call(
        "get_on_off",
        {
            "team": "DEN",
            "on": ["Murray", "Peyton Watson", "Christian Braun"],
            "off": ["Jokic", "Aaron Gordon", "Jamal Cain"],
        },
        via=via,
    )

    assert via.paths().count("/api/on_off") == 1
    assert result.structured_content["compare"] is None
    assert missing_from_text(result.structured_content, text_of(result)) == []
    assert (
        "Limit: No comparison: putting every named player on the floor together would be more than 5 players."
        in lines_of(result)
    )


def den_roster_of(*extra: str) -> FixtureTransport:
    roster = load("teams-season-minutes-den.json")
    roster["players"] += [
        {**roster["players"][0], "name": name, "player_id": 900 + i} for i, name in enumerate(extra)
    ]
    return FixtureTransport({"/teams/DEN/season-minutes": lambda r: httpx.Response(200, json=roster)})


async def test_exactly_five_on_the_floor_still_has_its_comparison(call):
    via = den_roster_of("Peyton Watson")

    result = await call(
        "get_on_off",
        {"team": "DEN", "on": ["Murray", "Peyton Watson", "Jamal Cain"], "off": ["Jokic", "Aaron Gordon"]},
        via=via,
    )

    assert via.paths().count("/api/on_off") == 2
    assert [v for k, v in via.on_off_params()[1] if k == "on[]"] == [
        "1627750",
        "900",
        CAIN,
        "203999",
        "203932",
    ]
    assert result.structured_content["compare"]["on"] == [
        "Jamal Murray",
        "Peyton Watson",
        "Jamal Cain",
        "Nikola Jokić",
        "Aaron Gordon",
    ]


async def test_a_player_named_twice_counts_once(call, transport):
    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic", "Nikola Jokic", "jokic"]})

    assert transport.on_off_params() == [
        [("team", "DEN"), ("season", "2025-26"), ("off[]", "203999")],
        [("team", "DEN"), ("season", "2025-26"), ("on[]", "203999")],
    ]
    assert result.structured_content["off"] == ["Nikola Jokić"]


async def test_an_unavailable_split_with_too_many_on_still_says_why_there_is_no_comparison(call):
    via = den_roster_of("Peyton Watson", "Christian Braun")
    unavailable = load("on-off-den-jokic-off.json") | {
        "status": "unavailable",
        "cached_at": None,
        "players": [],
    }
    via.overrides["/on_off"] = lambda r: httpx.Response(200, json=unavailable)

    result = await call(
        "get_on_off",
        {
            "team": "DEN",
            "on": ["Murray", "Peyton Watson", "Christian Braun"],
            "off": ["Jokic", "Aaron Gordon", "Jamal Cain"],
        },
        via=via,
    )

    assert (
        "Limit: No comparison: putting every named player on the floor together would be more than 5 players."
        in lines_of(result)
    )


async def test_a_rate_an_older_backend_copy_lacks_reads_n_a_never_zero(call):
    def before_fg3a_tov_fta(body):
        for p in body["players"]:
            for key in ("fg3a", "tov", "fta"):
                p["per36"].pop(key)

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(before_fg3a_tov_fta))

    assert lines_of(result)[1].startswith(
        "Jamal Murray: minutes 946, possessions 1856, usage 29.62%; per 36 PTS 25.76, REB 4.26, AST 8.45, "
        "3PM 2.85, FGA 18.76, 3PA n/a, TOV n/a, FTA n/a | with Nikola Jokić on the floor:"
    )
    assert result.structured_content["players"][0]["per36"]["TOV"] is None


async def test_a_stale_comparison_is_stated_next_to_its_numbers(call):
    def stale(body):
        body.update(stale=True, cached_at="2026-04-08T18:00:00+00:00")

    result = await call("get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=on_off_with(None, compare=stale))

    assert (
        ", compared with Nikola Jokić on the floor (status ok, cached 2026-04-08T18:00:00+00:00, stale)"
        in (lines_of(result)[0])
    )
    assert (
        "Limit: Stale: the comparison with Nikola Jokić on the floor is the copy cached at "
        "2026-04-08T18:00:00+00:00; state that date next to its numbers." in lines_of(result)
    )


@pytest.mark.parametrize(
    "compare",
    [
        lambda body: body.update(status="unavailable", cached_at=None, players=[]),
        httpx.Response(503, json={"error": {"code": "upstream_unavailable", "message": "PBPStats is down."}}),
        httpx.Response(429, json={"error": {"code": "rate_limited", "message": "Slow down."}}),
    ],
    ids=["unavailable", "backend error", "account refusal"],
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
        "Limit: The comparison with Nikola Jokić on the floor is unavailable; give the asked state's numbers "
        "alone." in lines_of(result)
    )
    assert result.structured_content["players"][0]["compare"] is None
    assert missing_from_text(result.structured_content, text_of(result)) == []


DOWN = {"error": {"code": "upstream_unavailable", "message": "PBPStats is down."}}


@pytest.mark.parametrize("compare", ["answers", "fails", "raises"])
async def test_a_failed_asked_split_is_a_tool_error_whatever_the_comparison_does(call, compare):
    def respond(request: httpx.Request) -> httpx.Response:
        if not request.url.params.get_list("on[]"):
            return httpx.Response(503, json=DOWN)
        if compare == "answers":
            return httpx.Response(200, json=load("on-off-den-jokic-on.json"))
        if compare == "raises":
            raise RuntimeError("comparison broke")
        return httpx.Response(429, json={"error": {"code": "rate_limited", "message": "Slow down."}})

    result = await call(
        "get_on_off", {"team": "DEN", "off": ["Jokic"]}, via=FixtureTransport({"/on_off": respond})
    )

    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (503 upstream_unavailable): PBPStats is down."


class ComparisonHeld(FixtureTransport):
    """Fails the asked Jokić-off split at once and holds the Jokić-on comparison for 2 s."""

    def __init__(self) -> None:
        super().__init__()
        self.comparison_cancelled = False

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/on_off" and not request.url.params.get_list("on[]"):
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
        if request.url.params.get_list("on[]"):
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
        "3PM 2.85, FGA 18.76, 3PA 6.74, TOV 3.35, FTA 6.09 | with Nikola Jokić on the floor: minutes 1702, "
        "usage 25.08%; per 36 PTS 21.22, REB 4, AST 6.39, 3PM 2.96, FGA 16.71, 3PA 8.16, TOV 2.22, FTA 4.02."
    )


async def test_the_new_tools_are_read_only_and_say_what_they_cannot_answer(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    for name in ("get_injuries", "get_on_off"):
        assert tools[name].annotations.read_only_hint is True
        assert "Cannot answer: picks, predictions or probabilities" in tools[name].description


# --- get_on_off and the backend's busy PBPStats slot (crf04/statsplus-mcp#195 D7) ---------------------

T0 = datetime(2026, 4, 10, 18, 0, 0, tzinfo=UTC)
JOKIC_OFF = [("team", "DEN"), ("season", "2025-26"), ("off[]", "203999")]
JOKIC_ON = [("team", "DEN"), ("season", "2025-26"), ("on[]", "203999")]
UNAVAILABLE = {"status": "unavailable", "cached_at": None, "stale": False, "players": []}


class FakeClock:
    """Seconds that move only when the tool sleeps or a test advances them."""

    def __init__(self, at: datetime = T0) -> None:
        self.now = at.timestamp()
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def stamped(name: str, seconds_after_t0: float, **changes) -> dict:
    body = load(name)
    body["cached_at"] = datetime.fromtimestamp(T0.timestamp() + seconds_after_t0, UTC).isoformat()
    body.update(changes)
    return body


class Splits(FixtureTransport):
    """/on_off answering the Jokić-off split from `asked` and the Jokić-on comparison from `compared`, each
    a list used in turn. The `first` side answers before the other; an answer is a body, or a
    `(seconds, body)` the clock advances by before it is sent."""

    def __init__(self, clock: FakeClock, asked: list, compared: list, *, first: str = "off") -> None:
        super().__init__()
        self.clock, self.answers, self.first = clock, {"off": asked, "on": compared}, first
        self.first_answered = asyncio.Event()

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/on_off":
            return await super()._handle(request)
        self.requests.append(request)
        side = "on" if request.url.params.get_list("on[]") else "off"
        if side != self.first:
            await self.first_answered.wait()
        answer = self.answers[side].pop(0)
        if isinstance(answer, tuple):
            seconds, answer = answer
            self.clock.now += seconds
        self.first_answered.set()
        return httpx.Response(200, json=answer)


async def get_jokic_off(transport: Splits, clock: FakeClock):
    return await on_off.run(
        make_api(transport),
        team="DEN",
        on=None,
        off=["Jokic"],
        season=None,
        now=clock.time,
        sleep=clock.sleep,
    )


async def test_a_comparison_refused_beside_a_fresh_asked_split_is_read_again_after_one_slot():
    clock = FakeClock()
    asked = [(1.5, stamped("on-off-den-jokic-off.json", 1.5))]
    compared = [UNAVAILABLE, stamped("on-off-den-jokic-on.json", 3.5)]
    transport = Splits(clock, asked, compared, first="on")

    result = await get_jokic_off(transport, clock)

    assert result.unavailable is None
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON, JOKIC_ON]
    assert clock.sleeps == [2.0]
    assert result.data["compare"] == {
        "on": ["Nikola Jokić"],
        "off": [],
        "status": "ok",
        "cached_at": "2026-04-10T18:00:03.500000+00:00",
        "stale": False,
    }
    assert result.data["players"][0]["compare"]["minutes"] == 1702


async def test_an_asked_split_refused_beside_a_fresh_comparison_is_read_again_after_one_slot():
    clock = FakeClock()
    asked = [UNAVAILABLE, stamped("on-off-den-jokic-off.json", 2.4)]
    compared = [(0.4, stamped("on-off-den-jokic-on.json", 0.4))]
    transport = Splits(clock, asked, compared)

    result = await get_jokic_off(transport, clock)

    assert result.unavailable is None
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON, JOKIC_OFF]
    assert clock.sleeps == [2.0]
    assert result.data["status"] == "ok"
    assert result.data["players"][0]["minutes"] == 946
    assert result.data["compare"]["status"] == "ok"


@pytest.mark.parametrize(
    "seconds_after_t0",
    [-86400 + 60, -3600, -3.0, 0.0, 3.0, 3600],
    ids=["a day old", "an hour old", "3 s behind", "now", "3 s ahead", "an hour ahead"],
)
async def test_whatever_the_fresh_sides_cached_at_the_refused_side_is_read_again_once(seconds_after_t0):
    clock = FakeClock()
    asked = [stamped("on-off-den-jokic-off.json", seconds_after_t0)]
    compared = [UNAVAILABLE, load("on-off-den-jokic-on.json")]
    transport = Splits(clock, asked, compared)

    result = await get_jokic_off(transport, clock)

    assert result.unavailable is None
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON, JOKIC_ON]
    assert clock.sleeps == [2.0]
    assert result.data["compare"]["status"] == "ok"


async def test_an_outage_on_both_splits_is_not_read_again():
    clock = FakeClock()
    transport = Splits(clock, [UNAVAILABLE], [UNAVAILABLE])

    result = await get_jokic_off(transport, clock)

    assert result.unavailable == "all"
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON]
    assert clock.sleeps == []


STALE_OFF = stamped("on-off-den-jokic-off.json", -86400 - 60, stale=True)
STALE_ON = stamped("on-off-den-jokic-on.json", -86400 - 60, stale=True)


@pytest.mark.parametrize(
    ("asked", "compared", "unavailable"),
    [([STALE_OFF], [UNAVAILABLE], "part"), ([UNAVAILABLE], [STALE_ON], "all")],
    ids=["comparison refused beside a stale asked split", "asked split refused beside a stale comparison"],
)
async def test_a_split_unavailable_beside_a_stale_copy_is_not_read_again(asked, compared, unavailable):
    clock = FakeClock()
    transport = Splits(clock, asked, compared)

    result = await get_jokic_off(transport, clock)

    assert result.unavailable == unavailable
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON]
    assert clock.sleeps == []


async def test_a_comparison_unavailable_again_on_the_reread_stays_partly_unavailable():
    clock = FakeClock()
    transport = Splits(clock, [load("on-off-den-jokic-off.json")], [UNAVAILABLE, UNAVAILABLE])

    result = await get_jokic_off(transport, clock)

    assert result.unavailable == "part"
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON, JOKIC_ON]
    assert clock.sleeps == [2.0]
    assert result.data["compare"]["status"] == "unavailable"


async def test_two_fresh_splits_answer_without_waiting():
    clock = FakeClock()
    asked = [stamped("on-off-den-jokic-off.json", -3600)]
    compared = [stamped("on-off-den-jokic-on.json", -3000)]
    transport = Splits(clock, asked, compared)

    result = await get_jokic_off(transport, clock)

    assert result.unavailable is None
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON]
    assert clock.sleeps == []


async def test_a_refusal_with_less_than_a_slot_left_stays_partly_unavailable():
    clock = FakeClock()
    # The two reads took 18.5 s of their 20 s, so the slot frees too late for a re-read.
    asked = [(17.0, load("on-off-den-jokic-off.json"))]
    compared = [(1.5, UNAVAILABLE)]
    transport = Splits(clock, asked, compared)

    result = await get_jokic_off(transport, clock)

    assert result.unavailable == "part"
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON]
    assert clock.sleeps == []


class RereadHangs(Splits):
    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.params.get_list("on[]") and not self.answers["on"]:
            self.requests.append(request)
            await asyncio.Event().wait()
        return await super()._handle(request)


async def test_a_reread_that_outlasts_the_reads_timeout_leaves_the_partly_unavailable_answer():
    clock = FakeClock()
    # The asked read took 17.95 s and the slot 2 s more, so the re-read gets the last 50 ms of the 20 s.
    asked = [(17.95, load("on-off-den-jokic-off.json"))]
    transport = RereadHangs(clock, asked, [UNAVAILABLE], first="on")

    result = await asyncio.wait_for(get_jokic_off(transport, clock), 5)

    assert result.unavailable == "part"
    assert transport.on_off_params() == [JOKIC_OFF, JOKIC_ON, JOKIC_ON]
    assert clock.sleeps == [2.0]
