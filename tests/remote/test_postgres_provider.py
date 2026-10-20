"""`StatsPlusAuthProvider` over the Postgres stores Railway runs (crf04/statsplus#272).

A restart is a second provider built from new store objects on a new pool, so nothing
the first process held in memory can reach it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from mcp.server.auth.provider import TokenError

asyncpg = pytest.importorskip("asyncpg")

from remote.test_firebase import keypair  # noqa: E402, F401  (fixture)
from remote.test_provider import _build_provider, _issued_code, _signed_in  # noqa: E402
from statsplus_mcp.remote.crypto import decrypt_refresh_token, hash_refresh_token  # noqa: E402
from statsplus_mcp.remote.postgres_clients import PostgresClientStore  # noqa: E402
from statsplus_mcp.remote.postgres_grants import PostgresGrantStore  # noqa: E402
from statsplus_mcp.remote.postgres_issued_tokens import PostgresIssuedTokenStore  # noqa: E402
from statsplus_mcp.remote.provider import SCOPE, StatsPlusAuthProvider  # noqa: E402


class _InjectedFailure(ConnectionError):
    pass


class _FailingIssuedTokenStore(PostgresIssuedTokenStore):
    """Drops the connection on the next access-token INSERT once armed."""

    fail_next_put = False

    async def put_access_token(self, access_token) -> None:  # type: ignore[no-untyped-def]
        if self.fail_next_put:
            self.fail_next_put = False
            raise _InjectedFailure("connection lost during INSERT INTO access_tokens")
        await super().put_access_token(access_token)


@pytest.fixture
async def pools(postgres_dsn: str) -> AsyncIterator[list[asyncpg.Pool]]:
    opened: list[asyncpg.Pool] = []
    yield opened
    for pool in opened:
        await pool.close()


async def _process(
    keypair,  # noqa: F811
    postgres_dsn: str,
    pools: list[asyncpg.Pool],
    *,
    like: StatsPlusAuthProvider | None = None,
    issued_token_store: type[PostgresIssuedTokenStore] = PostgresIssuedTokenStore,
) -> StatsPlusAuthProvider:
    """A provider process with its own pool and stores. `like` shares its key and settings,
    as a redeploy of the same service does."""

    pool = await asyncpg.create_pool(postgres_dsn)
    pools.append(pool)
    base = like if like is not None else _build_provider(keypair)
    grants = PostgresGrantStore(pool)
    kwargs = {
        **base._kwargs,
        "grant_store": grants,
        "client_store": PostgresClientStore(pool),
        "issued_token_store": issued_token_store(pool),
    }
    p = StatsPlusAuthProvider(**kwargs)
    p._private_key = base._private_key
    p._kwargs = base._kwargs
    p._pool = pool
    return p


@pytest.mark.anyio
async def test_an_access_token_issued_before_a_restart_loads_after_it(keypair, postgres_dsn, pools) -> None:  # noqa: F811
    before = await _process(keypair, postgres_dsn, pools)
    client, tokens, loaded_refresh = await _signed_in(before)
    issued = await before.load_access_token(tokens.access_token)

    after = await _process(keypair, postgres_dsn, pools, like=before)

    loaded = await after.load_access_token(tokens.access_token)
    assert loaded == issued
    assert (loaded.client_id, loaded.scopes, loaded.resource, loaded.subject, loaded.claims) == (
        client.client_id,
        [SCOPE],
        "https://mcp.statsplus.test/mcp",
        "uid-1",
        {"grant_id": loaded_refresh.grant_id},
    )


@pytest.mark.anyio
async def test_a_code_issued_before_a_restart_exchanges_once_after_it(keypair, postgres_dsn, pools) -> None:  # noqa: F811
    before = await _process(keypair, postgres_dsn, pools)
    client, code = await _issued_code(before)

    after = await _process(keypair, postgres_dsn, pools, like=before)

    loaded = await after.load_authorization_code(client, code)
    assert loaded is not None
    tokens = await after.exchange_authorization_code(client, loaded)
    assert await after.load_access_token(tokens.access_token) is not None
    assert await after.load_refresh_token(client, tokens.refresh_token) is not None

    assert await after.load_authorization_code(client, code) is None
    with pytest.raises(TokenError) as second:
        await after.exchange_authorization_code(client, loaded)
    assert second.value.error == "invalid_grant"


@pytest.mark.anyio
async def test_revoking_the_grant_in_one_process_signs_out_tokens_from_another(
    keypair,  # noqa: F811
    postgres_dsn,
    pools,
) -> None:
    first = await _process(keypair, postgres_dsn, pools)
    client, tokens, _loaded_refresh = await _signed_in(first)
    second = await _process(keypair, postgres_dsn, pools, like=first)

    await second.revoke_token(await second.load_refresh_token(client, tokens.refresh_token))

    assert await first.load_access_token(tokens.access_token) is None
    assert await first.load_refresh_token(client, tokens.refresh_token) is None


@pytest.mark.anyio
async def test_revoking_one_access_token_in_one_process_leaves_the_grants_other_working(
    keypair,  # noqa: F811
    postgres_dsn,
    pools,
) -> None:
    first = await _process(keypair, postgres_dsn, pools)
    client, tokens, loaded_refresh = await _signed_in(first)
    refreshed = await first.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    second = await _process(keypair, postgres_dsn, pools, like=first)

    await second.revoke_token(await second.load_access_token(tokens.access_token))

    assert await first.load_access_token(tokens.access_token) is None
    assert await first.load_access_token(refreshed.access_token) is not None


@pytest.mark.anyio
async def test_the_initial_refresh_token_is_stored_encrypted_with_the_code(
    keypair,  # noqa: F811
    postgres_dsn,
    pools,
) -> None:
    provider = await _process(keypair, postgres_dsn, pools)
    client, code = await _issued_code(provider)
    stored = bytes(
        await provider._pool.fetchval(
            "SELECT encrypted_initial_refresh_token FROM authorization_codes WHERE code_hash = $1",
            hash_refresh_token(code),
        )
    )

    tokens = await provider.exchange_authorization_code(
        client, await provider.load_authorization_code(client, code)
    )

    assert tokens.refresh_token.encode() not in stored
    assert decrypt_refresh_token(stored, provider.encryption_key) == tokens.refresh_token


@pytest.mark.anyio
async def test_a_failed_access_token_write_on_refresh_leaves_the_refresh_token_usable(
    keypair,  # noqa: F811
    postgres_dsn,
    pools,
) -> None:
    provider = await _process(keypair, postgres_dsn, pools, issued_token_store=_FailingIssuedTokenStore)
    client, tokens, loaded_refresh = await _signed_in(provider)

    provider.issued_token_store.fail_next_put = True
    with pytest.raises(_InjectedFailure):
        await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])

    retry = await provider.load_refresh_token(client, tokens.refresh_token)
    assert retry is not None
    refreshed = await provider.exchange_refresh_token(client, retry, [SCOPE])
    assert await provider.load_access_token(refreshed.access_token) is not None


@pytest.mark.anyio
async def test_a_failed_access_token_write_on_code_exchange_leaves_the_code_usable(
    keypair,  # noqa: F811
    postgres_dsn,
    pools,
) -> None:
    provider = await _process(keypair, postgres_dsn, pools, issued_token_store=_FailingIssuedTokenStore)
    client, code = await _issued_code(provider)
    loaded = await provider.load_authorization_code(client, code)

    provider.issued_token_store.fail_next_put = True
    with pytest.raises(_InjectedFailure):
        await provider.exchange_authorization_code(client, loaded)

    retry = await provider.load_authorization_code(client, code)
    assert retry is not None
    tokens = await provider.exchange_authorization_code(client, retry)
    assert await provider.load_access_token(tokens.access_token) is not None


@pytest.mark.anyio
async def test_a_refresh_or_code_exchange_that_loses_leaves_no_access_token_behind(
    keypair,  # noqa: F811
    postgres_dsn,
    pools,
) -> None:
    provider = await _process(keypair, postgres_dsn, pools)
    client, tokens, first = await _signed_in(provider)
    second = await provider.load_refresh_token(client, tokens.refresh_token)
    await provider.exchange_refresh_token(client, first, [SCOPE])
    code_client, code = await _issued_code(provider)
    loaded_code = await provider.load_authorization_code(code_client, code)
    await provider.exchange_authorization_code(code_client, loaded_code)

    async def live_tokens() -> int:
        return await provider._pool.fetchval(
            "SELECT count(*) FROM access_tokens WHERE grant_id = ANY($1::uuid[])",
            [first.grant_id, loaded_code.grant_id],
        )

    before = await live_tokens()
    with pytest.raises(TokenError):
        await provider.exchange_refresh_token(client, second, [SCOPE])
    with pytest.raises(TokenError):
        await provider.exchange_authorization_code(code_client, loaded_code)
    assert await live_tokens() == before == 3
