"""The `GrantStore` Railway runs: `migrations/0001_grants.sql` over asyncpg.

Kept out of `grants.py` so importing the grant-store interface, or using
`InMemoryGrantStore`, never requires asyncpg or a database. Every test here
runs against a real local Postgres (`tests/remote/test_postgres_grants.py`
skips itself when one is not reachable) rather than a mock, since the whole
point of this module is the SQL.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

import asyncpg

from statsplus_mcp.remote.grants import IDLE_EXPIRY, Grant, GrantNotFound


class PostgresGrantStore:
    """A `GrantStore` (structurally) backed by `migrations/0001_grants.sql`."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> PostgresGrantStore:
        return cls(await asyncpg.create_pool(dsn))

    async def close(self) -> None:
        await self._pool.close()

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
        grant_id = uuid4()
        expires_at = now + IDLE_EXPIRY
        await self._pool.execute(
            """
            INSERT INTO grants
                (id, uid, client_id, scopes, resource, encrypted_refresh_token,
                 refresh_token_hash, created_at, expires_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            grant_id,
            uid,
            client_id,
            " ".join(scopes),
            resource,
            encrypted_refresh_token,
            refresh_token_hash,
            now,
            expires_at,
        )
        return Grant(
            id=str(grant_id),
            uid=uid,
            client_id=client_id,
            scopes=scopes,
            resource=resource,
            encrypted_refresh_token=encrypted_refresh_token,
            refresh_token_hash=refresh_token_hash,
            created_at=now,
            expires_at=expires_at,
        )

    async def get(self, grant_id: str) -> Grant | None:
        row = await self._pool.fetchrow("SELECT * FROM grants WHERE id = $1", UUID(grant_id))
        return _from_row(row) if row else None

    async def get_by_refresh_hash(self, refresh_token_hash: str) -> Grant | None:
        row = await self._pool.fetchrow(
            "SELECT * FROM grants WHERE refresh_token_hash = $1", refresh_token_hash
        )
        return _from_row(row) if row else None

    async def rotate_refresh_token(
        self, grant_id: str, *, old_hash: str, new_hash: str, now: datetime
    ) -> Grant:
        expires_at = now + IDLE_EXPIRY
        row = await self._pool.fetchrow(
            """
            UPDATE grants SET refresh_token_hash = $2, expires_at = $3
            WHERE id = $1 AND refresh_token_hash = $4
            RETURNING *
            """,
            UUID(grant_id),
            new_hash,
            expires_at,
            old_hash,
        )
        if row is None:
            raise GrantNotFound(grant_id)
        return _from_row(row)

    async def update_encrypted_refresh_token(self, grant_id: str, encrypted_refresh_token: bytes) -> None:
        await self._pool.execute(
            "UPDATE grants SET encrypted_refresh_token = $2 WHERE id = $1",
            UUID(grant_id),
            encrypted_refresh_token,
        )

    async def delete(self, grant_id: str) -> None:
        await self._pool.execute("DELETE FROM grants WHERE id = $1", UUID(grant_id))


def _from_row(row: asyncpg.Record) -> Grant:
    return Grant(
        id=str(row["id"]),
        uid=row["uid"],
        client_id=row["client_id"],
        scopes=tuple(row["scopes"].split()),
        resource=row["resource"],
        encrypted_refresh_token=bytes(row["encrypted_refresh_token"]),
        refresh_token_hash=row["refresh_token_hash"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )
