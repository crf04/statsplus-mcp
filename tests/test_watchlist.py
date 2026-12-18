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


WILLIAMS = {
    1631114: {"player_id": 1631114, "name": "Jalen Williams", "team": "OKC"},
    1641000: {"player_id": 1641000, "name": "Jalen Williams", "team": "PHX"},
}


def _namesake_backend(catalog: dict[int, dict] = WILLIAMS) -> FixtureTransport:
    """The backend's injuries lookup and watchlist add and remove, which resolve a name in `catalog` as the
    contract does: the add or remove by name or id, and `GET /injuries?player=` its read-only twin."""

    def lookup(request: httpx.Request) -> httpx.Response:
        found = [p for p in catalog.values() if p["name"] == request.url.params["player"]]
        if len(found) == 1:
            return httpx.Response(200, json={"player": found[0], "statuses": [], "report_coverage": []})
        details = {"parameter": "player", "parameters": ["player"]}
        message = "The injuries player is not in the season's Athlete Catalog."
        if found:
            details["candidates"] = found
            message = "The injuries player matches more than one player; name him by player_id."
        return httpx.Response(
            400, json={"error": {"code": "invalid_input", "message": message, "details": details}}
        )

    def edit(status: str):
        def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json={"players": [], "limit": 100})
            results = []
            for reference in json.loads(request.content)["players"]:
                found = [p for p in catalog.values() if reference in (p["player_id"], p["name"])]
                if len(found) == 1:
                    results.append({"input": reference, "status": status, "player": found[0]})
                else:
                    results.append(
                        {"input": reference, "status": "ambiguous", "player": None, "candidates": found}
                    )
            watched = [{**WILLIAMS[1631114], "added_at": "2026-12-17T21:40:00Z"}] if status == "added" else []
            return httpx.Response(200, json={"results": results, "players": watched, "limit": 100})

        return answer

    return FixtureTransport(
        {"/injuries": lookup, "/user/watchlist": edit("added"), "/user/watchlist/remove": edit("removed")}
    )


async def test_name_and_team_picks_a_namesake_by_id_without_showing_it(call):
    via = _namesake_backend()
    result = await call("watch_players", {"players": ["Jalen Williams (OKC)"]}, via=via)

    assert text_of(result) == (
        "- Jalen Williams (OKC): added.\n"
        "Your watchlist holds 1 of 100 players:\n"
        "- Jalen Williams (OKC), added 2026-12-17"
    )
    # Looked up first, then only the one player on OKC is sent, by id; the id never reaches the answer.
    assert via.injuries_params() == [{"player": "Jalen Williams", "from_date": "2026-09-24"}]
    assert via.bodies("/user/watchlist") == [{"players": [1631114]}]
    assert "1631114" not in text_of(result)


async def test_a_team_no_namesake_plays_for_is_asked_and_never_sent(call):
    via = _namesake_backend()
    result = await call(
        "watch_players", {"players": ["Jalen Williams (BOS)", "Jalen Williams (PHX)"]}, via=via
    )

    assert text_of(result).splitlines()[0] == (
        "- Jalen Williams (BOS): matches 2 players: Jalen Williams (OKC), Jalen Williams (PHX). Ask the user "
        "which one they mean and pass it as 'Name (TEAM)'."
    )
    assert via.bodies("/user/watchlist") == [{"players": [1641000]}]


@pytest.mark.parametrize(
    ("tool", "path"), [("watch_players", "/user/watchlist"), ("unwatch_players", "/user/watchlist/remove")]
)
async def test_a_name_whose_only_player_is_on_another_team_writes_nothing(call, tool, path):
    only_phx = _namesake_backend({1641000: WILLIAMS[1641000]})
    result = await call(tool, {"players": ["Jalen Williams (OKC)"]}, via=only_phx)

    assert text_of(result).splitlines()[0] == (
        "- Jalen Williams (OKC): not changed: the only player by that name is Jalen Williams (PHX), not on OKC. "
        "Ask the user whether they mean him."
    )
    assert result.structured_content["needs_choice"] == ["Jalen Williams (OKC)"]
    assert only_phx.bodies(path) == []


