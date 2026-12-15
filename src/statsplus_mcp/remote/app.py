"""Builds the remote (Streamable HTTP) `MCPServer` over Firebase-authenticated,
Postgres-backed OAuth (crf04/statsplus-mcp#3).

Reuses `server.build_server` directly, so the same four tools, cards
(crf04/statsplus-mcp#2) and ops (limits, the shared Slate/Matchup cache, tool-call
logs; crf04/statsplus-mcp#4) apply to remote viewers exactly as they do to stdio.
This module supplies only what differs: a per-caller `StatsPlusAPI` built from the
calling grant's own Firebase refresh token instead of the process-wide owner token
(`api_for_caller`, using `remote/token_provider.py`'s `GrantTokenProvider`), the
OAuth server surface (`auth_server_provider`/`auth`), and the `/login` +
`/login/callback` routes.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date as Date
from urllib.parse import quote, urlsplit

import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.ops.limits import RateLimiter
from statsplus_mcp.remote.clients import ClientStore
from statsplus_mcp.remote.firebase import FirebaseVerificationError, GoogleJWKS, verify_id_token
from statsplus_mcp.remote.grants import GrantStore
from statsplus_mcp.remote.issued_tokens import IssuedTokenStore
from statsplus_mcp.remote.issuer_identification import IssuerIdentification
from statsplus_mcp.remote.legacy_hosts import LegacyHosts
from statsplus_mcp.remote.login import login_error_html, login_page_html
from statsplus_mcp.remote.provider import SCOPE, LoginFlowError, StatsPlusAuthProvider
from statsplus_mcp.remote.request_limits import RequestLimits
from statsplus_mcp.remote.settings import RemoteSettings
from statsplus_mcp.remote.token_provider import GrantTokenProvider, RemoteAuthError
from statsplus_mcp.server import build_server
from statsplus_mcp.web_cards import TIMEOUT_SECONDS as WEB_TIMEOUT_SECONDS
from statsplus_mcp.web_cards import WebAccess

logger = logging.getLogger(__name__)

# The sign-in page shows `/login/callback`'s refusal text as is.
_CALLBACK_INCOMPLETE = "Sign-in didn't complete. Please try again."

# What the `/__/auth/*` proxy forwards upstream, and what it strips from the answer: httpx
# has already decoded the body, so content-encoding/length no longer describe it, and
# hop-by-hop headers and cookies belong to the upstream connection, not this host.
_PROXY_REQUEST_HEADERS = frozenset({"accept", "accept-language", "content-type", "user-agent"})
_PROXY_DROPPED_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "content-encoding",
        "content-length",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "set-cookie",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


class BearerToken:
    """`api.TokenProvider` for a browser's own Firebase ID token: sent as is, never refreshed here."""

    def __init__(self, id_token: str) -> None:
        self._id_token = id_token

    async def token(self) -> str:
        return self._id_token

    def invalidate(self, token: str) -> None:
        pass


