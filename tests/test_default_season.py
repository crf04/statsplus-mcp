"""CourtAI's default season follows the web app's (crf04/statsplus-mcp#190, part of crf04/statsplus#348).

With no `season` named, `query_game_logs` reads the newest season `/games/seasons` offers not after
today's, and `get_slate` and `get_matchup` the newest not after the date's: what the Log Workspace and the
Matchups pages read. Only a season other than the Published Season is named on a request, so until 2026-27
is offered, or when `/games/seasons` fails, every request is as before.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from urllib.parse import parse_qsl

import httpx
import pytest

import test_omitted_season_golden as golden
from fixture_api import FixtureTransport, load, selection_api, strip_opening
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.season_choice import page_default
from test_save import saved_response
from test_selected_season import NEXT_SEASON, read, serving
from test_selected_season_matchup import TRAILING_LINES

pytestmark = pytest.mark.anyio

# 2026-10-28, in the 2026-27 season: the day the founder asked for the switch.
OCTOBER = date(2026, 10, 28)
OCTOBER_NOW = datetime(2026, 10, 28, 16, 0, tzinfo=UTC)
NEXT_DATE = "2026-10-29"
NEXT_GAME = {"game": "DET @ CHA", "date": NEXT_DATE, "player": "Cade Cunningham"}
DEFAULT = "Season 2026-27 is CourtAI's default season; 2025-26 is still its published season."
CHOSEN_2025_26 = "Season 2025-26 was chosen; CourtAI's default season is 2026-27."
IN_OCTOBER = {"clock": OCTOBER_NOW.timestamp, "today": OCTOBER}


def offering(transport: FixtureTransport, seasons: str = "seasons-next-offered.json") -> FixtureTransport:
    transport.overrides["/games/seasons"] = lambda request: httpx.Response(200, json=load(seasons))
    return transport


def failing_seasons(transport: FixtureTransport) -> FixtureTransport:
    refused = {"error": {"code": "provider_unavailable", "message": "The publication store is down."}}
    transport.overrides["/games/seasons"] = lambda request: httpx.Response(503, json=refused)
    return transport


def by_season() -> FixtureTransport:
    """The Slate and Matchups as `selection_api` answers them, except that `season=2025-26` reads the
    Published Season as an explicit choice: today's body with its `season_context`."""

    transport = selection_api()
    for key, respond in list(transport.overrides.items()):

        def published(request: httpx.Request, respond=respond) -> httpx.Response:
            if request.url.params.get("season") != "2025-26":
                return respond(request)
            body = json.loads(respond(httpx.Request("GET", request.url.copy_remove_param("season"))).content)
            return httpx.Response(
                200,
                json={
                    **body,
                    "season_context": {"selected_season": "2025-26", "published_season": "2025-26"},
                },
            )

        transport.overrides[key] = published
    return transport


def logs_by_season() -> FixtureTransport:
    """Game logs read with `season_filter=2026-27` from its held candidate, the Diets and play-type defense
    trailing on 2025-26 (as `test_selected_season.serving` answers a choice); with `2025-26` named, the
    Published Season as a choice; with none, as today."""

    chosen = json.loads(
        serving({"selected_season": "2026-27", "published_season": "2025-26"}, NEXT_SEASON)
        .overrides["/games/game_logs"](None)
        .content
    )

    def respond(request: httpx.Request) -> httpx.Response | None:
        season = request.url.params.get("season_filter")
        if season == "2026-27":
            return httpx.Response(200, json=chosen)
        if season == "2025-26":
            body = load("game-logs-cade-cunningham.json")
            context = {"selected_season": "2025-26", "published_season": "2025-26"}
            published = [read("player_game_logs", "2025-26", "2026-04-13T09:00:00+00:00", "active")]
            provenance = {"generation": published, "sources": {}}
            return httpx.Response(200, json={**body, "season_context": context, "provenance": provenance})
        return None

    return FixtureTransport({"/games/game_logs": respond, "/user/saved-filter-sets": saved_response()})


