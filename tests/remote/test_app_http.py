"""End-to-end HTTP tests against the Starlette app `build_remote_server` returns:
discovery, DCR, `/authorize` + PKCE, `/token`, refresh rotation and the audience
check, all over an in-process ASGI transport (no network, no real Firebase).

Firebase sign-in is exercised for real (a genuine signed JWT verified against a
`StaticJWKS`) up through `/login` and `/login/callback`; only the browser's
`signInWithRedirect` step is out of reach here and is stubbed by calling the
callback directly with a token this test mints, exactly as the login page's own
JS would post what Firebase gave it.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit, urlunsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from mcp.server.transport_security import TransportSecuritySettings

from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401
from statsplus_mcp.remote.app import build_remote_server
from statsplus_mcp.remote.clients import InMemoryClientStore
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import InMemoryGrantStore, utcnow
from statsplus_mcp.remote.issued_tokens import InMemoryIssuedTokenStore
from statsplus_mcp.remote.settings import RemoteSettings
from statsplus_mcp.remote.tokens import new_token

ISSUER = "https://mcp.statsplus.test"
# The issuer exactly as discovery serves it; RFC 9207 `iss` must equal it byte for byte.
ISSUER_IDENTIFIER = "https://mcp.statsplus.test/"


def _firebase_handler(request: httpx.Request) -> httpx.Response:
    """A Firebase exchange that always succeeds, echoing back whatever refresh token was
    presented (used by both `/login/callback`'s exchange and a `/token` refresh's). `user_id`
    is derived from the refresh token by this test module's own naming convention
    (`firebase-refresh-<n>` <-> `uid-<n>`, e.g. every `_sign_in` call here defaults to
    `firebase-refresh-1`/`uid-1`): `complete_login` requires it to match the signed-in
    `id_token`'s uid (review round 2, RR5)."""

    body = request.read().decode()
    refresh_token = dict(pair.split("=") for pair in body.split("&"))["refresh_token"]
    return httpx.Response(
        200,
        json={
            "id_token": f"id-token-for-{refresh_token}",
            "refresh_token": refresh_token,
            "expires_in": "3600",
            "user_id": "uid-" + refresh_token.removeprefix("firebase-refresh-"),
        },
    )


@pytest.fixture
def app_and_key(keypair):  # noqa: F811 (the fixture imported above)
    private_key, public_key = keypair
    settings = RemoteSettings(
        api_base_url="https://statsplus.test",
        firebase_api_key="web-api-key",
        firebase_project_id=PROJECT_ID,
        database_url="postgresql://unused",
        encryption_key=Fernet.generate_key(),
        issuer_url=ISSUER,
    )
    server = build_remote_server(
        settings=settings,
        grant_store=(grants := InMemoryGrantStore()),
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grants),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(_firebase_handler)),
    )
    return server.streamable_http_app(), private_key, server


@pytest.fixture
async def client(app_and_key):
    app, _private_key, _server = app_and_key
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as c:
        yield c


def _pkce_pair() -> tuple[str, str]:
    verifier = "a" * 64
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


async def _register_client(client: httpx.AsyncClient, redirect_uri: str | list[str]) -> dict:
    response = await client.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri] if isinstance(redirect_uri, str) else redirect_uri,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _sign_in(
    client: httpx.AsyncClient, private_key, *, redirect_uri: str, resource: str, uid: str = "uid-1"
) -> tuple[dict, str, str]:
    """Registers a client, drives /authorize -> /login -> /login/callback, and returns
    (client_info, code, code_verifier)."""

    return await _sign_in_at(
        client, private_key, ISSUER, redirect_uri=redirect_uri, resource=resource, uid=uid
    )


