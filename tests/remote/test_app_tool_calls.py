"""A real Streamable HTTP tool call, end to end, over the ASGI app: two viewers
sign in, and each `get_slate` call reaches the fixture `/api` transport bearing
that grant's own Firebase ID token - never the other viewer's, and never an
owner-style static token (Seam 2 of the parallel contract).
"""

from __future__ import annotations

import json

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
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter
from statsplus_mcp.remote.app import build_remote_server
from statsplus_mcp.remote.clients import InMemoryClientStore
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
        client_store=InMemoryClientStore(),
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


@pytest.fixture
def app_and_key_with_limiter(keypair, api_calls):  # noqa: F811 (the fixture imported above)
    """Same as `app_and_key`, but with a one-call-per-minute `RateLimiter` injected, to prove
    limits are keyed per caller (crf04/statsplus-mcp#4 consuming #3's Seam 1 over remote)."""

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
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=100), clock=lambda: 1_700_000_000.0)
    server = build_remote_server(
        settings=settings,
        grant_store=InMemoryGrantStore(),
        client_store=InMemoryClientStore(),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(_firebase_handler)),
        api_transport=httpx.MockTransport(api_handler),
        limiter=limiter,
    )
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


async def _call_get_slate(app, access_token: str, *, date: str = "2026-04-10") -> None:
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
        await session.call_tool("get_slate", {"date": date})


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

        # Distinct dates so the two calls land on different shared-cache keys (crf04/statsplus-mcp#4)
        # and each genuinely reaches the fixture backend, instead of viewer b's request being served
        # from viewer a's cached response.
        await _call_get_slate(app, token_a, date="2026-04-10")
        await _call_get_slate(app, token_b, date="2026-04-11")

    auth_headers = [c.headers["authorization"] for c in calls if c.url.path == "/api/games/slate"]
    assert auth_headers == [
        "Bearer id-token-for-firebase-refresh-a",
        "Bearer id-token-for-firebase-refresh-b",
    ]


# --- one tool surface: cards and ops apply to the remote server too (statsplus#91) -----------


@pytest.mark.anyio
async def test_card_tools_expose_a_ui_resource_uri_and_the_card_resources_are_listed(app_and_key) -> None:
    """crf04/statsplus-mcp#2's cards must reach remote viewers, not just stdio: `build_remote_server`
    is expected to reuse `server.build_server` (the single tool surface) rather than duplicate the
    tools without their `apps.tool(resource_uri=...)` registration."""

    app, private_key = app_and_key

    async with app.router.lifespan_context(app):
        access_token = await _sign_in_and_get_token(
            app, private_key, uid="uid-cards", firebase_refresh_token="firebase-refresh-cards"
        )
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
            tools = {t.name: t for t in (await session.list_tools()).tools}
            resources = {str(r.uri) for r in (await session.list_resources()).resources}

    assert tools["get_slate"].meta["ui"]["resourceUri"] == "ui://statsplus/slate.html"
    assert tools["get_matchup"].meta["ui"]["resourceUri"] == "ui://statsplus/matchup.html"
    assert tools["query_game_logs"].meta["ui"]["resourceUri"] == "ui://statsplus/game-logs.html"
    assert tools["get_targets"].meta is None or "ui" not in tools["get_targets"].meta
    assert {
        "ui://statsplus/slate.html",
        "ui://statsplus/matchup.html",
        "ui://statsplus/game-logs.html",
    } <= resources


@pytest.mark.anyio
async def test_resources_read_over_http_matches_the_list_meta_and_mime_type(app_and_key) -> None:
    """crf04/statsplus-mcp#2's cards must be fully readable by a remote viewer, not just listed
    (`resources/list`): `resources/read` over the real Streamable HTTP transport must return the
    inlined `text/html;profile=mcp-app` document with the same `_meta.ui` the list entry carries."""

    app, private_key = app_and_key
    uri = "ui://statsplus/slate.html"

    async with app.router.lifespan_context(app):
        access_token = await _sign_in_and_get_token(
            app, private_key, uid="uid-cards-read", firebase_refresh_token="firebase-refresh-cards-read"
        )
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
            listed = {str(r.uri): r for r in (await session.list_resources()).resources}
            read = await session.read_resource(uri)

    assert uri in listed
    content = read.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    assert content.meta == listed[uri].meta
    assert content.meta["ui"]["prefersBorder"] is True
    assert "/*SHARED_CSS*/" not in content.text
    assert "/*BRIDGE_JS*/" not in content.text


@pytest.mark.anyio
async def test_two_uids_get_separate_rate_limit_buckets_and_the_log_line_carries_a_hashed_uid(
    app_and_key_with_limiter, capsys
) -> None:
    """crf04/statsplus-mcp#4's per-uid limits and tool-call log must see the real caller identity
    remote grants carry (#3's Seam 1), not a single shared bucket: with a one-call-per-minute
    limiter, a second viewer must not be blocked by the first viewer's call, and the JSON log line
    for each call must carry a *different* hashed uid (never the raw Firebase uid)."""

    app, private_key = app_and_key_with_limiter

    async with app.router.lifespan_context(app):
        token_a = await _sign_in_and_get_token(
            app, private_key, uid="uid-limit-a", firebase_refresh_token="firebase-refresh-limit-a"
        )
        token_b = await _sign_in_and_get_token(
            app, private_key, uid="uid-limit-b", firebase_refresh_token="firebase-refresh-limit-b"
        )

        capsys.readouterr()  # discard any sign-in noise before the calls under test
        await _call_get_slate(app, token_a)
        first_line = capsys.readouterr().out.strip().splitlines()[-1]

        # If limits (or the log) fell back to a single "owner" bucket/identity, this second call
        # from a different uid would come back limit_reached, since the limiter allows only one
        # call per minute and the fake clock never advances.
        await _call_get_slate(app, token_b)
        second_line = capsys.readouterr().out.strip().splitlines()[-1]

    first_record = json.loads(first_line)
    second_record = json.loads(second_line)

    assert first_record["outcome"] == "ok"
    assert second_record["outcome"] == "ok"
    assert first_record["uid"] != second_record["uid"]
    assert "uid-limit-a" not in first_line
    assert "uid-limit-b" not in second_line


@pytest.mark.anyio
async def test_a_second_call_from_the_same_uid_is_actually_capped_by_the_injected_limiter(
    app_and_key_with_limiter, capsys
):
    """Distinct from the test above: that one proves two different uids get independent buckets,
    which would also pass if `build_remote_server` silently ignored the injected `limiter` kwarg
    and just built its own (limits keyed correctly, but never actually enforced). This proves the
    *same* uid calling twice, with a one-call-per-minute limiter and a clock that never advances,
    really is capped on the second call."""

    app, private_key = app_and_key_with_limiter

    async with app.router.lifespan_context(app):
        token = await _sign_in_and_get_token(
            app, private_key, uid="uid-same", firebase_refresh_token="firebase-refresh-same"
        )

        capsys.readouterr()
        await _call_get_slate(app, token, date="2026-04-10")
        first_line = capsys.readouterr().out.strip().splitlines()[-1]

        await _call_get_slate(app, token, date="2026-04-11")
        second_line = capsys.readouterr().out.strip().splitlines()[-1]

    assert json.loads(first_line)["outcome"] == "ok"
    assert json.loads(second_line)["outcome"] == "limit"
