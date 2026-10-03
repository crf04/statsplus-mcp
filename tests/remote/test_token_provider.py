from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet

from statsplus_mcp.remote.crypto import encrypt_refresh_token
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.token_provider import GrantRevoked, GrantTokenProvider, RemoteAuthError

KEY = Fernet.generate_key()


def _provider(handler, *, cache_seconds: int = 55 * 60) -> tuple[GrantTokenProvider, InMemoryGrantStore]:
    store = InMemoryGrantStore()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GrantTokenProvider(
        "grant-1",
        encrypt_refresh_token("firebase-refresh-1", KEY),
        api_key="web-api-key",
        encryption_key=KEY,
        grant_store=store,
        client=client,
        cache_seconds=cache_seconds,
    )
    return provider, store


@pytest.mark.anyio
async def test_token_exchanges_the_decrypted_refresh_token() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.read().decode()
        return httpx.Response(
            200, json={"id_token": "id-1", "refresh_token": "firebase-refresh-1", "expires_in": "3600"}
        )

    provider, _store = _provider(handler)
    token = await provider.token()

    assert token == "id-1"
    assert "firebase-refresh-1" in seen["body"]


@pytest.mark.anyio
async def test_token_is_cached_across_calls() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json={"id_token": f"id-{calls}", "refresh_token": "firebase-refresh-1", "expires_in": "3600"}
        )

    provider, _store = _provider(handler)
    first = await provider.token()
    second = await provider.token()

    assert first == second == "id-1"
    assert calls == 1


@pytest.mark.anyio
async def test_invalidate_forces_a_fresh_exchange_without_deleting_the_grant() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json={"id_token": f"id-{calls}", "refresh_token": "firebase-refresh-1", "expires_in": "3600"}
        )

    provider, _store = _provider(handler)
    first = await provider.token()
    provider.invalidate(first)
    second = await provider.token()

    assert first == "id-1"
    assert second == "id-2"
    assert calls == 2


@pytest.mark.anyio
async def test_a_rotated_firebase_refresh_token_is_persisted_back_to_the_grant() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"id_token": "id-1", "refresh_token": "rotated-refresh", "expires_in": "3600"}
        )

    store = InMemoryGrantStore()
    from datetime import timedelta

    from statsplus_mcp.remote.grants import utcnow

    grant = await store.create(
        uid="uid-1",
        client_id="client-1",
        scopes=("statsplus.read",),
        resource=None,
        encrypted_refresh_token=encrypt_refresh_token("firebase-refresh-1", KEY),
        refresh_token_hash="hash-1",
        now=utcnow() - timedelta(days=1),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GrantTokenProvider(
        grant.id,
        grant.encrypted_refresh_token,
        api_key="k",
        encryption_key=KEY,
        grant_store=store,
        client=client,
    )

    await provider.token()

    updated = await store.get(grant.id)
    assert updated is not None
    from statsplus_mcp.remote.crypto import decrypt_refresh_token

    assert decrypt_refresh_token(updated.encrypted_refresh_token, KEY) == "rotated-refresh"


@pytest.mark.anyio
async def test_a_refused_firebase_refresh_deletes_the_grant_and_raises_grant_revoked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 400, "message": "TOKEN_EXPIRED"}})

    store = InMemoryGrantStore()
    from statsplus_mcp.remote.grants import utcnow

    grant = await store.create(
        uid="uid-1",
        client_id="client-1",
        scopes=("statsplus.read",),
        resource=None,
        encrypted_refresh_token=encrypt_refresh_token("firebase-refresh-1", KEY),
        refresh_token_hash="hash-1",
        now=utcnow(),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GrantTokenProvider(
        grant.id,
        grant.encrypted_refresh_token,
        api_key="k",
        encryption_key=KEY,
        grant_store=store,
        client=client,
    )

    with pytest.raises(GrantRevoked):
        await provider.token()

    assert await store.get(grant.id) is None


@pytest.mark.anyio
async def test_a_refused_firebase_refresh_runs_on_revoked_with_the_grant_id() -> None:
    """Review round 1, R2 + R4: `remote/app.py` wires `on_revoked` to evict the grant's cached
    `StatsPlusAPI` and revoke its access tokens. That only happens if a refusal discovered
    mid-tool-call (not just at `/token` refresh) actually runs the hook."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 400, "message": "TOKEN_EXPIRED"}})

    store = InMemoryGrantStore()
    from statsplus_mcp.remote.grants import utcnow

    grant = await store.create(
        uid="uid-1",
        client_id="client-1",
        scopes=("statsplus.read",),
        resource=None,
        encrypted_refresh_token=encrypt_refresh_token("firebase-refresh-1", KEY),
        refresh_token_hash="hash-1",
        now=utcnow(),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    revoked: list[str] = []

    async def on_revoked(grant_id: str) -> None:
        revoked.append(grant_id)

    provider = GrantTokenProvider(
        grant.id,
        grant.encrypted_refresh_token,
        api_key="k",
        encryption_key=KEY,
        grant_store=store,
        client=client,
        on_revoked=on_revoked,
    )

    with pytest.raises(GrantRevoked):
        await provider.token()

    assert revoked == [grant.id]


@pytest.mark.anyio
async def test_warm_seeds_the_cache_so_the_next_call_skips_the_exchange() -> None:
    """Review round 1, R3's "warm the ID-token cache": `warm()` lets a Firebase exchange
    performed elsewhere (the OAuth `/token` refresh) seed this grant's cache directly."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "id_token": "should-not-be-used",
                "refresh_token": "firebase-refresh-1",
                "expires_in": "3600",
            },
        )

    provider, _store = _provider(handler)
    provider.warm("warmed-id-token", 3600)

    assert await provider.token() == "warmed-id-token"
    assert calls == 0


@pytest.mark.anyio
async def test_update_encrypted_refresh_token_changes_what_the_next_exchange_decrypts() -> None:
    """Review round 2, RR3: `remote/app.py` calls this after a `/token` refresh Firebase-rotates
    the grant's refresh token, so a cached `GrantTokenProvider` (built earlier, from the grant's
    *old* encrypted token) does not keep decrypting and presenting that stale token forever."""

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode()
        presented = dict(pair.split("=") for pair in body.split("&"))["refresh_token"]
        seen.append(presented)
        return httpx.Response(
            200, json={"id_token": "id-1", "refresh_token": presented, "expires_in": "3600"}
        )

    provider, _store = _provider(handler)
    provider.update_encrypted_refresh_token(encrypt_refresh_token("firebase-refresh-rotated", KEY))

    await provider.token()

    assert seen == ["firebase-refresh-rotated"]


@pytest.mark.anyio
async def test_a_network_error_raises_without_deleting_the_grant() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    store = InMemoryGrantStore()
    from statsplus_mcp.remote.grants import utcnow

    grant = await store.create(
        uid="uid-1",
        client_id="client-1",
        scopes=("statsplus.read",),
        resource=None,
        encrypted_refresh_token=encrypt_refresh_token("firebase-refresh-1", KEY),
        refresh_token_hash="hash-1",
        now=utcnow(),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GrantTokenProvider(
        grant.id,
        grant.encrypted_refresh_token,
        api_key="k",
        encryption_key=KEY,
        grant_store=store,
        client=client,
    )

    with pytest.raises(RemoteAuthError):
        await provider.token()

    assert await store.get(grant.id) is not None