async def _sign_in_at(
    client: httpx.AsyncClient,
    private_key,
    issuer: str,
    *,
    redirect_uri: str,
    resource: str,
    uid: str = "uid-1",
) -> tuple[dict, str, str]:
    """`_sign_in` against a server whose issuer is `issuer`."""

    client_info = await _register_client(client, redirect_uri)
    verifier, challenge = _pkce_pair()
    authorize = await client.get(
        "/authorize",
        params={
            "client_id": client_info["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "the-state",
            "resource": resource,
        },
        follow_redirects=False,
    )
    assert authorize.status_code == 302, authorize.text
    login_url = authorize.headers["location"]
    flow_id = login_url.split("flow=")[1]

    login_page = await client.get("/login", params={"flow": flow_id})
    assert login_page.status_code == 200
    assert "signInWithRedirect" in login_page.text
    assert "signInWithPopup" not in login_page.text
    assert f"authDomain: '{urlsplit(issuer).netloc}'," in login_page.text

    id_token = _token(private_key, "key-1", uid=uid)
    callback = await client.post(
        "/login/callback", json={"flow": flow_id, "id_token": id_token, "refresh_token": "firebase-refresh-1"}
    )
    assert callback.status_code == 200, callback.text
    destination, params = _split_redirect(callback.json()["redirect"])
    assert destination == redirect_uri
    code = params.pop("code")
    assert len(code) == 1 and code[0]
    assert params == {"state": ["the-state"], "iss": [f"{issuer}/"]}
    return client_info, code[0], verifier


async def _login_page(client: httpx.AsyncClient, redirect_uri: str) -> httpx.Response:
    client_info = await _register_client(client, redirect_uri)
    _verifier, challenge = _pkce_pair()
    authorize = await client.get(
        "/authorize",
        params={
            "client_id": client_info["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{ISSUER}/mcp",
        },
        follow_redirects=False,
    )
    assert authorize.status_code == 302, authorize.text
    return await client.get(authorize.headers["location"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("redirect_uri", "heading", "asking"),
    [
        ("https://claude.ai/api/mcp/auth_callback", "Connect CourtAI to Claude", "Claude is asking"),
        (
            "https://chatgpt.com/connector_platform_oauth_redirect",
            "Connect CourtAI to ChatGPT",
            "ChatGPT is asking",
        ),
        (
            "https://www.cursor.com/agents/mcp/oauth/callback",
            "Connect CourtAI to Grok Bot",
            "Grok Bot is asking",
        ),
        (
            "https://antigravity.google/oauth-callback",
            "Connect CourtAI to Antigravity",
            "Antigravity is asking",
        ),
        ("cursor://anysphere.cursor-mcp/oauth/callback", "Connect CourtAI to Cursor", "Cursor is asking"),
        ("https://agent.meta.ai/api/hatch/oauth/callback", "Connect CourtAI to Muse", "Muse is asking"),
        ("http://localhost:8765/callback", "Connect CourtAI", "An app on this computer is asking"),
    ],
)
async def test_the_login_page_names_the_app_asking_for_access(
    client: httpx.AsyncClient, redirect_uri: str, heading: str, asking: str
) -> None:
    page = await _login_page(client, redirect_uri)
    assert page.status_code == 200
    assert f"<h1>{heading}</h1>" in page.text
    assert f'<p class="lede">{asking} to read your CourtAI' in page.text
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page.text
    assert '<link rel="icon" href="data:image/svg+xml,' in page.text
    assert '<div class="brand"><svg class="mark"' in page.text
    # The consent sentence (crf04/statsplus#255, #600): reads, saves two things and edits or deletes a Target on
    # request, never edits or deletes a Saved Filter Set.
    assert (
        "<li>It can read your CourtAI data. When you ask, it can save Targets and Saved Filter Sets, and edit or "
        "delete a Target. It never edits or deletes a Saved Filter Set.</li>"
    ) in page.text
    assert "never edits or deletes anything" not in page.text
    assert (
        "<li>New to CourtAI? Signing in creates your account. Already use it? Pick the same Google account.</li>"
    ) in page.text
    assert "Read-only" not in page.text
    assert '<a href="https://courtai.app/privacy">Privacy</a>' in page.text
    assert '<a href="https://courtai.app/terms">Terms</a>' in page.text


@pytest.mark.anyio
async def test_an_unusable_sign_in_link_gets_a_branded_page_naming_no_app(client: httpx.AsyncClient) -> None:
    page = await client.get("/login", params={"flow": "flow_no-such-flow"})
    assert page.status_code == 400
    assert page.headers["content-type"].startswith("text/html")
    assert "<h1>This sign-in link can't be used</h1>" in page.text
    assert (
        '<p class="lede">This sign-in link was already used or has expired. '
        "Go back to the app you were connecting and start again.</p>"
    ) in page.text
    assert "Claude" not in page.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({}, "Sign-in didn't complete. Please try again."),
        ("not json", "Sign-in didn't complete. Please try again."),
        (
            {"id_token": "not-a-jwt", "refresh_token": "r"},
            "We couldn't confirm your Google sign-in. Please try again.",
        ),
    ],
)
async def test_a_refused_callback_gives_a_reason_without_jargon(
    client: httpx.AsyncClient, body: dict, expected: str
) -> None:
    page = await _login_page(client, "https://claude.ai/api/mcp/auth_callback")
    flow_id = parse_qs(urlsplit(str(page.url)).query)["flow"][0]
    if isinstance(body, str):
        response = await client.post("/login/callback", content=body)
    else:
        response = await client.post("/login/callback", json={**body, "flow": flow_id})
    assert response.status_code == 400
    assert response.text == expected


def _split_redirect(url: str) -> tuple[str, dict[str, list[str]]]:
    """The redirect's destination (scheme, authority and path, without the query) and its
    query parameters."""

    parts = urlsplit(url)
    return urlunsplit(parts._replace(query="")), parse_qs(parts.query)


@pytest.mark.anyio
async def test_protected_resource_metadata(client: httpx.AsyncClient) -> None:
    response = await client.get("/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    body = response.json()
    assert body["resource"] == f"{ISSUER}/mcp"
    assert body["authorization_servers"] == [ISSUER + "/"] or body["authorization_servers"] == [ISSUER]


@pytest.mark.anyio
async def test_authorization_server_metadata(client: httpx.AsyncClient) -> None:
    response = await client.get("/.well-known/oauth-authorization-server")
    assert response.status_code == 200
    body = response.json()
    assert body["authorization_endpoint"] == f"{ISSUER}/authorize"
    assert body["token_endpoint"] == f"{ISSUER}/token"
    assert body["registration_endpoint"] == f"{ISSUER}/register"
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert "statsplus.read" in body["scopes_supported"]


@pytest.mark.anyio
async def test_calling_a_tool_without_a_token_is_401_with_www_authenticate(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"},
    )
    assert response.status_code == 401
    www_auth = response.headers["www-authenticate"]
    assert "resource_metadata=" in www_auth
    assert "/.well-known/oauth-protected-resource/mcp" in www_auth


@pytest.mark.anyio
async def test_dynamic_client_registration(client: httpx.AsyncClient) -> None:
    info = await _register_client(client, "https://claude.ai/api/mcp/auth_callback")
    assert info["client_id"]
    assert info["redirect_uris"] == ["https://claude.ai/api/mcp/auth_callback"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://chatgpt.com/connector_platform_oauth_redirect",
        "https://claude.ai/api/mcp/auth_callback",
        "https://www.cursor.com/agents/mcp/oauth/callback",
        "https://antigravity.google/oauth-callback",
        "cursor://anysphere.cursor-mcp/oauth/callback",
        "https://agent.meta.ai/api/hatch/oauth/callback",
        "http://127.0.0.1:54123/callback",
    ],
)
async def test_registration_accepts_each_supported_client_callback(
    client: httpx.AsyncClient, redirect_uri: str
) -> None:
    info = await _register_client(client, redirect_uri)
    assert info["redirect_uris"] == [redirect_uri]


@pytest.mark.anyio
async def test_registration_accepts_cursors_three_callbacks_together(client: httpx.AsyncClient) -> None:
    """Cursor sends all three in one request, so refusing any one of them stops its sign-in."""

    callbacks = [
        "cursor://anysphere.cursor-mcp/oauth/callback",
        "https://www.cursor.com/agents/mcp/oauth/callback",
        "http://localhost:8787/callback",
    ]
    response = await client.post(
        "/register",
        json={
            "client_name": "Cursor",
            "redirect_uris": callbacks,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["redirect_uris"] == callbacks


@pytest.mark.anyio
@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://chatgpt.com.evil.example/connector_platform_oauth_redirect",
        "https://chatgpt.com/connector_platform_oauth_redirect/steal",
        "https://chatgpt.com/some/other/path",
    ],
)
async def test_registration_refuses_a_chatgpt_lookalike(client: httpx.AsyncClient, redirect_uri: str) -> None:
    response = await client.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


@pytest.mark.anyio
async def test_authorization_server_metadata_advertises_issuer_identification(
    client: httpx.AsyncClient,
) -> None:
    metadata = (await client.get("/.well-known/oauth-authorization-server")).json()
    assert metadata["issuer"] == "https://mcp.statsplus.test/"
    assert metadata["authorization_response_iss_parameter_supported"] is True
    resource = (await client.get("/.well-known/oauth-protected-resource/mcp")).json()
    assert resource["authorization_servers"] == ["https://mcp.statsplus.test/"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://chatgpt.com/connector_platform_oauth_redirect",
        "https://claude.ai/api/mcp/auth_callback",
        "https://www.cursor.com/agents/mcp/oauth/callback",
        "https://antigravity.google/oauth-callback",
        "cursor://anysphere.cursor-mcp/oauth/callback",
        "https://agent.meta.ai/api/hatch/oauth/callback",
        "http://127.0.0.1:54123/callback",
    ],
)
async def test_sign_in_returns_code_state_and_issuer_to_the_exact_callback(
    client: httpx.AsyncClient, app_and_key, redirect_uri: str
) -> None:
    _, private_key, _ = app_and_key
    # `_sign_in` asserts the destination is exactly `redirect_uri` and the query is exactly
    # code + state + iss.
    _, code, _ = await _sign_in(client, private_key, redirect_uri=redirect_uri, resource=f"{ISSUER}/mcp")
    assert code


