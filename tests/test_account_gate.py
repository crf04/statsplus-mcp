"""`rate_limited` (429 + Retry-After) and `waitlisted` (403) backend answers become clear tool results
(crf04/statsplus-mcp#59, part of crf04/statsplus#157). Fan-out tools never return a partial answer when
any call in the fan-out is refused. The backend does not send these codes yet; the fixture API does."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, make_api, target_backtests
from statsplus_mcp.api import APIError

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
RATE_MESSAGE = "Too many requests. Try again in a few seconds."
WAIT_MESSAGE = "The beta is full right now. You're on the waitlist and we'll let you in soon."

RATE_TEXT = (
    "CourtAI rate limit reached: Too many requests. Try again in a few seconds. "
    "Retry in 7 seconds; this connector does not retry automatically."
)
WAIT_TEXT = (
    "Your CourtAI account is on the beta waitlist: The beta is full right now. "
    "You're on the waitlist and we'll let you in soon."
)


def rate_limited(retry_after: str | None = "7"):
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return lambda request: httpx.Response(
        429, headers=headers, json={"error": {"code": "rate_limited", "message": RATE_MESSAGE}}
    )


def waitlisted(_retry_after: str | None = None):
    return lambda request: httpx.Response(
        403, json={"error": {"code": "waitlisted", "message": WAIT_MESSAGE}}
    )


GATES = [
    pytest.param(rate_limited, RATE_TEXT, id="rate_limited"),
    pytest.param(waitlisted, WAIT_TEXT, id="waitlisted"),
]


async def test_the_api_client_keeps_the_retry_after_seconds():
    api = make_api(FixtureTransport({"/games/slate": rate_limited("12")}))
    with pytest.raises(APIError) as caught:
        await api.slate(DATE)
    assert (caught.value.status, caught.value.code, caught.value.retry_after) == (429, "rate_limited", 12)


@pytest.mark.parametrize("header", [None, "soon", "-3"])
async def test_a_missing_or_unreadable_retry_after_is_none(header):
    api = make_api(FixtureTransport({"/games/slate": rate_limited(header)}))
    with pytest.raises(APIError) as caught:
        await api.slate(DATE)
    assert caught.value.retry_after is None


async def test_a_rate_limit_without_a_retry_after_names_no_delay(call):
    result = await call(
        "get_slate", {"date": DATE}, via=FixtureTransport({"/games/slate": rate_limited(None)})
    )
    assert result.is_error
    assert result.content[0].text == (
        "CourtAI rate limit reached: Too many requests. Try again in a few seconds. "
        "This connector does not retry automatically."
    )


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_a_refused_slate_read_is_the_whole_result(call, gate, text):
    result = await call("get_slate", {"date": DATE}, via=FixtureTransport({"/games/slate": gate()}))
    assert result.is_error
    assert result.content[0].text == text


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_one_refused_matchup_in_the_slate_fan_out_is_the_whole_result(call, gate, text):
    """The Slate's other Matchups answered; one game's refusal must not leave a partial Slate that
    reads complete (previously a per-game APIError became a `limits` line)."""

    transport = FixtureTransport({"/games/matchup?game_id=0022501151": gate()})
    result = await call("get_slate", {"date": DATE}, via=transport)
    assert result.is_error
    assert result.content[0].text == text


async def test_other_per_game_matchup_errors_still_degrade_the_slate(call):
    transport = FixtureTransport(
        {
            "/games/matchup?game_id=0022501151": lambda r: httpx.Response(
                500, json={"error": {"code": "server_error", "message": "boom"}}
            )
        }
    )
    result = await call("get_slate", {"date": DATE}, via=transport)
    assert not result.is_error


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_a_refused_targets_resolve_is_the_whole_result(call, gate, text):
    result = await call(
        "get_targets", {"date": DATE}, via=FixtureTransport({"/user/targets/resolve": gate()})
    )
    assert result.is_error
    assert result.content[0].text == text


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_a_refused_batch_backtest_read_is_the_whole_result(call, gate, text):
    """Targets resolved fine; the batch read being refused must not fall back to blank Backtests."""

    result = await call(
        "get_targets", {"date": DATE}, via=FixtureTransport({"/user/targets/backtests": gate()})
    )
    assert result.is_error
    assert result.content[0].text == text


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_a_refused_single_backtest_read_is_the_whole_result(call, gate, text):
    """The batch answered but Target 8 is `uncached`; its single read is refused while Target 7's
    Backtest is in hand. No partial Targets answer."""

    transport = FixtureTransport(
        {
            "/user/targets/backtests": lambda r: httpx.Response(200, json=target_backtests()),
            "/user/targets/8/backtest": gate(),
        }
    )
    result = await call("get_targets", {"date": DATE}, via=transport)
    assert result.is_error
    assert result.content[0].text == text


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_the_single_call_tools_return_it_too(call, gate, text):
    result = await call(
        "get_matchup",
        {"game": "DET @ CHA", "date": DATE, "player": None},
        via=FixtureTransport({"/games/matchup": gate()}),
    )
    assert result.is_error
    assert result.content[0].text == text


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_a_refused_defender_roster_read_is_the_whole_result(call, gate, text):
    """The fixture's CHA Target has a defender Condition, so its opponent roster is read."""

    transport = FixtureTransport({"/teams/CHA/season-minutes": gate()})
    result = await call("get_targets", {"date": DATE}, via=transport)
    assert result.is_error
    assert result.content[0].text == text


@pytest.mark.parametrize(("gate", "text"), GATES)
async def test_a_refused_player_list_check_after_game_logs_is_the_whole_result(call, gate, text):
    """Game logs answered, then the name check on /players is refused: not a logs answer with a
    'could not be checked' caveat."""

    result = await call(
        "query_game_logs",
        {"player": "Cade Cunningham", "market": "PTS"},
        via=FixtureTransport({"/players": gate()}),
    )
    assert result.is_error
    assert result.content[0].text == text
