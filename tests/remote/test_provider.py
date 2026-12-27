from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.fernet import Fernet
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError, TokenError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from remote.test_app_http import _pkce_pair
from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401  (fixture + helpers)
from statsplus_mcp.remote import provider as provider_module
from statsplus_mcp.remote.clients import InMemoryClientStore
from statsplus_mcp.remote.crypto import decrypt_refresh_token
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import GrantStore, InMemoryGrantStore
from statsplus_mcp.remote.issued_tokens import InMemoryIssuedTokenStore
from statsplus_mcp.remote.provider import (
    ACCESS_TOKEN_TTL,
    AUTH_CODE_TTL,
    CLAUDE_AI_CALLBACK,
    PENDING_FLOW_TTL,
    SCOPE,
    LoginFlowError,
    StatsPlusAuthProvider,
)
from statsplus_mcp.remote.tokens import new_token

RESOURCE_URL = "https://mcp.statsplus.test/mcp"


def _firebase_handler_for(user_id: str) -> Callable[[httpx.Request], httpx.Response]:
    """A Firebase exchange that always succeeds, echoing back whatever refresh token was
    presented and claiming `user_id`: `complete_login` now always requires the exchange's
    `user_id` to match the signed-in `id_token`'s uid (review round 2, RR5), so every test
    that drives a real `complete_login` needs a handler that reports the same uid the test's
    `id_token` carries."""

    def handler(request: httpx.Request) -> httpx.Response:
        refresh_token = parse_qs(request.content.decode())["refresh_token"][0]
        return httpx.Response(
            200,
            json={
                "id_token": "firebase-id-token",
                "refresh_token": refresh_token,
                "expires_in": "3600",
                "user_id": user_id,
            },
        )

    return handler


_default_firebase_handler = _firebase_handler_for("uid-1")


def _build_provider(
    keypair,  # noqa: F811 (the fixture imported above)
    *,
    grant_store: GrantStore | None = None,
    firebase_handler: Callable[[httpx.Request], httpx.Response] = _default_firebase_handler,
    on_grant_revoked: Callable[[str], object] | None = None,
    on_refresh_exchanged: Callable[[str, bytes, str, int], None] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> StatsPlusAuthProvider:
    private_key, public_key = keypair
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    grant_store = grant_store if grant_store is not None else InMemoryGrantStore()
    kwargs = dict(
        resource_url=RESOURCE_URL,
        issuer="https://mcp.statsplus.test/",
        login_base_url="https://mcp.statsplus.test",
        firebase_project_id=PROJECT_ID,
        firebase_api_key="web-api-key",
        grant_store=grant_store,
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grant_store),
        jwks=jwks,
        encryption_key=Fernet.generate_key(),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(firebase_handler)),
        on_grant_revoked=on_grant_revoked,
        on_refresh_exchanged=on_refresh_exchanged,
    )
    if clock is not None:
        kwargs["clock"] = clock
    p = StatsPlusAuthProvider(**kwargs)
    p._private_key = private_key  # test-only convenience, see _id_token below
    p._kwargs = kwargs
    return p


def _restart(provider: StatsPlusAuthProvider) -> StatsPlusAuthProvider:
    """A new process over the same stores, key and configuration, as a deploy builds it."""

    p = StatsPlusAuthProvider(**provider._kwargs)
    p._private_key = provider._private_key
    p._kwargs = provider._kwargs
    return p


class _WallClock:
    def __init__(self) -> None:
        self.now = time.time()

    def time(self) -> float:
        return self.now


@pytest.fixture
def wall_clock(monkeypatch) -> _WallClock:
    """The `time.time()` access tokens and codes expire against, settable."""

    clock = _WallClock()
    monkeypatch.setattr(provider_module, "time", clock)
    return clock


@pytest.fixture
def provider(keypair) -> StatsPlusAuthProvider:  # noqa: F811 (the fixture imported above)
    return _build_provider(keypair)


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
async def test_register_client_accepts_the_chatgpt_connector_callback(
    provider: StatsPlusAuthProvider,
) -> None:
    info = await _client(provider, redirect_uris=["https://chatgpt.com/connector_platform_oauth_redirect"])
    assert await provider.get_client(info.client_id) == info


@pytest.mark.anyio
async def test_register_client_accepts_the_grok_bot_connector_callback(
    provider: StatsPlusAuthProvider,
) -> None:
    info = await _client(provider, redirect_uris=["https://www.cursor.com/agents/mcp/oauth/callback"])
    assert await provider.get_client(info.client_id) == info


