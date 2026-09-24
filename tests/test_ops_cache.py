"""ops.cache: keys, TTLs (past held indefinitely, today briefly), and the reproduced ToolOutput."""

from __future__ import annotations

from statsplus_mcp.ops.cache import CacheSettings, SharedCache, eastern_today
from statsplus_mcp.results import ToolOutput


class FakeClock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_a_past_date_is_held_indefinitely():
    clock = FakeClock()
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=clock)
    today = eastern_today(clock)
    past = "2020-01-01"
    assert past < today
    output = ToolOutput({"date": past}, ["..."])
    cache.set(("get_slate", past), output, date=past)
    clock.now += 10_000_000.0  # far past any TTL
    assert cache.get(("get_slate", past)) is output


def test_todays_date_expires_after_the_configured_ttl():
    clock = FakeClock()
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=clock)
    today = eastern_today(clock)
    output = ToolOutput({"date": today}, ["..."])
    cache.set(("get_slate", today), output, date=today)
    assert cache.get(("get_slate", today)) is output
    clock.now += 4.0
    assert cache.get(("get_slate", today)) is output
    clock.now += 2.0  # past the 5s TTL
    assert cache.get(("get_slate", today)) is None


def test_a_none_date_is_todays_default_and_gets_the_short_ttl():
    clock = FakeClock()
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=clock)
    output = ToolOutput({"date": "today"}, ["..."])
    cache.set(("get_slate", None), output, date=None)
    clock.now += 6.0
    assert cache.get(("get_slate", None)) is None


def test_an_expired_entry_is_evicted_not_just_hidden():
    clock = FakeClock()
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=clock)
    today = eastern_today(clock)
    cache.set(("get_slate", today), ToolOutput({}, []), date=today)
    clock.now += 10.0
    assert cache.get(("get_slate", today)) is None
    assert ("get_slate", today) not in cache._entries


def test_keys_carry_game_and_player_so_different_matchup_views_do_not_collide():
    clock = FakeClock()
    cache = SharedCache(clock=clock)
    today = eastern_today(clock)
    team_view = ToolOutput({"who": "team"}, [])
    player_view = ToolOutput({"who": "player"}, [])
    cache.set(("get_matchup", today, "DET @ CHA", None), team_view, date=today)
    cache.set(("get_matchup", today, "DET @ CHA", "Cade Cunningham"), player_view, date=today)
    assert cache.get(("get_matchup", today, "DET @ CHA", None)) is team_view
    assert cache.get(("get_matchup", today, "DET @ CHA", "Cade Cunningham")) is player_view
    assert cache.get(("get_matchup", today, "BOS @ WAS", None)) is None


def test_a_miss_returns_none():
    assert SharedCache().get(("get_slate", "2026-04-10")) is None
