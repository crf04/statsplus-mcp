"""The `ClientStore` Railway runs: `migrations/0002_clients.sql` over asyncpg.

Kept out of `clients.py` so importing the client-store interface, or using
`InMemoryClientStore`, never requires asyncpg or a database, mirroring
`postgres_grants.py`. The whole RFC 7591 client-information response is stored
as one JSON document rather than modeled column by column: the SDK
(`OAuthClientInformationFull`) owns that shape, and a new field there should
not require a migration here.
"""

from __future__ import annotations

import asyncpg
from mcp.shared.auth import OAuthClientInformationFull


class PostgresClientStore:
    """A `ClientStore` (structurally) backed by `migrations/0002_clients.sql`."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> PostgresClientStore:
        return cls(await asyncpg.create_pool(dsn))

    async def close(self) -> None:
        await self._pool.close()

    async def get(self, client_id: str) -> OAuthClientInformationFull | None:
        row = await self._pool.fetchrow("SELECT data FROM oauth_clients WHERE client_id = $1", client_id)
        if row is None:
            return None
        return OAuthClientInformationFull.model_validate_json(row["data"])

    async def put(self, client_info: OAuthClientInformationFull) -> None:
        await self._pool.execute(
            """
            INSERT INTO oauth_clients (client_id, data)
            VALUES ($1, $2)
            ON CONFLICT (client_id) DO UPDATE SET data = EXCLUDED.data
            """,
            client_info.client_id,
            client_info.model_dump_json(),
        )
