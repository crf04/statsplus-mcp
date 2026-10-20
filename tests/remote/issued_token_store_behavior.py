"""Behavior shared by every `IssuedTokenStore` implementation. Both `test_issued_tokens.py`
(`InMemoryIssuedTokenStore`) and `test_postgres_issued_tokens.py` (`PostgresIssuedTokenStore`,
skipped without a local Postgres) run this against their own store, over a grant store that
shares its data the way a deploy's database does."""

from __future__ import annotations

import asyncio
import time

import pytest
from pydantic import AnyUrl

from statsplus_mcp.remote.grants import GrantNotFound, GrantStore, utcnow
from statsplus_mcp.remote.issued_tokens import IssuedTokenStore
from statsplus_mcp.remote.oauth_models import StatsPlusAccessToken, StatsPlusAuthorizationCode
from statsplus_mcp.remote.tokens import new_token

MISSING_GRANT = "00000000-0000-0000-0000-000000000000"


async def _grant_id(grants: GrantStore) -> str:
    grant = await grants.create(
        uid="uid-1",
        client_id="client-1",
        scopes=("statsplus.read",),
        resource="https://mcp.example/mcp",
        encrypted_refresh_token=b"encrypted",
        refresh_token_hash=new_token("hash"),
        now=utcnow(),
    )
    return grant.id


def _access_token(grant_id: str, expires_at: int) -> StatsPlusAccessToken:
    return StatsPlusAccessToken(
        token=new_token("mat"),
        client_id="client-1",
        scopes=["statsplus.read"],
        expires_at=expires_at,
        resource="https://mcp.example/mcp",
        subject="uid-1",
        claims={"grant_id": grant_id},
        uid="uid-1",
    )


def _code(grant_id: str, expires_at: int) -> StatsPlusAuthorizationCode:
    return StatsPlusAuthorizationCode(
        code=new_token("code"),
        scopes=["statsplus.read"],
        expires_at=expires_at,
        client_id="client-1",
        code_challenge="c" * 43,
        redirect_uri=AnyUrl("https://claude.ai/api/mcp/auth_callback"),
        redirect_uri_provided_explicitly=True,
        resource="https://mcp.example/mcp",
        subject="uid-1",
        grant_id=grant_id,
        encrypted_initial_refresh_token=b"encrypted-initial",
    )


async def check_issued_token_store_behavior(grants: GrantStore, store: IssuedTokenStore) -> None:
    now = int(time.time())
    grant_id = await _grant_id(grants)

    # Round trip: every field comes back as it went in.
    access_token = _access_token(grant_id, now + 3600)
    await store.put_access_token(access_token)
    assert await store.get_access_token(access_token.token, now=now) == access_token
    assert await store.get_access_token(new_token("mat"), now=now) is None

    code = _code(grant_id, now + 600)
    await store.put_code(code)
    assert await store.get_code(code.code, now=now) == code
    assert await store.get_code(code.code, now=now) == code  # reading does not consume it

    # Expiry: refused on read, then purged.
    assert await store.get_access_token(access_token.token, now=now + 3601) is None
    assert await store.get_code(code.code, now=now + 601) is None
    assert await store.take_code(code.code, now=now + 601) is None

    expiring_token = _access_token(grant_id, now + 10)
    expiring_code = _code(grant_id, now + 10)
    await store.put_access_token(expiring_token)
    await store.put_code(expiring_code)
    await store.purge_expired(now=now + 11)
    assert await store.get_access_token(expiring_token.token, now=now) is None
    assert await store.get_code(expiring_code.code, now=now) is None
    live_token = _access_token(grant_id, now + 3600)
    await store.put_access_token(live_token)
    await store.purge_expired(now=now + 11)
    assert await store.get_access_token(live_token.token, now=now) == live_token

    # Single use: of concurrent takes, exactly one gets the code.
    raced = _code(grant_id, now + 600)
    await store.put_code(raced)
    taken = await asyncio.gather(*(store.take_code(raced.code, now=now) for _ in range(8)))
    assert [t for t in taken if t is not None] == [raced]
    assert await store.get_code(raced.code, now=now) is None

    # Revoking one access token leaves the grant's others alone.
    first, second = _access_token(grant_id, now + 3600), _access_token(grant_id, now + 3600)
    await store.put_access_token(first)
    await store.put_access_token(second)
    await store.delete_access_token(first.token)
    assert await store.get_access_token(first.token, now=now) is None
    assert await store.get_access_token(second.token, now=now) == second
    await store.delete_access_token(first.token)  # deleting twice is a no-op

    # Deleting the grant takes its tokens and codes with it, and no other grant's.
    other_grant_id = await _grant_id(grants)
    other_token = _access_token(other_grant_id, now + 3600)
    await store.put_access_token(other_token)
    pending_code = _code(grant_id, now + 600)
    await store.put_code(pending_code)
    await grants.delete(grant_id)
    assert await store.get_access_token(second.token, now=now) is None
    assert await store.get_access_token(live_token.token, now=now) is None
    assert await store.get_code(pending_code.code, now=now) is None
    assert await store.take_code(pending_code.code, now=now) is None
    assert await store.get_access_token(other_token.token, now=now) == other_token

    # Nothing can be issued for a grant that does not exist.
    with pytest.raises(GrantNotFound):
        await store.put_access_token(_access_token(MISSING_GRANT, now + 3600))
    with pytest.raises(GrantNotFound):
        await store.put_code(_code(MISSING_GRANT, now + 600))