@pytest.mark.anyio
async def test_a_client_registered_for_codes_only_can_still_refresh(client: httpx.AsyncClient) -> None:
    """Antigravity registers `grant_types: ["authorization_code"]`, then refreshes hourly."""

    response = await client.post(
        "/register",
        json={
            "redirect_uris": ["https://antigravity.google/oauth-callback"],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["grant_types"] == ["authorization_code", "refresh_token"]
    refused = await client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": "unknown",
            "client_id": response.json()["client_id"],
        },
    )
    # Past the client's grant-type check: only the made-up token is refused.
    assert refused.json()["error"] == "invalid_grant"


@pytest.mark.anyio
async def test_the_antigravity_sign_in_page_says_where_the_code_may_be_pasted(
    client: httpx.AsyncClient,
) -> None:
    warning = "Paste the code you get only into Antigravity, never into a website or a message."
    assert warning in (await _login_page(client, "https://antigravity.google/oauth-callback")).text
    assert "Paste the code" not in (await _login_page(client, "https://claude.ai/api/mcp/auth_callback")).text


async def _authorize(
    client: httpx.AsyncClient, client_id: str, redirect_uri: str, **extra: str
) -> httpx.Response:
    _verifier, challenge = _pkce_pair()
    return await client.get(
        "/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "the-state",
            **extra,
        },
        follow_redirects=False,
    )


@pytest.mark.anyio
async def test_an_sdk_authorize_error_reaches_the_exact_callback_with_the_issuer(
    client: httpx.AsyncClient,
) -> None:
    callback = "https://chatgpt.com/connector_platform_oauth_redirect"
    client_info = await _register_client(client, callback)
    response = await _authorize(client, client_info["client_id"], callback, scope="not-a-scope")
    assert response.status_code == 302
    destination, params = _split_redirect(response.headers["location"])
    assert destination == "https://chatgpt.com/connector_platform_oauth_redirect"
    assert params.pop("error_description")
    assert params == {
        "error": ["invalid_scope"],
        "state": ["the-state"],
        "iss": ["https://mcp.statsplus.test/"],
    }


@pytest.mark.anyio
async def test_authorize_to_sign_in_does_not_carry_the_issuer(client: httpx.AsyncClient) -> None:
    callback = "https://chatgpt.com/connector_platform_oauth_redirect"
    client_info = await _register_client(client, callback)
    response = await _authorize(client, client_info["client_id"], callback, resource=f"{ISSUER}/mcp")
    assert response.status_code == 302
    destination, params = _split_redirect(response.headers["location"])
    assert destination == "https://mcp.statsplus.test/login"
    assert list(params) == ["flow"]


@pytest.mark.anyio
async def test_an_unknown_client_gets_a_direct_error_without_a_redirect(client: httpx.AsyncClient) -> None:
    response = await _authorize(
        client, "no-such-client", "https://chatgpt.com/connector_platform_oauth_redirect"
    )
    assert response.status_code == 400
    assert "location" not in response.headers
    assert response.json()["error"] == "invalid_request"


@pytest.mark.anyio
async def test_an_unregistered_redirect_gets_a_direct_error_without_a_redirect(
    client: httpx.AsyncClient,
) -> None:
    client_info = await _register_client(client, "https://chatgpt.com/connector_platform_oauth_redirect")
    response = await _authorize(client, client_info["client_id"], "https://claude.ai/api/mcp/auth_callback")
    assert response.status_code == 400
    assert "location" not in response.headers
    assert response.json()["error"] == "invalid_request"


