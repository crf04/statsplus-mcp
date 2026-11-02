"""Run requests side by side, where the first failure cancels the rest.

`asyncio.TaskGroup` does this, but before Python 3.13 it leaves its parent task's
`cancelling()` count raised after a child fails. anyio 4.16's cancel scopes (the MCP
server's) read that count as an outer cancellation and cancel the whole call
(crf04/statsplus-mcp#201), so the fan-outs use this instead.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterable
from typing import TypeVar

T = TypeVar("T")


async def all_or_first_failure(requests: Iterable[Awaitable[T]]) -> list[T]:
    """Each request's result, in order. If one fails, the others are cancelled and awaited, and that
    failure is raised as itself: a sibling's error while it was being cancelled never replaces it."""

    tasks = [asyncio.ensure_future(request) for request in requests]
    if not tasks:
        return []
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    # Failures that ended the wait come first (in request order if several finished together).
    for task in [t for t in tasks if t in done] + [t for t in tasks if t not in done]:
        if not task.cancelled() and (error := task.exception()) is not None:
            raise error
    return [task.result() for task in tasks]
