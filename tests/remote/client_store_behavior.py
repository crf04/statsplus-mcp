"""Behavior shared by every `ClientStore` implementation. Both `test_clients.py`
(`InMemoryClientStore`) and `test_postgres_clients.py` (`PostgresClientStore`,
skipped without a local Postgres) run this against their own store."""

from __future__ import annotations

from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from statsplus_mcp.remote.clients import ClientStore


def _client(
    client_id: str, *, redirect_uri: str = "https://claude.ai/api/mcp/auth_callback"
) -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=client_id,
        redirect_uris=[AnyUrl(redirect_uri)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
        client_name="Claude",
    )


async def check_client_store_behavior(store: ClientStore) -> None:
    assert await store.get("no-such-client") is None

    client = _client("client-1")
    await store.put(client)

    loaded = await store.get("client-1")
    assert loaded is not None
    assert loaded.client_id == "client-1"
    assert [str(uri) for uri in (loaded.redirect_uris or [])] == ["https://claude.ai/api/mcp/auth_callback"]
    assert loaded.grant_types == ["authorization_code", "refresh_token"]
    assert loaded.token_endpoint_auth_method == "none"
    assert loaded.client_name == "Claude"

    # A second registration under the same client_id replaces the first (re-registration,
    # or a redeploy that runs the migration again never duplicates a row).
    replacement = _client("client-1", redirect_uri="http://127.0.0.1:54123/callback")
    await store.put(replacement)
    reloaded = await store.get("client-1")
    assert reloaded is not None
    assert [str(uri) for uri in (reloaded.redirect_uris or [])] == ["http://127.0.0.1:54123/callback"]

    # A distinct client_id is stored independently.
    await store.put(_client("client-2"))
    assert (await store.get("client-2")).client_id == "client-2"  # type: ignore[union-attr]
    assert (await store.get("client-1")).client_id == "client-1"  # type: ignore[union-attr]