@pytest.mark.anyio
async def test_registration_refuses_an_unlisted_redirect_uri(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/register",
        json={
            "redirect_uris": ["https://evil.example/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


@pytest.mark.anyio
async def test_authorize_with_pkce_through_login_to_a_token(client: httpx.AsyncClient, app_and_key) -> None:
    _app, private_key, _server = app_and_key
    resource = f"{ISSUER}/mcp"
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    client_info, code, verifier = await _sign_in(
        client, private_key, redirect_uri=redirect_uri, resource=resource
    )

    token_response = await client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_info["client_id"],
            "code_verifier": verifier,
        },
    )
    assert token_response.status_code == 200, token_response.text
    body = token_response.json()
    assert body["token_type"] == "Bearer"
    assert body["access_token"]
    assert body["refresh_token"]
    assert body["scope"] == "statsplus.read"
    # A mutation that changed `ACCESS_TOKEN_TTL` (review round 2, RR7) still passed every other
    # test: nothing asserted the number itself.
    assert body["expires_in"] == 3600


@pytest.mark.anyio
async def test_token_endpoint_refuses_the_wrong_pkce_verifier(client: httpx.AsyncClient, app_and_key) -> None:
    _app, private_key, _server = app_and_key
    resource = f"{ISSUER}/mcp"
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    client_info, code, _verifier = await _sign_in(
        client, private_key, redirect_uri=redirect_uri, resource=resource
    )

    token_response = await client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_info["client_id"],
            "code_verifier": "wrong-verifier-wrong-verifier-wrong-verifier-00",
        },
    )
    assert token_response.status_code == 400
    assert token_response.json()["error"] == "invalid_grant"


@pytest.mark.anyio
async def test_refresh_rotation_over_http_refuses_the_old_token(
    client: httpx.AsyncClient, app_and_key
) -> None:
    _app, private_key, _server = app_and_key
    resource = f"{ISSUER}/mcp"
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    client_info, code, verifier = await _sign_in(
        client, private_key, redirect_uri=redirect_uri, resource=resource
    )
    tokens = (
        await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_info["client_id"],
                "code_verifier": verifier,
            },
        )
    ).json()

    refreshed = await client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_info["client_id"],
        },
    )
    assert refreshed.status_code == 200, refreshed.text
    new_tokens = refreshed.json()
    assert new_tokens["refresh_token"] != tokens["refresh_token"]

    reused = await client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_info["client_id"],
        },
    )
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"


@pytest.mark.anyio
async def test_audience_mismatch_is_refused_at_authorize(client: httpx.AsyncClient) -> None:
    client_info = await _register_client(client, "https://claude.ai/api/mcp/auth_callback")
    _verifier, challenge = _pkce_pair()
    response = await client.get(
        "/authorize",
        params={
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": "https://not-this-server.example/mcp",
        },
        follow_redirects=False,
    )
    # invalid_target has a registered client + redirect_uri, so the SDK redirects with the error.
    assert response.status_code == 302
    destination, params = _split_redirect(response.headers["location"])
    assert destination == "https://claude.ai/api/mcp/auth_callback"
    assert params["error"] == ["invalid_target"]
    assert params["iss"] == ["https://mcp.statsplus.test/"]


async def _grant_id(provider) -> str:
    grant = await provider.grant_store.create(
        uid="uid-1",
        client_id="someone",
        scopes=("statsplus.read",),
        resource=None,
        encrypted_refresh_token=b"unused",
        refresh_token_hash=new_token("hash"),
        now=utcnow(),
    )
    return grant.id


@pytest.mark.anyio
async def test_a_token_issued_for_a_different_resource_is_refused_on_a_tool_call(
    client: httpx.AsyncClient, app_and_key
) -> None:
    """The audience check (RFC 8707): `AuthSettings.validate_token_resource=True` means the
    bearer middleware refuses a token minted for another resource, exercised here by minting
    one directly against the provider (an already-obtained real token is always for this
    resource; a forged/foreign one is what this guards against)."""

    _app, _private_key, server = app_and_key
    # The running app's own provider, to mint a token for a resource other than this server's.
    provider = server._auth_server_provider
    foreign_token = await provider._mint_access_token(
        client_id="someone",
        uid="uid-1",
        scopes=["statsplus.read"],
        resource="https://foreign.example/mcp",
        grant_id=await _grant_id(provider),
    )

    response = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
            "Authorization": f"Bearer {foreign_token.token}",
        },
    )
    assert response.status_code == 401


# --- Review round 1, R6: one test per surviving mutation -------------------------------------


@pytest.mark.anyio
async def test_a_token_without_the_required_scope_is_refused_on_a_tool_call(
    client: httpx.AsyncClient, app_and_key
) -> None:
    """`AuthSettings(required_scopes=[SCOPE])` (`remote/app.py`): a mutation that passed `[]`
    instead still passed every other test, since every token this server itself issues already
    carries `statsplus.read`. Minting one without it directly against the provider is what
    catches that: the bearer middleware must refuse it regardless."""

    _app, _private_key, server = app_and_key
    provider = server._auth_server_provider
    scopeless_token = await provider._mint_access_token(
        client_id="someone",
        uid="uid-1",
        scopes=[],
        resource=f"{ISSUER}/mcp",
        grant_id=await _grant_id(provider),
    )

    response = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
            "Authorization": f"Bearer {scopeless_token.token}",
        },
    )
    # A valid but under-scoped token is 403 (insufficient_scope), not 401 (missing/invalid token).
    assert response.status_code == 403


