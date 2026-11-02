"""The fan-out helper: results in order, or the first failure with the others cancelled (crf04/statsplus-mcp#201)."""

import asyncio

import pytest

from statsplus_mcp.fan_out import all_or_first_failure

pytestmark = pytest.mark.anyio


async def test_results_come_back_in_request_order():
    async def after(delay, value):
        await asyncio.sleep(delay)
        return value

    assert await all_or_first_failure([after(0.02, "a"), after(0.0, "b")]) == ["a", "b"]
    assert await all_or_first_failure([]) == []


async def test_a_failure_cancels_the_others_and_leaves_the_caller_uncancelled():
    finished = []

    async def refused():
        await asyncio.sleep(0.01)
        raise PermissionError("waitlisted")

    async def slow():
        await asyncio.sleep(0.05)
        finished.append("slow")

    with pytest.raises(PermissionError, match="waitlisted"):
        await all_or_first_failure([slow(), refused()])
    await asyncio.sleep(0.1)
    assert finished == []
    # asyncio.TaskGroup before Python 3.13 leaves this at 1, which anyio 4.16 takes for a cancellation.
    assert asyncio.current_task().cancelling() == 0
