"""A game past its tip with no final status reads as started, never scheduled or live (crf04/statsplus#646).

CourtAI's catalog refreshes daily, so its stored state stays "scheduled" after tip-off and after the buzzer, and
`/games/board` calls any game past its tip "live". The tools say the game has started and that CourtAI does not
know yet whether it is over.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from fixture_api import FixtureTransport, lines_of, load, text_of
from statsplus_mcp.ops.cache import CacheSettings, SharedCache

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
# DET @ CHA tips at 23:00 UTC (7:00 PM ET); BOS @ WAS's state comes from each test.
BEFORE_TIP = datetime(2026, 4, 10, 22, 59, 50, tzinfo=UTC).timestamp
AFTER_TIP = datetime(2026, 4, 10, 23, 0, 10, tzinfo=UTC).timestamp


def slate_with(second: dict[str, str]) -> FixtureTransport:
    slate = load("slate-2026-04-10.json")
    slate["games"][0]["status"] = {"state": "scheduled", "label": "7:00 PM ET"}
    slate["games"][1]["status"] = second
    return FixtureTransport({"/games/slate": lambda _request: httpx.Response(200, json=slate)})


def slate_games(result) -> str:
    return next(line for line in lines_of(result) if line.startswith(f"{DATE} Slate:"))


@pytest.mark.parametrize(
    ("second", "shown"),
    [
        ({"state": "final", "label": "Final"}, "BOS @ WAS (final"),
        ({"state": "postponed", "label": "PPD"}, "BOS @ WAS PPD (postponed"),
    ],
)
async def test_get_slate_calls_a_game_past_its_tip_started_and_leaves_final_and_postponed(
    call, second, shown
):
    before = await call("get_slate", {"date": DATE}, via=slate_with(second), clock=BEFORE_TIP)
    after = await call("get_slate", {"date": DATE}, via=slate_with(second), clock=AFTER_TIP)

    assert "DET @ CHA 7:00 PM ET (scheduled; injury report" in slate_games(before)
    assert "DET @ CHA 7:00 PM ET (started, not known if over; injury report" in slate_games(after)
    assert [g["state"] for g in after.structured_content["games"]] == [
        "started, not known if over",
        second["state"],
    ]
    assert shown in slate_games(before)
    assert shown in slate_games(after)


async def test_a_slate_cached_before_tip_is_not_served_after_it(call):
    now = [BEFORE_TIP()]
    cache = SharedCache(CacheSettings(today_ttl_seconds=600), clock=lambda: now[0])
    via = slate_with({"state": "final", "label": "Final"})

    before = await call("get_slate", {"date": DATE}, via=via, cache=cache, clock=lambda: now[0])
    now[0] = AFTER_TIP()
    after = await call("get_slate", {"date": DATE}, via=via, cache=cache, clock=lambda: now[0])

    assert "DET @ CHA 7:00 PM ET (scheduled;" in slate_games(before)
    assert "DET @ CHA 7:00 PM ET (started, not known if over;" in slate_games(after)


async def test_a_slate_after_every_tip_is_still_cached(call):
    now = [AFTER_TIP()]
    cache = SharedCache(CacheSettings(today_ttl_seconds=600), clock=lambda: now[0])
    via = slate_with({"state": "final", "label": "Final"})

    await call("get_slate", {"date": DATE}, via=via, cache=cache, clock=lambda: now[0])
    now[0] += 60
    await call("get_slate", {"date": DATE}, via=via, cache=cache, clock=lambda: now[0])

    assert [r.url.path for r in via.requests].count("/api/games/slate") == 1


async def test_get_matchup_heads_a_game_past_its_tip_started(call):
    arguments = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
    via = slate_with({"state": "final", "label": "Final"})

    before = await call("get_matchup", arguments, via=via, clock=BEFORE_TIP)
    after = await call("get_matchup", arguments, via=via, clock=AFTER_TIP)

    assert "DET @ CHA, 2026-04-10 Slate (scheduled)." in lines_of(before)[0]
    assert "DET @ CHA, 2026-04-10 Slate (started, not known if over)." in lines_of(after)[0]
    assert after.structured_content["game"]["state"] == "started, not known if over"


async def test_a_matchup_cached_before_tip_is_not_served_after_it(call):
    arguments = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
    now = [BEFORE_TIP()]
    cache = SharedCache(CacheSettings(today_ttl_seconds=600), clock=lambda: now[0])
    via = slate_with({"state": "final", "label": "Final"})

    await call("get_matchup", arguments, via=via, cache=cache, clock=lambda: now[0])
    now[0] = AFTER_TIP()
    after = await call("get_matchup", arguments, via=via, cache=cache, clock=lambda: now[0])

    assert "DET @ CHA, 2026-04-10 Slate (started, not known if over)." in lines_of(after)[0]


async def test_a_board_read_before_a_tip_is_read_again_after_it(call):
    # Its later game tips at 02:00 UTC (10:00 PM ET); the backend then calls it live, with closing lines.
    body = load("board-2026-10-29-pts.json")
    now = [datetime(2026, 10, 30, 1, 59, 50, tzinfo=UTC).timestamp()]

    def respond(_request: httpx.Request) -> httpx.Response:
        body["games"][1]["status"] = (
            "scheduled" if now[0] < datetime(2026, 10, 30, 2, tzinfo=UTC).timestamp() else "live"
        )
        return httpx.Response(200, json=body)

    via = FixtureTransport({"/games/board": respond})
    cache = SharedCache(clock=lambda: now[0])
    arguments = {"date": "2026-10-29", "market": "PTS"}

    before = await call("get_board", arguments, via=via, cache=cache, clock=lambda: now[0])
    now[0] += 20
    after = await call("get_board", arguments, via=via, cache=cache, clock=lambda: now[0])

    assert "(10:00 PM ET)" in text_of(before)
    assert "(10:00 PM ET; started, not known if over, closing lines)" in text_of(after)


async def test_get_targets_names_a_game_past_its_tip_started(call):
    body = load("targets-resolve-2026-04-10.json")
    for item in body["targets"]:
        if item.get("game"):
            item["game"]["status"] = {"state": "scheduled", "label": "7:00 PM ET"}
    via = FixtureTransport({"/user/targets/resolve": lambda _request: httpx.Response(200, json=body)})

    before = await call("get_targets", {"date": DATE}, via=via, clock=BEFORE_TIP)
    after = await call("get_targets", {"date": DATE}, via=via, clock=AFTER_TIP)

    assert "(7:00 PM ET)" in text_of(before)
    assert "(7:00 PM ET, started, not known if over)" in text_of(after)


# The preview's today game, LAL @ OKC, tips at 00:30 UTC on 2026-04-11 (7:30 PM ET on 2026-04-10).
@pytest.mark.parametrize(
    ("clock", "shown"),
    [
        (datetime(2026, 4, 11, 0, 29, tzinfo=UTC).timestamp, "(scheduled, 7:30 PM ET)"),
        (datetime(2026, 4, 11, 0, 31, tzinfo=UTC).timestamp, "(started, not known if over, 7:30 PM ET)"),
    ],
)
async def test_backtest_draft_target_states_todays_game_against_its_tip(call, clock, shown):
    draft = {
        "opponent": "OKC",
        "qualifiers": [
            {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
        ],
    }
    result = await call("backtest_draft_target", draft, clock=clock)

    assert f"Today: OKC plays in LAL @ OKC {shown};" in text_of(result)
