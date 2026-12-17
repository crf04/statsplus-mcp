"""get_watchlist, watch_players, unwatch_players and get_changes (crf04/statsplus#558) over the fixture /api.

The backend shapes are crf04/statsplus `docs/contracts/watchlist-changes.md`; the fixtures are its examples.
"""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load

pytestmark = pytest.mark.anyio

DAY = "2026-12-17"


def text_of(result) -> str:
    return result.content[0].text


def answering(path: str, body) -> FixtureTransport:
    return FixtureTransport({path: lambda request: httpx.Response(200, json=body)})


# --- get_watchlist ----------------------------------------------------------------------------------


async def test_get_watchlist_lists_each_player_with_team_and_the_day_added_in_eastern_time(call, transport):
    result = await call("get_watchlist", {})

    assert not result.is_error
    assert text_of(result) == (
        "Your watchlist holds 2 of 100 players:\n"
        "- Jayson Tatum (BOS), added 2026-12-16\n"
        # Added 03:30 UTC on Dec 17, which is still Dec 16 in US Eastern.
        "- Jalen Brunson (NYK), added 2026-12-16"
    )
    assert [r.url.path for r in transport.requests] == ["/api/user/watchlist"]


async def test_an_empty_watchlist_says_so_and_how_to_add(call):
    result = await call("get_watchlist", {}, via=answering("/user/watchlist", {"players": [], "limit": 100}))

    assert (
        text_of(result)
        == "Your watchlist holds 0 of 100 players: it is empty. Add players with watch_players."
    )


# --- watch_players and unwatch_players ---------------------------------------------------------------


async def test_watch_players_reports_each_name_and_the_watchlist_after(call, transport):
    players = ["Jayson Tatum", "Jalen Brunson", "Jalen Williams", "Nobody Atall"]
    result = await call("watch_players", {"players": players})

    assert not result.is_error
    assert text_of(result) == (
        "- Jayson Tatum (BOS): added.\n"
        "- Jalen Brunson (NYK): already on your watchlist.\n"
        "- Jalen Williams: matches 2 players: Jalen Williams (OKC), Jalen Williams (PHX). Ask the user which one "
        "they mean and pass it as 'Name (TEAM)'.\n"
        "- Nobody Atall: matches no player in this season's catalog.\n"
        "Your watchlist holds 2 of 100 players:\n"
        "- Jalen Brunson (NYK), added 2026-12-16\n"
        "- Jayson Tatum (BOS), added 2026-12-17"
    )
    assert result.structured_content["needs_choice"] == ["Jalen Williams"]
    assert transport.bodies("/user/watchlist") == [{"players": players}]


async def test_a_full_watchlist_is_reported_per_player_and_the_others_still_apply(call):
    body = {
        "results": [
            {
                "input": "Luka Doncic",
                "status": "limit_reached",
                "player": {"player_id": 1629029, "name": "Luka Doncic", "team": "LAL"},
            }
        ],
        "players": load("watchlist.json")["players"],
        "limit": 100,
    }
    result = await call("watch_players", {"players": ["Luka Doncic"]}, via=answering("/user/watchlist", body))

    assert text_of(result).splitlines()[0] == (
        "- Luka Doncic (LAL): not added: your watchlist already holds the 100 players it can."
    )


async def test_unwatch_players_reports_each_name_and_the_watchlist_after(call, transport):
    players = ["Jayson Tatum", "Luka Doncic", "Jalen Williams", "Nobody Atall"]
    result = await call("unwatch_players", {"players": players})

    assert not result.is_error
    assert text_of(result) == (
        "- Jayson Tatum (BOS): removed.\n"
        "- Luka Doncic (LAL): not on your watchlist.\n"
        "- Jalen Williams: matches 2 players: Jalen Williams (OKC), Jalen Williams (PHX). Ask the user which one "
        "they mean and pass it as 'Name (TEAM)'.\n"
        "- Nobody Atall: matches no player in this season's catalog.\n"
        "Your watchlist holds 1 of 100 players:\n"
        "- Jalen Brunson (NYK), added 2026-12-16"
    )
    assert transport.bodies("/user/watchlist/remove") == [{"players": players}]
    assert transport.bodies("/user/watchlist") == []