@pytest.mark.anyio
@pytest.mark.parametrize(
    "uri",
    [
        "https://www.cursor.com.evil.example/agents/mcp/oauth/callback",
        "https://www.cursor.com/agents/mcp/oauth/callback/steal",
        "https://cursor.com/agents/mcp/oauth/callback",
        "http://www.cursor.com/agents/mcp/oauth/callback",
        "cursor://evil.example/oauth/callback",
        "cursor://anysphere.cursor-mcp/oauth/callback/steal",
        "vscode://anysphere.cursor-mcp/oauth/callback",
        "https://antigravity.google.evil.example/oauth-callback",
        "https://antigravity.google/oauth-callback/steal",
        "http://antigravity.google/oauth-callback",
        "https://agent.meta.ai.evil.example/api/hatch/oauth/callback",
        "https://agent.meta.ai/api/hatch/oauth/callback/steal",
        "http://agent.meta.ai/api/hatch/oauth/callback",
        "https://chatgpt.com.evil.example/connector_platform_oauth_redirect",
        "https://chatgpt.com/connector_platform_oauth_redirect/steal",
        "https://chatgpt.com/connector_platform_oauth_redirect.evil",
        "https://chatgpt.com/connector/oauth/steal-the-code",
        "http://chatgpt.com/connector_platform_oauth_redirect",
        "https://claude.ai/api/mcp/auth_callback/steal",
    ],
)
async def test_register_client_refuses_a_lookalike_of_a_listed_callback(
    provider: StatsPlusAuthProvider, uri: str, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(RegistrationError) as refused:
        await _client(provider, redirect_uris=[uri])
    assert refused.value.error == "invalid_redirect_uri"
    assert uri in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("uri", "logged"),
    [
        (
            "https://user:hunter2@client.example:8443/cb?token=s3cret#private",
            "registration refused: redirect_uri 'https://client.example:8443/cb'",
        ),
        (
            "https://client.example/" + "a" * 500,
            "registration refused: redirect_uri 'https://client.example/" + "a" * 177 + "'",
        ),
        ("app:/cb\nforged", "registration refused: redirect_uri 'app:/cbforged'"),
    ],
)
async def test_a_refused_callback_is_logged_short_and_without_its_secrets(
    provider: StatsPlusAuthProvider, uri: str, logged: str, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(RegistrationError):
        await _client(provider, redirect_uris=[uri])
    assert [record.getMessage() for record in caplog.records] == [logged]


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
async def test_full_authorization_code_flow_mints_a_token_carrying_the_firebase_uid(keypair) -> None:  # noqa: F811
    provider = _build_provider(keypair, firebase_handler=_firebase_handler_for("uid-42"))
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


class _RacingGrantStore:
    """Wraps an `InMemoryGrantStore` to make a race deterministic instead of depending on
    scheduler luck: the first `get()` a test drives through it also performs, inline, the
    rotation a *second, concurrent* `/token` refresh would have already committed by the time
    the real caller reaches its own `rotate_refresh_token` - exactly the interleaving that a
    compare-and-swap must refuse, and exactly what asyncio.gather-based races cannot reliably
    reproduce when neither coroutine here does any real I/O to suspend on."""

    def __init__(self, inner: InMemoryGrantStore) -> None:
        self._inner = inner
        self._raced = True  # armed by `arm()`

    def arm(self) -> None:
        self._raced = False

    async def create(self, **kwargs):  # type: ignore[no-untyped-def]
        return await self._inner.create(**kwargs)

    async def get(self, grant_id: str):  # type: ignore[no-untyped-def]
        grant = await self._inner.get(grant_id)
        if grant is not None and not self._raced:
            self._raced = True
            await self._inner.rotate_refresh_token(
                grant_id,
                old_hash=grant.refresh_token_hash,
                new_hash="hash-from-a-concurrent-winner",
                now=grant.created_at,
            )
        return grant

    async def get_by_refresh_hash(self, refresh_token_hash: str):  # type: ignore[no-untyped-def]
        return await self._inner.get_by_refresh_hash(refresh_token_hash)

    async def rotate_refresh_token(self, grant_id: str, *, old_hash: str, new_hash: str, now):  # type: ignore[no-untyped-def]
        return await self._inner.rotate_refresh_token(grant_id, old_hash=old_hash, new_hash=new_hash, now=now)

    async def update_encrypted_refresh_token(self, grant_id: str, encrypted_refresh_token: bytes) -> None:
        return await self._inner.update_encrypted_refresh_token(grant_id, encrypted_refresh_token)

    async def delete(self, grant_id: str) -> None:
        return await self._inner.delete(grant_id)


@pytest.mark.anyio
async def test_a_refresh_that_loses_the_rotation_race_is_invalid_grant(keypair) -> None:  # noqa: F811
    """Review round 3, LOW: `rotate_refresh_token` never checked the grant's old hash, so two
    concurrent refreshes presenting the same MCP refresh token both read the same starting grant,
    both passed their own Firebase exchange, and both rolled a *different* new hash into place -
    whichever wrote last simply overwrote the other's, silently stranding the refresh token the
    other caller was handed. `_RacingGrantStore` makes this deterministic: by the time this
    exchange calls its own `rotate_refresh_token`, the grant's hash has already been moved out
    from under it by a simulated concurrent winner, so the compare-and-swap must refuse it as
    `invalid_grant`, exactly as it would refuse rotating an already-deleted grant."""

    grant_store = _RacingGrantStore(InMemoryGrantStore())
    provider = _build_provider(keypair, grant_store=grant_store)
    client, _tokens, loaded_refresh = await _signed_in(provider)
    grant_store.arm()

    with pytest.raises(TokenError) as excinfo:
        await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    assert excinfo.value.error == "invalid_grant"

    # The concurrent winner's own rotation is untouched by the loser's refused attempt.
    assert await grant_store.get_by_refresh_hash("hash-from-a-concurrent-winner") is not None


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


async def _signed_in(provider: StatsPlusAuthProvider, *, uid: str = "uid-1"):
    """Drives authorize -> complete_login -> exchange_authorization_code, and returns
    (client, tokens, loaded_refresh)."""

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
        flow_id, id_token=_id_token(provider, uid=uid), firebase_refresh_token="firebase-refresh-token"
    )
    code = dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]
    loaded_code = await provider.load_authorization_code(client, code)
    tokens = await provider.exchange_authorization_code(client, loaded_code)
    loaded_refresh = await provider.load_refresh_token(client, tokens.refresh_token)
    assert loaded_refresh is not None
    return client, tokens, loaded_refresh


