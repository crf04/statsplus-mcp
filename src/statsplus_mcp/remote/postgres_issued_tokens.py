"""The `IssuedTokenStore` Railway runs: `migrations/0003_issued_tokens.sql` over asyncpg.

Kept out of `issued_tokens.py` so importing the interface, or using
`InMemoryIssuedTokenStore`, never requires asyncpg or a database, mirroring
`postgres_grants.py`. The provider mints every token with `subject == uid` and
`claims == {"grant_id": ...}`, so a row stores `uid` and `grant_id` once and
rebuilds both from them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import asyncpg
from pydantic import AnyUrl

from statsplus_mcp.remote.crypto import hash_refresh_token
from statsplus_mcp.remote.grants import GrantNotFound
from statsplus_mcp.remote.oauth_models import StatsPlusAccessToken, StatsPlusAuthorizationCode


class PostgresIssuedTokenStore:
    """An `IssuedTokenStore` (structurally) backed by `migrations/0003_issued_tokens.sql`."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def put_access_token(self, access_token: StatsPlusAccessToken) -> None:
        grant_id = (access_token.claims or {})["grant_id"]
        try:
            await self._pool.execute(
                """
                INSERT INTO access_tokens (token_hash, grant_id, client_id, scopes, resource, uid, expires_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                hash_refresh_token(access_token.token),
                UUID(grant_id),
                access_token.client_id,
                " ".join(access_token.scopes),
                access_token.resource,
                access_token.uid,
                _timestamp(access_token.expires_at),
            )
        except asyncpg.ForeignKeyViolationError as error:
            raise GrantNotFound(grant_id) from error

    async def get_access_token(self, token: str, *, now: float) -> StatsPlusAccessToken | None:
        row = await self._pool.fetchrow(
            "SELECT * FROM access_tokens WHERE token_hash = $1 AND expires_at >= $2",
            hash_refresh_token(token),
            _timestamp(now),
        )
        if row is None:
            return None
        return StatsPlusAccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=int(row["expires_at"].timestamp()),
            resource=row["resource"],
            subject=row["uid"],
            claims={"grant_id": str(row["grant_id"])},
            uid=row["uid"],
        )

    async def delete_access_token(self, token: str) -> None:
        await self._pool.execute("DELETE FROM access_tokens WHERE token_hash = $1", hash_refresh_token(token))

    async def put_code(self, code: StatsPlusAuthorizationCode) -> None:
        try:
            await self._pool.execute(
                """
                INSERT INTO authorization_codes
                    (code_hash, grant_id, client_id, scopes, resource, uid, code_challenge,
                     redirect_uri, redirect_uri_provided_explicitly, encrypted_initial_refresh_token,
                     expires_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                """,
                hash_refresh_token(code.code),
                UUID(code.grant_id),
                code.client_id,
                " ".join(code.scopes),
                code.resource,
                code.subject,
                code.code_challenge,
                str(code.redirect_uri),
                code.redirect_uri_provided_explicitly,
                code.encrypted_initial_refresh_token,
                _timestamp(code.expires_at),
            )
        except asyncpg.ForeignKeyViolationError as error:
            raise GrantNotFound(code.grant_id) from error

    async def get_code(self, code: str, *, now: float) -> StatsPlusAuthorizationCode | None:
        row = await self._pool.fetchrow(
            "SELECT * FROM authorization_codes WHERE code_hash = $1 AND expires_at >= $2",
            hash_refresh_token(code),
            _timestamp(now),
        )
        return _code_from_row(code, row) if row else None

    async def take_code(self, code: str, *, now: float) -> StatsPlusAuthorizationCode | None:
        row = await self._pool.fetchrow(
            "DELETE FROM authorization_codes WHERE code_hash = $1 RETURNING *", hash_refresh_token(code)
        )
        if row is None or row["expires_at"] < _timestamp(now):
            return None
        return _code_from_row(code, row)

    async def purge_expired(self, *, now: float) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM access_tokens WHERE expires_at < $1", _timestamp(now))
            await conn.execute("DELETE FROM authorization_codes WHERE expires_at < $1", _timestamp(now))


def _timestamp(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _code_from_row(code: str, row: asyncpg.Record) -> StatsPlusAuthorizationCode:
    return StatsPlusAuthorizationCode(
        code=code,
        scopes=row["scopes"].split(),
        expires_at=row["expires_at"].timestamp(),
        client_id=row["client_id"],
        code_challenge=row["code_challenge"],
        redirect_uri=AnyUrl(row["redirect_uri"]),
        redirect_uri_provided_explicitly=row["redirect_uri_provided_explicitly"],
        resource=row["resource"],
        subject=row["uid"],
        grant_id=str(row["grant_id"]),
        encrypted_initial_refresh_token=bytes(row["encrypted_initial_refresh_token"]),
    )
