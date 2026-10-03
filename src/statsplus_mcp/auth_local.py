"""The owner's token for local (stdio) use.

Exchanges the owner's Firebase refresh token for a Firebase ID token at Google's
Secure Token endpoint, caches it for about 55 minutes, and hands it to the /api
client as `Authorization: Bearer`. The exchange and the cache are shared with the
remote per-grant token (`statsplus_mcp.firebase_tokens`, crf04/statsplus-mcp#3);
this module keeps its own refresh-token storage (in memory, for the process
lifetime) and its own error text.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable

import httpx

from statsplus_mcp.firebase_tokens import (
    CACHE_SECONDS,
    SECURE_TOKEN_URL,
    ExchangeRefused,
    ExchangeUnavailable,
    TokenCache,
)
from statsplus_mcp.firebase_tokens import exchange_refresh_token as firebase_exchange_refresh_token

# SECURE_TOKEN_URL is re-exported: tests/test_auth_local.py imports it from here.
__all__ = ["SECURE_TOKEN_URL", "AuthError", "FirebaseTokenProvider"]


class AuthError(RuntimeError):
    """The owner token could not be obtained. The message never contains a secret."""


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
        self._cache = TokenCache(clock=clock, cache_seconds=cache_seconds)

    @classmethod
    def from_env(cls, *, client: httpx.AsyncClient | None = None) -> FirebaseTokenProvider:
        return cls(
            os.environ.get("STATSPLUS_FIREBASE_API_KEY", ""),
            os.environ.get("STATSPLUS_FIREBASE_REFRESH_TOKEN", ""),
            client=client,
        )

    def invalidate(self, token: str) -> None:
        """Drop `token` after the /api refused it, unless a newer token has already replaced it."""

        self._cache.invalidate(token)

    async def token(self) -> str:
        return await self._cache.get(self._exchange)

    async def _exchange(self) -> tuple[str, int]:
        try:
            result = await firebase_exchange_refresh_token(
                self._refresh_token, api_key=self._api_key, client=self._client
            )
        except ExchangeRefused as error:
            raise AuthError(
                f"Firebase token exchange was refused ({error.status_code} {error.error_code})."
            ) from error
        except ExchangeUnavailable as error:
            raise AuthError(str(error)) from error
        # Google may rotate the refresh token; keep the newest one for this process.
        self._refresh_token = result.refresh_token
        return result.id_token, result.expires_in