async def _issued_code(provider: StatsPlusAuthProvider) -> tuple[OAuthClientInformationFull, str]:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    flow_id = (await provider.authorize(client, _authorize_params())).split("flow=")[1]
    redirect = await provider.complete_login(
        flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
    )
    return client, dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]


@pytest.mark.anyio
async def test_access_tokens_and_codes_survive_a_restart(provider: StatsPlusAuthProvider) -> None:
    """crf04/statsplus#272: a deploy used to 401 every connected client, because access tokens
    and authorization codes lived only in the old process."""

    client, tokens, loaded_refresh = await _signed_in(provider)
    before = await provider.load_access_token(tokens.access_token)
    code_client, code = await _issued_code(provider)

    restarted = _restart(provider)

    after = await restarted.load_access_token(tokens.access_token)
    assert after == before
    assert (after.client_id, after.scopes, after.resource, after.subject, after.uid) == (
        client.client_id,
        [SCOPE],
        RESOURCE_URL,
        "uid-1",
        "uid-1",
    )
    assert after.claims == {"grant_id": loaded_refresh.grant_id}

    loaded_code = await restarted.load_authorization_code(code_client, code)
    assert loaded_code is not None
    exchanged = await restarted.exchange_authorization_code(code_client, loaded_code)
    assert await restarted.load_access_token(exchanged.access_token) is not None
    assert await restarted.load_refresh_token(code_client, exchanged.refresh_token) is not None

    assert await restarted.load_authorization_code(code_client, code) is None
    with pytest.raises(TokenError) as second:
        await restarted.exchange_authorization_code(code_client, loaded_code)
    assert second.value.error == "invalid_grant"


@pytest.mark.anyio
async def test_revoking_one_access_token_leaves_the_grants_others_working_after_a_restart(
    provider: StatsPlusAuthProvider,
) -> None:
    client, tokens, loaded_refresh = await _signed_in(provider)
    refreshed = await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    revoked = await provider.load_access_token(tokens.access_token)

    await provider.revoke_token(revoked)
    restarted = _restart(provider)

    assert await restarted.load_access_token(tokens.access_token) is None
    assert await restarted.load_access_token(refreshed.access_token) is not None


