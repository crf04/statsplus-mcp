"""The grant store: one row per signed-in viewer (crf04/statsplus-mcp#3).

A grant is the durable credential behind a viewer's MCP refresh token: their
Firebase uid, their encrypted Firebase refresh token, and a hash of the current
MCP refresh token. `GrantStore` is the narrow interface both implementations
satisfy, so the OAuth provider and its tests never depend on which one backs it.
`InMemoryGrantStore` is used by every test; `PostgresGrantStore` is the one
Railway runs, exercised against a live Postgres only where one is available.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

IDLE_EXPIRY = timedelta(days=30)


@dataclass(frozen=True)
class Grant:
    id: str
    uid: str
    client_id: str
    scopes: tuple[str, ...]
    resource: str | None
    encrypted_refresh_token: bytes
    refresh_token_hash: str
    created_at: datetime
    expires_at: datetime


class GrantNotFound(LookupError):
    """No grant matches the id or refresh-token hash given."""


class GrantStore(Protocol):
    async def create(
        self,
        *,
        uid: str,
        client_id: str,
        scopes: tuple[str, ...],
        resource: str | None,
        encrypted_refresh_token: bytes,
        refresh_token_hash: str,
        now: datetime,
    ) -> Grant:
        """Creates a new grant, idle-expiring `IDLE_EXPIRY` from `now`."""

    async def get(self, grant_id: str) -> Grant | None: ...

    async def get_by_refresh_hash(self, refresh_token_hash: str) -> Grant | None: ...

    async def rotate_refresh_token(
        self, grant_id: str, *, old_hash: str, new_hash: str, now: datetime
    ) -> Grant:
        """Replaces the grant's refresh-token hash and rolls `expires_at` forward from `now`,
        but only if the grant's *current* hash is still `old_hash` (compare-and-swap): two
        concurrent refreshes presenting the same MCP refresh token must not both succeed, since
        each would otherwise roll a different, mutually-exclusive new hash into place and one
        caller's freshly-minted refresh token would silently stop resolving.

        Raises `GrantNotFound` if the grant no longer exists or `old_hash` no longer matches.
        """

    async def update_encrypted_refresh_token(self, grant_id: str, encrypted_refresh_token: bytes) -> None:
        """Records a Firebase-rotated refresh token. No-op if the grant no longer exists."""

    async def delete(self, grant_id: str) -> None:
        """No-op if the grant does not exist."""


class InMemoryGrantStore:
    """A `GrantStore` for tests and single-process development."""

    def __init__(self) -> None:
        self._grants: dict[str, Grant] = {}
        self._lock = asyncio.Lock()

    async def create(
        self,
        *,
        uid: str,
        client_id: str,
        scopes: tuple[str, ...],
        resource: str | None,
        encrypted_refresh_token: bytes,
        refresh_token_hash: str,
        now: datetime,
    ) -> Grant:
        grant = Grant(
            id=str(uuid4()),
            uid=uid,
            client_id=client_id,
            scopes=scopes,
            resource=resource,
            encrypted_refresh_token=encrypted_refresh_token,
            refresh_token_hash=refresh_token_hash,
            created_at=now,
            expires_at=now + IDLE_EXPIRY,
        )
        async with self._lock:
            self._grants[grant.id] = grant
        return grant

    async def get(self, grant_id: str) -> Grant | None:
        return self._grants.get(grant_id)

    async def get_by_refresh_hash(self, refresh_token_hash: str) -> Grant | None:
        for grant in self._grants.values():
            if grant.refresh_token_hash == refresh_token_hash:
                return grant
        return None

    async def rotate_refresh_token(
        self, grant_id: str, *, old_hash: str, new_hash: str, now: datetime
    ) -> Grant:
        async with self._lock:
            grant = self._grants.get(grant_id)
            if grant is None or grant.refresh_token_hash != old_hash:
                raise GrantNotFound(grant_id)
            updated = replace(grant, refresh_token_hash=new_hash, expires_at=now + IDLE_EXPIRY)
            self._grants[grant_id] = updated
            return updated

    async def update_encrypted_refresh_token(self, grant_id: str, encrypted_refresh_token: bytes) -> None:
        async with self._lock:
            grant = self._grants.get(grant_id)
            if grant is not None:
                self._grants[grant_id] = replace(grant, encrypted_refresh_token=encrypted_refresh_token)

    async def delete(self, grant_id: str) -> None:
        async with self._lock:
            self._grants.pop(grant_id, None)


def utcnow() -> datetime:
    return datetime.now(UTC)
