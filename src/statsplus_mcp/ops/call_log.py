"""One structured JSON log line per tool call, to stdout (Railway logs).

crf04/statsplus-mcp#4: the hashed uid, the tool and its arguments, latency,
backend calls made, response size, whether the cache was hit, and the outcome
(ok, error or limit). No raw uid, no third party, no durable storage.

Named `call_log` rather than `logging` so nothing in this package (or a reader
skimming its imports) confuses this module with the stdlib `logging` package
that `server.py` already uses for its own diagnostics.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

# A one-element list, not a bare int: contextvars copy the *variable* per asyncio
# task, but a mutable object it holds is shared, so the concurrent api.get() calls
# a single tool call fans out (get_slate's per-game Matchup fetches) all add to the
# same counter, while sibling tool calls each get their own list from `reset`.
_BACKEND_CALLS: ContextVar[list[int] | None] = ContextVar("statsplus_mcp_backend_calls", default=None)


def reset_backend_calls() -> None:
    """Start counting backend calls for one tool call. Call once per dispatch, before `work()` runs."""

    _BACKEND_CALLS.set([0])


def note_backend_call() -> None:
    """The one line `StatsPlusAPI.get` adds (Seam 3). A no-op when no tool call is in progress."""

    counter = _BACKEND_CALLS.get()
    if counter is not None:
        counter[0] += 1


def backend_calls() -> int:
    counter = _BACKEND_CALLS.get()
    return counter[0] if counter is not None else 0


def hash_uid(uid: str) -> str:
    """A stable, non-reversible stand-in for the uid. Never log `uid` itself."""

    return hashlib.sha256(uid.encode()).hexdigest()[:16]


def _default(value: Any) -> Any:
    if hasattr(value, "model_dump"):  # pydantic tool arguments (e.g. query_game_logs' `vs`)
        return value.model_dump()
    return str(value)


def _stdout(line: str) -> None:
    print(line, file=sys.stdout, flush=True)


def log_call(
    *,
    tool: str,
    uid: str,
    arguments: dict[str, Any],
    latency_ms: float,
    response_size: int,
    cache_hit: bool,
    outcome: str,
    sink: Callable[[str], None] | None = None,
) -> None:
    """Emit one well-formed JSON line. `sink` defaults to stdout; tests pass their own to capture it."""

    record = {
        "tool": tool,
        "uid": hash_uid(uid),
        "arguments": arguments,
        "latency_ms": round(latency_ms, 1),
        "backend_calls": backend_calls(),
        "response_size": response_size,
        "cache_hit": cache_hit,
        "outcome": outcome,
    }
    (sink or _stdout)(json.dumps(record, sort_keys=True, default=_default))
