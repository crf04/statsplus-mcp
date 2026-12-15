"""A real Streamable HTTP tool call, end to end, over the ASGI app: two viewers
sign in, and each `get_slate` call reaches the fixture `/api` transport bearing
that grant's own Firebase ID token - never the other viewer's, and never an
owner-style static token.
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.transport_security import TransportSecuritySettings

from fixture_api import FixtureTransport, load
from remote.test_app_http import _pkce_pair, _register_client, gemini_redirects
from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter
from statsplus_mcp.remote.app import build_remote_server
from statsplus_mcp.remote.clients import InMemoryClientStore
from statsplus_mcp.remote.crypto import hash_refresh_token
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.issued_tokens import InMemoryIssuedTokenStore
from statsplus_mcp.remote.oauth_models import StatsPlusRefreshToken
from statsplus_mcp.remote.provider import SCOPE
from statsplus_mcp.remote.settings import RemoteSettings

ISSUER = "https://mcp.statsplus.test"


def _firebase_handler(request: httpx.Request) -> httpx.Response:
    # Each grant's decrypted Firebase refresh token names the ID token it gets back,
    # so a captured Authorization header traces straight back to whose sign-in it was.
    # `user_id` is derived the same way, by this test module's own naming convention
    # (`firebase-refresh-<suffix>` <-> `uid-<suffix>`, e.g. "firebase-refresh-a"/"uid-a"):
    # `complete_login` requires it to match the signed-in `id_token`'s uid (review round 2, RR5).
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
def api_calls():
    calls: list[httpx.Request] = []

    games = FixtureTransport()

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path in {"/api/games/game_logs", "/api/players", "/api/games/seasons"}:
            return await games.handle_async_request(request)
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
        grant_store=(grants := InMemoryGrantStore()),
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grants),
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
    limits are keyed per caller (crf04/statsplus-mcp#4 consuming each remote grant's own uid)."""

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
        grant_store=(grants := InMemoryGrantStore()),
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grants),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(_firebase_handler)),
        api_transport=httpx.MockTransport(api_handler),
        limiter=limiter,
    )
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    return app, private_key


