"""Builds the StatsPlus `MCPServer`: four read tools and the vocabulary resource.

SDK traps from crf04/statsplus#79:
- `MCPServer(extensions=[apps])` reads the Apps extension at construction, so a
  UI tool registered afterwards is silently dropped. The cards arrive in
  crf04/statsplus-mcp#2: register their `apps.tool(...)`s first, then pass
  `extensions=[apps]` here. No UI tool exists yet, so no extension is passed.
- A tool annotated `-> dict` silently gets no structuredContent. Every tool here
  returns a `CallToolResult` built by `results.to_result`.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date as Date
from typing import Annotated

from mcp.server.apps import client_supports_apps
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from statsplus_mcp.api import APIError, ConfigurationError, EndpointNotAllowed, Settings, StatsPlusAPI
from statsplus_mcp.auth_local import AuthError, FirebaseTokenProvider
from statsplus_mcp.resolve import valid_date
from statsplus_mcp.results import ToolOutput, error_result, to_result
from statsplus_mcp.tools import game_logs, matchup, slate, targets
from statsplus_mcp.vocabulary import RANK_SCALE, vocabulary_markdown

logger = logging.getLogger(__name__)

INSTRUCTIONS = (
    "StatsPlus reports NBA matchup facts from the user's own StatsPlus account; it never predicts. "
    f"Every opponent rank is on one scale: {RANK_SCALE}. Matchup Scores are labelled on the value "
    "(positive favours the player). Name games by teams and date ('DET @ CHA', 2026-04-10). When a tool "
    "returns needs_choice, ask the user which player they mean. Limits come back as data: say them in the "
    "same sentence as the number. The statsplus://vocabulary resource has the glossary and filter table."
)

DateArg = Annotated[str | None, Field(description="Slate date, YYYY-MM-DD (US Eastern). Omit for today.")]
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)


def _default_api() -> StatsPlusAPI:
    return StatsPlusAPI(Settings.from_env(), FirebaseTokenProvider.from_env())


def build_server(
    api_factory: Callable[[], StatsPlusAPI] = _default_api,
    *,
    today: Callable[[], Date] = Date.today,
) -> MCPServer:
    api_holder: dict[str, StatsPlusAPI] = {}

    def api() -> StatsPlusAPI:
        # Built on first use so the server starts (and lists tools) without credentials.
        if "api" not in api_holder:
            api_holder["api"] = api_factory()
        return api_holder["api"]

    async def call(
        ctx: Context, date: str | None, work: Callable[[], Awaitable[ToolOutput]]
    ) -> CallToolResult:
        if not valid_date(date):
            return error_result(f"date must be YYYY-MM-DD, got {date!r}.")
        try:
            output = await work()
        except (ConfigurationError, AuthError) as error:
            return error_result(f"StatsPlus is not configured: {error}")
        except EndpointNotAllowed as error:
            return error_result(str(error))
        except APIError as error:
            return error_result(f"StatsPlus returned an error ({error.status} {error.code}): {error.message}")
        return to_result(output, structured=client_supports_apps(ctx))

    async def get_slate(ctx: Context, date: DateArg = None) -> CallToolResult:
        return await call(ctx, date, lambda: slate.run(api(), date))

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
        return await call(ctx, date, lambda: matchup.run(api(), game, date, player))

    async def query_game_logs(
        player: Annotated[str, Field(description="Player name, e.g. 'Cade Cunningham'.")],
        ctx: Context,
        vs: Annotated[
            list[game_logs.VsFilter] | None,
            Field(
                description="Opponent filters; each keeps opponents ranked low..high (1 = allows the most)."
            ),
        ] = None,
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
            lambda: game_logs.run(
                api(),
                player=player,
                vs=vs,
                last_n=last_n,
                season=season,
                date=date,
                market=market,
                send_date_to=api().settings.send_date_to,
                today=today,
            ),
        )

    async def get_targets(ctx: Context, date: DateArg = None) -> CallToolResult:
        return await call(ctx, date, lambda: targets.run(api(), date))

    server = MCPServer("StatsPlus", instructions=INSTRUCTIONS)
    for fn, name, title, description in (
        (get_slate, "get_slate", "Slate", slate.DESCRIPTION),
        (get_matchup, "get_matchup", "Matchup", matchup.DESCRIPTION),
        (query_game_logs, "query_game_logs", "Game logs", game_logs.DESCRIPTION),
        (get_targets, "get_targets", "Targets", targets.DESCRIPTION),
    ):
        server.add_tool(fn, name=name, title=title, description=description, annotations=READ_ONLY)

    @server.resource(
        "statsplus://vocabulary",
        name="StatsPlus vocabulary",
        description="Glossary, the 1-30 rank scale, the Base -> game-log filter table and shot-zone fallbacks.",
        mime_type="text/markdown",
    )
    def vocabulary() -> str:
        return vocabulary_markdown()

    return server


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    build_server().run()


if __name__ == "__main__":
    main()
