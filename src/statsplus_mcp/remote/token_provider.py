"""A per-grant `TokenProvider` for `/api` (crf04/statsplus-mcp#3).

`build_server` (`server.py`) builds one `StatsPlusAPI` from the owner's own
refresh token for the whole process. The remote server instead builds one of
these per grant, so each viewer's tool calls carry their own Firebase ID token.
`StatsPlusAPI.get` and the endpoint allowlist (`api.py`) are unchanged; this
only supplies a different `TokenProvider`.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

import httpx

from statsplus_mcp.firebase_tokens import CACHE_SECONDS, ExchangeRefused, ExchangeUnavailable, TokenCache
from statsplus_mcp.firebase_tokens import exchange_refresh_token as firebase_exchange_refresh_token
from statsplus_mcp.remote.crypto import decrypt_refresh_token, encrypt_refresh_token
from statsplus_mcp.remote.grants import GrantStore


class RemoteAuthError(RuntimeError):
    """A grant's Firebase credential could not be exchanged for an ID token."""


class GrantRevoked(RemoteAuthError):
    """Firebase explicitly refused the grant's stored refresh token. The grant is deleted;
    the viewer must sign in again."""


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
        on_revoked: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._grant_id = grant_id
        self._encrypted_refresh_token = encrypted_refresh_token
        self._api_key = api_key
        self._encryption_key = encryption_key
        self._grant_store = grant_store
        self._client = client
        self._on_revoked = on_revoked
        self._cache = TokenCache(clock=clock, cache_seconds=cache_seconds)

    def invalidate(self, token: str) -> None:
        self._cache.invalidate(token)

    def update_encrypted_refresh_token(self, encrypted_refresh_token: bytes) -> None:
        """Updates this provider's own copy of the grant's encrypted Firebase refresh token,
        without touching the grant store (the caller already persisted it there). Lets a
        Firebase exchange performed elsewhere (the OAuth `/token` refresh,
        `StatsPlusAuthProvider.exchange_refresh_token`) that rotated the refresh token keep a
        cached `GrantTokenProvider` (`remote/app.py`'s `api_cache`) in sync, so the next tool
        call for this grant decrypts the current token instead of the one it was built with."""

        self._encrypted_refresh_token = encrypted_refresh_token

    def warm(self, id_token: str, expires_in: int) -> None:
        """Seeds this grant's cache with an ID token a Firebase refresh already fetched
        elsewhere (the OAuth `/token` refresh exchange, `StatsPlusAuthProvider.exchange_refresh_token`),
        so the next tool call for this grant does not repeat that exchange."""

        self._cache.warm(id_token, expires_in)

    async def token(self) -> str:
        return await self._cache.get(self._exchange)

    async def _exchange(self) -> tuple[str, int]:
        refresh_token = decrypt_refresh_token(self._encrypted_refresh_token, self._encryption_key)
        try:
            result = await firebase_exchange_refresh_token(
                refresh_token, api_key=self._api_key, client=self._client
            )
        except ExchangeRefused as error:
            await self._grant_store.delete(self._grant_id)
            if self._on_revoked is not None:
                await self._on_revoked(self._grant_id)
            raise GrantRevoked(
                "StatsPlus sign-in was revoked (the account was disabled, deleted, or signed out "
                "everywhere). Sign in again."
            ) from error
        except ExchangeUnavailable as error:
            raise RemoteAuthError(f"StatsPlus sign-in could not be refreshed right now: {error}") from error

        if result.refresh_token != refresh_token:
            self._encrypted_refresh_token = encrypt_refresh_token(result.refresh_token, self._encryption_key)
            await self._grant_store.update_encrypted_refresh_token(
                self._grant_id, self._encrypted_refresh_token
            )
        return result.id_token, result.expires_in