@pytest.mark.anyio
async def test_refresh_token_expiry_is_enforced_at_the_token_endpoint(
    client: httpx.AsyncClient, app_and_key
) -> None:
    """The SDK's own `TokenHandler` refuses an expired refresh token (RFC 6749 §10.5) before
    ever reaching `exchange_refresh_token`; a mutation that dropped that SDK-side check (or
    stopped wiring `expires_at` through `load_refresh_token`) still passed every other test,
    since none of them waits out the grant's real 30-day idle expiry. Signing in with the
    provider's clock already 31 days in the past gives a grant whose `expires_at` is already
    behind real wall-clock time, without waiting."""

    _app, private_key, server = app_and_key
    provider = server._auth_server_provider
    provider._clock = lambda: datetime.now(UTC) - timedelta(days=31)
    try:
        resource = f"{ISSUER}/mcp"
        redirect_uri = "https://claude.ai/api/mcp/auth_callback"
        client_info, code, verifier = await _sign_in(
            client, private_key, redirect_uri=redirect_uri, resource=resource
        )
    finally:
        provider._clock = lambda: datetime.now(UTC)

    tokens = (
        await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_info["client_id"],
                "code_verifier": verifier,
            },
        )
    ).json()

    refreshed = await client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_info["client_id"],
        },
    )
    assert refreshed.status_code == 400
    assert refreshed.json()["error"] == "invalid_grant"


# --- Legacy URL (2026-10-17: the server moved from its Railway address to mcp.courtai.app) ---

LEGACY_ISSUER = "https://statsplus-mcp-legacy.test"


def _server(
    key_pair, issuer: str, grant_store, client_store, issued_token_store, legacy: tuple[str, ...] = ()
):
    _private_key, public_key = key_pair
    settings = RemoteSettings(
        api_base_url="https://statsplus.test",
        firebase_api_key="web-api-key",
        firebase_project_id=PROJECT_ID,
        database_url="postgresql://unused",
        encryption_key=ENCRYPTION_KEY,
        issuer_url=issuer,
        legacy_issuer_urls=legacy,
    )
    server = build_remote_server(
        settings=settings,
        grant_store=grant_store,
        client_store=client_store,
        issued_token_store=issued_token_store,
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(_firebase_handler)),
    )
    return server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )


ENCRYPTION_KEY = Fernet.generate_key()


async def _initialize(client: httpx.AsyncClient, access_token: str) -> httpx.Response:
    """An MCP `initialize`: the first request a connector makes after sign-in."""

    return await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers={
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
            "Authorization": f"Bearer {access_token}",
        },
    )


@pytest.mark.anyio
async def test_a_grant_made_under_the_legacy_url_keeps_working_after_the_move(keypair) -> None:  # noqa: F811
    """Production on 2026-10-17: connectors signed in under the Railway URL refreshed fine after
    STATSPLUS_ISSUER_URL moved, but every tool call was 401 because the refreshed token still
    named the old resource. Sign in on the old server, then refresh and call a tool on the new
    one, sharing the same stores, exactly as the redeploy did."""

    private_key, _public_key = keypair
    grants, clients = InMemoryGrantStore(), InMemoryClientStore()
    issued = InMemoryIssuedTokenStore(grants)
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"

    old_app = _server(keypair, LEGACY_ISSUER, grants, clients, issued)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=old_app), base_url=LEGACY_ISSUER) as old:
        client_info, code, verifier = await _sign_in_at(
            old, private_key, LEGACY_ISSUER, redirect_uri=redirect_uri, resource=f"{LEGACY_ISSUER}/mcp"
        )
        tokens = (
            await old.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_info["client_id"],
                    "code_verifier": verifier,
                },
            )
        ).json()

    new_app = _server(keypair, ISSUER, grants, clients, issued, legacy=(LEGACY_ISSUER,))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=new_app), base_url=LEGACY_ISSUER) as new:
        refreshed = await new.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": client_info["client_id"],
                "resource": f"{LEGACY_ISSUER}/mcp",
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        async with new_app.router.lifespan_context(new_app):
            response = await _initialize(new, refreshed.json()["access_token"])

    assert response.status_code == 200, response.text


@pytest.mark.anyio
async def test_a_new_sign_in_from_the_legacy_url_reaches_a_tool_call(keypair) -> None:  # noqa: F811
    """A connector added from the old Railway link sends that URL as its `resource`; with the
    old URL configured as legacy, sign-in succeeds and the token works on a tool call."""

    private_key, _public_key = keypair
    app = _server(
        keypair,
        ISSUER,
        (grants := InMemoryGrantStore()),
        InMemoryClientStore(),
        InMemoryIssuedTokenStore(grants),
        legacy=(LEGACY_ISSUER,),
    )
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LEGACY_ISSUER) as client:
        client_info, code, verifier = await _sign_in_at(
            client, private_key, ISSUER, redirect_uri=redirect_uri, resource=f"{LEGACY_ISSUER}/mcp"
        )
        tokens = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_info["client_id"],
                "code_verifier": verifier,
            },
        )
        assert tokens.status_code == 200, tokens.text
        async with app.router.lifespan_context(app):
            response = await _initialize(client, tokens.json()["access_token"])

    assert response.status_code == 200, response.text


@pytest.mark.anyio
async def test_the_legacy_url_is_refused_when_it_is_not_configured(keypair) -> None:  # noqa: F811
    app = _server(
        keypair,
        ISSUER,
        (grants := InMemoryGrantStore()),
        InMemoryClientStore(),
        InMemoryIssuedTokenStore(grants),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ISSUER) as client:
        client_info = await _register_client(client, "https://claude.ai/api/mcp/auth_callback")
        _verifier, challenge = _pkce_pair()
        response = await client.get(
            "/authorize",
            params={
                "client_id": client_info["client_id"],
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{LEGACY_ISSUER}/mcp",
            },
            follow_redirects=False,
        )
    _destination, params = _split_redirect(response.headers["location"])
    assert params["error"] == ["invalid_target"]


class _MemoryTokenStorage:
    def __init__(self) -> None:
        self.tokens = None
        self.client_info = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens) -> None:
        self.tokens = tokens

    async def get_client_info(self):
        return self.client_info

    async def set_client_info(self, client_info) -> None:
        self.client_info = client_info


