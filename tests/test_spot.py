"""get_spot (crf04/statsplus#557): one player and market on one Slate date in one call, its four sections composed
from the reads behind get_board, get_rotation, get_injuries, get_matchup and query_game_logs, each section naming
the call to drill in with, and a section whose read fails said to be unavailable while the others answer.

The Slate is the fixtures' 2026-04-10 DET @ CHA. The day's report lists Jalen Duren (DET) as Out, so the game
logs are also read without him; the fixture backend answers that read with his first 4 games only.
"""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any

import httpx
import pytest
from mcp import Client

from fixture_api import GAME_CONTEXT, GAME_LINE, FixtureTransport, load, with_game_context
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from test_matchup_game_context import CONTEXT_LINES
from test_matchup_game_line import LINE as GAME_LINE_TEXT

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
SPOT = {"player": "Cade Cunningham", "date": DATE}
POSTED = {
    "lines": {"PTS": {"value": 27.5, "provider": "prizepicks"}},
    "game_date": DATE,
    "matchup": "DET @ CHA",
}
BOARD = {
    "date": DATE,
    "season": "2025-26",
    "players_total": 1,
    "moves_sources": ["draftkings"],
    "pulled": {},
    "games": [
        {
            "game_id": "0022501151",
            "label": "DET @ CHA",
            "tip": "2026-04-10T23:00:00Z",
            "status": "scheduled",
            "players": [
                {
                    "player_id": 1630595,
                    "name": "Cade Cunningham",
                    "team": "DET",
                    "injury_status": "Questionable",
                    "lines": {"prizepicks": 27.5, "underdog": 26.5},
                    "line_prices": {"underdog": {"over": 110, "under": -136}},
                    "book_lines": {
                        "as_of": "2026-09-24T15:59:00Z",
                        "closing": False,
                        "books": [
                            {
                                "book": "draftkings",
                                "line": 26.5,
                                "over": -115,
                                "under": -105,
                                "updated_at": "2026-09-24T15:58:00Z",
                            }
                        ],
                    },
                    "moves": {
                        "draftkings": {
                            "open": {
                                "line": 25.5,
                                "over": -110,
                                "under": -110,
                                "seen_at": "2026-04-10T15:00:00Z",
                            },
                            "previous": {
                                "line": 25.5,
                                "over": -110,
                                "under": -110,
                                "changed_at": "2026-04-10T20:00:00Z",
                            },
                            "unchanged": False,
                        }
                    },
                }
            ],
        }
    ],
}


def game_logs(request: httpx.Request) -> httpx.Response:
    """Cade's logs with today's posted PTS line; without Jalen Duren, only his first 4 games."""

    body = load("game-logs-cade-cunningham.json") | {"posted_line": POSTED}
    if request.url.params.get_list("players_off[]") == ["Jalen Duren"]:
        body["game_logs"] = sorted(body["game_logs"], key=lambda r: r["GAME_DATE"])[:4]
    return httpx.Response(200, json=body)


def rotation(request: httpx.Request) -> httpx.Response:
    body = copy.deepcopy(load("rotation-player-ausar-thompson.json"))
    body["player"]["name"] = "Cade Cunningham"
    return httpx.Response(200, json=body)


def board(request: httpx.Request) -> httpx.Response:
    if request.url.params.get("moves") == "true":
        return httpx.Response(200, json=BOARD)
    plain = copy.deepcopy(BOARD)
    for game in plain["games"]:
        for player in game["players"]:
            del player["moves"]
    return httpx.Response(200, json={k: v for k, v in plain.items() if k not in ("moves_sources", "pulled")})


def spot_api(**overrides: Any) -> FixtureTransport:
    return FixtureTransport(
        {"/games/game_logs": game_logs, "/games/rotation": rotation, "/games/board": board, **overrides}
    )


def text_of(result) -> str:
    return result.content[0].text


def section_text(text: str, title: str) -> str:
    """The lines under one `# title (...)` heading, up to the next one or the as-of footer."""

    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"# {title} "))
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith(("# ", "Data as of"))), len(lines)
    )
    return "\n".join(lines[start:end])


