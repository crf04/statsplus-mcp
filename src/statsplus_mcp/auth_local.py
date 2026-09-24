"""The owner's token for local (stdio) use.

Exchanges the owner's Firebase refresh token for a Firebase ID token at Google's
Secure Token endpoint, caches it for about 55 minutes, and hands it to the /api
client as `Authorization: Bearer`. Remote multi-user auth is crf04/statsplus-mcp#3.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

SECURE_TOKEN_URL = "https://securetoken.googleapis.com/v1/token"
CACHE_SECONDS = 55 * 60


class AuthError(RuntimeError):
    """The owner token could not be obtained. The message never contains a secret."""


@dataclass
class _Cached:
    token: str
    expires_at: float


class FirebaseTokenProvider:
    def __init__(
        self,
        api_key: str,
        refresh_token: str,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        cache_seconds: int = CACHE_SECONDS,
    ) -> None:
        if not api_key or not refresh_token:
            raise AuthError(
                "Set STATSPLUS_FIREBASE_API_KEY and STATSPLUS_FIREBASE_REFRESH_TOKEN to use the owner token."
            )
        self._api_key = api_key
        self._refresh_token = refresh_token
        self._client = client
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._cached: _Cached | None = None
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls, *, client: httpx.AsyncClient | None = None) -> FirebaseTokenProvider:
        return cls(
            os.environ.get("STATSPLUS_FIREBASE_API_KEY", ""),
            os.environ.get("STATSPLUS_FIREBASE_REFRESH_TOKEN", ""),
            client=client,
        )

    def invalidate(self, token: str) -> None:
        """Drop `token` after the /api refused it, unless a newer token has already replaced it."""

        if self._cached and self._cached.token == token:
            self._cached = None

    async def token(self) -> str:
        async with self._lock:
            now = self._clock()
            if self._cached and now < self._cached.expires_at:
                return self._cached.token
            token, lifetime = await self._exchange()
            self._cached = _Cached(token, now + min(self._cache_seconds, max(lifetime - 60, 0)))
            return token

    async def _exchange(self) -> tuple[str, int]:
        client = self._client or httpx.AsyncClient(timeout=15)
        try:
            response = await client.post(
                SECURE_TOKEN_URL,
                params={"key": self._api_key},
                data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as error:
            raise AuthError(f"Firebase token exchange failed: {type(error).__name__}") from error
        finally:
            if self._client is None:
                await client.aclose()
        if response.status_code != 200:
            code = _error_code(response)
            raise AuthError(f"Firebase token exchange was refused ({response.status_code} {code}).")
        try:
            body = response.json()
        except ValueError as error:
            raise AuthError("Firebase token exchange returned a response that is not JSON.") from error
        if not isinstance(body, dict):
            raise AuthError("Firebase token exchange returned an unexpected response.")
        token = body.get("id_token")
        if not token:
            raise AuthError("Firebase token exchange returned no id_token.")
        # Google may rotate the refresh token; keep the newest one for this process.
        self._refresh_token = body.get("refresh_token") or self._refresh_token
        try:
            lifetime = int(body.get("expires_in", 3600))
        except (TypeError, ValueError):
            lifetime = 3600
        return token, lifetime


def _error_code(response: httpx.Response) -> str:
    """Google's error message, never the body itself: a body that is not a JSON object is not echoed."""

    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):  # not JSON, or JSON that is not an object
        return "unreadable error"
    if isinstance(error, dict):
        return str(error.get("message", "unknown error"))
    return str(error or "unknown error")
