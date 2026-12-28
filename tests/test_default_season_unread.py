"""A `/games/seasons` read that fails never lets an answer fall to another season (crf04/statsplus#644).

With no `season` named, a tool reads CourtAI's default season, which only the season list names. When that
list cannot be read, the backend would answer its Published Season with nothing in the text to say so. So a
failed read is answered from the last list read; with none read yet, a 5xx is tried once more, and a read
that still fails is the call's error, never another season's numbers.
"""

from __future__ import annotations

import httpx
import pytest

import test_omitted_season_golden as golden
from fixture_api import FixtureTransport, selection_api, text_of
from statsplus_mcp.ops.cache import SharedCache
from test_default_season import (
    DEFAULT,
    IN_OCTOBER,
    OCTOBER,
    OCTOBER_NOW,
    logs_by_season,
    offering,
    seasons_sent,
)

pytestmark = pytest.mark.anyio


def refused_503(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        503, json={"error": {"code": "provider_unavailable", "message": "The publication store is down."}}
    )


def refused_429(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        429,
        headers={"Retry-After": "30"},  # past the one wait a Backtest waits out
        json={"error": {"code": "rate_limited", "message": "Too many requests. Try again in a few seconds."}},
    )


def timed_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("the seasons read timed out", request=request)


# Each failure, its answer, and how many times the list is read for it: only a 5xx is tried again.
FAILURES = {
    "503": (
        refused_503,
        "CourtAI returned an error (503 provider_unavailable): The publication store is down.",
        2,
    ),
    "429": (
        refused_429,
        "CourtAI rate limit reached: Too many requests. Try again in a few seconds. "
        "Retry in 30 seconds; this connector does not retry automatically.",
        1,
    ),
    "timeout": (
        timed_out,
        "CourtAI returned an error (0 network_error): CourtAI could not be reached (ReadTimeout).",
        1,
    ),
}

# Every tool that needs CourtAI's default season, as the golden calls it. A Rotation game view and a
# Target save name no default season, and the game logs' past date settles theirs.
READS_THE_DEFAULT = {
    "get_slate",
    "get_matchup",
    "get_matchup_game",
    "get_matchup_unscheduled",
    "get_matchup_unscheduled_team",
    "get_targets",
    "get_on_off",
    "backtest_draft_target",
    "get_rotation_player",
    "get_rotation_team",
    "save_filter_set",
}


@pytest.mark.parametrize("failure", list(FAILURES))
async def test_an_unread_season_list_is_the_whole_answer_for_every_tool_that_reads_the_default(call, failure):
    respond, expected, reads = FAILURES[failure]
    answered = {}
    for key in golden.SCENARIOS["mixed-pool"]:
        via = golden.transport("mixed-pool")
        via.overrides["/games/seasons"] = respond
        result = await call(golden.name_of(key), golden.OMITTED[key], via=via, **IN_OCTOBER)
        paths = [path for path, _ in seasons_sent(via)]
        if "/games/seasons" in paths and key != "query_game_logs":
            answered[key] = (bool(result.is_error), text_of(result), paths.count("/games/seasons"))
            # Nothing after the failed list is read: no answer is built from another season.
            assert set(paths[paths.index("/games/seasons") :]) == {"/games/seasons"}, key

    expected_by_tool = {key: (True, expected, reads) for key in READS_THE_DEFAULT}
    if failure == "429":
        expected_by_tool["backtest_draft_target"] = (
            True,
            "CourtAI rate limit reached: Too many requests. Try again in a few seconds. Retry in 30 seconds. "
            "Draft Backtests are limited per minute: run them one at a time, not in parallel.",
            1,
        )
    assert answered == expected_by_tool


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_defense_ranks", {"base": "Traditional"}),
        ("get_position_defense", {"stat": "REB"}),
        ("query_game_logs", {"player": "Cade Cunningham"}),
    ],
)
async def test_other_calls_that_need_the_list_are_the_failed_reads_error(call, tool, args):
    via = FixtureTransport({"/games/seasons": refused_503})

    result = await call(tool, args, via=via, **IN_OCTOBER)

    assert result.is_error
    assert text_of(result) == FAILURES["503"][1]
    assert [path for path, _ in seasons_sent(via)] == ["/games/seasons", "/games/seasons"]