async def test_one_call_answers_all_four_sections_each_naming_its_drill_in(call):
    via = spot_api()
    result = await call("get_spot", SPOT, via=via)
    text, data = text_of(result), result.structured_content

    assert not result.is_error, text
    sections = data["sections"]
    assert {key: s["drill_in"] for key, s in sections.items()} == {
        "lines": ["get_board(date='2026-04-10', market='PTS', team='DET', moves=true)"],
        "minutes": [
            "get_rotation(player='Cade Cunningham', last_n=10)",
            "get_injuries(date='2026-04-10', team='DET')",
        ],
        "matchup": [
            "get_matchup(game='DET', date='2026-04-10', player='Cade Cunningham', market='PTS')",
            "get_injuries(date='2026-04-10', team='CHA')",
        ],
        "game_logs": ["query_game_logs(player='Cade Cunningham', market='PTS', date='2026-04-10')"],
    }
    assert not any("unavailable" in s for s in sections.values())

    lines = section_text(text, "Lines")
    assert (
        "| ≠ Cade Cunningham (Questionable) | DET | 27.5 | 26.5 +110/-136 | 26.5 -115/-105 (opened 25.5 -110/-110"
        in lines
    )
    minutes = section_text(text, "Minutes and role")
    assert "Cade Cunningham (DET)" in minutes and "31.2" in minutes  # his recent minutes, from the rotation
    assert "Jalen Duren (DET): Out (Left ankle sprain)" in minutes
    assert "Brandon Miller" not in minutes  # CHA's entry is not his teammate's
    matchup = section_text(text, "Matchup")
    assert "2026-04-10 official NBA injury report for CHA: 1 players listed." in matchup
    assert "Brandon Miller (CHA): Out (Right knee soreness)" in matchup and "Jalen Duren" not in matchup
    assert "PTS: Season +8% vs league (favourable)." in matchup

    assert sections["game_logs"]["season"] == {
        "games": 11,
        "average": 29.36,
        "season_average": 25.8,
        "line": 27.5,
        "line_source": "posted_line",
        "over_line": "8/11",
    }
    assert sections["game_logs"]["without"] == [
        {
            "teammate": "Jalen Duren",
            "drill_in": "query_game_logs(player='Cade Cunningham', market='PTS', date='2026-04-10', "
            "without=['Jalen Duren'])",
            "games": 4,
            "average": 29.36,
            "season_average": 25.8,
            "line": 27.5,
            "line_source": "posted_line",
            "over_line": "4/4",
        }
    ]
    logs = section_text(text, "Game logs at the line")
    assert (
        "This season: 11 games; PTS average 29.36 (season 25.8); over the line 27.5 (posted_line) in 8/11."
    ) in logs
    assert (
        "last 5" not in logs and "last 10" not in logs
    )  # the season is the count; a short window picks a story
    assert missing_from_text(data, text) == []

    # One read per source, plus the logs again without the teammate listed Out; the board asked with his team.
    board_reads = [dict(r.url.params) for r in via.requests if r.url.path == "/api/games/board"]
    assert board_reads == [{"date": DATE, "market": "PTS", "team": "DET", "moves": "true", "links": "true"}]
    without = [p for p in via.game_log_params() if ("players_off[]", "Jalen Duren") in p]
    assert len(via.game_log_params()) == 2 and len(without) == 1


LINKS = {
    "draftkings": {"over": "https://dk.example/o", "under": "https://dk.example/u"},
    "kalshi": {
        "over": "https://kalshi.com/markets/x?side=yes",
        "under": "https://kalshi.com/markets/x?side=no",
    },
}


def linked_board(request: httpx.Request) -> httpx.Response:
    body = copy.deepcopy(BOARD)
    cade = body["games"][0]["players"][0]
    cade["lines"]["kalshi"] = 28.5
    cade["bet_links"] = LINKS
    mate = copy.deepcopy(cade) | {"player_id": 1, "name": "Tobias Harris"}
    mate["bet_links"] = {"kalshi": {"over": "https://mate.example/o", "under": "https://mate.example/u"}}
    body["games"][0]["players"].append(mate)
    return httpx.Response(200, json=body)


