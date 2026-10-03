from __future__ import annotations

import pytest

asyncpg = pytest.importorskip("asyncpg")

from remote.client_store_behavior import check_client_store_behavior  # noqa: E402
from statsplus_mcp.remote.postgres_clients import PostgresClientStore  # noqa: E402


@pytest.mark.anyio
async def test_postgres_client_store_behavior(postgres_dsn: str) -> None:
    store = await PostgresClientStore.connect(postgres_dsn)
    try:
        await check_client_store_behavior(store)
    finally:
        await store.close()
