"""Behavior shared by every `GrantStore` implementation. Both `test_grants.py`
(`InMemoryGrantStore`) and `test_postgres_grants.py` (`PostgresGrantStore`, skipped
without a local Postgres) run this against their own store."""

from __future__ import annotations

from datetime import timedelta

import pytest

from statsplus_mcp.remote.grants import IDLE_EXPIRY, GrantNotFound, GrantStore, utcnow


async def check_grant_store_behavior(store: GrantStore) -> None:
    now = utcnow()

    grant = await store.create(
        uid="uid-1",
        client_id="client-1",
        scopes=("statsplus.read",),
        resource="https://mcp.example/mcp",
        encrypted_refresh_token=b"encrypted-1",
        refresh_token_hash="hash-1",
        now=now,
    )
    assert grant.uid == "uid-1"
    assert grant.expires_at == now + IDLE_EXPIRY

    by_id = await store.get(grant.id)
    assert by_id == grant

    by_hash = await store.get_by_refresh_hash("hash-1")
    assert by_hash == grant

    assert await store.get_by_refresh_hash("no-such-hash") is None
    assert await store.get("00000000-0000-0000-0000-000000000000") is None

    # Rotation: the old hash stops resolving, the new one does, and the idle expiry rolls forward.
    later = now + timedelta(days=10)
    rotated = await store.rotate_refresh_token(grant.id, old_hash="hash-1", new_hash="hash-2", now=later)
    assert rotated.refresh_token_hash == "hash-2"
    assert rotated.expires_at == later + IDLE_EXPIRY
    assert await store.get_by_refresh_hash("hash-1") is None
    assert await store.get_by_refresh_hash("hash-2") == rotated

    with pytest.raises(GrantNotFound):
        await store.rotate_refresh_token(
            "00000000-0000-0000-0000-000000000000", old_hash="x", new_hash="x", now=later
        )

    # Compare-and-swap: two concurrent refreshes presenting the same (now-superseded) MCP
    # refresh token must not both succeed - the loser, still passing the pre-rotation hash,
    # is refused exactly like rotating a grant that no longer exists.
    with pytest.raises(GrantNotFound):
        await store.rotate_refresh_token(grant.id, old_hash="hash-1", new_hash="hash-3", now=later)
    # The winner's rotation (to hash-2) is untouched by the loser's refused attempt.
    assert await store.get_by_refresh_hash("hash-2") is not None
    assert await store.get_by_refresh_hash("hash-3") is None

    # Firebase may rotate its own refresh token independently of MCP refresh rotation.
    await store.update_encrypted_refresh_token(grant.id, b"encrypted-2")
    refreshed = await store.get(grant.id)
    assert refreshed is not None
    assert refreshed.encrypted_refresh_token == b"encrypted-2"
    # Everything else about the grant, including the current MCP refresh hash, is untouched.
    assert refreshed.refresh_token_hash == "hash-2"

    await store.delete(grant.id)
    assert await store.get(grant.id) is None
    assert await store.get_by_refresh_hash("hash-2") is None
    await store.delete(grant.id)  # deleting twice is a no-op, not an error
