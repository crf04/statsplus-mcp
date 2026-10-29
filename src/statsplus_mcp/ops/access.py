"""Who may be served from the shared cache.

The shared Slate/Matchup cache holds results the backend only gives to a signed-in, non-waitlisted
account. MCP sign-in verifies the Firebase identity and nothing more, so a cache hit alone would
hand a waitlisted caller what the backend refuses them, and skip their backend rate limit too.
Before serving a hit, `server.py` asks this memo whether the caller's account was seen to pass the
backend's gates within the last few minutes; on a miss it makes one cheap gated backend call with
the caller's own token (`StatsPlusAPI.confirm_access`).

The memo is filled by any gated `/api` call that succeeded with the caller's token (the request
context carries the caller's standing, which `StatsPlusAPI` marks: `note_authorized`), so a caller
who just had a fresh answer is not asked again. A waitlisted or rate-limited answer is never
memoised. A waitlisted one forgets the uid the moment `StatsPlusAPI` receives it (`note_waitlisted`),
whatever the tool then does with the error: several tools answer around a failed read, so a check
after the tool runs would miss it. In process, like the cache: per replica.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from statsplus_mcp.envutil import env_float

if TYPE_CHECKING:
    from statsplus_mcp.api import APIError

DEFAULT_ACCESS_TTL_SECONDS = 300.0  # a change of the account's standing reaches the cache within this
MAX_UIDS = 10_000


@dataclass
class _Standing:
    """What the backend said of the caller's account during one request."""

    revoke: Callable[[], None]  # forgets the caller's uid in the memo
    authorized: bool = False  # a gated endpoint answered 2xx
    waitlisted: APIError | None = None  # the first waitlist refusal


# Shared by reference, as `call_log._BACKEND_CALLS` is: the fan-out's child tasks see the object their
# parent's context holds, so a mark set in any of them is seen by the request.
_STANDING: ContextVar[_Standing | None] = ContextVar("statsplus_mcp_standing", default=None)


def watch_account(revoke: Callable[[], None]) -> None:
    """Start a request with nothing heard of the caller's account; `revoke` forgets its uid. Called once
    per tool dispatch or web request."""

    _STANDING.set(_Standing(revoke))


def note_authorized() -> None:
    """A gated `/api` endpoint answered 2xx to the caller's token. A no-op outside a request."""

    if (standing := _STANDING.get()) is not None:
        standing.authorized = True


def note_waitlisted(error: APIError) -> None:
    """The backend refused the caller's token as waitlisted: forget the uid now. A no-op outside a request."""

    if (standing := _STANDING.get()) is not None:
        standing.waitlisted = standing.waitlisted or error
        standing.revoke()


def was_authorized() -> bool:
    """A gated endpoint let the caller in during this request and none refused them as waitlisted."""

    standing = _STANDING.get()
    return standing is not None and standing.authorized and standing.waitlisted is None


def waitlisted() -> APIError | None:
    """The backend's waitlist refusal, if any request in this one met it, wherever it was caught."""

    standing = _STANDING.get()
    return standing.waitlisted if standing is not None else None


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