def _namesake_backend() -> FixtureTransport:
    """The backend's add, which resolves names and ids as the contract does: two Jalen Williams."""

    williams = {
        1631114: {"player_id": 1631114, "name": "Jalen Williams", "team": "OKC"},
        1641000: {"player_id": 1641000, "name": "Jalen Williams", "team": "PHX"},
    }

    def add(request: httpx.Request) -> httpx.Response:
        results = []
        for reference in json.loads(request.content)["players"]:
            if reference in williams:
                results.append({"input": reference, "status": "added", "player": williams[reference]})
            else:
                results.append(
                    {
                        "input": reference,
                        "status": "ambiguous",
                        "player": None,
                        "candidates": list(williams.values()),
                    }
                )
        watched = [{**williams[1631114], "added_at": "2026-12-17T21:40:00Z"}]
        return httpx.Response(200, json={"results": results, "players": watched, "limit": 100})

    return FixtureTransport({"/user/watchlist": add})


async def test_name_and_team_picks_a_namesake_by_id_without_showing_it(call):
    via = _namesake_backend()
    result = await call("watch_players", {"players": ["Jalen Williams (OKC)"]}, via=via)

    assert text_of(result) == (
        "- Jalen Williams (OKC): added.\n"
        "Your watchlist holds 1 of 100 players:\n"
        "- Jalen Williams (OKC), added 2026-12-17"
    )
    # The bare name first, then the one candidate on OKC by id; the id never reaches the answer.
    assert via.bodies("/user/watchlist") == [{"players": ["Jalen Williams"]}, {"players": [1631114]}]
    assert "1631114" not in text_of(result)


async def test_a_team_no_candidate_plays_for_leaves_the_name_ambiguous(call):
    via = _namesake_backend()
    result = await call("watch_players", {"players": ["Jalen Williams (BOS)"]}, via=via)

    assert text_of(result).splitlines()[0] == (
        "- Jalen Williams (BOS): matches 2 players: Jalen Williams (OKC), Jalen Williams (PHX). Ask the user "
        "which one they mean and pass it as 'Name (TEAM)'."
    )
    assert via.bodies("/user/watchlist") == [{"players": ["Jalen Williams"]}]


# --- get_changes ------------------------------------------------------------------------------------


async def test_get_changes_groups_injury_teammate_and_line_changes_under_each_watched_player(call, transport):
    result = await call("get_changes", {"date": DAY})

    assert not result.is_error
    assert text_of(result) == (
        "What changed for your 2 watched players on the 2026-12-17 Slate, since 6:10 PM Dec 16 ET (your last "
        "check); checked 4:40 PM ET.\n"
        "## Jayson Tatum (BOS)\n"
        "- Injury: Jayson Tatum (BOS) Questionable → Out (Injury/Illness - Right Achilles; Tendon Repair), report "
        "1:30 PM ET. Drill in: get_injury_scenarios(date='2026-12-17', game='BOS').\n"
        "- Teammate injury: Jaylen Brown (BOS) not listed → Questionable (Injury/Illness - Left Knee; Soreness), "
        "report 4:30 PM ET. Drill in: get_injury_scenarios(date='2026-12-17', game='BOS').\n"
        "- Line moved: PTS at DraftKings, 27.5 -115/-105 (first seen 9:02 AM ET) → 26.5 -110/-110 (first seen "
        "1:31 PM ET). Drill in: get_spot(player='Jayson Tatum', market='PTS', date='2026-12-17') or "
        "get_board(date='2026-12-17', market='PTS', game='BOS').\n"
        "- Line pulled: REB at FanDuel, last 8.5 -120/-110 (first seen 9:02 AM ET); when it was pulled is not "
        "stored. Drill in: get_spot(player='Jayson Tatum', market='REB', date='2026-12-17') or "
        "get_board(date='2026-12-17', market='REB', game='BOS').\n"
        "## Jalen Brunson (NYK)\n"
        "- Line posted: 3PM at BetMGM, 2.5 +105/-135 (first seen 3:15 PM ET). Drill in: get_spot(player='Jalen "
        "Brunson', market='3PM', date='2026-12-17') or get_board(date='2026-12-17', market='3PM', game='NYK')."
    )
    assert result.structured_content["changed"] is True
    assert transport.bodies("/user/changes") == [{"date": DAY}]
    # Ids stay server-side.
    assert "0022600420" not in text_of(result) and "1628369" not in text_of(result)


async def test_get_changes_without_a_date_asks_for_todays_slate(call, transport):
    await call("get_changes", {})

    assert transport.bodies("/user/changes") == [{"date": "2026-09-24"}]


