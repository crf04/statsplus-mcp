"""Who may be served from the shared cache.

The shared Slate/Matchup cache holds results the backend only gives to a signed-in, non-waitlisted
account. MCP sign-in verifies the Firebase identity and nothing more, so a cache hit alone would
hand a waitlisted caller what the backend refuses them, and skip their backend rate limit too.
Before serving a hit, `server.py` asks this memo whether the caller's account was seen to pass the
backend's gates within the last few minutes; on a miss it makes one cheap gated backend call with
the caller's own token (`StatsPlusAPI.confirm_access`).

The memo is filled by any gated `/api` call that succeeded with the caller's token (the request
context carries a mark that `StatsPlusAPI` sets, `note_authorized`), so a caller who just had a
fresh answer is not asked again. A waitlisted or rate-limited answer is never memoised, and a
waitlisted one forgets the uid. In process, like the cache: per replica.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar

from statsplus_mcp.envutil import env_float

DEFAULT_ACCESS_TTL_SECONDS = 300.0  # a change of the account's standing reaches the cache within this
MAX_UIDS = 10_000

# A one-element list for the same reason as `call_log._BACKEND_CALLS`: the fan-out's child tasks
# share the list their parent's context holds, so a mark set in any of them is seen by the dispatch.
_AUTHORIZED: ContextVar[list[bool] | None] = ContextVar("statsplus_mcp_authorized", default=None)


def reset_authorized() -> None:
    """Start a tool call with no gated backend success seen. Called once per dispatch."""

    _AUTHORIZED.set([False])


def note_authorized() -> None:
    """A gated `/api` endpoint answered 2xx to the caller's token. A no-op outside a tool call."""

    mark = _AUTHORIZED.get()
    if mark is not None:
        mark[0] = True


def was_authorized() -> bool:
    mark = _AUTHORIZED.get()
    return mark is not None and mark[0]


class AccessMemo:
    def __init__(self, ttl_seconds: float | None = None, *, clock: Callable[[], float] = time.time):
        self._ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else env_float("STATSPLUS_ACCESS_TTL_SECONDS", DEFAULT_ACCESS_TTL_SECONDS)
        )
        self._clock = clock
        self._expires: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def allowed(self, uid: str) -> bool:
        with self._lock:
            expires_at = self._expires.get(uid)
            if expires_at is None:
                return False
            if self._clock() >= expires_at:
                del self._expires[uid]
                return False
            return True

    def grant(self, uid: str) -> None:
        with self._lock:
            self._expires[uid] = self._clock() + self._ttl
            self._expires.move_to_end(uid)
            while len(self._expires) > MAX_UIDS:
                self._expires.popitem(last=False)

    def revoke(self, uid: str) -> None:
        with self._lock:
            self._expires.pop(uid, None)