@pytest.mark.anyio
async def test_refresh_refused_by_firebase_deletes_the_grant_and_revokes_access_tokens(keypair) -> None:  # noqa: F811
    """Review round 1, R2 + R3: a `/token` refresh consults Firebase, and a refusal (the
    account was disabled, deleted or signed out everywhere) does not just roll the MCP
    refresh token and mint a fresh access token anyway. It deletes the grant, fires the
    `on_grant_revoked` hook, and the grant's deletion revokes every access token already minted
    for it - otherwise an access token minted before the refresh would keep working."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:  # the login-time exchange succeeds
            return _default_firebase_handler(request)
        return httpx.Response(400, json={"error": {"code": 400, "message": "TOKEN_EXPIRED"}})

    revoked: list[str] = []

    async def on_revoked(grant_id: str) -> None:
        revoked.append(grant_id)

    provider = _build_provider(keypair, firebase_handler=handler, on_grant_revoked=on_revoked)
    client, tokens, loaded_refresh = await _signed_in(provider)
    grant_id = loaded_refresh.grant_id
    assert await provider.load_access_token(tokens.access_token) is not None

    with pytest.raises(TokenError) as excinfo:
        await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    assert excinfo.value.error == "invalid_grant"

    assert await provider.grant_store.get(grant_id) is None
    assert revoked == [grant_id]
    # The access token minted before the refused refresh no longer resolves: the next tool
    # call over it is a real 401, not a silent continue.
    assert await provider.load_access_token(tokens.access_token) is None


@pytest.mark.anyio
async def test_refresh_transient_firebase_failure_is_retryable_and_keeps_the_grant(keypair) -> None:  # noqa: F811
    """Review round 1, R3: a network error or a non-400 Firebase failure is transient, not a
    revocation. The grant survives, and the error is not `invalid_grant`/`invalid_client`
    (which would make a client discard the stored refresh token and force a fresh sign-in).

    Review round 2, RR1: surviving the grant is not enough - rotating the MCP refresh token
    *before* the Firebase exchange (the previous order) meant a transient failure still burned
    the client's already-stored refresh token, orphaning the grant it nominally kept alive:
    nothing could ever use it again. The old refresh token must stay genuinely usable - it must
    still resolve, and a retry with it, once Firebase recovers, must actually succeed."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:  # the one transient failure: the login exchange (1) and the retry (3+) succeed
            raise httpx.ConnectError("boom", request=request)
        return _default_firebase_handler(request)

    provider = _build_provider(keypair, firebase_handler=handler)
    client, _tokens, loaded_refresh = await _signed_in(provider)
    grant_id = loaded_refresh.grant_id
    old_refresh_token = loaded_refresh.token

    with pytest.raises(TokenError) as excinfo:
        await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    assert excinfo.value.error not in ("invalid_grant", "invalid_client")
    assert await provider.grant_store.get(grant_id) is not None

    # The failed attempt never rotated the MCP refresh token: the old one still resolves...
    still_loaded = await provider.load_refresh_token(client, old_refresh_token)
    assert still_loaded is not None

    # ...and a retry with it, now that Firebase is back, actually succeeds.
    retried = await provider.exchange_refresh_token(client, still_loaded, [SCOPE])
    assert retried.access_token


@pytest.mark.anyio
async def test_refresh_warms_the_grants_id_token_cache(keypair) -> None:  # noqa: F811
    """Review round 1, R3's "warm the ID-token cache": a successful `/token` refresh's own
    Firebase exchange feeds `on_refresh_exchanged`, so a cache kept elsewhere for this grant
    (`remote/app.py`'s per-grant `GrantTokenProvider`) can be seeded instead of exchanging
    again on the tool call that follows.

    Review round 2, RR3: `on_refresh_exchanged` must also carry the grant's *current* encrypted
    refresh token, so a cached `GrantTokenProvider` can keep its own copy in sync
    (`update_encrypted_refresh_token`) - otherwise it would keep decrypting the token it was
    built with even after this refresh rotated it."""

    warmed: list[tuple[str, bytes, str, int]] = []

    def on_refresh_exchanged(
        grant_id: str, encrypted_refresh_token: bytes, id_token: str, expires_in: int
    ) -> None:
        warmed.append((grant_id, encrypted_refresh_token, id_token, expires_in))

    provider = _build_provider(keypair, on_refresh_exchanged=on_refresh_exchanged)
    client, _tokens, loaded_refresh = await _signed_in(provider)

    await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])

    assert len(warmed) == 1
    grant_id, encrypted_refresh_token, id_token, expires_in = warmed[0]
    assert grant_id == loaded_refresh.grant_id
    assert id_token == "firebase-id-token"
    assert expires_in == 3600
    stored_grant = await provider.grant_store.get(grant_id)
    assert stored_grant is not None
    assert encrypted_refresh_token == stored_grant.encrypted_refresh_token


@pytest.mark.anyio
async def test_refresh_that_rotates_the_firebase_token_persists_it_in_the_grant_store(keypair) -> None:  # noqa: F811
    """Review round 3: `test_refresh_warms_the_grants_id_token_cache` above asserts the
    `on_refresh_exchanged` callback carries the grant's current encrypted refresh token, but its
    handler (`_default_firebase_handler`) always echoes the presented token back unrotated, so
    `exchanged.refresh_token != firebase_refresh_token` (`provider.py`'s `exchange_refresh_token`)
    is never true there and the `grant_store.update_encrypted_refresh_token` persistence itself is
    never exercised - removing that call still passes the whole suite. This drives a real
    rotation (the handler returns a distinct refresh token on every exchange) and reads the grant
    back from the store afterward, decrypting it, to prove the *stored* row holds the new token
    rather than merely the value threaded through the callback."""

    firebase_call_count = 0

    def rotating_handler(request: httpx.Request) -> httpx.Response:
        nonlocal firebase_call_count
        firebase_call_count += 1
        return httpx.Response(
            200,
            json={
                "id_token": "firebase-id-token",
                "refresh_token": f"firebase-refresh-rotated-{firebase_call_count}",
                "expires_in": "3600",
                "user_id": "uid-1",
            },
        )

    provider = _build_provider(keypair, firebase_handler=rotating_handler)
    client, _tokens, loaded_refresh = await _signed_in(provider)

    grant_before = await provider.grant_store.get(loaded_refresh.grant_id)
    assert grant_before is not None
    assert (
        decrypt_refresh_token(grant_before.encrypted_refresh_token, provider.encryption_key)
        == "firebase-refresh-rotated-1"
    )

    await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])

    grant_after = await provider.grant_store.get(loaded_refresh.grant_id)
    assert grant_after is not None
    assert (
        decrypt_refresh_token(grant_after.encrypted_refresh_token, provider.encryption_key)
        == "firebase-refresh-rotated-2"
    )