async def test_the_lines_section_links_the_asked_players_line_at_each_source(call):
    result = await call("get_spot", SPOT, via=spot_api(**{"/games/board": linked_board}))
    text, data = text_of(result), result.structured_content

    assert data["sections"]["lines"]["bet_links"] == [
        {"source": "DraftKings", "line": 26.5, **LINKS["draftkings"]},
        {"source": "Kalshi", "line": 28.5, **LINKS["kalshi"]},
    ]
    assert (
        "- Kalshi 28.5: over https://kalshi.com/markets/x?side=yes | under https://kalshi.com/markets/x?side=no"
    ) in section_text(text, "Lines")
    assert "mate.example" not in text
    assert "always the over and the under together, never as a suggestion" in text
    assert missing_from_text(data, text) == []


async def test_links_are_read_again_on_every_call(call):
    # The backend drops a link at the tip, so an answer held from before it would still offer one.
    via = spot_api(**{"/games/board": linked_board})
    held = SharedCache()
    await call("get_spot", SPOT, via=via, cache=held)
    via.overrides["/games/board"] = board
    again = await call("get_spot", SPOT, via=via, cache=held)

    assert "bet_links" not in again.structured_content["sections"]["lines"]


async def test_fanduels_link_names_its_state(call):
    def board_with_fanduel(request: httpx.Request) -> httpx.Response:
        body = copy.deepcopy(BOARD)
        cade = body["games"][0]["players"][0]
        cade["book_lines"]["books"][0]["book"] = "fanduel"
        cade["bet_links"] = {"fanduel": {"over": "https://fd.example/o", "under": "https://fd.example/u"}}
        return httpx.Response(200, json=body)

    text = text_of(await call("get_spot", SPOT, via=spot_api(**{"/games/board": board_with_fanduel})))

    assert "- FanDuel (New York) 26.5: over https://fd.example/o | under https://fd.example/u" in text


async def test_a_backend_that_does_not_take_links_still_answers_the_lines(call):
    def older(request: httpx.Request) -> httpx.Response:
        if "links" in request.url.params:
            error = {"code": "invalid_input", "message": "x", "details": {"parameters": ["links"]}}
            return httpx.Response(400, json={"error": error})
        return board(request)

    result = await call("get_spot", SPOT, via=spot_api(**{"/games/board": older}))

    assert "opened 25.5" in section_text(text_of(result), "Lines")  # with its line history
    assert "bet_links" not in result.structured_content["sections"]["lines"]


async def test_a_failed_section_is_unavailable_and_the_others_still_answer(call):
    down = {
        "/games/board": lambda r: httpx.Response(503, json={"error": {"code": "unavailable", "message": "x"}})
    }
    result = await call("get_spot", SPOT, via=spot_api(**down))
    text, sections = text_of(result), result.structured_content["sections"]

    assert not result.is_error
    assert sections["lines"]["unavailable"] == [
        "get_board(date='2026-04-10', market='PTS', team='DET', moves=true): CourtAI returned an error "
        "(503 unavailable)"
    ]
    assert "Unavailable, get_board(" in section_text(text, "Lines")
    assert [key for key, s in sections.items() if "unavailable" in s] == ["lines"]
    assert "PTS: Season +8% vs league (favourable)." in section_text(text, "Matchup")
    assert sections["game_logs"]["season"]["over_line"] == "8/11"
    assert missing_from_text(result.structured_content, text) == []


async def test_a_name_that_needs_a_choice_is_asked_before_the_team_reads(call, transport):
    result = await call("get_spot", {"player": "Ball", "date": DATE})

    assert result.structured_content == {
        "needs_choice": [{"name": "LaMelo Ball"}, {"name": "Lonzo Ball"}],
        "reason": "ambiguous",
    }
    assert not any(p in transport.paths() for p in ("/api/games/board", "/api/games/matchup"))


async def test_a_named_line_is_counted_in_the_season_and_every_split(call):
    result = await call("get_spot", {**SPOT, "line": 30.5}, via=spot_api())
    logs = result.structured_content["sections"]["game_logs"]

    assert (logs["season"]["line"], logs["season"]["line_source"], logs["season"]["over_line"]) == (
        30.5,
        "user",
        "5/11",
    )
    assert [(w["line"], w["line_source"], w["over_line"]) for w in logs["without"]] == [(30.5, "user", "2/4")]