async def test_a_lookup_the_backend_cannot_answer_writes_nothing_and_the_rest_still_apply(call):
    via = _namesake_backend()
    via.overrides["/injuries"] = lambda r: httpx.Response(
        503, json={"error": {"code": "provider_unavailable", "message": "The injury report is not enabled."}}
    )
    result = await call("watch_players", {"players": ["Jalen Williams (OKC)", "Jalen Williams"]}, via=via)

    assert text_of(result).splitlines()[0] == (
        "- Jalen Williams (OKC): not changed: CourtAI could not look up who plays for OKC right now; try again "
        "later."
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


def _hundred_watched() -> dict:
    """The fixture's first watched player's changes for 100 watched players: past the result cap whole."""

    body = load("changes-2026-12-17.json")
    first = body["players"][0]
    body["players"] = [{**first, "name": f"Watched Player {i}"} for i in range(100)]
    body["watchlist_size"] = 100
    return body


async def test_a_hundred_watched_players_fit_the_whole_result_cap(call):
    via = answering("/user/changes", _hundred_watched())
    result = await call("get_changes", {"date": DAY}, via=via)

    assert not result.is_error
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert 100_000 < size <= 150_000
    shown = result.structured_content["players"]
    left_out = result.structured_content["players_left_out"]
    assert len(shown) + len(left_out) == 100
    assert left_out[0] == f"Watched Player {len(shown)} (BOS)"


async def test_players_past_the_budget_are_named_with_the_call_that_reads_them(call, monkeypatch):
    from statsplus_mcp.tools import watchlist

    monkeypatch.setattr(watchlist, "CHANGES_BUDGET", 2800)
    result = await call("get_changes", {"date": DAY})
    lines = text_of(result).splitlines()

    assert lines[1] == "## Jayson Tatum (BOS)"
    assert "## Jalen Brunson (NYK)" not in lines
    again = "get_changes(date='2026-12-17', from_check='k3Jx9QpLm2Vw4RtY', players=[\"Jalen Brunson (NYK)\"])"
    assert lines[-1] == (
        "1 player left out to fit this answer: Jalen Brunson (NYK). The next check starts after this one; "
        f"{again} reads them as of this check and records nothing."
    )
    assert result.structured_content["read_left_out"] == again


def _rereading() -> FixtureTransport:
    """The fixture backend, answering a `from_check` re-read with that answer, recorded false, as the contract
    says."""

    def changes(request: httpx.Request) -> httpx.Response:
        body = load("changes-2026-12-17.json")
        if "from_check" in json.loads(request.content):
            body["recorded"] = False
        return httpx.Response(200, json=body)

    return FixtureTransport({"/user/changes": changes})


async def test_the_left_out_call_rereads_that_answer_for_the_players_left_out(call, monkeypatch):
    from statsplus_mcp.tools import watchlist

    monkeypatch.setattr(watchlist, "CHANGES_BUDGET", 2800)
    via = _rereading()
    first = await call("get_changes", {"date": DAY}, via=via)
    hint = first.structured_content["read_left_out"]
    arguments = {
        "date": hint.split("date='")[1].split("'")[0],
        "from_check": hint.split("from_check='")[1].split("'")[0],
        "players": json.loads(hint.split("players=")[1].removesuffix(")")),
    }
    again = await call("get_changes", arguments, via=via)
    lines = text_of(again).splitlines()

    assert via.bodies("/user/changes") == [{"date": DAY}, {"date": DAY, "from_check": "k3Jx9QpLm2Vw4RtY"}]
    assert lines[0] == (
        "What changed for Jalen Brunson (NYK) on your watchlist on the 2026-12-17 Slate, since 6:10 PM Dec 16 ET "
        "(your last check); a re-read of the check at 4:40 PM ET, which records nothing."
    )
    assert lines[1] == "## Jalen Brunson (NYK)"
    assert "## Jayson Tatum (BOS)" not in lines
    assert [p["player"] for p in again.structured_content["players"]] == ["Jalen Brunson (NYK)"]
    assert "players_left_out" not in again.structured_content


async def test_players_names_without_a_team_and_unchanged_players_are_nothing_changed(call):
    named = await call("get_changes", {"date": DAY, "players": ["jayson tatum"]})
    unchanged = await call("get_changes", {"date": DAY, "players": ["Jaylen Brown (BOS)"]})
    other_team = await call("get_changes", {"date": DAY, "players": ["Jayson Tatum (NYK)"]})

    assert [p["player"] for p in named.structured_content["players"]] == ["Jayson Tatum (BOS)"]
    assert text_of(unchanged).splitlines()[1] == "Nothing changed."
    assert text_of(other_team).splitlines()[1] == "Nothing changed."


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


async def test_get_changes_says_each_call_records_the_check_and_since_rereads(server_for, transport):
    tool = {t.name: t for t in await server_for(transport).list_tools()}["get_changes"]

    assert "Each call records this check, so the next call starts from it" in tool.description
    assert (
        "`from_check` (an earlier answer's check, as in its read_left_out call) re-reads exactly that answer and records nothing"
        in tool.description
    )
    hints = tool.annotations
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == (False, False, False)