async def test_nothing_changed_is_a_short_complete_answer(call):
    body = {
        **load("changes-2026-12-17.json"),
        "since": "2026-12-17T21:40:00Z",
        "checked_at": "2026-12-17T21:45:00Z",
        "changed": False,
        "players": [],
    }
    result = await call("get_changes", {"date": DAY}, via=answering("/user/changes", body))

    assert not result.is_error
    assert text_of(result) == (
        "What changed for your 2 watched players on the 2026-12-17 Slate, since 4:40 PM ET (your last check); "
        "checked 4:45 PM ET.\nNothing changed."
    )
    assert result.structured_content["changed"] is False


async def test_an_empty_watchlist_lists_every_status_change_on_the_report(call):
    result = await call(
        "get_changes", {"date": DAY}, via=answering("/user/changes", load("changes-empty-watchlist.json"))
    )

    assert text_of(result) == (
        "What changed for the injury report (0 watched players, so every status change on it) on the 2026-12-17 "
        "Slate, since 4:40 PM Dec 16 ET (24 hours ago: your first check); checked 4:40 PM ET.\n"
        "- Injury: Jayson Tatum (BOS) Questionable → Out (Injury/Illness - Right Achilles; Tendon Repair), report "
        "1:30 PM ET. Drill in: get_injury_scenarios(date='2026-12-17', game='BOS').\n"
        "- Injury: Miles McBride (NYK) Probable → no longer listed (Illness), report 5:30 PM ET. Drill in: "
        "get_injury_scenarios(date='2026-12-17', game='NYK')."
    )


async def test_since_overrides_the_last_check_and_a_clamp_is_said(call, transport):
    asked = "2026-12-14T00:00:00Z"
    body = {**load("changes-2026-12-17.json"), "since": "2026-12-15T21:40:00Z", "since_from": "request"}
    via = answering("/user/changes", body)
    result = await call("get_changes", {"date": DAY, "since": asked}, via=via)

    assert via.bodies("/user/changes") == [{"date": DAY, "since": asked}]
    assert text_of(result).splitlines()[0] == (
        "What changed for your 2 watched players on the 2026-12-17 Slate, since 4:40 PM Dec 15 ET (the time you "
        "gave), moved to 48 hours before this check, the furthest back CourtAI compares; checked 4:40 PM ET."
    )


async def test_a_since_the_backend_keeps_is_not_called_moved(call):
    body = {**load("changes-2026-12-17.json"), "since": "2026-12-17T15:00:00Z", "since_from": "request"}
    result = await call(
        "get_changes",
        {"date": DAY, "since": "2026-12-17T10:00:00-05:00"},
        via=answering("/user/changes", body),
    )

    assert text_of(result).splitlines()[0] == (
        "What changed for your 2 watched players on the 2026-12-17 Slate, since 10:00 AM ET (the time you "
        "gave); checked 4:40 PM ET."
    )


async def test_players_past_the_budget_are_named_with_how_to_read_them(call, monkeypatch):
    from statsplus_mcp.tools import watchlist

    monkeypatch.setattr(watchlist, "CHANGES_BUDGET", 1200)
    result = await call("get_changes", {"date": DAY})
    lines = text_of(result).splitlines()

    assert lines[1] == "## Jayson Tatum (BOS)"
    assert "## Jalen Brunson (NYK)" not in lines
    assert lines[-1] == (
        "1 player left out to fit this answer: Jalen Brunson (NYK). Their changes are counted as seen; call "
        "get_changes again with since='2026-12-16T23:10:04Z' to read them."
    )


# --- failures ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "path"),
    [
        ("get_watchlist", {}, "/user/watchlist"),
        ("watch_players", {"players": ["Jayson Tatum"]}, "/user/watchlist"),
        ("unwatch_players", {"players": ["Jayson Tatum"]}, "/user/watchlist/remove"),
        ("get_changes", {}, "/user/changes"),
    ],
)
async def test_a_sign_in_failure_fails_the_call(call, tool, arguments, path):
    refused = FixtureTransport(
        {
            path: lambda r: httpx.Response(
                401, json={"error": {"code": "invalid_token", "message": "Sign in again."}}
            )
        }
    )
    result = await call(tool, arguments, via=refused)

    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (401 invalid_token): Sign in again."


async def test_a_future_since_is_the_backends_refusal(call):
    refused = FixtureTransport(
        {
            "/user/changes": lambda r: httpx.Response(
                400,
                json={
                    "error": {
                        "code": "invalid_input",
                        "message": "since must not be in the future.",
                        "details": {"parameters": ["since"]},
                    }
                },
            )
        }
    )
    result = await call("get_changes", {"since": "2030-01-01T00:00:00Z"}, via=refused)

    assert result.is_error
    assert (
        text_of(result) == "CourtAI returned an error (400 invalid_input): since must not be in the future."
    )