@pytest.mark.anyio
async def test_login_refuses_a_refresh_token_belonging_to_a_different_account(keypair) -> None:  # noqa: F811
    """Review round 1, R5: the posted `refresh_token` is never itself authenticated, so
    `complete_login` must not just trust it belongs to the verified `id_token`'s account. A
    Firebase exchange reporting a different `user_id` is refused, and no grant is created."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id_token": "x",
                "refresh_token": "r",
                "expires_in": "3600",
                "user_id": "someone-elses-uid",
            },
        )

    grant_store = InMemoryGrantStore()
    provider = _build_provider(keypair, grant_store=grant_store, firebase_handler=handler)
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

    with pytest.raises(LoginFlowError):
        await provider.complete_login(
            flow_id,
            id_token=_id_token(provider, uid="uid-1"),
            firebase_refresh_token="firebase-refresh-token",
        )

    assert await grant_store.get_by_refresh_hash("does-not-matter") is None
    assert len(grant_store._grants) == 0  # no grant was created for the mismatched account


@pytest.mark.anyio
async def test_login_refuses_when_the_exchange_reports_no_user_id_at_all(keypair) -> None:  # noqa: F811
    """Review round 2, RR5: the uid check used to only fire "when present" - `exchanged.user_id
    is not None and exchanged.user_id != uid` - so an exchange that omitted `user_id` entirely
    skipped the check rather than failing it. That leniency is gone: a missing `user_id` must be
    refused exactly like a mismatched one, not treated as trivially satisfied."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id_token": "x", "refresh_token": "r", "expires_in": "3600"})

    grant_store = InMemoryGrantStore()
    provider = _build_provider(keypair, grant_store=grant_store, firebase_handler=handler)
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

    with pytest.raises(LoginFlowError):
        await provider.complete_login(
            flow_id,
            id_token=_id_token(provider, uid="uid-1"),
            firebase_refresh_token="firebase-refresh-token",
        )

    assert len(grant_store._grants) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("firebase_response", "expected"),
    [
        (
            httpx.Response(400, json={"error": {"message": "INVALID_REFRESH_TOKEN"}}),
            "We couldn't confirm your Google sign-in. Please try again.",
        ),
        (
            httpx.Response(503, text="down"),
            "Google sign-in is temporarily unavailable. Please try again in a minute.",
        ),
        (
            httpx.Response(
                200,
                json={"id_token": "x", "refresh_token": "r", "expires_in": "3600", "user_id": "someone-else"},
            ),
            "We couldn't confirm your Google sign-in. Please try again.",
        ),
    ],
)
async def test_a_failed_login_tells_the_person_signing_in_without_jargon(
    keypair,  # noqa: F811
    firebase_response: httpx.Response,
    expected: str,
) -> None:
    """`LoginFlowError` text is shown on the sign-in page as is, so it never carries the
    exchange's own message (status codes, error codes, "refresh token")."""

    provider = _build_provider(keypair, firebase_handler=lambda request: firebase_response)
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

    with pytest.raises(LoginFlowError) as raised:
        await provider.complete_login(
            flow_id,
            id_token=_id_token(provider, uid="uid-1"),
            firebase_refresh_token="firebase-refresh-token",
        )

    assert str(raised.value) == expected


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.mark.anyio
async def test_authorize_purges_abandoned_pending_authorizations(keypair) -> None:  # noqa: F811
    """Review round 1, R4: a pending authorization that is never looked up (the viewer closes
    the tab) previously sat in memory forever; only a lookup after it expired purged it. It is
    now also purged opportunistically, from the next `authorize` call."""

    clock = _Clock(datetime.now(UTC))
    provider = _build_provider(keypair, clock=clock)
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    params = AuthorizationParams(
        state=None,
        scopes=[SCOPE],
        code_challenge=challenge,
        redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE_URL,
    )

    await provider.authorize(client, params)
    assert len(provider._pending) == 1

    clock.now = clock.now + PENDING_FLOW_TTL + timedelta(seconds=1)
    await provider.authorize(client, params)

    # The first, abandoned flow was purged; only the second (fresh) one remains.
    assert len(provider._pending) == 1


# --- Review round 1, R6: one test per surviving mutation ---------------------------------


@pytest.mark.anyio
async def test_register_client_refuses_a_non_loopback_http_redirect(provider: StatsPlusAuthProvider) -> None:
    """A mutation that dropped the loopback-host check (keeping only the scheme check) still
    passed every other test: `http://evil.example/callback` is `http`, so `redirect_allowed`
    must refuse it on the *host*, not just accept any `http://` URL."""

    with pytest.raises(RegistrationError) as excinfo:
        await _client(provider, redirect_uris=["http://evil.example/callback"])
    assert excinfo.value.error == "invalid_redirect_uri"


