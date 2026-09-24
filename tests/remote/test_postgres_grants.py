from __future__ import annotations

import pytest

asyncpg = pytest.importorskip("asyncpg")

from remote.grant_store_behavior import check_grant_store_behavior  # noqa: E402
from statsplus_mcp.remote.postgres_grants import PostgresGrantStore  # noqa: E402


@pytest.mark.anyio
async def test_postgres_grant_store_behavior(postgres_dsn: str) -> None:
    store = await PostgresGrantStore.connect(postgres_dsn)
    try:
        await check_grant_store_behavior(store)
    finally:
        await store.close()
