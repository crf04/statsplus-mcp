"""The as-of footer (crf04/statsplus#107): every tool's answer ends with the data it was read from.

Fixture-driven: `FixtureTransport(provenance=...)` serves the backend's `provenance` block from
tests/fixtures/provenance-<scenario>.json, and each test asserts the exact footer text. "Now" is
fixture_api.NOW (2026-09-24 12:00 US Eastern).
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime

import httpx
import pytest

from fixture_api import NOW, FixtureTransport, full_slate, load, strip_opening, text_of
from parity import missing_from_text
from statsplus_mcp.ops.cache import CacheSettings, SharedCache

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
LOGS = {"player": "Cade Cunningham", "date": DATE}


def footer(result) -> list[str]:
    """The footer the card shows (`data_as_of`), checked to be exactly the text's last lines."""

    lines = (result.structured_content or {}).get("data_as_of", [])
    text_lines = text_of(result).splitlines()
    assert text_lines[len(text_lines) - len(lines) :] == lines
    return lines


async def logs(call, scenario: str | None):
    return await call("query_game_logs", LOGS, via=FixtureTransport(provenance=scenario))


async def test_game_logs_all_fresh_is_exactly_one_footer_line(call):
    result = await logs(call, "fresh")
    assert footer(result) == [
        "Data as of the 2026-09-23 game logs and Diets, and the 2026-09-22 play-type defense."
    ]


