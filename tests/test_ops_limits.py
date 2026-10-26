"""ops.limits: per-uid caps, their reset, `limit_reached` shape/text, and caller identity."""

from __future__ import annotations

import pytest

from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter, caller_uid, limit_reached_output
from statsplus_mcp.results import ToolOutput

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_allows_up_to_the_per_minute_cap_then_reaches_it():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=3, per_day=100), clock=clock)
    for _ in range(3):
        assert limiter.allow("u1").allowed
    decision = limiter.allow("u1")
    assert decision.allowed is False
    assert decision.window == "minute"
    assert decision.limit == 3
    assert decision.retry_after_seconds == 60


def test_the_per_minute_cap_resets_after_the_window_elapses():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=clock)
    assert limiter.allow("u1").allowed
    assert limiter.allow("u1").allowed is False
    clock.now += 60.0
    assert limiter.allow("u1").allowed is True


def test_the_daily_cap_is_independent_of_the_per_minute_cap():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=1000, per_day=2), clock=clock)
    assert limiter.allow("u1").allowed
    clock.now += 60.0  # the minute window resets; the day cap still applies
    assert limiter.allow("u1").allowed
    decision = limiter.allow("u1")
    assert decision.allowed is False
    assert decision.window == "day"
    assert decision.limit == 2


def test_the_daily_cap_resets_after_a_day_elapses():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=1000, per_day=1), clock=clock)
    assert limiter.allow("u1").allowed
    assert limiter.allow("u1").allowed is False
    clock.now += 86400.0
    assert limiter.allow("u1").allowed is True


def test_a_rejected_call_is_not_counted_against_the_cap():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=clock)
    assert limiter.allow("u1").allowed
    for _ in range(5):
        assert limiter.allow("u1").allowed is False
    clock.now += 60.0
    assert limiter.allow("u1").allowed is True  # still exactly one call recorded before the reset


def test_charge_day_counts_only_against_the_daily_cap_all_or_none():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=10), clock=clock)
    assert limiter.allow("u1").allowed
    assert limiter.charge_day("u1", 8).allowed  # past the per-minute cap of 1: it is not charged
    assert limiter.allow("u1").allowed is False  # the minute holds only the one allow()
    refused = limiter.charge_day("u1", 2)  # 9 used, 1 left: a charge of 2 is refused whole
    assert (refused.allowed, refused.window, refused.limit, refused.retry_after_seconds) == (
        False,
        "day",
        10,
        86400,
    )
    clock.now += 60.0
    assert limiter.allow("u1").allowed  # the refused charge recorded nothing: 10 of 10 now
    assert limiter.allow("u2").allowed
    clock.now += 60.0
    assert limiter.allow("u1").window == "day"
    clock.now += 86400.0
    assert limiter.charge_day("u1", 10).allowed  # a new day


def test_callers_are_tracked_independently():
    clock = FakeClock()
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=clock)
    assert limiter.allow("u1").allowed
    assert limiter.allow("u1").allowed is False
    assert limiter.allow("u2").allowed is True  # a different uid has its own bucket


def test_limit_reached_output_is_data_not_an_error_and_the_text_states_the_window_and_wait():
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=FakeClock())
    limiter.allow("u1")
    decision = limiter.allow("u1")
    output = limit_reached_output(decision)
    assert isinstance(output, ToolOutput)
    assert output.error is False  # a limited call is a normal result, never a transport error
    assert output.data == {
        "limit_reached": {"window": "minute", "limit": 1, "retry_after_seconds": 60},
    }
    assert "minute limit reached" in output.text
    assert "1 calls per minute" in output.text
    assert "60s" in output.text


# --- caller identity ----------------------------------------------------------


def test_caller_uid_is_owner_with_no_access_token_in_context():
    # No ASGI auth middleware has run (stdio, or a test with no context set): get_access_token() is None.
    assert caller_uid() == "owner"


async def test_caller_uid_reads_the_uid_off_a_simulated_authenticated_caller():
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    class FakeAccessToken(AccessToken):
        """Stands in for crf04/statsplus-mcp#3's provider-issued AccessToken subclass, which carries `uid`."""

        uid: str

    token = FakeAccessToken(token="t", client_id="c", scopes=[], uid="firebase-uid-123")
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        assert caller_uid() == "firebase-uid-123"
    finally:
        auth_context_var.reset(reset)
    assert caller_uid() == "owner"  # the context is restored afterwards


# --- O6: env configurability of defaults was untested ---------------------------


def test_limiter_settings_from_env_reads_per_minute_and_per_day(monkeypatch):
    monkeypatch.setenv("STATSPLUS_LIMIT_PER_MINUTE", "5")
    monkeypatch.setenv("STATSPLUS_LIMIT_PER_DAY", "50")
    settings = LimiterSettings.from_env()
    assert settings.per_minute == 5
    assert settings.per_day == 50


def test_limiter_settings_from_env_falls_back_to_defaults_when_unset(monkeypatch):
    monkeypatch.delenv("STATSPLUS_LIMIT_PER_MINUTE", raising=False)
    monkeypatch.delenv("STATSPLUS_LIMIT_PER_DAY", raising=False)
    settings = LimiterSettings.from_env()
    assert settings.per_minute == 20
    assert settings.per_day == 300