async def test_the_matchup_section_states_the_game_context_and_line_until_brief_leaves_them_out(call):
    def served() -> FixtureTransport:
        via = spot_api()
        block = {**copy.deepcopy(GAME_CONTEXT), "game_line": copy.deepcopy(GAME_LINE)}
        via.matchups["0022501151"] = with_game_context(load("matchup-0022501151.json"), block)
        return via

    full = section_text(text_of(await call("get_spot", SPOT, via=served())), "Matchup").splitlines()
    brief = section_text(text_of(await call("get_spot", {**SPOT, "brief": True}, via=served())), "Matchup")

    told = [*CONTEXT_LINES, GAME_LINE_TEXT]
    assert [line for line in full if line in told] == told
    assert [line for line in brief.splitlines() if line in told] == []
    assert "PTS: Season +8% vs league (favourable)." in brief


async def test_the_routing_makes_get_spot_a_preview_that_research_goes_past(server_for, transport):
    async with Client(server_for(transport)) as client:
        told = client.instructions
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert (
        "For a quick look at one player against his line in one market tonight, call get_spot. It is a preview, "
        "not the research: when the user wants a judgment on the line, a deep dive or prop research, go on to the "
        "tools for whatever stands out in it"
    ) in told
    assert "never that chain" not in told
    assert (
        "not enough on its own for a judgment, a deep dive or prop research, which go on to the tools"
    ) in tools["get_spot"].description
    assert "instead of chaining" not in tools["get_spot"].description
    assert "call query_game_logs once with `players` (2 to 15 names), never once per player." in told
    assert tools["get_spot"].annotations.read_only_hint
    assert tools["get_spot"].input_schema["required"] == ["player"]
    assert "players" in tools["query_game_logs"].input_schema["properties"]


async def test_the_answer_asks_for_more_calls_before_a_judgment(call):
    reading = next(
        line
        for line in text_of(await call("get_spot", SPOT, via=spot_api())).splitlines()
        if "Reading:" in line
    )
    assert "do not answer yet: first make at least two more calls on what stands out here" in reading


async def test_the_opponents_injuries_are_said_to_be_unavailable_when_the_matchup_read_fails(call):
    down = {"/games/matchup": lambda r: httpx.Response(503, json={"error": {"code": "unavailable"}})}
    result = await call("get_spot", SPOT, via=spot_api(**down))

    assert (
        "Unavailable, get_injuries(date='2026-04-10'): the Matchup read did not name his opponent."
    ) in section_text(text_of(result), "Matchup")
    assert "Jalen Duren (DET): Out" in section_text(text_of(result), "Minutes and role")


async def test_a_team_with_no_game_on_the_slate_still_gets_his_games(call):
    """The Matchup read then names no game, and the card, his season against the line, is still drawn."""

    slate = load("slate-2026-04-10.json")
    slate["games"] = [g for g in slate["games"] if g["away_team"]["tricode"] != "DET"]
    assert slate["games"]
    via = spot_api(**{"/games/slate": lambda r: httpx.Response(200, json=slate)})
    result = await call("get_spot", SPOT, via=via)
    text = text_of(result)

    assert not result.is_error, text
    assert '"DET" does not name exactly one game on the 2026-04-10 Slate.' in section_text(text, "Matchup")
    assert "This season: " in section_text(text, "Game logs at the line")
    assert result.meta["courtai/spot"]["game"] is None
    assert result.meta["courtai/spot"]["games"]


DRILL_ROTATION = "get_rotation(player='Cade Cunningham', last_n=10)"
NO_SPLIT_UNKNOWN = "Who is Out today is unknown, so there is no without split."


async def test_a_without_split_under_3_games_is_counted_but_not_shown(call):
    def two_without(request: httpx.Request) -> httpx.Response:
        response = game_logs(request)
        if request.url.params.get_list("players_off[]"):
            body = response.json()
            body["game_logs"] = body["game_logs"][:2]
            return httpx.Response(200, json=body)
        return response

    result = await call("get_spot", SPOT, via=spot_api(**{"/games/game_logs": two_without}))

    assert result.structured_content["sections"]["game_logs"]["without"] == [
        {
            "teammate": "Jalen Duren",
            "drill_in": "query_game_logs(player='Cade Cunningham', market='PTS', date='2026-04-10', "
            "without=['Jalen Duren'])",
            "games": 2,
        }
    ]
    assert (
        "Without Jalen Duren (Out today; query_game_logs(player='Cade Cunningham', market='PTS', "
        "date='2026-04-10', without=['Jalen Duren'])): 2 games, fewer than 3, so no split is shown."
    ) in section_text(text_of(result), "Game logs at the line")


