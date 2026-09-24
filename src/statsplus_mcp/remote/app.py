"""Builds the remote (Streamable HTTP) `MCPServer`: the same four tools as
`server.py`, over Firebase-authenticated Postgres-backed OAuth (crf04/statsplus-mcp#3).

Deliberately does not import from `server.py` or reuse its `build_server`: that
function memoizes one `StatsPlusAPI` for the whole process (right for the
single-owner stdio server), while every tool call here must use the calling
grant's own `StatsPlusAPI` (Seam 2 of the parallel contract). Sharing `call(...)`
across the two would need threading a caller-scoped cache through a file
`crf04/statsplus-mcp#4` also edits, which the contract asks to keep small; the
tool registration and dispatch shape below is intentionally the same as
`server.py`'s, just parameterized by the request's grant instead of one
process-wide token.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable
from datetime import date as Date
from typing import Annotated

from mcp.server.apps import client_supports_apps
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import AnyHttpUrl, Field
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

from statsplus_mcp.api import APIError, ConfigurationError, EndpointNotAllowed, Settings, StatsPlusAPI
from statsplus_mcp.remote.firebase import GoogleJWKS
from statsplus_mcp.remote.grants import GrantStore
from statsplus_mcp.remote.login import login_page_html
from statsplus_mcp.remote.provider import SCOPE, LoginFlowError, StatsPlusAuthProvider
from statsplus_mcp.remote.settings import RemoteSettings
from statsplus_mcp.remote.token_provider import GrantTokenProvider, RemoteAuthError
from statsplus_mcp.resolve import valid_date
from statsplus_mcp.results import ToolOutput, error_result, to_result
from statsplus_mcp.tools import game_logs, matchup, slate, targets
from statsplus_mcp.vocabulary import RANK_SCALE, vocabulary_markdown

logger = logging.getLogger(__name__)

DateArg = Annotated[str | None, Field(description="Slate date, YYYY-MM-DD (US Eastern). Omit for today.")]
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
_INSTRUCTIONS = (
    "StatsPlus reports NBA matchup facts from your own StatsPlus account; it never predicts. Every opponent "
    f"rank is on one scale: {RANK_SCALE}. Matchup Scores are labelled on the value (positive favours the "
    "player). Name games by teams and date ('DET @ CHA', 2026-04-10). When a tool returns needs_choice, ask "
    "which player is meant. Limits come back as data: say them in the same sentence as the number. The "
    "statsplus://vocabulary resource has the glossary and filter table."
)


def build_remote_server(
    *,
    settings: RemoteSettings,
    grant_store: GrantStore,
    jwks=None,
    today: Callable[[], Date] = Date.today,
    firebase_http_client=None,
    api_transport=None,
) -> MCPServer:
    """`firebase_http_client` and `api_transport` are test seams: they inject the
    transport `GrantTokenProvider`'s Firebase exchange and each grant's `StatsPlusAPI`
    use, so tests never touch the real network. Both default to `None`, which is a
    real `httpx.AsyncClient` (production)."""

    jwks = jwks or GoogleJWKS()
    auth_provider = StatsPlusAuthProvider(
        resource_url=settings.resource_url,
        login_base_url=settings.issuer_url,
        firebase_project_id=settings.firebase_project_id,
        firebase_api_key=settings.firebase_api_key,
        grant_store=grant_store,
        jwks=jwks,
        encryption_key=settings.encryption_key,
    )

    api_cache: dict[str, StatsPlusAPI] = {}

    async def api_for_caller() -> StatsPlusAPI:
        token = get_access_token()
        grant_id = (token.claims or {}).get("grant_id") if token else None
        if token is None or not grant_id:
            raise RemoteAuthError("No signed-in StatsPlus grant for this request.")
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
        )
        api = StatsPlusAPI(
            Settings(
                base_url=settings.api_base_url,
                send_date_to=settings.send_date_to,
                sheet_filters=settings.sheet_filters,
            ),
            token_provider,
            transport=api_transport,
        )
        api_cache[grant_id] = api
        return api

    async def call(
        ctx: Context, date: str | None, work: Callable[[StatsPlusAPI], Awaitable[ToolOutput]]
    ) -> CallToolResult:
        if not valid_date(date):
            return error_result(f"date must be YYYY-MM-DD, got {date!r}.")
        try:
            api = await api_for_caller()
            output = await work(api)
        except (ConfigurationError, RemoteAuthError) as error:
            # The grant's Firebase credential was refused (or none exists): the caller must
            # sign in again. Surfaced as a tool error, since Streamable HTTP tool results
            # carry outcomes as data rather than a fresh HTTP status per call.
            return error_result(f"StatsPlus sign-in is required or was revoked: {error}")
        except EndpointNotAllowed as error:
            return error_result(str(error))
        except APIError as error:
            return error_result(f"StatsPlus returned an error ({error.status} {error.code}): {error.message}")
        return to_result(output, structured=client_supports_apps(ctx))

    async def get_slate(ctx: Context, date: DateArg = None) -> CallToolResult:
        return await call(ctx, date, lambda api: slate.run(api, date, sheet_filters=settings.sheet_filters))

    async def get_matchup(
        game: Annotated[
            str, Field(description="The game by its teams, e.g. 'DET @ CHA' or 'Pistons at Hornets'.")
        ],
        ctx: Context,
        date: DateArg = None,
        player: Annotated[
            str | None,
            Field(
                description="Player name. Omit for both teams. Use 'Name (TEAM)' to pick between namesakes."
            ),
        ] = None,
    ) -> CallToolResult:
        return await call(
            ctx, date, lambda api: matchup.run(api, game, date, player, sheet_filters=settings.sheet_filters)
        )

    async def query_game_logs(
        player: Annotated[str, Field(description="Player name, e.g. 'Cade Cunningham'.")],
        ctx: Context,
        vs: Annotated[list[game_logs.VsFilter] | None, Field(description="Opponent filters.")] = None,
        last_n: Annotated[int | None, Field(ge=1, le=82, description="Keep only his last N games.")] = None,
        season: Annotated[str | None, Field(description="Season as 'YYYY-YY', e.g. '2025-26'.")] = None,
        date: DateArg = None,
        market: Annotated[
            game_logs.Market, Field(description="The stat the question is about (charted). Default PTS.")
        ] = "PTS",
    ) -> CallToolResult:
        return await call(
            ctx,
            date,
            lambda api: game_logs.run(
                api,
                player=player,
                vs=vs,
                last_n=last_n,
                season=season,
                date=date,
                market=market,
                send_date_to=settings.send_date_to,
                sheet_filters=settings.sheet_filters,
                today=today,
            ),
        )

    async def get_targets(ctx: Context, date: DateArg = None) -> CallToolResult:
        return await call(ctx, date, lambda api: targets.run(api, date))

    server = MCPServer(
        "StatsPlus",
        instructions=_INSTRUCTIONS,
        auth_server_provider=auth_provider,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.issuer_url),
            resource_server_url=AnyHttpUrl(settings.resource_url),
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
        ),
    )
    for fn, name, title, description in (
        (get_slate, "get_slate", "Slate", slate.description(settings.sheet_filters)),
        (get_matchup, "get_matchup", "Matchup", matchup.description(settings.sheet_filters)),
        (query_game_logs, "query_game_logs", "Game logs", game_logs.description(settings.sheet_filters)),
        (get_targets, "get_targets", "Targets", targets.DESCRIPTION),
    ):
        server.add_tool(fn, name=name, title=title, description=description, annotations=READ_ONLY)

    @server.resource(
        "statsplus://vocabulary",
        name="StatsPlus vocabulary",
        description="Glossary, the 1-30 rank scale and how a Matchup row chains into a game-log filter.",
        mime_type="text/markdown",
    )
    def vocabulary() -> str:
        return vocabulary_markdown(settings.sheet_filters)

    @server.custom_route("/login", methods=["GET"])
    async def login(request: Request) -> Response:
        flow_id = request.query_params.get("flow", "")
        try:
            auth_provider.pending_authorization(flow_id)
        except LoginFlowError as error:
            return PlainTextResponse(str(error), status_code=400)
        return HTMLResponse(
            login_page_html(
                api_key=settings.firebase_api_key,
                auth_domain=f"{settings.firebase_project_id}.firebaseapp.com",
                project_id=settings.firebase_project_id,
                flow_id=flow_id,
                callback_url=f"{settings.issuer_url.rstrip('/')}/login/callback",
            )
        )

    @server.custom_route("/login/callback", methods=["POST"])
    async def login_callback(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            return PlainTextResponse("invalid JSON body", status_code=400)
        flow_id = body.get("flow", "")
        id_token = body.get("id_token", "")
        firebase_refresh_token = body.get("refresh_token", "")
        if not (flow_id and id_token and firebase_refresh_token):
            return PlainTextResponse("flow, id_token and refresh_token are required", status_code=400)
        try:
            redirect_url = await auth_provider.complete_login(
                flow_id, id_token=id_token, firebase_refresh_token=firebase_refresh_token
            )
        except LoginFlowError as error:
            return PlainTextResponse(str(error), status_code=400)
        return JSONResponse({"redirect": redirect_url})

    return server


def main() -> None:  # pragma: no cover - process entry point; exercised by deployment, not tests
    import asyncio

    logging.basicConfig(level=logging.INFO)
    settings = RemoteSettings.from_env()

    async def run() -> None:
        from statsplus_mcp.remote.postgres_grants import PostgresGrantStore

        grant_store = await PostgresGrantStore.connect(settings.database_url)
        server = build_remote_server(settings=settings, grant_store=grant_store)
        port = int(os.environ.get("PORT", "8000"))
        try:
            await server.run_streamable_http_async(host="0.0.0.0", port=port)
        finally:
            await grant_store.close()

    asyncio.run(run())


if __name__ == "__main__":  # pragma: no cover
    main()