@pytest.mark.anyio
async def test_the_sdk_client_signs_in_from_the_legacy_url_and_initializes(keypair) -> None:  # noqa: F811
    """Review round 1 of the legacy alias: the MCP SDK's own OAuth client checks that the
    protected-resource metadata names the URL it connected to, so with only the current
    resource advertised it stopped at discovery. Drive that client from the legacy URL through
    discovery, registration, /authorize, /login/callback and /token to an `initialize`."""

    import httpx2
    from mcp.client.auth.oauth2 import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

    private_key, _public_key = keypair
    app = _server(
        keypair,
        ISSUER,
        (grants := InMemoryGrantStore()),
        InMemoryClientStore(),
        InMemoryIssuedTokenStore(grants),
        legacy=(LEGACY_ISSUER,),
    )
    callback = "http://localhost:8765/callback"
    result: dict[str, AuthorizationCodeResult] = {}
    authorize_urls: list[str] = []

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
    ):

        async def redirect_handler(authorize_url: str) -> None:
            # The browser's part: /authorize -> /login -> Firebase -> /login/callback.
            authorize_urls.append(authorize_url)
            login = await http.get(authorize_url, follow_redirects=False)
            assert login.status_code == 302, login.text
            flow_id = login.headers["location"].split("flow=")[1]
            done = await http.post(
                f"{ISSUER}/login/callback",
                json={
                    "flow": flow_id,
                    "id_token": _token(private_key, "key-1", uid="uid-1"),
                    "refresh_token": "firebase-refresh-1",
                },
            )
            assert done.status_code == 200, done.text
            _destination, params = _split_redirect(done.json()["redirect"])
            result["code"] = AuthorizationCodeResult(
                code=params["code"][0], state=params["state"][0], iss=params["iss"][0]
            )

        async def callback_handler() -> AuthorizationCodeResult:
            return result["code"]

        auth = OAuthClientProvider(
            server_url=f"{LEGACY_ISSUER}/mcp",
            client_metadata=OAuthClientMetadata(redirect_uris=[callback]),
            storage=_MemoryTokenStorage(),
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
        )
        response = await http.post(
            f"{LEGACY_ISSUER}/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            headers={"Accept": "application/json, text/event-stream"},
            auth=auth,
        )

    assert response.status_code == 200, response.text
    assert parse_qs(urlsplit(authorize_urls[0]).query)["resource"] == [f"{LEGACY_ISSUER}/mcp"]


@pytest.mark.anyio
async def test_discovery_on_the_legacy_host_names_the_legacy_resource(keypair) -> None:  # noqa: F811
    app = _server(
        keypair,
        ISSUER,
        (grants := InMemoryGrantStore()),
        InMemoryClientStore(),
        InMemoryIssuedTokenStore(grants),
        legacy=(LEGACY_ISSUER,),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=LEGACY_ISSUER
        ) as legacy:
            legacy_metadata = (await legacy.get("/.well-known/oauth-protected-resource/mcp")).json()
            legacy_challenge = (await legacy.post("/mcp", json={})).headers["www-authenticate"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ISSUER) as current:
            current_metadata = (await current.get("/.well-known/oauth-protected-resource/mcp")).json()
            current_challenge = (await current.post("/mcp", json={})).headers["www-authenticate"]

    assert legacy_metadata["resource"] == "https://statsplus-mcp-legacy.test/mcp"
    assert legacy_metadata["authorization_servers"] == ["https://mcp.statsplus.test/"]
    assert (
        'resource_metadata="https://statsplus-mcp-legacy.test/.well-known/oauth-protected-resource/mcp"'
        in legacy_challenge
    )
    assert current_metadata["resource"] == "https://mcp.statsplus.test/mcp"
    assert (
        'resource_metadata="https://mcp.statsplus.test/.well-known/oauth-protected-resource/mcp"'
        in current_challenge
    )


def _proxy_app(handler):
    settings = RemoteSettings(
        api_base_url="https://statsplus.test",
        firebase_api_key="web-api-key",
        firebase_project_id=PROJECT_ID,
        database_url="postgresql://unused",
        encryption_key=Fernet.generate_key(),
        issuer_url=ISSUER,
    )
    server = build_remote_server(
        settings=settings,
        grant_store=(grants := InMemoryGrantStore()),
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grants),
        jwks=StaticJWKS({}),
        auth_proxy_http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return httpx.ASGITransport(app=server.streamable_http_app())


@pytest.mark.anyio
async def test_auth_proxy_forwards_path_and_query_to_firebase_and_returns_its_answer():
    seen: list[httpx.Request] = []

    def firebase(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            404 if request.url.path.endswith("missing.js") else 200,
            content=gzip.compress(b"<html>handler</html>"),
            headers={
                "content-type": "text/html; charset=utf-8",
                "content-encoding": "gzip",
                "set-cookie": "upstream=1",
                "cache-control": "no-store",
            },
        )

    async with httpx.AsyncClient(transport=_proxy_app(firebase), base_url=ISSUER) as c:
        handler = await c.get("/__/auth/handler", params={"apiKey": "k", "authType": "signInViaRedirect"})
        missing = await c.get("/__/auth/iframe/missing.js")

    assert str(seen[0].url) == (
        f"https://{PROJECT_ID}.firebaseapp.com/__/auth/handler?apiKey=k&authType=signInViaRedirect"
    )
    assert str(seen[1].url) == f"https://{PROJECT_ID}.firebaseapp.com/__/auth/iframe/missing.js"
    assert handler.status_code == 200
    assert handler.text == "<html>handler</html>"
    assert handler.headers["content-type"] == "text/html; charset=utf-8"
    assert handler.headers["cache-control"] == "no-store"
    assert "set-cookie" not in handler.headers
    assert "content-encoding" not in handler.headers
    assert missing.status_code == 404