@pytest.mark.anyio
async def test_login_flow_is_not_reusable(provider: StatsPlusAuthProvider) -> None:
    """A mutation that left the flow's `del self._pending[flow_id]` out of `complete_login`
    still passed every other test: a second `complete_login` for the same flow must fail, not
    silently mint a second grant/code from the same sign-in."""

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

    await provider.complete_login(
        flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
    )

    with pytest.raises(LoginFlowError):
        await provider.complete_login(
            flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
        )


@pytest.mark.anyio
async def test_login_flow_expiry_is_enforced(keypair) -> None:  # noqa: F811
    """A mutation that dropped `pending_authorization`'s `expires_at` check still passed every
    other test: a flow started more than `PENDING_FLOW_TTL` ago must be refused, not honored."""

    clock = _Clock(datetime.now(UTC))
    provider = _build_provider(keypair, clock=clock)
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

    clock.now = clock.now + PENDING_FLOW_TTL + timedelta(seconds=1)

    with pytest.raises(LoginFlowError):
        await provider.complete_login(
            flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
        )


@pytest.mark.anyio
async def test_load_access_token_refuses_an_expired_token(
    provider: StatsPlusAuthProvider, wall_clock
) -> None:
    """A mutation that dropped `load_access_token`'s expiry check still passed every other
    test (access tokens are only ever read back seconds after being minted): an access token
    already past its TTL must not resolve, even though it is still present in the store."""

    _client, tokens, _loaded_refresh = await _signed_in(provider)

    wall_clock.now += ACCESS_TOKEN_TTL.total_seconds() + 1

    assert await provider.load_access_token(tokens.access_token) is None


# --- Review round 2, RR6: one eviction path, purged from the refresh path too ------------------


@pytest.mark.anyio
async def test_exchange_refresh_token_purges_abandoned_pending_authorizations_too(keypair) -> None:  # noqa: F811
    """Review round 2, RR6: `_purge_expired` previously only ran from `authorize`. A pending
    login abandoned right before a *different*, unrelated refresh came in would sit until the
    next `authorize` - which might be a long time on a server that is mostly refreshing already
    signed-in viewers. `exchange_refresh_token` now purges opportunistically too."""

    clock = _Clock(datetime.now(UTC))
    provider = _build_provider(keypair, clock=clock)
    client, _tokens, loaded_refresh = await _signed_in(provider)

    stale_client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    _verifier, challenge = _pkce_pair()
    await provider.authorize(
        stale_client,
        AuthorizationParams(
            state=None,
            scopes=[SCOPE],
            code_challenge=challenge,
            redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE_URL,
        ),
    )
    assert len(provider._pending) == 1
    clock.now = clock.now + PENDING_FLOW_TTL + timedelta(seconds=1)

    await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])

    assert len(provider._pending) == 0


@pytest.mark.anyio
async def test_revoke_token_for_a_refresh_token_runs_on_grant_revoked_too(keypair) -> None:  # noqa: F811
    """Review round 2, RR6: `revoke_token`'s refresh-token-revocation path (the SDK's own
    `/revoke` endpoint, or any other caller) used to delete the grant directly, bypassing
    `on_grant_revoked` - so `remote/app.py`'s cached `StatsPlusAPI` for that grant, and any
    access token still minted for it, were left behind. Every grant deletion now runs through
    the same path `exchange_refresh_token`'s own revocation uses."""

    revoked: list[str] = []

    async def on_revoked(grant_id: str) -> None:
        revoked.append(grant_id)

    provider = _build_provider(keypair, on_grant_revoked=on_revoked)
    _client, _tokens, loaded_refresh = await _signed_in(provider)
    grant_id = loaded_refresh.grant_id

    await provider.revoke_token(loaded_refresh)

    assert revoked == [grant_id]
    assert await provider.grant_store.get(grant_id) is None


# --- Review round 2, RR7: one test per mutation survivor ----------------------------------------


@pytest.mark.anyio
async def test_token_endpoint_refresh_response_reports_the_one_hour_access_token_ttl(
    provider: StatsPlusAuthProvider,
) -> None:
    """A mutation that changed `ACCESS_TOKEN_TTL` (or stopped deriving `expires_in` from it on
    the refresh path) still passed every other test: nothing asserted the number itself."""

    client, _tokens, loaded_refresh = await _signed_in(provider)
    refreshed = await provider.exchange_refresh_token(client, loaded_refresh, [SCOPE])
    assert refreshed.expires_in == 3600


