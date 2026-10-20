from __future__ import annotations

import pytest

asyncpg = pytest.importorskip("asyncpg")

from remote.issued_token_store_behavior import check_issued_token_store_behavior  # noqa: E402
from statsplus_mcp.remote.postgres_grants import PostgresGrantStore  # noqa: E402
from statsplus_mcp.remote.postgres_issued_tokens import PostgresIssuedTokenStore  # noqa: E402


@pytest.mark.anyio
async def test_postgres_issued_token_store_behavior(postgres_dsn: str) -> None:
    pool = await asyncpg.create_pool(postgres_dsn)
    try:
        await check_issued_token_store_behavior(PostgresGrantStore(pool), PostgresIssuedTokenStore(pool))
    finally:
        await pool.close()


@pytest.mark.anyio
async def test_postgres_issued_token_store_never_stores_a_token_or_code_in_the_clear(
    postgres_dsn: str,
) -> None:
    import time

    from remote.issued_token_store_behavior import _access_token, _code, _grant_id

    pool = await asyncpg.create_pool(postgres_dsn)
    try:
        grants, store = PostgresGrantStore(pool), PostgresIssuedTokenStore(pool)
        grant_id = await _grant_id(grants)
        access_token = _access_token(grant_id, int(time.time()) + 3600)
        code = _code(grant_id, int(time.time()) + 600)
        await store.put_access_token(access_token)
        await store.put_code(code)

        rows = [
            str(dict(row))
            for table in ("access_tokens", "authorization_codes")
            for row in await pool.fetch(f"SELECT * FROM {table}")
        ]
        assert rows
        assert not any(access_token.token in row or code.code in row for row in rows)
    finally:
        await pool.close()