async def test_one_failed_season_read_is_tried_again_before_the_answer(call):
    respond = refused_503
    via = offering(selection_api())
    listed = via.overrides["/games/seasons"]
    sent = []

    def once_failing(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return respond(request) if len(sent) == 1 else listed(request)

    via.overrides["/games/seasons"] = once_failing

    result = await call("get_slate", {"date": "2026-10-29"}, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert seasons_sent(via) == [
        ("/games/seasons", None),
        ("/games/seasons", None),
        ("/games/slate", "2026-27"),
        ("/games/matchup", "2026-27"),
        ("/games/matchup", "2026-27"),
    ]
    assert DEFAULT in text_of(result).splitlines()


@pytest.mark.parametrize("failure", list(FAILURES))
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_slate", {"date": "2026-10-29"}),
        ("get_matchup", {"game": "DET @ CHA", "date": "2026-10-29", "player": "Cade Cunningham"}),
    ],
)
async def test_a_known_season_list_answers_a_failed_read_and_is_not_held_as_a_fresh_one(
    call, tool, args, failure
):
    now = [OCTOBER_NOW.timestamp()]
    clock = lambda: now[0]  # noqa: E731
    cache = SharedCache(clock=clock)
    via = offering(selection_api())
    listed = via.overrides["/games/seasons"]

    async def ask():
        start = len(via.requests)
        result = await call(tool, args, via=via, cache=cache, clock=clock, today=OCTOBER)
        assert not result.is_error, text_of(result)
        return result, seasons_sent(via)[start:]

    first, _ = await ask()
    via.overrides["/games/seasons"] = FAILURES[failure][0]
    now[0] += 61  # past the list's hold and the answer's
    during, sent_during = await ask()
    via.overrides["/games/seasons"] = listed
    now[0] += 1
    _, sent_after = await ask()

    assert DEFAULT in text_of(first).splitlines()
    # The failed read is answered from the list read before it: still 2026-27, said in the text.
    assert sent_during[0] == ("/games/seasons", None)
    assert {season for path, season in sent_during if path != "/games/seasons"} == {"2026-27"}
    assert DEFAULT in text_of(during).splitlines()
    assert during.structured_content == first.structured_content
    # The known list was not held as a fresh read: the next call reads the list again.
    assert sent_after[:1] == [("/games/seasons", None)]


@pytest.mark.parametrize(
    ("tool", "args", "season"),
    [
        ("get_slate", {"date": "2026-10-29", "season": "2026-27"}, "2026-27"),
        ("get_matchup", {"game": "DET @ CHA", "date": "2026-10-29", "season": "2026-27"}, "2026-27"),
        ("query_game_logs", {"player": "Cade Cunningham", "season": "2025-26"}, "2025-26"),
        # A past date names its season by itself.
        ("query_game_logs", {"player": "Cade Cunningham", "date": "2026-04-10"}, "2025-26"),
    ],
)
async def test_a_call_whose_season_is_settled_is_answered_without_the_list(call, tool, args, season):
    via = selection_api() if tool != "query_game_logs" else logs_by_season()
    via.overrides["/games/seasons"] = refused_503

    result = await call(tool, args, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    asked = {sent for path, sent in seasons_sent(via) if path not in ("/games/seasons", "/players")}
    assert asked == {season}


async def test_a_season_list_over_an_hour_old_no_longer_answers_a_failed_read(call):
    now = [OCTOBER_NOW.timestamp()]
    clock = lambda: now[0]  # noqa: E731
    cache = SharedCache(clock=clock)
    via = offering(selection_api())
    await call("get_slate", {"date": "2026-10-29"}, via=via, cache=cache, clock=clock, today=OCTOBER)
    now[0] += 59
    await call("get_slate", {"date": "2026-10-30"}, via=via, cache=cache, clock=clock, today=OCTOBER)
    via.overrides["/games/seasons"] = refused_503
    now[0] += 3542  # an hour after the list was read; the held copy the second call used does not renew it

    result = await call("get_slate", {"date": "2026-10-29"}, via=via, cache=cache, clock=clock, today=OCTOBER)

    assert result.is_error
    assert text_of(result) == FAILURES["503"][1]


async def test_a_spot_with_no_season_list_is_the_failed_reads_error(call):
    via = FixtureTransport({"/games/seasons": refused_503})

    result = await call("get_spot", {"player": "Cade Cunningham"}, via=via, **IN_OCTOBER)

    assert result.is_error
    assert text_of(result) == FAILURES["503"][1]


async def test_a_spot_keeps_his_projected_minutes_when_nothing_else_is_read(call):
    via = FixtureTransport({"/games/seasons": refused_429, "/injuries": refused_429})

    result = await call("get_spot", {"player": "Scottie Barnes", "date": "2026-12-14"}, via=via, **IN_OCTOBER)

    assert not result.is_error, text_of(result)
    assert "CourtAI's minutes read, made 11:42 AM ET, is 35.0 min" in text_of(result)