async def _sign_in_and_get_token(
    app, private_key, *, uid: str, firebase_refresh_token: str, redirects: list[str] | None = None
) -> str:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as client:
        urls = redirects or ["https://claude.ai/api/mcp/auth_callback"]
        client_info = await _register_client(client, urls)
        verifier, challenge = _pkce_pair()
        authorize = await client.get(
            "/authorize",
            params={
                "client_id": client_info["client_id"],
                "redirect_uri": urls[0],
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
        assert redirect_url.split("?")[0] == urls[0]
        code = dict(pair.split("=") for pair in redirect_url.split("?", 1)[1].split("&"))["code"]
        token_response = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": urls[0],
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


@pytest.mark.anyio
@pytest.mark.parametrize(
    "refresh_outcome", ["succeeds", "access_token_write_fails", "loses_the_rotation_race"]
)
async def test_a_refresh_that_rotates_the_firebase_token_updates_a_cached_grant_token_provider(
    keypair,  # noqa: F811
    monkeypatch,
    refresh_outcome: str,
) -> None:
    """Review round 2, RR3 (round 3 rework): a tool call before a `/token` refresh caches this
    grant's own `GrantTokenProvider`, built from the grant's *then-current* encrypted Firebase
    refresh token. If that refresh later rotates the token at Firebase and the cached provider's
    own copy is never told (`app.py`'s `_warm_grant_cache` calling
    `cached.tokens.update_encrypted_refresh_token`, app.py:93), the provider keeps decrypting and
    re-presenting the stale, already-superseded token on its next real exchange.

    `get_slate` makes 3 `/api` calls (one `slate`, one `matchup` per game in the two-game
    fixture), so every Firebase exchange and every backend call in this flow is counted by
    position: call 1 is the login's own exchange, call 2 is the first tool call's own exchange
    (its per-grant cache starts empty), call 3 is the `/token` refresh's own exchange - the
    *only* point this test ever rotates the Firebase refresh token - and call 4 is the second
    tool call's forced re-exchange, triggered by one 401 on that call's very first backend
    request (so the warmed-but-unrotated ID-token cache is invalidated before it could mask a
    stale refresh token by never being consulted again). If `_warm_grant_cache` never synced the
    cached provider's own copy of the encrypted refresh token, call 4 would present the
    already-superseded pre-rotation token instead.

    The grant store keeps the rotated token even when the refresh then fails, at the access-token
    write or at the refresh-token compare-and-swap, so the cached copy must follow it in those
    cases too (crf04/statsplus#272): Firebase refuses the superseded token here, and that refusal
    would delete the still-valid grant."""

    calls: list[httpx.Request] = []
    api_call_count = 0

    def api_handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_call_count
        if request.url.path == "/api/usage/mcp-tool-calls":  # the background usage event, not a read
            return httpx.Response(204)
        api_call_count += 1
        calls.append(request)
        if api_call_count == 4:  # the second tool call's very first backend request
            return httpx.Response(401, json={"error": "invalid_token"})
        return httpx.Response(200, json=load("slate-2026-04-10.json"))

    firebase_call_count = 0

    def firebase_handler(request: httpx.Request) -> httpx.Response:
        nonlocal firebase_call_count
        firebase_call_count += 1
        body = request.read().decode()
        presented = dict(pair.split("=") for pair in body.split("&"))["refresh_token"]
        # Rotate on exactly the third Firebase exchange - the /token refresh's own exchange -
        # and never on any other call, so a rotation surfacing anywhere else (a tool call's own
        # exchange rotating and persisting it independently, the very bug that made the old
        # version of this test vacuous) would not accidentally satisfy this test too.
        if firebase_call_count == 3:
            return httpx.Response(
                200,
                json={
                    "id_token": f"id-token-for-{presented}",
                    "refresh_token": "firebase-refresh-rotated",
                    "expires_in": "3600",
                    "user_id": "uid-rr3",
                },
            )
        if firebase_call_count > 3 and presented != "firebase-refresh-rotated":
            return httpx.Response(400, json={"error": {"message": "INVALID_REFRESH_TOKEN"}})
        return httpx.Response(
            200,
            json={
                "id_token": f"id-token-for-{presented}",
                "refresh_token": presented,
                "expires_in": "3600",
                "user_id": "uid-rr3",
            },
        )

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
        issued_token_store=(issued_tokens := InMemoryIssuedTokenStore(grants)),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(firebase_handler)),
        api_transport=httpx.MockTransport(api_handler),
    )
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )

    async with app.router.lifespan_context(app):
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
                    "id_token": _token(private_key, "key-1", uid="uid-rr3"),
                    "refresh_token": "firebase-refresh-initial-untouched",
                },
            )
            redirect_url = callback.json()["redirect"]
            code = dict(pair.split("=") for pair in redirect_url.split("?", 1)[1].split("&"))["code"]
            token_response = (
                await client.post(
                    "/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                        "client_id": client_info["client_id"],
                        "code_verifier": verifier,
                    },
                )
            ).json()

            # First tool call: caches this grant's GrantTokenProvider, still built off the
            # unrotated refresh token.
            await _call_get_slate(app, token_response["access_token"], date="2026-04-10")

            if refresh_outcome == "access_token_write_fails":

                async def failing_put(access_token) -> None:
                    raise ConnectionError("access-token write failed")

                monkeypatch.setattr(issued_tokens, "put_access_token", failing_put)
            elif refresh_outcome == "loses_the_rotation_race":
                rotate = grants.rotate_refresh_token

                async def rotated_first_by_a_concurrent_refresh(grant_id, *, old_hash, new_hash, now):
                    await rotate(
                        grant_id, old_hash=old_hash, new_hash=hash_refresh_token("mrt-winner"), now=now
                    )
                    return await rotate(grant_id, old_hash=old_hash, new_hash=new_hash, now=now)

                monkeypatch.setattr(grants, "rotate_refresh_token", rotated_first_by_a_concurrent_refresh)

            # /token refresh: Firebase rotates the refresh token this time.
            refresh_request = client.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": token_response["refresh_token"],
                    "client_id": client_info["client_id"],
                },
            )
            if refresh_outcome == "access_token_write_fails":
                with pytest.raises(ConnectionError):
                    await refresh_request
                access_token = token_response["access_token"]
            elif refresh_outcome == "loses_the_rotation_race":
                assert (await refresh_request).json()["error"] == "invalid_grant"
                access_token = token_response["access_token"]
            else:
                access_token = (await refresh_request).json()["access_token"]
            monkeypatch.undo()

            # Second tool call: the backend's one 401 forces a real re-exchange (not just the
            # warmed cache), which must present the *rotated* token.
            await _call_get_slate(app, access_token, date="2026-04-11")
            assert await issued_tokens.get_access_token(access_token, now=time.time()) is not None

    auth_headers = [c.headers["authorization"] for c in calls if c.url.path == "/api/games/slate"]
    assert auth_headers[-1] == "Bearer id-token-for-firebase-refresh-rotated"


# --- Review round 2, RR7: one test per mutation survivor ----------------------------------------


@pytest.mark.anyio
async def test_a_tool_call_right_after_a_refresh_does_not_repeat_the_firebase_exchange(keypair) -> None:  # noqa: F811
    """`remote/app.py:87` (`_warm_grant_cache`'s `cached.tokens.warm(...)` call): a mutation that
    made `warm` a no-op still passed every other test - the tool call right after a refresh just
    paid for one avoidable extra Firebase exchange, and nothing here counted exchanges to notice.
    This counts them: after the refresh warms the grant's cache, the tool call that follows must
    not trigger another one.

    `expires_in` is deliberately short (real wall-clock seconds, `TokenCache` has no injectable
    clock through this stack) and the first tool call's own cache entry is left to actually
    expire before the refresh: with a normal ~1-hour `expires_in`, that first entry would still
    be fresh by the time of the second tool call regardless of whether `warm` ran, masking the
    mutation entirely."""

    firebase_call_count = 0

    def firebase_handler(request: httpx.Request) -> httpx.Response:
        nonlocal firebase_call_count
        firebase_call_count += 1
        body = request.read().decode()
        presented = dict(pair.split("=") for pair in body.split("&"))["refresh_token"]
        return httpx.Response(
            200,
            json={
                "id_token": f"id-{firebase_call_count}",
                "refresh_token": presented,
                "expires_in": "61",  # TokenCache keeps it for expires_in - 60 = ~1 real second
                "user_id": "uid-warm",
            },
        )

    def api_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=load("slate-2026-04-10.json"))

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
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(firebase_handler)),
        api_transport=httpx.MockTransport(api_handler),
    )
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )

    async with app.router.lifespan_context(app):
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
                    "id_token": _token(private_key, "key-1", uid="uid-warm"),
                    "refresh_token": "firebase-refresh-warm",
                },
            )
            redirect_url = callback.json()["redirect"]
            code = dict(pair.split("=") for pair in redirect_url.split("?", 1)[1].split("&"))["code"]
            token_response = (
                await client.post(
                    "/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                        "client_id": client_info["client_id"],
                        "code_verifier": verifier,
                    },
                )
            ).json()
            assert firebase_call_count == 1  # only the login's own exchange so far

            await _call_get_slate(app, token_response["access_token"], date="2026-04-10")
            assert firebase_call_count == 2  # the tool call's cache was empty: one real exchange

            # Let that first exchange's ~1-second cache entry actually expire (real wall-clock:
            # see the docstring above) before refreshing, so only `warm` - not a still-fresh
            # leftover entry - can explain the second tool call skipping a fourth exchange.
            await asyncio.sleep(1.2)

            refreshed = (
                await client.post(
                    "/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": token_response["refresh_token"],
                        "client_id": client_info["client_id"],
                    },
                )
            ).json()
            assert firebase_call_count == 3  # the refresh's own exchange, which warms the grant's cache

            await _call_get_slate(app, refreshed["access_token"], date="2026-04-11")
            assert firebase_call_count == 3  # served from the warmed cache: no fourth exchange


@pytest.mark.anyio
async def test_a_tool_call_that_hits_grant_revoked_makes_the_access_token_401_afterward(
    keypair,  # noqa: F811
    api_calls,
) -> None:
    """`remote/app.py:78` (app.py:75-78, `_evict_grant`): a `GrantRevoked` discovered *during* a
    tool call - Firebase explicitly refusing the grant's stored refresh token, not just a
    `/token` refresh - must still revoke that grant's access tokens via the `on_revoked` hook
    wired into `GrantTokenProvider` (`api_for_caller`). A request already holding that access
    token must then get a real HTTP 401, not keep being served or merely error at the tool level."""

    _calls, api_handler = api_calls
    firebase_call_count = 0

    def firebase_handler(request: httpx.Request) -> httpx.Response:
        nonlocal firebase_call_count
        firebase_call_count += 1
        body = request.read().decode()
        presented = dict(pair.split("=") for pair in body.split("&"))["refresh_token"]
        if firebase_call_count == 1:  # the login's own exchange succeeds
            return httpx.Response(
                200,
                json={
                    "id_token": "id-1",
                    "refresh_token": presented,
                    "expires_in": "3600",
                    "user_id": "uid-revoke",
                },
            )
        # The grant's *first ever* tool-call exchange (the per-grant cache starts empty) is
        # refused: no backend trickery needed to reach GrantRevoked from inside a tool call.
        return httpx.Response(400, json={"error": {"code": 400, "message": "TOKEN_EXPIRED"}})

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
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(firebase_handler)),
        api_transport=httpx.MockTransport(api_handler),
    )
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )

    async with app.router.lifespan_context(app):
        access_token = await _sign_in_and_get_token(
            app, private_key, uid="uid-revoke", firebase_refresh_token="firebase-refresh-revoke"
        )
        # The tool call's own exchange is refused: GrantRevoked, surfaced as a tool error.
        await _call_get_slate(app, access_token, date="2026-04-10")
        assert not _calls  # never reached the backend: the exchange failed first

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as raw_client:
            response = await raw_client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-06-18",
                    "Authorization": f"Bearer {access_token}",
                },
            )
    assert response.status_code == 401