async def test_an_answer_that_cannot_be_parsed_marks_only_its_section_unavailable(call):
    result = await call(
        "get_spot", SPOT, via=spot_api(**{"/games/rotation": lambda r: httpx.Response(200, json=[])})
    )
    text, sections = text_of(result), result.structured_content["sections"]

    assert not result.is_error, text
    assert sections["minutes"]["unavailable"] == [f"{DRILL_ROTATION}: CourtAI's answer could not be read"]
    assert [key for key, s in sections.items() if "unavailable" in s] == ["minutes"]
    assert "Jalen Duren (DET): Out (Left ankle sprain)" in section_text(text, "Minutes and role")
    assert sections["game_logs"]["season"]["over_line"] == "8/11"
    assert "PTS: Season +8% vs league (favourable)." in section_text(text, "Matchup")


async def test_an_unread_injury_report_is_unknown_not_an_empty_out_list(call):
    down = {
        "/injuries": lambda r: httpx.Response(
            503, json={"error": {"code": "provider_unavailable", "message": "x"}}
        )
    }
    result = await call("get_spot", SPOT, via=spot_api(**down))
    text, sections = text_of(result), result.structured_content["sections"]

    logs = section_text(text, "Game logs at the line")
    assert NO_SPLIT_UNKNOWN in logs
    assert "No teammate is listed Out" not in logs
    assert "without" not in sections["game_logs"]
    assert sections["minutes"]["unavailable"] == [
        "get_injuries(date='2026-04-10', team='DET'): 2026-04-10 injury report: unavailable. Limit: The injury "
        "report is unavailable (provider_unavailable); say so, and do not infer that no one is injured."
    ]


async def test_an_empty_injury_report_keeps_get_injuries_own_warning(call):
    empty = {"/injuries": lambda r: httpx.Response(200, json={"date": DATE, "injuries": []})}
    result = await call("get_spot", SPOT, via=spot_api(**empty))
    text = text_of(result)

    assert (
        "Limit: No injury-report entries returned for 2026-04-10 (no games, no report stored yet, or no listed "
        "player); that does not mean no one is hurt."
    ) in section_text(text, "Minutes and role")
    logs = section_text(text, "Game logs at the line")
    assert "The day's injury report has no entries, so there is no without split." in logs
    assert "No teammate is listed Out" not in logs


def no_games(request: httpx.Request) -> httpx.Response:
    body = load("game-logs-cade-cunningham.json") | {"posted_line": POSTED, "game_logs": []}
    return httpx.Response(200, json=body)