def seasons_sent(transport: FixtureTransport) -> list[tuple[str, str | None]]:
    """Each request's path and the season it names (`season`, or game logs' `season_filter`)."""

    return [
        (
            r.url.path.removeprefix("/api"),
            r.url.params.get("season") or r.url.params.get("season_filter"),
        )
        for r in transport.requests
    ]


def text_of(result) -> str:
    return result.content[0].text


# --- the rule -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seasons", "ceiling", "expected"),
    [
        (load("seasons-next-offered.json"), "2026-27", "2026-27"),
        (load("seasons-next-offered.json"), "2027-28", "2026-27"),
        (load("seasons-next-offered.json"), "2025-26", None),
        (load("seasons-next-offered.json"), "2024-25", None),
        (load("seasons.json"), "2026-27", None),
        # The web app's rule with no Published Season: the newest offered season is named.
        ({**load("seasons-next-offered.json"), "default_season": None}, "2026-27", "2026-27"),
        # A backend that predates `choices`, or a list the web app's decoder refuses, names no season.
        ({"seasons": ["2025-26"], "default_season": "2025-26"}, "2026-27", None),
        (
            {"default_season": "2025-26", "choices": [{"season": "2026-27"}, {"season": "next"}]},
            "2026-27",
            None,
        ),
        ({"default_season": 2025, "choices": [{"season": "2026-27"}]}, "2026-27", None),
        (["2026-27"], "2026-27", None),
    ],
)
def test_the_default_is_the_newest_offered_season_up_to_the_ceiling_when_newer_than_published(
    seasons, ceiling, expected
):
    assert page_default(seasons, ceiling) == expected


def _offered_with(**changes) -> dict:
    """The documented list with 2026-27 offered, its 2026-27 choice changed by `changes` (None drops a key)."""

    seasons = load("seasons-next-offered.json")
    choice = seasons["choices"][0]
    for key, value in changes.items():
        if value is None:
            del choice[key]
        else:
            choice[key] = value
    return seasons


def _family(**changes) -> dict:
    return {"game_logs": {"served_season": "2026-27", "state": "serving", **changes}}


@pytest.mark.parametrize(
    "seasons",
    [
        {key: value for key, value in load("seasons-next-offered.json").items() if key != "seasons"},
        {**load("seasons-next-offered.json"), "seasons": ["2025-26", "next"]},
        {**load("seasons-next-offered.json"), "seasons": "2025-26"},
        _offered_with(mode=None),
        _offered_with(mode="candidate"),
        _offered_with(families=None),
        _offered_with(families=[]),
        _offered_with(families=_family(state="ready")),
        _offered_with(families=_family(served_season=None)),
        _offered_with(families=_family(state="unavailable")),
        _offered_with(families=_family(reason="not_a_reason")),
        _offered_with(families={"game_logs": "serving"}),
        _offered_with(team_games={"min": 4, "max": 2}),
        _offered_with(team_games={"min": -1, "max": 2}),
        _offered_with(team_games={"min": True, "max": 2}),
        _offered_with(team_games=[2, 4]),
        {**load("seasons-next-offered.json"), "choices": [*load("seasons-next-offered.json")["choices"]] * 2},
    ],
    ids=[
        "no-seasons",
        "seasons-not-a-season",
        "seasons-not-a-list",
        "no-mode",
        "unknown-mode",
        "no-families",
        "families-not-a-record",
        "unknown-family-state",
        "serving-family-without-season",
        "unavailable-family-with-season",
        "unknown-family-reason",
        "family-not-a-record",
        "team-games-min-over-max",
        "team-games-negative",
        "team-games-boolean",
        "team-games-not-a-record",
        "duplicate-choices",
    ],
)
def test_a_list_the_web_app_decoder_refuses_names_no_season(seasons):
    # The web app's /seasons decoder (statsplus-frontend src/seasonsApi.js) refuses each of these, so its
    # pages read the Published Season; the documented list it accepts names 2026-27.
    assert page_default(load("seasons-next-offered.json"), "2026-27") == "2026-27"
    assert page_default(seasons, "2026-27") is None


