"""Seam 2 of the parallel contract: a per-caller ID-token source for `/api`.

`build_server` (`server.py`) builds one `StatsPlusAPI` from the owner's own
refresh token for the whole process. The remote server instead builds one of
these per grant, so each viewer's tool calls carry their own Firebase ID token.
`StatsPlusAPI.get` and the endpoint allowlist (`api.py`) are unchanged; this
only supplies a different `TokenProvider`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from statsplus_mcp.remote.crypto import decrypt_refresh_token, encrypt_refresh_token
from statsplus_mcp.remote.firebase import (
    FirebaseExchangeRefused,
    FirebaseExchangeUnavailable,
    exchange_refresh_token,
)
from statsplus_mcp.remote.grants import GrantStore

CACHE_SECONDS = 55 * 60


class RemoteAuthError(RuntimeError):
    """A grant's Firebase credential could not be exchanged for an ID token."""


class GrantRevoked(RemoteAuthError):
    """Firebase explicitly refused the grant's stored refresh token. The grant is deleted;
    the viewer must sign in again."""


@dataclass
class _Cached:
    token: str
    expires_at: float


class GrantTokenProvider:
    """`api.TokenProvider` for one grant. `invalidate` never deletes the grant itself:
    only `GrantRevoked` (a Firebase-confirmed rejection) does."""

    def __init__(
        self,
        grant_id: str,
        encrypted_refresh_token: bytes,
        *,
        api_key: str,
        encryption_key: bytes,
        grant_store: GrantStore,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        cache_seconds: int = CACHE_SECONDS,
    ) -> None:
        self._grant_id = grant_id
        self._encrypted_refresh_token = encrypted_refresh_token
        self._api_key = api_key
        self._encryption_key = encryption_key
        self._grant_store = grant_store
        self._client = client
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._cached: _Cached | None = None
        self._lock = asyncio.Lock()

    def invalidate(self, token: str) -> None:
        if self._cached and self._cached.token == token:
            self._cached = None

    async def token(self) -> str:
        async with self._lock:
            now = self._clock()
            if self._cached and now < self._cached.expires_at:
                return self._cached.token
            id_token, lifetime = await self._exchange()
            self._cached = _Cached(id_token, now + min(self._cache_seconds, max(lifetime - 60, 0)))
            return id_token

    async def _exchange(self) -> tuple[str, int]:
        refresh_token = decrypt_refresh_token(self._encrypted_refresh_token, self._encryption_key)
        try:
            result = await exchange_refresh_token(refresh_token, api_key=self._api_key, client=self._client)
        except FirebaseExchangeRefused as error:
            await self._grant_store.delete(self._grant_id)
            raise GrantRevoked(
                "StatsPlus sign-in was revoked (the account was disabled, deleted, or signed out "
                "everywhere). Sign in again."
            ) from error
        except FirebaseExchangeUnavailable as error:
            raise RemoteAuthError(f"StatsPlus sign-in could not be refreshed right now: {error}") from error

        if result.refresh_token != refresh_token:
            self._encrypted_refresh_token = encrypt_refresh_token(result.refresh_token, self._encryption_key)
            await self._grant_store.update_encrypted_refresh_token(
                self._grant_id, self._encrypted_refresh_token
            )
        return result.id_token, result.expires_in