async def test_game_logs_name_a_stale_group_with_its_age(call):
    result = await logs(call, "stale")
    assert footer(result) == [
        "Data as of the 2026-09-23 Diets, the 2026-09-22 play-type defense, and the 2026-09-09 game logs.",
        "Stale: game logs (as of 9/9/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


async def test_game_logs_say_an_unavailable_stream_is_unavailable_never_stale(call):
    result = await logs(call, "unavailable")
    assert footer(result) == [
        "Data as of the 2026-09-23 Diets, and the 2026-09-22 play-type defense.",
        "Unavailable: game logs.",
    ]
    assert "stale" not in text_of(result).casefold()


async def test_game_logs_from_a_past_season_name_that_season(call):
    result = await logs(call, "past-season")
    assert footer(result) == [
        "Data as of the 2024-25 season's 2025-04-14 game logs, Diets and play-type defense.",
        "Stale: game logs, Diets and play-type defense (as of 4/14/2025). "
        "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


async def test_an_older_backend_without_a_block_gets_no_footer(call):
    with_block, without = await logs(call, "fresh"), await logs(call, None)
    assert "Data as of" not in text_of(without)
    assert "provenance" not in without.structured_content
    assert "data_as_of" not in without.structured_content
    named = (
        text_of(with_block)
        .replace("game logs, 2025-26,", "game logs, current season,")
        .replace("&season_filter=2025-26", "")
        .replace(
            "default line.\nLimit",
            "default line. The link names no season, so it opens on the web app's default season.\nLimit",
        )
    )
    assert named.splitlines()[:-1] == text_of(without).splitlines()


MATCHUP_FRESH = (
    "Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the "
    "2026-09-22 play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: "
    "schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries retrieved 1 hour ago."
)
GAME_MATCHUPS = [
    {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"},
    {"game": "DET @ CHA", "date": DATE},
]
UNSCHEDULED = [
    {"player": "Cade Cunningham", "opponent": "Charlotte"},
    {"team": "Pistons", "opponent": "Hornets"},
]


@pytest.mark.parametrize("arguments", GAME_MATCHUPS)
async def test_matchup_all_fresh_is_exactly_one_footer_line(call, arguments):
    result = await call("get_matchup", arguments, via=FixtureTransport(provenance="fresh"))
    assert footer(result) == [MATCHUP_FRESH]


@pytest.mark.parametrize("arguments", GAME_MATCHUPS + UNSCHEDULED)
async def test_matchup_names_stale_diets_with_their_age(call, arguments):
    result = await call("get_matchup", arguments, via=FixtureTransport(provenance="stale"))
    assert footer(result)[1:] == [
        "Stale: Diets (as of 9/15/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
    ]


@pytest.mark.parametrize("arguments", GAME_MATCHUPS)
async def test_matchup_says_unavailable_streams_and_sources_are_unavailable(call, arguments):
    result = await call("get_matchup", arguments, via=FixtureTransport(provenance="unavailable"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, Diets and assist-location defense, and the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: "
        "schedule retrieved 4 hours ago, player pool retrieved 2 hours ago.",
        "Unavailable: team defense, injuries.",
    ]
    assert "stale" not in "\n".join(footer(result)).casefold()


@pytest.mark.parametrize("arguments", UNSCHEDULED)
async def test_unscheduled_matchup_footer_has_no_sources(call, arguments):
    result = await call("get_matchup", arguments, via=FixtureTransport(provenance="fresh"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the "
        "2026-09-22 play-type defense, shot-zone defense and shot-type defense."
    ]


async def test_the_matchups_older_stream_keyed_provenance_alone_is_no_block(call):
    # The Unscheduled fixture's own `provenance: {}` (stream-keyed entries only) predates the block.
    result = await call("get_matchup", UNSCHEDULED[0])
    assert "Data as of the" not in text_of(result)
    assert "data_as_of" not in result.structured_content


@pytest.mark.parametrize("arguments", GAME_MATCHUPS)
async def test_structured_content_carries_the_matchups_block_exactly_as_received(call, arguments):
    result = await call("get_matchup", arguments, via=FixtureTransport(provenance="fresh"))
    sent = load("provenance-fresh.json")["matchup"]
    assert "player_per36" in sent  # the Matchup's older stream-keyed entry rides in the same object
    assert result.structured_content["provenance"] == sent


async def test_two_windows_of_one_name_in_different_states_are_named_by_window(call):
    result = await call("get_matchup", GAME_MATCHUPS[0], via=FixtureTransport(provenance="window"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, Diets, Season team defense and assist-location defense, the "
        "2026-09-22 play-type defense, shot-zone defense and shot-type defense, and the 2026-09-20 Last 15 "
        "team defense. Sources outside Publications: schedule retrieved 4 hours ago, player pool retrieved "
        "2 hours ago, injuries retrieved 1 hour ago.",
        "Stale: Last 15 team defense (as of 9/20/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


SLATE_ONLY_FRESH = "Data as of: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries retrieved 1 hour ago."


@pytest.mark.parametrize(
    ("arguments", "slate"),
    [
        ({"game": "ZZZ @ YYY", "date": DATE}, None),
        ({"game": "CHA @ DET", "date": "2026-10-28"}, {"slate_date": "2026-10-28", "games": []}),
    ],
    ids=["unmatched-game", "empty-slate"],
)
async def test_a_matchup_answer_from_the_slate_alone_carries_the_slates_block(call, arguments, slate):
    overrides = {"/games/slate": lambda request: httpx.Response(200, json=slate)} if slate else None
    result = await call("get_matchup", arguments, via=FixtureTransport(overrides, provenance="fresh"))
    assert footer(result) == [SLATE_ONLY_FRESH]
    assert result.structured_content["provenance"] == load("provenance-fresh.json")["slate"]


async def test_a_source_the_mcp_does_not_know_is_named_from_its_key(call):
    body = {
        **load("slate-2026-04-10.json"),
        "provenance": {
            "generation": [],
            "sources": {"lineup_feed": {"status": "stale", "retrieved_at": "2026-09-24T10:00:00+00:00"}},
        },
    }
    transport = FixtureTransport({"/games/slate": lambda request: httpx.Response(200, json=body)})
    result = await call("get_matchup", {"game": "ZZZ @ YYY", "date": DATE}, via=transport)
    assert footer(result) == [
        "Stale: lineup feed (retrieved 6 hours ago). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
    ]


# The Slate's own sources (schedule, player pool, injuries) and its games' Matchups agree when fresh.
SLATE_FRESH = (
    "Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the "
    "2026-09-22 play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: "
    "schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries retrieved 1 hour ago."
)


@pytest.mark.parametrize("tool", ["get_slate", "get_targets"])
async def test_slate_and_targets_all_fresh_is_exactly_one_footer_line(call, tool):
    # The Slate route reads no Publication; the Slate's drivers come from each game's Matchup.
    result = await call(tool, {"date": DATE}, via=FixtureTransport(provenance="fresh"))
    assert footer(result) == [SLATE_FRESH]


@pytest.mark.parametrize("tool", ["get_slate", "get_targets"])
async def test_slate_and_targets_name_stale_diets_with_their_age(call, tool):
    result = await call(tool, {"date": DATE}, via=FixtureTransport(provenance="stale"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, team defense and assist-location defense, the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense, and the 2026-09-15 Diets. Sources "
        "outside Publications: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries "
        "retrieved 1 hour ago.",
        "Stale: Diets (as of 9/15/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


@pytest.mark.parametrize("tool", ["get_slate", "get_targets"])
async def test_slate_and_targets_say_unavailable_team_defense_and_matchup_injuries(call, tool):
    # The Slate's own injury read is fresh; its games' Matchups read none, and the least fresh wins.
    result = await call(tool, {"date": DATE}, via=FixtureTransport(provenance="unavailable"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, Diets and assist-location defense, and the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: "
        "schedule retrieved 4 hours ago, player pool retrieved 2 hours ago.",
        "Unavailable: team defense, injuries.",
    ]
    assert "stale" not in "\n".join(footer(result)).casefold()


BACKTEST = {
    "opponent": "OKC",
    "qualifiers": [
        {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
    ],
}


async def test_a_backtest_ends_with_the_previews_footer_and_carries_its_block(call):
    result = await call("backtest_draft_target", BACKTEST, via=FixtureTransport(provenance="stale"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, team defense and assist-location defense, the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense, and the 2026-09-15 Diets. Sources "
        "outside Publications: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries "
        "retrieved 1 hour ago.",
        "Stale: Diets (as of 9/15/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]
    assert result.structured_content["provenance"] == load("provenance-stale.json")["targets"]


async def test_a_backtest_from_an_older_backend_gets_no_footer(call):
    result = await call("backtest_draft_target", BACKTEST, via=FixtureTransport())
    assert "Data as of" not in text_of(result)
    assert "data_as_of" not in result.structured_content


async def test_the_slate_carries_its_own_block_and_ties_each_game_to_its_matchups_reads(call):
    result = await call("get_slate", {"date": DATE}, via=FixtureTransport(provenance="unavailable"))
    sent = load("provenance-unavailable.json")
    data = result.structured_content
    assert data["provenance"] == sent["slate"]
    assert data["matchup_generation"] == sent["matchup"]["generation"]
    every = list(range(len(sent["matchup"]["generation"])))
    assert [g["matchup_provenance"] for g in data["games"]] == [
        {"generation": every, "sources": sent["matchup"]["sources"]},
        {"generation": every, "sources": sent["matchup"]["sources"]},
    ]


# A full Slate as the QA backend served it (fixture_api.full_slate): its footer.
FULL_SLATE_FOOTER = [
    "Data as of the 2026-09-09 play-type Diets, shot-zone Diets and shot-type Diets, the 2026-09-06 "
    "shot-zone defense, the 2026-08-24 play-type defense and shot-type defense, and the 2026-08-21 game "
    "logs, per-36 rates, team defense and assist-location defense.",
    "Stale: game logs, per-36 rates, team defense and assist-location defense (as of 8/21/2026), play-type "
    "Diets, shot-zone Diets and shot-type Diets (as of 9/9/2026), play-type defense and shot-type defense "
    "(as of 8/24/2026), shot-zone defense (as of 9/6/2026), schedule (retrieved 15 days ago). "
    "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    "Unavailable: assist-location Diets, injuries, player pool.",
]


async def test_a_full_slate_answers_an_apps_client_within_the_result_cap(call):
    from statsplus_mcp.results import MAX_RESULT_CHARS

    sent = load("provenance-qa-full-slate.json")
    assert len(json.dumps(sent["matchup"])) > 22_000  # each game's Matchup block, as the backend sent it
    result = await call("get_slate", {"date": DATE}, via=full_slate())
    assert not result.is_error
    data = result.structured_content
    assert len(data["games"]) == 15
    assert len(text_of(result)) + len(json.dumps(data)) < MAX_RESULT_CHARS
    assert footer(result) == FULL_SLATE_FOOTER


def aged(block: dict, seconds: int) -> dict:
    """A copy of a Matchup block read `seconds` later: every reported age that much greater."""

    copy = deepcopy(block)
    for read in copy["generation"]:
        if read["age_seconds"] is not None:
            read["age_seconds"] += seconds
    return copy


async def test_a_full_slate_read_across_fifteen_seconds_lists_each_publication_once(call):
    # A slower backend: the 15 Matchups read the same Publications one second apart, so only
    # `age_seconds` differs between their blocks. The QA block reads 15 Publications.
    from statsplus_mcp.results import MAX_RESULT_CHARS

    sent = load("provenance-qa-full-slate.json")["matchup"]
    blocks = [aged(sent, seconds) for seconds in range(15)]
    result = await call("get_slate", {"date": DATE}, via=full_slate(matchup_blocks=blocks))
    assert not result.is_error, text_of(result)
    data = result.structured_content
    assert len(text_of(result)) + len(json.dumps(data)) < MAX_RESULT_CHARS
    assert len(data["matchup_generation"]) == 15
    # Each listed as the least fresh read of it: the last game's, 14 seconds older than the first's.
    assert data["matchup_generation"] == blocks[14]["generation"]
    assert [g["matchup_provenance"]["generation"] for g in data["games"]] == [list(range(15))] * 15
    assert footer(result) == FULL_SLATE_FOOTER


# The fresh scenario's Diets, read a second later, just past the backend's freshness rule.
STALE_A_SECOND_LATER = {
    "synergy_play_types": 111601,
    "exact_shot_zones": 111601,
    "grouped_shot_types": 111601,
    "player_assist_locations": 111601,
}


@pytest.mark.parametrize("stale_game", [0, 1], ids=["stale-first", "stale-last"])
async def test_a_publication_one_game_read_stale_is_stale_for_the_whole_slate(call, stale_game):
    fresh = load("provenance-fresh.json")["matchup"]
    stale = deepcopy(fresh)
    for read in stale["generation"]:
        if read["stream_key"] in STALE_A_SECOND_LATER:
            read["freshness"], read["age_seconds"] = "stale", STALE_A_SECOND_LATER[read["stream_key"]]
    blocks = [stale, fresh] if stale_game == 0 else [fresh, stale]
    result = await call(
        "get_slate", {"date": DATE}, via=full_slate(2, scenario="fresh", matchup_blocks=blocks)
    )
    data = result.structured_content
    assert data["matchup_generation"] == stale["generation"]
    assert footer(result) == [
        SLATE_FRESH,
        "Stale: Diets (as of 9/23/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


async def test_distinct_game_publications_remain_tied_to_the_right_game(call):
    # A correction between two games' Matchup reads: the second game read new Publications.
    first = load("provenance-fresh.json")["matchup"]
    second = deepcopy(first)
    for read in second["generation"]:
        read["publication_id"] = f"corrected-{read['publication_id']}"
    via = full_slate(2, scenario="fresh", matchup_blocks=[first, second])
    data = (await call("get_slate", {"date": DATE}, via=via)).structured_content
    entries = data["matchup_generation"]
    assert len(entries) == 28
    assert [
        [entries[i]["publication_id"] for i in g["matchup_provenance"]["generation"]] for g in data["games"]
    ] == [
        [read["publication_id"] for read in first["generation"]],
        [read["publication_id"] for read in second["generation"]],
    ]
    assert [entries[i] for i in data["games"][1]["matchup_provenance"]["generation"]] == second["generation"]


async def test_the_slate_carries_its_matchups_publication_reads_once_and_each_games_sources(call):
    sent = load("provenance-qa-full-slate.json")
    data = (await call("get_slate", {"date": DATE}, via=full_slate(3))).structured_content
    assert data["provenance"] == sent["slate"]
    # Every distinct Publication read behind the games' Matchups, each exactly as received, once.
    assert data["matchup_generation"] == sent["matchup"]["generation"]
    for game in data["games"]:
        reads = game["matchup_provenance"]
        assert [data["matchup_generation"][i] for i in reads["generation"]] == sent["matchup"]["generation"]
        assert reads["sources"] == sent["matchup"]["sources"]
        assert "provenance" not in game


async def test_a_slate_game_whose_matchup_failed_carries_no_block(call):
    failed = {
        "/games/matchup?game_id=0022501152": lambda request: httpx.Response(
            500, json={"error": {"code": "internal_error", "message": "boom"}}
        )
    }
    result = await call("get_slate", {"date": DATE}, via=FixtureTransport(failed, provenance="fresh"))
    sent = load("provenance-fresh.json")["matchup"]
    games = result.structured_content["games"]
    assert games[0]["matchup_provenance"]["sources"] == sent["sources"]
    assert "matchup_provenance" not in games[1]


async def test_a_stale_source_is_stated_with_its_own_retrieval_age(call):
    result = await call("get_slate", {"date": DATE}, via=FixtureTransport(provenance="stale-source"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the "
        "2026-09-22 play-type defense, shot-zone defense and shot-type defense. Sources outside "
        "Publications: schedule retrieved 4 hours ago, injuries retrieved 1 hour ago.",
        "Stale: player pool (retrieved 3 days ago). "
        "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


# One pool provider answered and another did not: the backend's pool freshness has no status, only a
# retrieval time. The MCP states that age and gives no verdict of its own (fresh, stale or unavailable).
MIXED_POOL = (
    "Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the "
    "2026-09-22 play-type defense, shot-zone defense and shot-type defense. Sources outside Publications: "
    "schedule retrieved 4 hours ago, player pool retrieved 2 hours ago (freshness not reported), injuries "
    "retrieved 1 hour ago."
)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [*(("get_matchup", arguments) for arguments in GAME_MATCHUPS), ("get_targets", {"date": DATE})],
)
async def test_a_source_with_a_retrieval_time_but_no_status_states_its_age_not_unavailable(
    call, tool, arguments
):
    result = await call(tool, arguments, via=FixtureTransport(provenance="mixed-pool"))
    assert footer(result) == [MIXED_POOL]


async def test_a_source_with_no_status_does_not_mask_another_reads_stale_verdict(call):
    # The Slate's own pool read is stale; its games' Matchups read the pool with no status.
    result = await call("get_slate", {"date": DATE}, via=FixtureTransport(provenance="mixed-pool"))
    assert footer(result) == [
        "Data as of the 2026-09-23 per-36 rates, Diets, team defense and assist-location defense, and the "
        "2026-09-22 play-type defense, shot-zone defense and shot-type defense. Sources outside "
        "Publications: schedule retrieved 4 hours ago, injuries retrieved 1 hour ago.",
        "Stale: player pool (retrieved 3 days ago). "
        "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


# --- the shared cache ---------------------------------------------------------


class Clock:
    """A settable clock, starting at fixture_api.NOW."""

    def __init__(self) -> None:
        self.now = NOW.timestamp()

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("tool", "arguments", "fresh_footer"),
    [("get_slate", {"date": DATE}, SLATE_FRESH), ("get_matchup", GAME_MATCHUPS[0], MATCHUP_FRESH)],
    ids=["get_slate", "get_matchup"],
)
async def test_a_cache_hit_renders_the_footer_stored_with_its_entry(call, tool, arguments, fresh_footer):
    transport = FixtureTransport(provenance="fresh")
    cache = SharedCache(clock=Clock())
    first = await call(tool, arguments, via=transport, cache=cache)
    transport.provenance = "stale"  # the backend has moved on; the cached entry has not
    made = len(transport.requests)

    hit = await call(tool, arguments, via=transport, cache=cache)
    assert len(transport.requests) == made
    assert footer(hit) == [fresh_footer]
    assert footer(hit) == footer(first)
    assert hit.structured_content["provenance"] == load("provenance-fresh.json")[tool.removeprefix("get_")]

    uncached = await call(tool, arguments, via=transport)
    assert footer(uncached)[1] == (
        "Stale: Diets (as of 9/15/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
    )


async def test_a_past_date_entry_is_refetched_after_its_one_hour_lifetime(call):
    transport = FixtureTransport(provenance="fresh")
    clock = Clock()
    cache = SharedCache(CacheSettings(today_ttl_seconds=60.0), clock=clock)
    await call("get_matchup", GAME_MATCHUPS[0], via=transport, cache=cache)
    transport.provenance = "stale"
    made = len(transport.requests)

    clock.now += 3599
    held = await call("get_matchup", GAME_MATCHUPS[0], via=transport, cache=cache)
    # The caller's access memo (minutes) has lapsed, so the hit costs the one account check and no data;
    # the seasons list, held a minute, is read again to key it on its default season (crf04/statsplus#348).
    assert [r.url.path for r in transport.requests[made:]] == ["/api/games/seasons", "/api/user/profile"]
    assert footer(held) == [MATCHUP_FRESH]

    clock.now += 1  # one hour after it was cached
    made = len(transport.requests)
    refetched = await call("get_matchup", GAME_MATCHUPS[0], via=transport, cache=cache)
    assert len(transport.requests) > made
    assert footer(refetched)[1] == (
        "Stale: Diets (as of 9/15/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
    )


async def test_todays_entry_still_lives_sixty_seconds(call):
    transport = FixtureTransport(provenance="fresh")
    clock = Clock()
    cache = SharedCache(CacheSettings(), clock=clock)
    today = {"date": "2026-09-24"}
    await call("get_slate", today, via=transport, cache=cache)
    transport.provenance = "stale"
    made = len(transport.requests)

    clock.now += 59
    held = await call("get_slate", today, via=transport, cache=cache)
    assert len(transport.requests) == made
    assert footer(held) == [SLATE_FRESH]

    clock.now += 1
    refetched = await call("get_slate", today, via=transport, cache=cache)
    assert len(transport.requests) > made
    assert footer(refetched) == STALE_FOOTERS["slate"]


# --- every tool -----------------------------------------------------------------

EVERY_CALL = [
    ("get_slate", {"date": DATE}),
    *(("get_matchup", arguments) for arguments in GAME_MATCHUPS + UNSCHEDULED),
    ("query_game_logs", LOGS),
    ("get_targets", {"date": DATE}),
]


@pytest.mark.parametrize("scenario", ["fresh", "stale", "unavailable"])
@pytest.mark.parametrize(("tool", "arguments"), EVERY_CALL)
async def test_every_tool_keeps_text_parity_and_ids_server_side_with_a_block(call, tool, arguments, scenario):
    result = await call(tool, arguments, via=FixtureTransport(provenance=scenario))
    assert footer(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []
    blob = text_of(result) + json.dumps(result.structured_content)
    assert "0022501151" not in blob and "game_id" not in blob
    assert "1630595" not in blob


STALE_DIETS = "Stale: Diets (as of 9/15/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>."
STALE_FOOTERS = {
    "slate": [
        "Data as of the 2026-09-23 per-36 rates, team defense and assist-location defense, the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense, and the 2026-09-15 Diets. Sources "
        "outside Publications: schedule retrieved 4 hours ago, player pool retrieved 2 hours ago, injuries "
        "retrieved 1 hour ago.",
        STALE_DIETS,
    ],
    "unscheduled": [
        "Data as of the 2026-09-23 per-36 rates, team defense and assist-location defense, the 2026-09-22 "
        "play-type defense, shot-zone defense and shot-type defense, and the 2026-09-15 Diets.",
        STALE_DIETS,
    ],
    "game logs": [
        "Data as of the 2026-09-23 Diets, the 2026-09-22 play-type defense, and the 2026-09-09 game logs.",
        "Stale: game logs (as of 9/9/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ],
}
# A game Matchup and Targets read the same sources as the Slate.
PLAIN_FOOTERS = [
    STALE_FOOTERS["slate"],
    *([STALE_FOOTERS["slate"]] * len(GAME_MATCHUPS)),
    *([STALE_FOOTERS["unscheduled"]] * len(UNSCHEDULED)),
    STALE_FOOTERS["game logs"],
    STALE_FOOTERS["slate"],
]


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"), [(*c, f) for c, f in zip(EVERY_CALL, PLAIN_FOOTERS, strict=True)]
)
async def test_a_client_without_apps_reads_the_same_footer(call, tool, arguments, expected):
    transport = FixtureTransport(provenance="stale")
    with_apps = await call(tool, arguments, via=transport)
    plain = await call(tool, arguments, via=transport, apps=False)
    assert plain.structured_content is None
    assert text_of(plain).splitlines()[-len(expected) :] == expected
    assert strip_opening(text_of(plain)) == strip_opening(text_of(with_apps))


async def test_parity_still_catches_a_footer_dropped_from_the_text(call):
    result = await call("query_game_logs", LOGS, via=FixtureTransport(provenance="stale"))
    dropped = "\n".join(text_of(result).splitlines()[:-1])
    assert any(
        m.startswith("$.data_as_of[1]=") for m in missing_from_text(result.structured_content, dropped)
    )


# --- what Claude is told ----------------------------------------------------------

STALENESS_RULE = (
    "Answers end with a 'Data as of' line. Close your answer with one italic line giving the age of only "
    "the stale or unavailable data groups the answer used (e.g. '*Play-type shares are 9 days old.*'); on a "
    "follow-up, say 'same data age as above' unless the ages changed. "
)


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_the_vocabulary_resource_explains_the_as_of_line(server_for, transport, sheet_filters):
    from mcp import Client

    async with Client(server_for(transport, sheet_filters=sheet_filters)) as client:
        resource = await client.read_resource("statsplus://vocabulary")
    text = resource.contents[0].text
    assert (
        "- **As of / stale**: every answer ends with the date of the data it was read from (its "
        "Publications' cutoff dates, US Eastern). **Stale** means CourtAI's own freshness rule says that "
        "data is older than it should be; the line gives its date. **Unavailable** means the data is missing, "
        "not old. Schedule, player pool and injuries are not Publications and are stated with their own "
        "retrieval age; **freshness not reported** after that age means CourtAI read the source then but gave "
        "it no fresh or stale verdict (e.g. one player-pool provider answered and another did not)."
    ) in text


async def test_a_past_season_backtest_footer_names_its_season(call):
    # 2026-10-05: 2026-27 is published and the default Backtest reads 2025-26's retained Publications.
    generation = load("provenance-fresh.json")["targets"]["generation"]
    body = {
        **load("targets-preview-okc.json"),
        "season": "2025-26",
        "season_reason": "default",
        "published_season": "2026-27",
        "today": None,
        "provenance": {"generation": generation, "sources": {}},
    }
    via = FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})
    october = datetime(2026, 10, 5, 16, 0, tzinfo=UTC).timestamp
    result = await call("backtest_draft_target", BACKTEST, via=via, clock=october)
    assert footer(result) == [
        "Data as of the 2025-26 season's 2026-09-23 per-36 rates, Diets, team defense and assist-location "
        "defense, and the 2025-26 season's 2026-09-22 play-type defense, shot-zone defense and shot-type defense."
    ]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("query_game_logs", LOGS),
        ("get_matchup", {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}),
        ("get_slate", {"date": DATE}),
    ],
)
async def test_hiding_data_age_drops_only_the_footer(call, tool, arguments):
    """STATSPLUS_HIDE_DATA_AGE (crf04/statsplus#143): neither the text nor the card states data age,
    and every other line, `Limit:` lines included, is unchanged."""

    via = FixtureTransport(provenance="stale")
    shown = await call(tool, arguments, via=via)
    hidden = await call(tool, arguments, via=FixtureTransport(provenance="stale"), hide_data_age=True)
    shown_footer = footer(shown)
    assert shown_footer[-1].startswith("Stale: ")
    assert text_of(hidden).splitlines() == text_of(shown).splitlines()[: -len(shown_footer)]
    assert "data_as_of" not in hidden.structured_content
    for word in ("Data as of", "Stale:", "days old"):
        assert word not in text_of(hidden)


async def test_hiding_data_age_drops_the_staleness_rule_and_the_glossary_entry(server_for, transport):
    from mcp import Client

    async with Client(server_for(transport, hide_data_age=True)) as client:
        told = client.instructions
        vocabulary = (await client.read_resource("statsplus://vocabulary")).contents[0].text
    assert STALENESS_RULE not in told
    assert "Data as of" not in told
    assert told.endswith("The statsplus://vocabulary resource has the glossary and filter table.")
    assert "As of / stale" not in vocabulary


async def test_the_hide_data_age_env_var_reaches_the_server(transport, monkeypatch):
    from mcp import Client

    from fixture_api import make_api
    from statsplus_mcp.server import build_server

    monkeypatch.setenv("STATSPLUS_HIDE_DATA_AGE", "1")
    async with Client(build_server(lambda: make_api(transport), sheet_filters=False)) as client:
        assert STALENESS_RULE not in client.instructions


async def test_hiding_data_age_also_drops_an_unavailable_line(call):
    hidden = await call(
        "query_game_logs", LOGS, via=FixtureTransport(provenance="unavailable"), hide_data_age=True
    )
    assert "Unavailable:" not in text_of(hidden)
    assert "data_as_of" not in hidden.structured_content