def test_a_list_the_web_app_decoder_accepts_names_its_default():
    unavailable = _offered_with(
        families=_family(served_season=None, state="unavailable", reason="upstream_missing"), team_games=None
    )

    assert page_default(unavailable, "2026-27") == "2026-27"


# --- AC1: with 2026-27 offered, an unseasoned call reads it as CourtAI's default ---------------------------


@pytest.mark.parametrize("args", [{"date": NEXT_DATE}, {}])
async def test_an_unseasoned_slate_of_a_2026_27_day_reads_2026_27_as_the_default(call, args):
    via = offering(selection_api())

    result = await call("get_slate", args, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert seasons_sent(via) == [
        ("/games/seasons", None),
        ("/games/slate", "2026-27"),
        ("/games/matchup", "2026-27"),
        ("/games/matchup", "2026-27"),
    ]
    text = text_of(result)
    assert "was chosen" not in text
    assert result.structured_content["season_choice"]["words"] == [DEFAULT, *TRAILING_LINES]
    assert result.structured_content["season_choice"]["default_season"] == "2026-27"
    for line in [DEFAULT, *TRAILING_LINES]:
        assert line in text.splitlines()
    assert missing_from_text(result.structured_content, text) == []


async def test_an_unseasoned_matchup_of_a_2026_27_game_reads_2026_27_as_the_default(call):
    via = offering(selection_api())

    result = await call("get_matchup", NEXT_GAME, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert seasons_sent(via) == [
        ("/games/seasons", None),
        ("/games/slate", "2026-27"),
        ("/games/matchup", "2026-27"),
    ]
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1:4] == [DEFAULT, *TRAILING_LINES]
    assert "was chosen" not in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_unseasoned_game_logs_read_2026_27_as_the_default_and_link_it(call):
    via = offering(logs_by_season())

    result = await call("query_game_logs", {"player": "Cade Cunningham"}, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert seasons_sent(via) == [
        ("/games/seasons", None),
        ("/games/game_logs", "2026-27"),
        ("/players", None),
    ]
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1:5] == [
        DEFAULT,
        "Sample: 3 2026-27 games for him, 3 matching the filters.",
        "Trailing input: Diets, 2025-26 season, sample not reported.",
        "Trailing input: play-type defense, 2025-26 season, sample not reported.",
    ]
    assert "was chosen" not in text_of(result)
    data = result.structured_content
    assert data["data_as_of"][0] == DEFAULT  # the footer says it too, for a client that hides the text
    assert data["applied"]["season"] == "2026-27"
    # The Log Workspace link pins the season served (crf04/statsplus#285), so it opens on these logs.
    assert ("season_filter", "2026-27") in parse_qsl(data["url"].split("?", 1)[1])
    assert missing_from_text(data, text_of(result)) == []


async def test_naming_the_default_2026_27_reads_as_the_default_too(call):
    via = offering(logs_by_season())

    result = await call(
        "query_game_logs", {"player": "Cade Cunningham", "season": "2026-27"}, via=via, **IN_OCTOBER
    )

    assert strip_opening(text_of(result)).splitlines()[1] == DEFAULT


async def test_a_filter_set_finds_the_player_in_the_default_and_saves_no_season(call):
    via = offering(logs_by_season())

    result = await call(
        "save_filter_set", {"name": "Cade", "player": "Cade Cunningham", "last_n": 10}, via=via, **IN_OCTOBER
    )

    assert not result.is_error, text_of(result)
    assert ("/games/game_logs", "2026-27") in seasons_sent(via)
    [saved] = [json.loads(r.content) for r in via.requests if r.url.path == "/api/user/saved-filter-sets"]
    # As the web app saves none for its own default: the set opens on whatever default the web app has then.
    assert saved == {"name": "Cade", "query_string": "player_name=Cade+Cunningham&game_filter=10"}
    assert f"Limit: {DEFAULT}" in text_of(result)


# --- AC2: a 2025-26 date or game reads 2025-26, never a refusal -----------------------------------------


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_slate", {"date": "2026-04-10"}),
        ("get_matchup", {**NEXT_GAME, "date": "2026-04-10"}),
    ],
)
async def test_a_2025_26_day_or_game_names_no_season_with_2026_27_offered(call, tool, args):
    via = offering(selection_api())

    result = await call(tool, args, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert {season for path, season in seasons_sent(via)} == {None}
    assert "season_choice" not in result.structured_content


async def test_game_logs_before_the_2026_27_season_name_no_season_with_it_offered(call):
    # Today in 2025-26 (the fixture day, 2026-09-24): the Log Workspace's ceiling is 2025-26.
    via = offering(logs_by_season())

    result = await call("query_game_logs", {"player": "Cade Cunningham"}, via=via)

    assert not result.is_error, text_of(result)
    assert {season for path, season in seasons_sent(via)} == {None}
    assert "season_choice" not in result.structured_content


# --- AC3: a failed /seasons read, or only 2025-26 offered, keeps every request as today -----------------

# What each call sent before crf04/statsplus#348, in order, /games/seasons aside.
TODAYS_REQUESTS = {
    "get_slate": [
        f"/api/games/slate?date={NEXT_DATE}",
        "/api/games/matchup?game_id=0022501151",
        "/api/games/matchup?game_id=0022501152",
    ],
    "get_matchup": [f"/api/games/slate?date={NEXT_DATE}", "/api/games/matchup?game_id=0022501151"],
    "query_game_logs": [
        "/api/games/game_logs?player_name=Cade+Cunningham",
        "/api/players",
    ],
}
CALL_ARGS = {
    "get_slate": {"date": NEXT_DATE},
    "get_matchup": NEXT_GAME,
    "query_game_logs": {"player": "Cade Cunningham"},
}


@pytest.mark.parametrize("tool", list(TODAYS_REQUESTS))
@pytest.mark.parametrize(
    "seasons",
    [failing_seasons, lambda t: offering(t, "seasons.json"), lambda t: offering(t, "players.json")],
    ids=["seasons-503", "only-2025-26", "not-a-seasons-list"],
)
async def test_without_2026_27_on_offer_every_request_is_as_today(call, tool, seasons):
    via = seasons(selection_api() if tool != "query_game_logs" else logs_by_season())

    result = await call(tool, CALL_ARGS[tool], via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    sent = [str(r.url).removeprefix("https://statsplus.test") for r in via.requests]
    assert sent[0] == "/api/games/seasons"
    assert sent[1:] == TODAYS_REQUESTS[tool]
    assert "season_choice" not in result.structured_content


async def test_a_failed_seasons_read_answers_every_tool_exactly_as_the_golden(call, monkeypatch):
    recorded_transport = golden.transport
    monkeypatch.setattr(
        golden, "transport", lambda provenance: failing_seasons(recorded_transport(provenance))
    )

    assert await golden.answers(call) == json.loads(golden.GOLDEN.read_text())


# --- a no-date read that falls forward into the next season reads that day's default --------------------

SEPTEMBER_30 = datetime(2026, 9, 30, 16, 0, tzinfo=UTC)
IN_SEPTEMBER = {"clock": SEPTEMBER_30.timestamp, "today": SEPTEMBER_30.date()}


def opening_night() -> FixtureTransport:
    """`selection_api`'s Slate and Matchups on 2026-10-20, opening night: its games are 2026-27's
    (`00226...`), and a no-date read on 2026-09-30, a day with no games, falls forward to it."""

    selected = selection_api()

    def moved(respond):
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(respond(request).content.decode().replace("00225", "00226"))
            if request.url.path == "/api/games/slate":
                body["slate_date"] = "2026-10-20"
                body["fallback"] = None if "date" in request.url.params else "next_game_day"
            return httpx.Response(200, json=body)

        return handle

    overrides = {"/games/slate": moved(selected.overrides["/games/slate"])}
    for game_id in ("0022501151", "0022501152"):
        overrides[f"/games/matchup?game_id={game_id.replace('00225', '00226')}"] = moved(
            selected.overrides[f"/games/matchup?game_id={game_id}"]
        )
    return offering(FixtureTransport(overrides))


def urls_sent(transport: FixtureTransport) -> list[str]:
    return [str(r.url).removeprefix("https://statsplus.test/api") for r in transport.requests]


async def test_a_no_date_slate_that_falls_forward_into_2026_27_reads_it_again_on_2026_27(call):
    via = opening_night()

    result = await call("get_slate", {}, via=via, **IN_SEPTEMBER)

    assert not result.is_error, text_of(result)
    # As the web app's Slate page: today's default finds the day, that day's default reads it.
    assert urls_sent(via) == [
        "/games/seasons",
        "/games/slate?fallback=next_game_day",
        "/games/slate?date=2026-10-20&season=2026-27",
        "/games/matchup?game_id=0022601151&season=2026-27",
        "/games/matchup?game_id=0022601152&season=2026-27",
    ]
    data = result.structured_content
    assert (data["date"], data["fallback"]) == ("2026-10-20", "next_game_day")
    assert data["season_choice"]["words"] == [DEFAULT, *TRAILING_LINES]


async def test_a_no_date_matchup_that_falls_forward_into_2026_27_reads_its_game_on_2026_27(call):
    via = opening_night()

    result = await call(
        "get_matchup", {"game": "DET @ CHA", "player": "Cade Cunningham"}, via=via, **IN_SEPTEMBER
    )

    assert not result.is_error, text_of(result)
    assert urls_sent(via) == [
        "/games/seasons",
        "/games/slate?fallback=next_game_day",
        "/games/matchup?game_id=0022601151&season=2026-27",
    ]
    assert result.structured_content["season_choice"]["words"] == [DEFAULT, *TRAILING_LINES]
    assert DEFAULT in text_of(result).splitlines()


# --- a held answer is keyed on the season it read --------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args"),
    [("get_slate", {"date": "2026-10-27"}), ("get_matchup", {**NEXT_GAME, "date": "2026-10-27"})],
)
async def test_a_held_past_date_answer_gives_way_once_2026_27_is_offered(call, tool, args):
    now = [OCTOBER_NOW.timestamp()]
    clock = lambda: now[0]  # noqa: E731
    cache = SharedCache(clock=clock)
    via = offering(selection_api(), "seasons.json")

    async def ask():
        result = await call(tool, args, via=via, cache=cache, clock=clock, today=OCTOBER)
        assert not result.is_error, text_of(result)
        return result.structured_content

    before = await ask()
    offering(via)
    now[0] += 61  # past the /games/seasons hold, well inside the past date's hour
    after = await ask()
    now[0] += 1
    sent = len(via.requests)
    held = await ask()

    assert "season_choice" not in before
    assert after["season_choice"]["words"] == [DEFAULT, *TRAILING_LINES]
    # The 2026-27 answer is held for the rest of the past date's hour, as the published one was.
    assert held == after
    assert via.requests[sent:] == []


# --- a season CourtAI does not offer says how to read the published one ----------------------------------


async def test_an_unoffered_season_names_the_published_one_to_read_while_2026_27_is_the_default(call):
    via = offering(logs_by_season())
    respond = via.overrides["/games/game_logs"]
    refused = {
        "error": {
            "code": "season_unavailable",
            "message": "That season is not available.",
            "details": {"selected_season": "2027-28", "published_season": "2025-26"},
        }
    }
    via.overrides["/games/game_logs"] = lambda request: (
        httpx.Response(503, json=refused)
        if request.url.params.get("season_filter") == "2027-28"
        else respond(request)
    )

    refusal = await call(
        "query_game_logs", {"player": "Cade Cunningham", "season": "2027-28"}, via=via, **IN_OCTOBER
    )
    advised = await call(
        "query_game_logs", {"player": "Cade Cunningham", "season": "2025-26"}, via=via, **IN_OCTOBER
    )

    assert refusal.is_error
    assert text_of(refusal) == (
        "Season 2027-28 is not available in CourtAI yet, so there is no 2027-28 answer, and none from another "
        "season in its place. CourtAI's published season is 2025-26; ask again with `season` '2025-26' to read it."
    )
    assert advised.structured_content["applied"]["season"] == "2025-26"


# --- naming 2025-26 is still a choice -------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "args"), [("get_slate", {"date": NEXT_DATE}), ("get_matchup", NEXT_GAME)])
async def test_naming_2025_26_while_the_default_is_2026_27_is_worded_as_chosen(call, tool, args):
    via = offering(by_season())

    result = await call(tool, {**args, "season": "2025-26"}, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert {season for path, season in seasons_sent(via) if path != "/games/seasons"} == {"2025-26"}
    assert result.structured_content["season_choice"]["words"] == [CHOSEN_2025_26]
    assert CHOSEN_2025_26 in text_of(result).splitlines()
    assert DEFAULT not in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_game_logs_naming_2025_26_while_the_default_is_2026_27_are_worded_as_chosen(call):
    via = offering(logs_by_season())

    result = await call(
        "query_game_logs", {"player": "Cade Cunningham", "season": "2025-26"}, via=via, **IN_OCTOBER
    )

    assert not result.is_error, text_of(result)
    assert ("/games/game_logs", "2025-26") in seasons_sent(via)
    lines = strip_opening(text_of(result)).splitlines()
    assert lines[1] == CHOSEN_2025_26
    assert result.structured_content["data_as_of"] == [CHOSEN_2025_26, "Data as of the 2026-04-13 game logs."]
    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- AC4: no description or instruction says the default is 2025-26 ------------------------------------

DEFAULT_IS_2025_26 = re.compile(r"default(?: season)?(?: is)?(?: still)?,? 2025-26|2025-26 default")


async def test_no_description_or_instruction_says_the_default_is_2025_26(server_for, transport):
    from mcp import Client

    async with Client(server_for(transport)) as client:
        told = client.instructions
        tools = (await client.list_tools()).tools
    surfaces = {"instructions": told} | {
        tool.name: f"{tool.description} {json.dumps(tool.input_schema)}" for tool in tools
    }

    assert {name: DEFAULT_IS_2025_26.findall(text) for name, text in surfaces.items()} == {
        name: [] for name in surfaces
    }
    assert "read CourtAI's default season, as the web app does" in told


# --- an Unscheduled Matchup -----------------------------------------------------------------------------

NO_GAME = {"player": "Cade Cunningham", "opponent": "CHA"}


async def test_an_unscheduled_matchup_reads_the_default_season(call):
    via = offering(by_season())
    result = await call("get_matchup", NO_GAME, via=via, **IN_OCTOBER)

    assert ("/matchups/unscheduled", "2026-27") in seasons_sent(via)
    assert "say its data is the 2026-27 season" in text_of(result)
    assert DEFAULT in text_of(result)
    assert "was chosen" not in text_of(result)


@pytest.mark.parametrize(
    ("status", "code", "details"),
    [(503, "season_unavailable", {}), (400, "invalid_input", {"parameters": ["season"]})],
)
async def test_an_unscheduled_matchup_the_default_season_cannot_serve_reads_the_published_one(
    call, status, code, details
):
    via = offering(by_season())
    answered = via.overrides["/matchups/unscheduled"]
    refusal = {"code": code, "message": "The 2026-27 season is unavailable.", "details": details}
    via.overrides["/matchups/unscheduled"] = lambda request: (
        httpx.Response(status, json={"error": refusal})
        if request.url.params.get("season") == "2026-27"
        else answered(request)
    )
    result = await call("get_matchup", NO_GAME, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert [s for p, s in seasons_sent(via) if p == "/matchups/unscheduled"] == ["2026-27", None]
    assert (
        "CourtAI's default season, 2026-27, could not be read (The 2026-27 season is unavailable), so this "
        "reads CourtAI's published season instead."
    ) in text_of(result)