@pytest.mark.anyio
async def test_grant_revocation_evicts_the_cached_api_client_not_just_deletes_the_grant(
    keypair,  # noqa: F811
    api_calls,
) -> None:
    """`remote/app.py:75-77`: `_evict_grant` must actually pop and close this grant's cached
    `StatsPlusAPI`, not just leave it in `api_cache`. A grant revoked through a path that never
    itself fails a Firebase exchange - `provider.revoke_token` for a refresh token, wired to
    `_evict_grant` by review round 2's RR6 - would otherwise leave a perfectly-working cached
    client behind: the next request for that `grant_id` would be served from `api_cache` before
    ever consulting the grant store, bypassing the revocation entirely."""

    calls, api_handler = api_calls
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
        api_transport=httpx.MockTransport(api_handler),
    )
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    provider = server._auth_server_provider

    async with app.router.lifespan_context(app):
        access_token = await _sign_in_and_get_token(
            app, private_key, uid="uid-evict", firebase_refresh_token="firebase-refresh-evict"
        )
        await _call_get_slate(app, access_token, date="2026-04-10")  # seeds api_cache[grant_id]

        loaded = await provider.load_access_token(access_token)
        assert loaded is not None
        grant_id = (loaded.claims or {})["grant_id"]
        # A second access token for the grant, standing in for a request already in flight
        # when the revocation lands.
        in_flight = await provider._mint_access_token(
            client_id="client-1",
            uid="uid-evict",
            scopes=[SCOPE],
            resource=settings.resource_url,
            grant_id=grant_id,
        )

        # Stands in for the SDK's own /revoke endpoint revoking this grant's refresh token -
        # Firebase itself is never consulted, so a still-working cached client is the only thing
        # that could serve a request for this grant afterward.
        await provider.revoke_token(
            StatsPlusRefreshToken(token="unused", client_id="unused", scopes=[SCOPE], grant_id=grant_id)
        )
        assert await provider.grant_store.get(grant_id) is None

        before = len(calls)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as raw_client:
            response = await raw_client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-06-18",
                    "Authorization": f"Bearer {in_flight.token}",
                },
            )

    # Deleting the grant revoked the in-flight token, and no stale cached client served it.
    assert response.status_code == 401
    assert len(calls) == before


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
    assert tools["get_targets"].meta["ui"]["resourceUri"] == "ui://statsplus/targets.html"
    assert tools["backtest_draft_target"].meta["ui"]["resourceUri"] == "ui://statsplus/backtest.html"
    assert {
        "ui://statsplus/slate.html",
        "ui://statsplus/matchup.html",
        "ui://statsplus/game-logs.html",
        "ui://statsplus/targets.html",
        "ui://statsplus/backtest.html",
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
    remote grants carry, not a single shared bucket: with a one-call-per-minute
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


@pytest.mark.anyio
async def test_gemini_card_transport_is_per_client_even_on_a_cached_slate(app_and_key) -> None:
    app, private_key = app_and_key
    apps = {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}

    async def slate(token, extensions):
        http_client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ISSUER,
            headers={"Authorization": f"Bearer {token}"},
        )
        async with (
            streamable_http_client(f"{ISSUER}/mcp", http_client=http_client) as (read, write),
            ClientSession(read, write, extensions=extensions) as session,
        ):
            await session.initialize()
            return await session.call_tool("get_slate", {"date": "2026-04-10"})

    async with app.router.lifespan_context(app):
        gemini = await _sign_in_and_get_token(
            app,
            private_key,
            uid="uid-a",
            firebase_refresh_token="firebase-refresh-a",
            redirects=gemini_redirects(),
        )
        claude = await _sign_in_and_get_token(
            app, private_key, uid="uid-a", firebase_refresh_token="firebase-refresh-a"
        )
        google = await slate(gemini, apps)
        assert not google.is_error
        assert google.structured_content is None
        assert "2026-04-10" in google.content[0].text
        assert "user sees this answer" not in google.content[0].text
        payload = json.loads(google.content[1].text)["courtai/card"]
        assert payload["date"] == "2026-04-10"
        assert payload["game_count"] == 2
        regular = await slate(claude, apps)
        assert regular.structured_content["game_count"] == 2
        assert len(regular.content) == 1
        plain = await slate(gemini, None)
        assert plain.structured_content is None
        assert len(plain.content) == 1
        assert "2026-04-10" in plain.content[0].text


