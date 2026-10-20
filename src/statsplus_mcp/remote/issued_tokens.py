"""The issued-token store: the access tokens and authorization codes the provider has
minted and not yet seen expire or be used (crf04/statsplus#272).

Before this store they lived in the provider's process memory, so every deploy
401'd every connected client. Each row belongs to a grant and goes with it.
Rows are keyed by `hash_refresh_token` of the token or code, never the value
itself. `IssuedTokenStore` is the narrow interface both implementations
satisfy, mirroring `grants.GrantStore`. `InMemoryIssuedTokenStore` is used by
every test; `PostgresIssuedTokenStore` is the one Railway runs.

`now` is POSIX seconds (`time.time()`), the clock the SDK checks both expiries
against.
"""

from __future__ import annotations

from typing import Protocol

from statsplus_mcp.remote.crypto import hash_refresh_token
from statsplus_mcp.remote.grants import GrantNotFound, GrantStore
from statsplus_mcp.remote.oauth_models import StatsPlusAccessToken, StatsPlusAuthorizationCode


class IssuedTokenStore(Protocol):
    async def put_access_token(self, access_token: StatsPlusAccessToken) -> None:
        """Stores the token under its `claims["grant_id"]`. Raises `GrantNotFound` if that
        grant does not exist."""

    async def get_access_token(self, token: str, *, now: float) -> StatsPlusAccessToken | None:
        """`None` if the token is unknown, expired, revoked or its grant is gone."""

    async def delete_access_token(self, token: str) -> None:
        """No-op if the token does not exist."""

    async def put_code(self, code: StatsPlusAuthorizationCode) -> None:
        """Raises `GrantNotFound` if the code's grant does not exist."""

    async def get_code(self, code: str, *, now: float) -> StatsPlusAuthorizationCode | None: ...

    async def take_code(self, code: str, *, now: float) -> StatsPlusAuthorizationCode | None:
        """Removes and returns the code. Of any number of concurrent calls for one code, across
        processes, at most one gets it."""

    async def purge_expired(self, *, now: float) -> None: ...


class InMemoryIssuedTokenStore:
    """An `IssuedTokenStore` for tests and single-process development. It reads its rows'
    grants through `grants`, so a deleted grant takes its tokens with it as Postgres's
    `ON DELETE CASCADE` does."""

    def __init__(self, grants: GrantStore) -> None:
        self._grants = grants
        self._access_tokens: dict[str, StatsPlusAccessToken] = {}
        self._codes: dict[str, StatsPlusAuthorizationCode] = {}

    async def put_access_token(self, access_token: StatsPlusAccessToken) -> None:
        grant_id = (access_token.claims or {})["grant_id"]
        if await self._grants.get(grant_id) is None:
            raise GrantNotFound(grant_id)
        self._access_tokens[hash_refresh_token(access_token.token)] = access_token

    async def get_access_token(self, token: str, *, now: float) -> StatsPlusAccessToken | None:
        access_token = self._access_tokens.get(hash_refresh_token(token))
        if access_token is None or access_token.expires_at is None or access_token.expires_at < now:
            return None
        if await self._grants.get((access_token.claims or {})["grant_id"]) is None:
            return None
        return access_token

    async def delete_access_token(self, token: str) -> None:
        self._access_tokens.pop(hash_refresh_token(token), None)

    async def put_code(self, code: StatsPlusAuthorizationCode) -> None:
        if await self._grants.get(code.grant_id) is None:
            raise GrantNotFound(code.grant_id)
        self._codes[hash_refresh_token(code.code)] = code

    async def get_code(self, code: str, *, now: float) -> StatsPlusAuthorizationCode | None:
        return await self._live_code(self._codes.get(hash_refresh_token(code)), now)

    async def take_code(self, code: str, *, now: float) -> StatsPlusAuthorizationCode | None:
        return await self._live_code(self._codes.pop(hash_refresh_token(code), None), now)

    async def _live_code(
        self, code: StatsPlusAuthorizationCode | None, now: float
    ) -> StatsPlusAuthorizationCode | None:
        if code is None or code.expires_at < now or await self._grants.get(code.grant_id) is None:
            return None
        return code

    async def purge_expired(self, *, now: float) -> None:
        for key, access_token in list(self._access_tokens.items()):
            if access_token.expires_at is None or access_token.expires_at < now:
                del self._access_tokens[key]
        for key, code in list(self._codes.items()):
            if code.expires_at < now:
                del self._codes[key]