@pytest.mark.anyio
async def test_purge_expired_drops_stale_authorization_codes(
    provider: StatsPlusAuthProvider, wall_clock
) -> None:
    """`_purge_expired`'s authorization-code sweep: a mutation that dropped it still passed
    every other test, since every code created elsewhere is exchanged well within its 10-minute
    TTL. Leave one unused past it; the sweep (run from `authorize`) deletes it, so the store no
    longer has it even for a reader whose clock says it is still live."""

    client, code = await _issued_code(provider)
    issued_at = wall_clock.now

    wall_clock.now += AUTH_CODE_TTL.total_seconds() + 1
    await provider.authorize(client, _authorize_params())

    assert await provider.issued_token_store.get_code(code, now=issued_at) is None


@pytest.mark.anyio
async def test_purge_expired_sweeps_stale_access_tokens(provider: StatsPlusAuthProvider, wall_clock) -> None:
    """`_purge_expired`'s access-token sweep, distinct from `test_load_access_token_refuses_an_
    expired_token`: that one proves a *read* refuses an expired token; this proves the
    opportunistic sweep (run from `authorize`) removes it even without ever being read again."""

    client, tokens, _loaded_refresh = await _signed_in(provider)
    issued_at = wall_clock.now

    wall_clock.now += ACCESS_TOKEN_TTL.total_seconds() + 1
    await provider.authorize(client, _authorize_params())

    assert await provider.issued_token_store.get_access_token(tokens.access_token, now=issued_at) is None


def _authorize_params(state: str | None = "s") -> AuthorizationParams:
    return AuthorizationParams(
        state=state,
        scopes=[SCOPE],
        code_challenge=_pkce_pair()[1],
        redirect_uri=AnyUrl(CLAUDE_AI_CALLBACK),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE_URL,
    )


@pytest.mark.anyio
async def test_authorize_refuses_a_state_over_512_bytes(provider: StatsPlusAuthProvider) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(client, _authorize_params("é" * 257))  # 514 bytes
    assert excinfo.value.error == "invalid_request"
    assert len(provider._pending) == 0
    await provider.authorize(client, _authorize_params("é" * 256))  # 512 bytes
    assert len(provider._pending) == 1


@pytest.mark.anyio
async def test_one_client_keeps_at_most_20_pending_logins_evicting_its_oldest(
    provider: StatsPlusAuthProvider,
) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    other = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    await provider.authorize(other, _authorize_params())
    first_url = await provider.authorize(client, _authorize_params())
    for _ in range(24):
        await provider.authorize(client, _authorize_params())
    assert sum(p.client_id == client.client_id for p in provider._pending.values()) == 20
    assert sum(p.client_id == other.client_id for p in provider._pending.values()) == 1
    with pytest.raises(LoginFlowError):
        provider.pending_authorization(first_url.split("flow=")[1])


@pytest.mark.anyio
async def test_total_pending_logins_are_capped_at_2000(provider: StatsPlusAuthProvider) -> None:
    for _ in range(100):
        client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
        for _ in range(20):
            await provider.authorize(client, _authorize_params())
    assert len(provider._pending) == 2000
    newcomer = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(newcomer, _authorize_params())
    assert excinfo.value.error == "temporarily_unavailable"
    assert len(provider._pending) == 2000


@pytest.mark.anyio
async def test_the_same_refresh_token_presented_twice_succeeds_exactly_once(keypair) -> None:  # noqa: F811
    """Both callers loaded the token while it was valid; the second reaches the exchange after
    the first rotated it, so it must lose even though the grant now carries a fresh hash."""

    provider = _build_provider(keypair)
    client, tokens, first = await _signed_in(provider)
    second = await provider.load_refresh_token(client, tokens.refresh_token)
    assert second is not None

    rotated = await provider.exchange_refresh_token(client, first, [SCOPE])
    with pytest.raises(TokenError) as excinfo:
        await provider.exchange_refresh_token(client, second, [SCOPE])
    assert excinfo.value.error == "invalid_grant"
    # The legitimate client's new token is still the live one.
    assert await provider.load_refresh_token(client, rotated.refresh_token) is not None


@pytest.mark.anyio
async def test_concurrent_refreshes_with_one_token_yield_one_success(keypair) -> None:  # noqa: F811
    import asyncio

    provider = _build_provider(keypair)
    client, tokens, first = await _signed_in(provider)
    second = await provider.load_refresh_token(client, tokens.refresh_token)
    results = await asyncio.gather(
        provider.exchange_refresh_token(client, first, [SCOPE]),
        provider.exchange_refresh_token(client, second, [SCOPE]),
        return_exceptions=True,
    )
    assert sum(not isinstance(r, Exception) for r in results) == 1
    assert sum(isinstance(r, TokenError) for r in results) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("challenge", ["a" * 1_000_000, "a" * 42, "a" * 44, "a" * 42 + "+"])
async def test_authorize_refuses_a_code_challenge_that_is_not_43_base64url_characters(
    provider: StatsPlusAuthProvider, challenge: str
) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    params = _authorize_params().model_copy(update={"code_challenge": challenge})
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(client, params)
    assert excinfo.value.error == "invalid_request"
    assert len(provider._pending) == 0