@pytest.mark.anyio
async def test_gemini_without_cards_gets_a_chart_link_and_inline_plot_guidance(
    app_and_key, monkeypatch
) -> None:
    app, private_key = app_and_key

    async def logs(token, extensions=None, **filters):
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ISSUER,
            headers={"Authorization": f"Bearer {token}"},
        )
        async with (
            streamable_http_client(f"{ISSUER}/mcp", http_client=client) as (read, write),
            ClientSession(read, write, extensions=extensions) as session,
        ):
            await session.initialize()
            result = await session.call_tool(
                "query_game_logs", {"player": "Cade Cunningham", "season": "2025-26", **filters}
            )
            assert not result.is_error, result.content[0].text
            assert result.structured_content is None
            assert len(result.content) == (2 if extensions else 1)
            return result.content[0].text

    async with app.router.lifespan_context(app):
        google = await _sign_in_and_get_token(
            app,
            private_key,
            uid="uid-a",
            firebase_refresh_token="firebase-refresh-a",
            redirects=gemini_redirects(),
        )
        other = await _sign_in_and_get_token(
            app, private_key, uid="uid-a", firebase_refresh_token="firebase-refresh-a"
        )
        args = {"market": "AST", "line": 8.5, "without": ["Jalen Duren"]}
        answer = await logs(google, **args)
        url = (
            "https://courtai.app/?player_name=Cade+Cunningham&season_filter=2025-26"
            "&players_off%5B%5D=Jalen+Duren&line_type=AST&line=8.5"
        )
        assert f"[Open interactive chart in CourtAI]({url})" in answer.splitlines()[1]
        assert answer.count(url) == 1
        plot = "draw one interactive bar chart inline"
        assert plot in answer.splitlines()[2]
        assert "unless the user wants a different format" in answer
        assert "only the returned game rows" in answer
        assert "Label the season average if available" in answer
        assert "leave missing values as gaps" in answer
        assert "No external requests or publishing" in answer
        assert "If inline charts are unavailable, keep the text and CourtAI link" in answer
        assert "Games, oldest first:" in answer
        apps = {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}
        assert plot not in await logs(google, extensions=apps, **args)
        regular = await logs(other, **args)
        assert "Open interactive chart" not in regular
        assert plot not in regular
        assert regular.index("Games, oldest first:") < regular.index(url)
        brief = await logs(google, **args, brief=True)
        assert "https://courtai.app/" not in brief
        assert plot not in brief
        limited = await logs(google, market="POTENTIAL_AST", line=14.5)
        assert "The web app cannot chart POTENTIAL_AST" in limited.splitlines()[1]
        empty = await logs(google, **{"with": ["Jayson Tatum"]})
        assert "Open interactive chart" not in empty
        assert plot not in empty
        uncertain = await logs(google, player="Cade Cuningham")
        assert "closest match" in uncertain and plot not in uncertain
        mismatch = await logs(google, player="Cade Cunningham (MEM)")
        assert "a namesake cannot be selected by team" in mismatch and plot not in mismatch

        # The fixture API ordinarily returns the whole season regardless of last_n.
        body = load("game-logs-cade-cunningham.json")
        short = {**body, "game_logs": body["game_logs"][:1]}
        monkeypatch.setattr(
            "fixture_api.load",
            lambda name: short if name == "game-logs-cade-cunningham.json" else load(name),
        )
        one = await logs(google, last_n=1)
        assert "Open interactive chart" in one and plot not in one
        short["game_logs"] = body["game_logs"][:2]
        assert plot in await logs(google, last_n=2)
