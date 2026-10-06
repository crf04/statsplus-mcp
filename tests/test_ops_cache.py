"""ops.cache: keys, TTLs (past held an hour, today briefly), and the reproduced ToolOutput."""

from __future__ import annotations

from statsplus_mcp.ops.cache import CacheSettings, SharedCache, eastern_today, normalize_key_text
from statsplus_mcp.results import ToolOutput


class FakeClock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_a_past_date_is_held_for_one_hour():
    clock = FakeClock()
    cache = SharedCache(CacheSettings(today_ttl_seconds=5.0), clock=clock)
    today = eastern_today(clock)
    past = "2020-01-01"
    assert past < today
    output = ToolOutput({"date": past}, ["..."])
    cache.set(("get_slate", past), output, date=past)
    clock.now += 3599.0  # well past today's TTL, within the hour
    assert cache.get(("get_slate", past)) is output
    clock.now += 1.0
    assert cache.get(("get_slate", past)) is None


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


# --- O2: date=None is resolved to a concrete key -------------------------------


def test_resolve_date_passes_through_a_concrete_date():
    cache = SharedCache(clock=FakeClock())
    assert cache.resolve_date("2020-01-01") == "2020-01-01"


def test_resolve_date_resolves_none_against_the_caches_own_clock():
    clock = FakeClock()
    cache = SharedCache(clock=clock)
    assert cache.resolve_date(None) == eastern_today(clock)


# --- O3: cheap cache-key text normalisation (case/whitespace only) -------------


def test_normalize_key_text_folds_case_and_whitespace_only():
    assert normalize_key_text("  DET   @  CHA ") == normalize_key_text("det @ cha")
    assert normalize_key_text(None) is None
    assert normalize_key_text("Pistons at Hornets") != normalize_key_text("DET @ CHA")


# --- O4: the cache caps entries and evicts least-recently-used -----------------


def test_a_cache_over_its_cap_evicts_the_least_recently_used_entry():
    clock = FakeClock()
    cache = SharedCache(CacheSettings(max_entries=2), clock=clock)
    a, b, c = ToolOutput({}, []), ToolOutput({}, []), ToolOutput({}, [])
    cache.set(("a",), a, date="2020-01-01")
    cache.set(("b",), b, date="2020-01-01")
    cache.get(("a",))  # touch a, so b becomes the least recently used
    cache.set(("c",), c, date="2020-01-01")  # pushes the cache over its cap of 2
    assert cache.get(("b",)) is None  # evicted
    assert cache.get(("a",)) is a
    assert cache.get(("c",)) is c


# --- O6: env configurability of defaults was untested ---------------------------


def test_cache_settings_from_env_reads_ttl_and_the_new_max_entries_var(monkeypatch):
    monkeypatch.setenv("STATSPLUS_CACHE_TODAY_TTL_SECONDS", "12")
    monkeypatch.setenv("STATSPLUS_CACHE_MAX_ENTRIES", "7")
    settings = CacheSettings.from_env()
    assert settings.today_ttl_seconds == 12.0
    assert settings.max_entries == 7


def test_cache_settings_from_env_falls_back_to_defaults_when_unset(monkeypatch):
    monkeypatch.delenv("STATSPLUS_CACHE_TODAY_TTL_SECONDS", raising=False)
    monkeypatch.delenv("STATSPLUS_CACHE_MAX_ENTRIES", raising=False)
    settings = CacheSettings.from_env()
    assert settings.today_ttl_seconds == 60.0
    assert settings.max_entries == 500
