"""Firebase Secure Token refresh-exchange and the ID-token cache it feeds.

Shared by the owner's stdio token (`auth_local.py`) and each remote viewer's
per-grant token (`remote/token_provider.py`, crf04/statsplus-mcp#3): both
exchange a Firebase refresh token for an ID token at Google's Secure Token
endpoint and cache the result for about 55 minutes, under a lock so a burst of
calls does not race multiple exchanges. This module owns that HTTP call and
that cache; each caller keeps its own refresh-token storage (stdio holds it in
memory, remote holds it encrypted in the grant store) and its own error text,
since the two callers react differently to a refusal.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

SECURE_TOKEN_URL = "https://securetoken.googleapis.com/v1/token"
CACHE_SECONDS = 55 * 60


class ExchangeError(RuntimeError):
    """A Firebase refresh-token exchange failed. The message never contains a secret."""

    def __init__(
        self, message: str, *, status_code: int | None = None, error_code: str | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class ExchangeRefused(ExchangeError):
    """Google explicitly rejected the refresh token (HTTP 400): a disabled/deleted user
    or a revoked grant. The caller should treat this as a permanent `invalid_grant`."""


class ExchangeUnavailable(ExchangeError):
    """The exchange could not be completed: a network error, a non-400 failure, or an
    unreadable response. Transient, unlike `ExchangeRefused`."""


@dataclass(frozen=True)
class ExchangeResult:
    id_token: str
    refresh_token: str
    expires_in: int
    user_id: str | None = None


async def exchange_refresh_token(
    refresh_token: str, *, api_key: str, client: httpx.AsyncClient | None = None
) -> ExchangeResult:
    """Exchanges `refresh_token` at Google's Secure Token endpoint for a fresh ID token."""

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15)
    try:
        try:
            response = await http.post(
                SECURE_TOKEN_URL,
                params={"key": api_key},
                data={"grant_type": "refresh_token", "refresh_token": refresh_token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as error:
            raise ExchangeUnavailable(f"Firebase token exchange failed: {type(error).__name__}.") from error
    finally:
        if owns_client:
            await http.aclose()

    if response.status_code == 400:
        raise ExchangeRefused(
            f"Firebase token exchange was refused ({response.status_code} {_error_code(response)}).",
            status_code=response.status_code,
            error_code=_error_code(response),
        )
    if response.status_code >= 400:
        raise ExchangeUnavailable(f"Firebase token exchange returned {response.status_code}.")

    try:
        body = response.json()
    except ValueError as error:
        raise ExchangeUnavailable("Firebase token exchange returned a response that is not JSON.") from error
    if not isinstance(body, dict) or not body.get("id_token"):
        raise ExchangeUnavailable("Firebase token exchange returned an unexpected response.")
    try:
        expires_in = int(body.get("expires_in", 3600))
    except (TypeError, ValueError):
        expires_in = 3600
    return ExchangeResult(
        id_token=body["id_token"],
        # Google normally rotates the refresh token, but not every caller's fixture
        # includes one; keep the token that was presented rather than error.
        refresh_token=body.get("refresh_token") or refresh_token,
        expires_in=expires_in,
        user_id=body.get("user_id") or None,
    )


def _error_code(response: httpx.Response) -> str:
    """Google's error message, never the body itself: a body that is not a JSON object is not echoed."""

    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):  # not JSON, or JSON that is not an object
        return "unreadable error"
    if isinstance(error, dict):
        return str(error.get("message", "unknown error"))
    return str(error or "unknown error")


@dataclass
class _Cached:
    token: str
    expires_at: float


class TokenCache:
    """Caches whatever `fetch()` returns (an ID token and its lifetime in seconds) for
    `cache_seconds`, refreshing once the cache is stale. One `fetch()` runs at a time
    per cache: a burst of concurrent callers waits on the same exchange rather than
    each starting their own."""

    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic, cache_seconds: int = CACHE_SECONDS
    ) -> None:
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._cached: _Cached | None = None
        self._lock = asyncio.Lock()

    def invalidate(self, token: str) -> None:
        """Drop `token` if it is still the cached one; a newer token already cached is kept."""

        if self._cached and self._cached.token == token:
            self._cached = None

    def warm(self, token: str, lifetime: int) -> None:
        """Seeds the cache with a token already fetched elsewhere (e.g. a Firebase
        refresh performed during the OAuth `/token` refresh exchange), so the next
        `get()` does not repeat that exchange."""

        self._cached = _Cached(token, self._clock() + min(self._cache_seconds, max(lifetime - 60, 0)))

    async def get(self, fetch: Callable[[], Awaitable[tuple[str, int]]]) -> str:
        async with self._lock:
            now = self._clock()
            if self._cached and now < self._cached.expires_at:
                return self._cached.token
            token, lifetime = await fetch()
            self._cached = _Cached(token, now + min(self._cache_seconds, max(lifetime - 60, 0)))
            return token