@pytest.mark.anyio
async def test_auth_proxy_answers_502_when_firebase_is_unreachable():
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    async with httpx.AsyncClient(transport=_proxy_app(down), base_url=ISSUER) as c:
        response = await c.get("/__/auth/handler")

    assert response.status_code == 502
    assert response.text == "Google sign-in is temporarily unavailable. Please try again in a minute."


@pytest.mark.anyio
@pytest.mark.parametrize(
    "path",
    [
        "/__/auth/",
        "/__/auth/..%2F..%2Fx",
        "/__/auth/%2E%2E/x",
        "/__/auth/a%2F..%2Fx",
        "/__/auth/..%5Cx",
    ],
)
async def test_auth_proxy_refuses_paths_that_could_leave_the_auth_prefix(path):
    seen: list[httpx.Request] = []

    def firebase(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"leaked")

    async with httpx.AsyncClient(transport=_proxy_app(firebase), base_url=ISSUER) as c:
        response = await c.get(path)

    assert response.status_code == 404
    assert seen == []


# -- input bounds and rate limits on the unauthenticated endpoints --------------------------

# Registration bodies as the real clients send them (small: a name, a callback, a few flags).
_REAL_REGISTRATIONS = {
    "claude": {
        "client_name": "Claude",
        "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": "statsplus.read",
    },
    "chatgpt": {
        "client_name": "ChatGPT",
        "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "client_secret_post",
    },
    "grok-bot": {
        "client_name": "Cursor",
        "redirect_uris": ["https://www.cursor.com/agents/mcp/oauth/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    },
    "claude-code": {
        "client_name": "Claude Code (statsplus)",
        "redirect_uris": ["http://localhost:54123/callback", "http://127.0.0.1:54123/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "software_id": "claude-code",
        "software_version": "2.1.0",
    },
}


@pytest.mark.anyio
@pytest.mark.parametrize("name", sorted(_REAL_REGISTRATIONS))
async def test_real_client_registrations_still_succeed(client: httpx.AsyncClient, name: str) -> None:
    response = await client.post("/register", json=_REAL_REGISTRATIONS[name])
    assert response.status_code == 201, response.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "override",
    [
        {"client_name": "x" * 101},
        {"redirect_uris": [f"http://localhost:{n}/cb" for n in range(6)]},
        {"redirect_uris": ["http://localhost/" + "a" * 2100]},
        {"software_id": "x" * 5000},
    ],
    ids=["name-101", "six-redirects", "long-redirect", "document-over-4kb"],
)
async def test_oversized_registration_is_invalid_client_metadata(
    client: httpx.AsyncClient, override: dict
) -> None:
    body = {**_REAL_REGISTRATIONS["claude-code"], **override}
    response = await client.post("/register", json=body)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client_metadata"


@pytest.mark.anyio
async def test_a_100_character_client_name_is_still_accepted(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/register", json={**_REAL_REGISTRATIONS["claude"], "client_name": "x" * 100}
    )
    assert response.status_code == 201


@pytest.mark.anyio
async def test_an_oversized_state_is_refused_without_creating_a_login(client: httpx.AsyncClient) -> None:
    callback = "https://claude.ai/api/mcp/auth_callback"
    client_info = await _register_client(client, callback)
    response = await _authorize(
        client, client_info["client_id"], callback, resource=f"{ISSUER}/mcp", state="s" * 513
    )
    assert response.status_code == 302
    destination, params = _split_redirect(response.headers["location"])
    assert destination == callback
    assert params["error"] == ["invalid_request"]
    assert "flow" not in params


@pytest.mark.anyio
async def test_a_512_byte_state_still_reaches_sign_in(client: httpx.AsyncClient) -> None:
    callback = "https://claude.ai/api/mcp/auth_callback"
    client_info = await _register_client(client, callback)
    response = await _authorize(
        client, client_info["client_id"], callback, resource=f"{ISSUER}/mcp", state="s" * 512
    )
    assert response.status_code == 302
    assert response.headers["location"].startswith("https://mcp.statsplus.test/login?flow=")


@pytest.mark.anyio
async def test_a_3mb_client_name_is_refused_before_it_is_parsed(client: httpx.AsyncClient) -> None:
    body = {**_REAL_REGISTRATIONS["claude"], "client_name": "x" * 3_000_000}
    response = await client.post("/register", json=body)
    assert response.status_code == 413


@pytest.mark.anyio
async def test_register_is_rate_limited_per_ip_with_429_and_retry_after(client: httpx.AsyncClient) -> None:
    body = _REAL_REGISTRATIONS["claude"]
    statuses = [(await client.post("/register", json=body)).status_code for _ in range(11)]
    assert statuses == [201] * 10 + [429]
    limited = await client.post("/register", json=body)
    assert limited.json()["error"] == "temporarily_unavailable"
    assert int(limited.headers["retry-after"]) >= 1
    # A different caller, as the trusted proxy reports it, has its own bucket.
    other = await client.post("/register", json=body, headers={"x-forwarded-for": "203.0.113.9"})
    assert other.status_code == 201


@pytest.mark.anyio
async def test_a_forged_leading_forwarded_for_entry_does_not_escape_the_limit(
    client: httpx.AsyncClient,
) -> None:
    body = _REAL_REGISTRATIONS["claude"]
    statuses = []
    for n in range(11):
        forged = {"x-forwarded-for": f"198.51.100.{n}, 203.0.113.7"}
        statuses.append((await client.post("/register", json=body, headers=forged)).status_code)
    assert statuses == [201] * 10 + [429]


@pytest.mark.anyio
async def test_get_authorize_with_an_oversized_code_challenge_is_refused(client: httpx.AsyncClient) -> None:
    callback = "https://claude.ai/api/mcp/auth_callback"
    client_info = await _register_client(client, callback)
    response = await client.get(
        "/authorize",
        params={
            "client_id": client_info["client_id"],
            "redirect_uri": callback,
            "response_type": "code",
            "code_challenge": "a" * 5000,
            "code_challenge_method": "S256",
            "resource": f"{ISSUER}/mcp",
        },
        follow_redirects=False,
    )
    _, params = _split_redirect(response.headers["location"])
    assert params["error"] == ["invalid_request"]
    assert "flow" not in params


@pytest.mark.anyio
async def test_post_authorize_with_an_oversized_challenge_or_2000_scopes(
    client: httpx.AsyncClient, app_and_key
) -> None:
    _app, _key, server = app_and_key
    callback = "https://claude.ai/api/mcp/auth_callback"
    client_info = await _register_client(client, callback)
    _verifier, challenge = _pkce_pair()
    form = {
        "client_id": client_info["client_id"],
        "redirect_uri": callback,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": f"{ISSUER}/mcp",
    }
    bad = await client.post("/authorize", data={**form, "code_challenge": "a" * 20_000})
    _, params = _split_redirect(bad.headers["location"])
    assert params["error"] == ["invalid_request"]

    many = await client.post("/authorize", data={**form, "scope": " ".join(["statsplus.read"] * 2000)})
    assert many.status_code == 302
    assert many.headers["location"].startswith("https://mcp.statsplus.test/login?flow=")
    # What the server retained for that login: one scope, not 2,000.
    pending = list(server._auth_server_provider._pending.values())
    assert [p.scopes for p in pending] == [["statsplus.read"]]


# Representative custom-app registrations. One connector ID on all three Google hosts.
def gemini_redirects(connector: str = "0123456789abcdef01234567") -> list[str]:
    return [
        f"https://oauth-redirect{host}.googleusercontent.com/{path}/user_bound_custom-mcp-{connector}"
        for path in ("r", "a")
        for host in ("", "-sandbox", "-test")
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "state",
    ["s" * 1019, "s" * 2048, "s" * 2046 + "é"],
    ids=["observed-size", "2048-ascii", "2048-multibyte"],
)
async def test_gemini_state_round_trips_through_sign_in(
    client: httpx.AsyncClient, app_and_key, state: str
) -> None:
    _app, private_key, _server = app_and_key
    urls = gemini_redirects()
    info = await _register_client(client, urls)
    response = await _authorize(client, info["client_id"], urls[0], resource=f"{ISSUER}/mcp", state=state)
    assert response.status_code == 302
    destination, params = _split_redirect(response.headers["location"])
    assert destination == f"{ISSUER}/login"
    callback = await client.post(
        "/login/callback",
        json={
            "flow": params["flow"][0],
            "id_token": _token(private_key, "key-1", uid="uid-1"),
            "refresh_token": "firebase-refresh-1",
        },
    )
    assert callback.status_code == 200
    destination, params = _split_redirect(callback.json()["redirect"])
    assert destination == urls[0]
    assert params["code"][0]
    assert params["state"] == [state]


@pytest.mark.anyio
async def test_gemini_refuses_a_2049_byte_state(client: httpx.AsyncClient) -> None:
    urls = gemini_redirects()
    info = await _register_client(client, urls)
    response = await _authorize(client, info["client_id"], urls[0], state="s" * 2047 + "é")
    assert response.status_code == 302
    destination, params = _split_redirect(response.headers["location"])
    assert destination == urls[0]
    assert params["error"] == ["invalid_request"]
    assert params["error_description"] == ["state is longer than 2048 bytes"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "connector", ["0123456789abcdef01234567", "123456789012345678901-mcp_statsplus_test"]
)
async def test_gemini_consent_and_redirect_binding(client: httpx.AsyncClient, connector: str) -> None:
    urls = gemini_redirects(connector)
    info = await _register_client(client, urls[::-1])
    assert sorted(info["redirect_uris"]) == sorted(urls)
    for url in urls:
        authorize = await _authorize(client, info["client_id"], url)
        assert authorize.status_code == 302
        page = await client.get(authorize.headers["location"])
        assert "<h1>Connect CourtAI to Gemini</h1>" in page.text
    other = await _authorize(client, info["client_id"], gemini_redirects("ffffffffffffffffffffffff")[0])
    assert other.status_code == 400
    assert "location" not in other.headers


@pytest.mark.anyio
@pytest.mark.parametrize(
    "urls",
    [
        gemini_redirects()[:-1],
        [*gemini_redirects(), gemini_redirects()[0]],
        [*gemini_redirects()[:5], gemini_redirects()[0]],
        [*gemini_redirects()[:5], gemini_redirects("ffffffffffffffffffffffff")[5]],
        [*gemini_redirects()[:5], "http://localhost:1234/callback"],
        [
            u.replace(".googleusercontent.com", ".googleusercontent.com.example.org")
            for u in gemini_redirects()
        ],
        [u.replace("https://", "http://") for u in gemini_redirects()],
        [u.replace("https://", "https://user@") for u in gemini_redirects()],
        [u.replace("user_bound_custom-mcp-", "other-") for u in gemini_redirects()],
        gemini_redirects("123456789012345678901-elsewhere_com"),
        gemini_redirects("0123456789abcdef01234567/other"),
        gemini_redirects("0123456789abcdef01234567?redirect=elsewhere"),
        gemini_redirects("0123456789abcdef01234567#fragment"),
        gemini_redirects("z" * 24),
        gemini_redirects("*"),
    ],
)
async def test_gemini_dcr_rejects_incomplete_or_untrusted_sets(
    client: httpx.AsyncClient, urls: list[str]
) -> None:
    result = await client.post(
        "/register",
        json={"client_name": "Gemini", "redirect_uris": urls, "token_endpoint_auth_method": "none"},
    )
    assert result.status_code == 400
    assert result.json()["error"] in ("invalid_client_metadata", "invalid_redirect_uri")