def build_remote_server(
    *,
    settings: RemoteSettings,
    grant_store: GrantStore,
    client_store: ClientStore,
    issued_token_store: IssuedTokenStore,
    jwks=None,
    today: Callable[[], Date] = Date.today,
    firebase_http_client=None,
    auth_proxy_http_client=None,
    api_transport=None,
    limiter: RateLimiter | None = None,
    cache: SharedCache | None = None,
    clock: Callable[[], float] = time.time,
) -> MCPServer:
    """`firebase_http_client` and `api_transport` are test seams: they inject the
    transport `GrantTokenProvider`'s Firebase exchange and each grant's `StatsPlusAPI`
    use, so tests never touch the real network; `auth_proxy_http_client` is the client the
    `/__/auth/*` proxy to Firebase's hosted sign-in handler uses. All default to `None`, which is a
    real `httpx.AsyncClient` (production).

    `limiter`/`cache` let tests inject their own `RateLimiter`/`SharedCache` (fake clock,
    small caps); production leaves them `None` and `build_server` builds one process-wide
    `RateLimiter`/`SharedCache` for the life of this server, shared by every viewer's calls.
    `clock` is `build_server`'s "now".

    The web app's Report Builder routes (`web_cards.py`, crf04/statsplus#382) verify a browser's Firebase
    ID token as `/login/callback` does, against Google's JWKS for this Firebase project, and call the
    backend with that same token.
    """

    jwks = jwks or GoogleJWKS()
    api_cache: dict[str, StatsPlusAPI] = {}

    async def _evict_grant(grant_id: str) -> None:
        """Runs once a grant's Firebase credential is confirmed revoked (from either the
        `/token` refresh path or a tool call's own refresh): drops and closes this grant's
        cached `StatsPlusAPI` (its httpx client otherwise lived, unused, for the process
        lifetime). Deleting the grant already revoked its access tokens."""

        cached = api_cache.pop(grant_id, None)
        if cached is not None:
            await cached.aclose()

    def _warm_grant_cache(
        grant_id: str, encrypted_refresh_token: bytes, id_token: str, expires_in: int
    ) -> None:
        """Runs after a `/token` refresh's own Firebase exchange: if this grant already has a
        cached `StatsPlusAPI` (a viewer who has called a tool before), seed its ID-token cache
        so the tool call the client makes right after refreshing does not repeat the exchange,
        and update its cached `GrantTokenProvider`'s own copy of the encrypted refresh token
        (review round 2, RR3) - otherwise that cached provider would keep decrypting the token
        it was built with even after Firebase rotated it during this refresh."""

        cached = api_cache.get(grant_id)
        if cached is not None:
            cached.tokens.warm(id_token, expires_in)  # type: ignore[attr-defined]
            cached.tokens.update_encrypted_refresh_token(encrypted_refresh_token)  # type: ignore[attr-defined]

    # The issuer exactly as discovery serves it (pydantic normalizes it, e.g. adds a trailing
    # slash); RFC 9207's `iss` must match it byte for byte.
    issuer = str(AnyHttpUrl(settings.issuer_url))
    auth_provider = StatsPlusAuthProvider(
        resource_url=settings.resource_url,
        legacy_resource_urls=settings.legacy_resource_urls,
        issuer=issuer,
        login_base_url=settings.issuer_url,
        firebase_project_id=settings.firebase_project_id,
        firebase_api_key=settings.firebase_api_key,
        grant_store=grant_store,
        client_store=client_store,
        issued_token_store=issued_token_store,
        jwks=jwks,
        encryption_key=settings.encryption_key,
        firebase_http_client=firebase_http_client,
        on_grant_revoked=_evict_grant,
        on_refresh_exchanged=_warm_grant_cache,
    )

    api_settings = Settings(
        base_url=settings.api_base_url,
        send_date_to=settings.send_date_to,
        sheet_filters=settings.sheet_filters,
    )

    async def api_for_caller() -> StatsPlusAPI:
        """The per-call `api_factory`: resolves the calling grant from the current request's
        `AccessToken` and builds (or reuses) that grant's own `StatsPlusAPI`."""

        token = get_access_token()
        grant_id = (token.claims or {}).get("grant_id") if token else None
        if token is None or not grant_id:
            raise RemoteAuthError("No signed-in CourtAI grant for this request.")
        cached = api_cache.get(grant_id)
        if cached is not None:
            return cached
        grant = await grant_store.get(grant_id)
        if grant is None:
            raise RemoteAuthError("This grant no longer exists; sign in again.")
        token_provider = GrantTokenProvider(
            grant_id,
            grant.encrypted_refresh_token,
            api_key=settings.firebase_api_key,
            encryption_key=settings.encryption_key,
            grant_store=grant_store,
            client=firebase_http_client,
            on_revoked=_evict_grant,
        )
        api = StatsPlusAPI(api_settings, token_provider, transport=api_transport)
        api_cache[grant_id] = api
        return api

    # SDK registrations have unique client IDs. Cache only the wire format,
    # never the client secret or any user's result, across calls and grants.
    formats: dict[str, bool] = {}

    async def json_card_client() -> bool:
        token = get_access_token()
        if token is None:
            return False
        if token.client_id not in formats:
            client = await auth_provider.get_client(token.client_id)
            if client is None:
                return False
            if len(formats) >= 256:
                formats.pop(next(iter(formats)))
            formats[token.client_id] = auth_provider.is_gemini(client)
        return formats[token.client_id]

    web_api_settings = replace(api_settings, timeout_seconds=WEB_TIMEOUT_SECONDS)

    async def verify_web_token(id_token: str) -> str | None:
        try:
            claims = await verify_id_token(id_token, project_id=settings.firebase_project_id, jwks=jwks)
        except FirebaseVerificationError:
            return None
        return claims["uid"]

    server = build_server(
        api_for_caller,
        today=today,
        clock=clock,
        sheet_filters=settings.sheet_filters,
        limiter=limiter,
        cache=cache,
        auth_server_provider=auth_provider,
        json_card_client=json_card_client,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(issuer),
            resource_server_url=AnyHttpUrl(settings.resource_url),
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
        ),
        # A grant's Firebase credential was refused (or none exists): the caller must sign in
        # again. Surfaced as a tool error, since Streamable HTTP tool results carry outcomes as
        # data rather than a fresh HTTP status per call.
        auth_errors=(RemoteAuthError,),
        auth_error_text=lambda error: f"CourtAI sign-in is required or was revoked: {error}",
        web=WebAccess(
            verify=verify_web_token,
            api_for=lambda id_token: StatsPlusAPI(
                web_api_settings, BearerToken(id_token), transport=api_transport
            ),
            origins=settings.web_origins,
        ),
    )

    @server.custom_route("/login", methods=["GET"])
    async def login(request: Request) -> Response:
        flow_id = request.query_params.get("flow", "")
        try:
            pending = auth_provider.pending_authorization(flow_id)
        except LoginFlowError as error:
            return HTMLResponse(login_error_html(str(error)), status_code=400)
        return HTMLResponse(
            login_page_html(
                api_key=settings.firebase_api_key,
                auth_domain=urlsplit(settings.issuer_url).netloc,
                project_id=settings.firebase_project_id,
                flow_id=flow_id,
                callback_url=f"{settings.issuer_url.rstrip('/')}/login/callback",
                app_name=pending.app_name,
            )
        )

    # Firebase redirect best practices, option 3 (crf04/statsplus#237): the login page's
    # `authDomain` is this server's own host, so Firebase's redirect handler and helper must
    # answer here. Browsers that partition third-party storage otherwise return signed out.
    proxy_client = auth_proxy_http_client or httpx.AsyncClient(timeout=10.0)
    firebase_auth_origin = f"https://{settings.firebase_project_id}.firebaseapp.com"

    @server.custom_route("/__/auth/{path:path}", methods=["GET", "HEAD", "POST"])
    async def firebase_auth_proxy(request: Request) -> Response:
        path = request.path_params["path"]
        # The path arrives decoded (`..%2F` is `../`): refuse anything that could climb out of
        # `/__/auth/` on the Firebase host.
        if not path or any(segment in (".", "..") for segment in path.replace("\\", "/").split("/")):
            return PlainTextResponse("not found", status_code=404)
        upstream_headers = {
            name: value for name, value in request.headers.items() if name.lower() in _PROXY_REQUEST_HEADERS
        }
        try:
            upstream = await proxy_client.request(
                request.method,
                f"{firebase_auth_origin}/__/auth/{quote(path, safe='/')}",
                params=request.query_params,
                headers=upstream_headers,
                content=await request.body(),
                follow_redirects=False,
            )
        except httpx.HTTPError:
            logger.warning("firebase auth proxy: upstream request failed")
            return PlainTextResponse(
                "Google sign-in is temporarily unavailable. Please try again in a minute.", status_code=502
            )
        return Response(
            upstream.content,
            status_code=upstream.status_code,
            headers={
                name: value
                for name, value in upstream.headers.items()
                if name.lower() not in _PROXY_DROPPED_RESPONSE_HEADERS
            },
        )

    @server.custom_route("/login/callback", methods=["POST"])
    async def login_callback(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            return PlainTextResponse(_CALLBACK_INCOMPLETE, status_code=400)
        flow_id = body.get("flow", "")
        id_token = body.get("id_token", "")
        firebase_refresh_token = body.get("refresh_token", "")
        if not (flow_id and id_token and firebase_refresh_token):
            return PlainTextResponse(_CALLBACK_INCOMPLETE, status_code=400)
        try:
            redirect_url = await auth_provider.complete_login(
                flow_id, id_token=id_token, firebase_refresh_token=firebase_refresh_token
            )
        except LoginFlowError as error:
            return PlainTextResponse(str(error), status_code=400)
        return JSONResponse({"redirect": redirect_url})

    # Every app this server builds, including `run_streamable_http_async`'s, goes through
    # `streamable_http_app`; wrap it so the SDK's discovery and /authorize routes identify
    # the issuer (RFC 9207), which they cannot do themselves.
    build_app = server.streamable_http_app

    def streamable_http_app(**kwargs):  # type: ignore[no-untyped-def]
        app = build_app(**kwargs)
        app.add_middleware(
            IssuerIdentification,
            issuer=issuer,
            login_prefix=f"{settings.issuer_url.rstrip('/')}/login?",
        )
        if settings.legacy_issuer_urls:
            app.add_middleware(
                LegacyHosts, issuer_url=settings.issuer_url, legacy_issuer_urls=settings.legacy_issuer_urls
            )
        # Added last, so outermost: an over-limit request is refused before anything parses it.
        app.add_middleware(RequestLimits)
        return app

    server.streamable_http_app = streamable_http_app  # type: ignore[method-assign]
    return server


def main() -> None:  # pragma: no cover - process entry point; exercised by deployment, not tests
    import asyncio

    logging.basicConfig(level=logging.INFO)
    # httpx logs every request URL at INFO, and the Firebase token exchange carries the API key in its query.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = RemoteSettings.from_env()

    async def run() -> None:
        import asyncpg

        from statsplus_mcp.remote.postgres_clients import PostgresClientStore
        from statsplus_mcp.remote.postgres_grants import PostgresGrantStore
        from statsplus_mcp.remote.postgres_issued_tokens import PostgresIssuedTokenStore

        pool = await asyncpg.create_pool(settings.database_url)
        server = build_remote_server(
            settings=settings,
            grant_store=PostgresGrantStore(pool),
            client_store=PostgresClientStore(pool),
            issued_token_store=PostgresIssuedTokenStore(pool),
        )
        port = int(os.environ.get("PORT", "8000"))
        try:
            await server.run_streamable_http_async(host="0.0.0.0", port=port)
        finally:
            await pool.close()

    asyncio.run(run())


if __name__ == "__main__":  # pragma: no cover
    main()
