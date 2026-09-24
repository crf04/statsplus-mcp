"""A real Streamable HTTP tool call, end to end, over the ASGI app: two viewers
sign in, and each `get_slate` call reaches the fixture `/api` transport bearing
that grant's own Firebase ID token - never the other viewer's, and never an
owner-style static token (Seam 2 of the parallel contract).
"""

from __future__ import annotations

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.transport_security import TransportSecuritySettings

from fixture_api import load
from remote.test_app_http import _pkce_pair, _register_client
from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401
from statsplus_mcp.remote.app import build_remote_server
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.settings import RemoteSettings

ISSUER = "https://mcp.statsplus.test"


def _firebase_handler(request: httpx.Request) -> httpx.Response:
    # Each grant's decrypted Firebase refresh token names the ID token it gets back,
    # so a captured Authorization header traces straight back to whose sign-in it was.
    body = request.read().decode()
    refresh_token = dict(pair.split("=") for pair in body.split("&"))["refresh_token"]
    return httpx.Response(
        200,
        json={
            "id_token": f"id-token-for-{refresh_token}",
            "refresh_token": refresh_token,
            "expires_in": "3600",
        },
    )


@pytest.fixture
def api_calls():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=load("slate-2026-04-10.json"))

    return calls, handler


@pytest.fixture
def app_and_key(keypair, api_calls):  # noqa: F811 (the fixture imported above)
    _calls, api_handler = api_calls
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
        grant_store=InMemoryGrantStore(),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(_firebase_handler)),
        api_transport=httpx.MockTransport(api_handler),
    )
    # The fixture's issuer host (mcp.statsplus.test) is synthetic, so DNS-rebinding
    # protection (which only auto-allows loopback hosts) is disabled for this test app.
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    return app, private_key


async def _sign_in_and_get_token(app, private_key, *, uid: str, firebase_refresh_token: str) -> str:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as client:
        client_info = await _register_client(client, "https://claude.ai/api/mcp/auth_callback")
        verifier, challenge = _pkce_pair()
        authorize = await client.get(
            "/authorize",
            params={
                "client_id": client_info["client_id"],
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{ISSUER}/mcp",
            },
            follow_redirects=False,
        )
        flow_id = authorize.headers["location"].split("flow=")[1]
        callback = await client.post(
            "/login/callback",
            json={
                "flow": flow_id,
                "id_token": _token(private_key, "key-1", uid=uid),
                "refresh_token": firebase_refresh_token,
            },
        )
        redirect_url = callback.json()["redirect"]
        code = dict(pair.split("=") for pair in redirect_url.split("?", 1)[1].split("&"))["code"]
        token_response = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "client_id": client_info["client_id"],
                "code_verifier": verifier,
            },
        )
        return token_response.json()["access_token"]


async def _call_get_slate(app, access_token: str) -> None:
    http_client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),  # type: ignore[attr-defined]
        base_url=ISSUER,
        headers={"Authorization": f"Bearer {access_token}"},
    )
    async with (
        streamable_http_client(f"{ISSUER}/mcp", http_client=http_client) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        await session.call_tool("get_slate", {"date": "2026-04-10"})


@pytest.mark.anyio
async def test_two_viewers_tool_calls_carry_their_own_id_token(app_and_key, api_calls) -> None:
    app, private_key = app_and_key
    calls, _handler = api_calls

    # The Streamable HTTP session manager needs its task group running, which Starlette
    # normally starts from the ASGI lifespan protocol; an ASGITransport client alone
    # never sends it, so the app's lifespan is entered explicitly here.
    async with app.router.lifespan_context(app):
        token_a = await _sign_in_and_get_token(
            app, private_key, uid="uid-a", firebase_refresh_token="firebase-refresh-a"
        )
        token_b = await _sign_in_and_get_token(
            app, private_key, uid="uid-b", firebase_refresh_token="firebase-refresh-b"
        )

        await _call_get_slate(app, token_a)
        await _call_get_slate(app, token_b)

    auth_headers = [c.headers["authorization"] for c in calls if c.url.path == "/api/games/slate"]
    assert auth_headers == [
        "Bearer id-token-for-firebase-refresh-a",
        "Bearer id-token-for-firebase-refresh-b",
    ]
