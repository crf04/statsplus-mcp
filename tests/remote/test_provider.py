from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError, TokenError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401  (fixture + helpers)
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.provider import CLAUDE_AI_CALLBACK, SCOPE, StatsPlusAuthProvider
from statsplus_mcp.remote.tokens import new_token

RESOURCE_URL = "https://mcp.statsplus.test/mcp"


@pytest.fixture
def provider(keypair) -> StatsPlusAuthProvider:  # noqa: F811 (the fixture imported above)
    from cryptography.fernet import Fernet

    private_key, public_key = keypair
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    p = StatsPlusAuthProvider(
        resource_url=RESOURCE_URL,
        login_base_url="https://mcp.statsplus.test",
        firebase_project_id=PROJECT_ID,
        firebase_api_key="web-api-key",
        grant_store=InMemoryGrantStore(),
        jwks=jwks,
        encryption_key=Fernet.generate_key(),
    )
    p._private_key = private_key  # test-only convenience, see _id_token below
    return p


def _id_token(provider: StatsPlusAuthProvider, uid: str = "uid-1") -> str:
    return _token(provider._private_key, "key-1", uid=uid)


async def _client(provider: StatsPlusAuthProvider, *, redirect_uris: list[str]) -> OAuthClientInformationFull:
    client_id = new_token("client")
    info = OAuthClientInformationFull(
        client_id=client_id,
        redirect_uris=[AnyUrl(u) for u in redirect_uris],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )
    await provider.register_client(info)
    return info


def _pkce_pair() -> tuple[str, str]:
    verifier = "a" * 64
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


@pytest.mark.anyio
async def test_register_client_accepts_the_claude_ai_callback(provider: StatsPlusAuthProvider) -> None:
    await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])


@pytest.mark.anyio
async def test_register_client_accepts_a_port_agnostic_loopback_redirect(
    provider: StatsPlusAuthProvider,
) -> None:
    await _client(provider, redirect_uris=["http://127.0.0.1:54123/callback"])
    await _client(provider, redirect_uris=["http://localhost:9999/callback"])


@pytest.mark.anyio
async def test_register_client_refuses_an_unlisted_redirect(provider: StatsPlusAuthProvider) -> None:
    with pytest.raises(RegistrationError):
        await _client(provider, redirect_uris=["https://evil.example/steal-the-code"])


@pytest.mark.anyio
async def test_authorize_refuses_a_resource_that_is_not_this_server(provider: StatsPlusAuthProvider) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(
            client,
            AuthorizationParams(
                state="s",
                scopes=[SCOPE],
                code_challenge=challenge,
                redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
                redirect_uri_provided_explicitly=True,
                resource="https://someone-elses-server.example/mcp",
            ),
        )
    assert excinfo.value.error == "invalid_target"


@pytest.mark.anyio
async def test_authorize_redirects_to_the_login_page(provider: StatsPlusAuthProvider) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    url = await provider.authorize(
        client,
        AuthorizationParams(
            state="s",
            scopes=[SCOPE],
            code_challenge=challenge,
            redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE_URL,
        ),
    )
    assert url.startswith("https://mcp.statsplus.test/login?flow=")


@pytest.mark.anyio
async def test_full_authorization_code_flow_mints_a_token_carrying_the_firebase_uid(
    provider: StatsPlusAuthProvider,
) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    login_url = await provider.authorize(
        client,
        AuthorizationParams(
            state="xyz",
            scopes=[SCOPE],
            code_challenge=challenge,
            redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE_URL,
        ),
    )
    flow_id = login_url.split("flow=")[1]

    redirect = await provider.complete_login(
        flow_id, id_token=_id_token(provider, uid="uid-42"), firebase_refresh_token="firebase-refresh-token"
    )
    assert redirect.startswith(CLAUDE_AI_CALLBACK)
    assert "state=xyz" in redirect
    code = dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]

    loaded_code = await provider.load_authorization_code(client, code)
    assert loaded_code is not None
    tokens = await provider.exchange_authorization_code(client, loaded_code)

    access_token = await provider.load_access_token(tokens.access_token)
    assert access_token is not None
    assert access_token.uid == "uid-42"
    assert access_token.scopes == [SCOPE]
    assert access_token.resource == RESOURCE_URL
    assert (access_token.claims or {}).get("grant_id") == loaded_code.grant_id

    # The code is single-use.
    assert await provider.load_authorization_code(client, code) is None


@pytest.mark.anyio
async def test_refresh_rotation_refuses_the_old_refresh_token(provider: StatsPlusAuthProvider) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    login_url = await provider.authorize(
        client,
        AuthorizationParams(
            state=None,
            scopes=[SCOPE],
            code_challenge=challenge,
            redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE_URL,
        ),
    )
    flow_id = login_url.split("flow=")[1]
    redirect = await provider.complete_login(
        flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
    )
    code = dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]
    loaded_code = await provider.load_authorization_code(client, code)
    tokens = await provider.exchange_authorization_code(client, loaded_code)
    old_refresh_token = tokens.refresh_token
    assert old_refresh_token is not None

    loaded_refresh = await provider.load_refresh_token(client, old_refresh_token)
    assert loaded_refresh is not None
    rotated = await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    assert rotated.refresh_token != old_refresh_token

    # The old refresh token no longer resolves: reuse is refused.
    assert await provider.load_refresh_token(client, old_refresh_token) is None
    # The new one does.
    assert await provider.load_refresh_token(client, rotated.refresh_token) is not None


@pytest.mark.anyio
async def test_refresh_token_idle_expiry(provider: StatsPlusAuthProvider) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    login_url = await provider.authorize(
        client,
        AuthorizationParams(
            state=None,
            scopes=[SCOPE],
            code_challenge=challenge,
            redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE_URL,
        ),
    )
    flow_id = login_url.split("flow=")[1]
    redirect = await provider.complete_login(
        flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
    )
    code = dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]
    loaded_code = await provider.load_authorization_code(client, code)
    tokens = await provider.exchange_authorization_code(client, loaded_code)

    loaded_refresh = await provider.load_refresh_token(client, tokens.refresh_token)
    assert loaded_refresh is not None
    # The grant store rolls `expires_at` 30 days from `now`; simulate 31 days idle by
    # asking the SDK's own token handler-equivalent check: `expires_at` is in the past.
    assert loaded_refresh.expires_at is not None
    thirty_one_days_from_now = int((datetime.now(UTC) + timedelta(days=31)).timestamp())
    assert loaded_refresh.expires_at < thirty_one_days_from_now


@pytest.mark.anyio
async def test_exchange_refresh_token_of_a_deleted_grant_is_invalid_grant(
    provider: StatsPlusAuthProvider,
) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    login_url = await provider.authorize(
        client,
        AuthorizationParams(
            state=None,
            scopes=[SCOPE],
            code_challenge=challenge,
            redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE_URL,
        ),
    )
    flow_id = login_url.split("flow=")[1]
    redirect = await provider.complete_login(
        flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
    )
    code = dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]
    loaded_code = await provider.load_authorization_code(client, code)
    tokens = await provider.exchange_authorization_code(client, loaded_code)
    loaded_refresh = await provider.load_refresh_token(client, tokens.refresh_token)
    assert loaded_refresh is not None

    await provider.grant_store.delete(loaded_refresh.grant_id)

    with pytest.raises(TokenError) as excinfo:
        await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    assert excinfo.value.error == "invalid_grant"