def no_logs(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": "Not found."}})


@pytest.mark.parametrize("logs", [no_games, no_logs])
async def test_a_player_with_no_games_yet_takes_his_team_from_his_rotation(call, logs):
    via = spot_api(**{"/games/game_logs": logs})
    result = await call("get_spot", SPOT, via=via)
    text, data = text_of(result), result.structured_content

    assert not result.is_error, text
    assert data["team"] == "DET"
    assert data["sections"]["lines"]["drill_in"] == [
        "get_board(date='2026-04-10', market='PTS', team='DET', moves=true)"
    ]
    assert "unavailable" not in data["sections"]["lines"]
    assert "unavailable" not in data["sections"]["matchup"]
    assert "PTS: Season +8% vs league (favourable)." in section_text(text, "Matchup")
    assert "Jalen Duren (DET): Out (Left ankle sprain)" in section_text(text, "Minutes and role")
    assert [dict(r.url.params)["team"] for r in via.requests if r.url.path == "/api/games/board"] == ["DET"]
    if logs is no_logs:
        assert data["sections"]["game_logs"]["unavailable"] == [
            "query_game_logs(player='Cade Cunningham', market='PTS', date='2026-04-10'): Cade Cunningham is in "
            "the CourtAI player list, but CourtAI has no game logs for them in the current season."
        ]


DELAYS = {
    "logs": 0.2,
    "split": 0.4,
    "/games/rotation": 1.0,
    "/injuries": 0.5,
    "/games/board": 0.4,
    "/games/matchup": 0.4,
}


class SlowAPI(FixtureTransport):
    """The spot fixtures, each read answering after its own delay: the without split by its `players_off[]`."""

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        if path == "/games/game_logs":
            path = "split" if request.url.params.get_list("players_off[]") else "logs"
        await asyncio.sleep(DELAYS.get(path, 0))
        return await super()._handle(request)


async def test_each_read_starts_once_what_it_needs_has_answered(call):
    # The longest chain is the rotation (1.0 s). Waiting for every first read before the board, Matchup and
    # split would take 1.0 + 0.4 = 1.4 s; logs then board is 0.6 s and the report then the split 0.9 s.
    via = SlowAPI({"/games/game_logs": game_logs, "/games/rotation": rotation, "/games/board": board})
    began = time.perf_counter()
    result = await call("get_spot", SPOT, via=via)
    took = time.perf_counter() - began

    assert not result.is_error and "unavailable" not in str(result.structured_content["sections"])
    assert 1.0 <= took < 1.3, took


def raises(error: Exception):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


async def test_a_sign_in_failure_fails_the_call_not_one_section(call):
    from statsplus_mcp.auth_local import AuthError

    result = await call(
        "get_spot", SPOT, via=spot_api(**{"/games/rotation": raises(AuthError("token expired"))})
    )

    assert result.is_error
    assert "CourtAI is not configured: token expired" in text_of(result)


async def test_a_failed_reads_log_names_its_type_never_its_message(call, caplog):
    secret = "refresh-token-sentinel-9f3a"
    result = await call("get_spot", SPOT, via=spot_api(**{"/games/rotation": raises(ValueError(secret))}))

    assert not result.is_error
    assert "get_spot: a section's read failed (ValueError)" in caplog.text
    assert secret not in caplog.text


async def test_no_read_outlives_the_call():
    from statsplus_mcp.results import ToolOutput
    from statsplus_mcp.tools import spot

    finished: list[str] = []

    async def slow(name: str) -> ToolOutput:
        try:
            await asyncio.sleep(5)
        finally:
            finished.append(name)
        return ToolOutput({})

    async def needs_choice(**_: Any) -> ToolOutput:
        return ToolOutput({"needs_choice": ["LaMelo Ball", "Lonzo Ball"]}, ["Which Ball?"])

    reads = spot.Reads(
        game_logs=needs_choice,
        rotation=lambda: slow("rotation"),
        injuries=lambda: slow("injuries"),
        minutes=lambda: slow("minutes"),
        board=lambda team, moves: slow("board"),
        matchup=lambda team: slow("matchup"),
    )
    began = time.perf_counter()
    output = await spot.run("Ball", "PTS", None, DATE, None, reads)

    assert output.lines == ["Which Ball?"]
    assert time.perf_counter() - began < 1  # a refused name returns at once, not after the 5 s reads
    assert sorted(finished) == [
        "injuries",
        "minutes",
        "rotation",
    ]  # each started read was stopped before it returned


async def test_the_board_starts_on_the_rotations_team_without_waiting_for_slow_logs(call, monkeypatch):
    # Logs take 1.0 s; the rotation names his team at 0.2 s, so the board and Matchup end by 0.6 s and the split
    # (after logs and the report) at 1.1 s. Waiting for the logs' team would end the board at 1.4 s.
    monkeypatch.setitem(DELAYS, "logs", 1.0)
    monkeypatch.setitem(DELAYS, "/games/rotation", 0.2)
    monkeypatch.setitem(DELAYS, "split", 0.1)
    via = SlowAPI({"/games/game_logs": game_logs, "/games/rotation": rotation, "/games/board": board})
    began = time.perf_counter()
    result = await call("get_spot", SPOT, via=via)
    took = time.perf_counter() - began

    assert not result.is_error and "unavailable" not in str(result.structured_content["sections"])
    assert 1.0 <= took < 1.3, took