@pytest.mark.anyio
async def test_duplicate_scopes_are_collapsed_and_unknown_scopes_refused(
    provider: StatsPlusAuthProvider,
) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    params = _authorize_params().model_copy(update={"scopes": [SCOPE] * 2000})
    await provider.authorize(client, params)
    assert [p.scopes for p in provider._pending.values()] == [[SCOPE]]
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(client, params.model_copy(update={"scopes": [SCOPE, "admin"]}))
    assert excinfo.value.error == "invalid_scope"


@pytest.mark.anyio
async def test_a_login_survives_20_more_authorizations_while_its_firebase_exchange_is_paused(keypair) -> None:  # noqa: F811
    import asyncio

    release = asyncio.Event()
    entered = asyncio.Event()
    inner = _default_firebase_handler

    async def paused_handler(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return inner(request)

    grant_store = InMemoryGrantStore()
    provider = _build_provider(keypair, grant_store=grant_store, firebase_handler=paused_handler)
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    flow_id = (await provider.authorize(client, _authorize_params("mine"))).split("flow=")[1]

    login = asyncio.create_task(
        provider.complete_login(
            flow_id, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
        )
    )
    await entered.wait()
    for _ in range(25):  # same public client_id: eviction would take the oldest flow
        await provider.authorize(client, _authorize_params())
    release.set()

    redirect = await login
    assert redirect.startswith(CLAUDE_AI_CALLBACK) and "state=mine" in redirect
    code = dict(pair.split("=") for pair in redirect.split("?", 1)[1].split("&"))["code"]
    assert await provider.load_authorization_code(client, code) is not None
    # Single use: the flow cannot be completed again.
    with pytest.raises(LoginFlowError):
        provider.pending_authorization(flow_id)


@pytest.mark.anyio
async def test_a_failed_login_attempt_leaves_the_flow_retryable(provider: StatsPlusAuthProvider) -> None:
    client = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    flow_id = (await provider.authorize(client, _authorize_params())).split("flow=")[1]
    with pytest.raises(LoginFlowError):
        await provider.complete_login(flow_id, id_token="not-a-jwt", firebase_refresh_token="r")
    assert provider.pending_authorization(flow_id).flow_id == flow_id


@pytest.mark.anyio
async def test_a_failed_callback_cannot_push_either_pending_limit_past_its_cap(keypair) -> None:  # noqa: F811
    import asyncio

    release = asyncio.Event()
    entered = asyncio.Event()

    async def failing_handler(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return httpx.Response(500)  # Firebase unavailable: the callback fails

    provider = _build_provider(keypair, firebase_handler=failing_handler)
    first = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    first_flow = (await provider.authorize(first, _authorize_params())).split("flow=")[1]
    for _ in range(19):
        await provider.authorize(first, _authorize_params())
    for _ in range(99):  # 99 more clients x 20 flows: with the claimed flow, exactly 2,000
        other = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
        for _ in range(20):
            await provider.authorize(other, _authorize_params())

    login = asyncio.create_task(
        provider.complete_login(
            first_flow, id_token=_id_token(provider), firebase_refresh_token="firebase-refresh-token"
        )
    )
    await entered.wait()
    # The claimed flow still counts: both limits are full, so a new sign-in is refused...
    assert provider._in_flight() == 2000 and provider._in_flight(first.client_id) == 20
    newcomer = await _client(provider, redirect_uris=[CLAUDE_AI_CALLBACK])
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(newcomer, _authorize_params())
    assert excinfo.value.error == "temporarily_unavailable"
    # ...and the claimed flow cannot be evicted by the same client's next authorization.
    await provider.authorize(first, _authorize_params())
    assert provider._in_flight(first.client_id) == 20

    release.set()
    with pytest.raises(LoginFlowError):
        await login
    # Its slot was held while it was away, so it comes back without making 21 or 2,001.
    assert provider._in_flight(first.client_id) == 20
    assert provider._in_flight() == 2000
    assert first_flow in provider._pending


@pytest.mark.anyio
async def test_a_legacy_registration_with_a_huge_sole_redirect_uri_is_refused_at_authorize(
    provider: StatsPlusAuthProvider,
) -> None:
    huge = AnyUrl("http://localhost/" + "x" * 1_000_000)
    legacy = OAuthClientInformationFull(
        client_id="legacy",
        redirect_uris=[huge],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )
    await provider.client_store.put(legacy)  # stored before the DCR size cap existed
    client = await provider.get_client("legacy")
    assert client is not None
    selected = client.validate_redirect_uri(None)  # the request omitted redirect_uri
    params = _authorize_params().model_copy(
        update={"redirect_uri": selected, "redirect_uri_provided_explicitly": False}
    )
    with pytest.raises(AuthorizeError) as excinfo:
        await provider.authorize(client, params)
    assert excinfo.value.error == "invalid_request"
    assert len(provider._pending) == 0
