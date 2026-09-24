"""Builds the StatsPlus `MCPServer`: four read tools and the vocabulary resource.

SDK traps from crf04/statsplus#79:
- `MCPServer(extensions=[apps])` reads the Apps extension at construction, so a
  UI tool registered afterwards is silently dropped. `apps.tool(...)` is called
  for every UI-bound tool (get_slate, get_matchup, query_game_logs) before the
  `MCPServer(...)` call; `get_targets` stays text-only and is added afterwards
  with `server.add_tool`, since it carries no card (crf04/statsplus-mcp#2).
- A tool annotated `-> dict` silently gets no structuredContent. Every tool here
  returns a `CallToolResult` built by `results.to_result`.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import date as Date
from pathlib import Path
from typing import Annotated, Any

from mcp.server.apps import Apps, client_supports_apps
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from statsplus_mcp.api import APIError, ConfigurationError, EndpointNotAllowed, Settings, StatsPlusAPI
from statsplus_mcp.auth_local import AuthError, FirebaseTokenProvider
from statsplus_mcp.ops.cache import CacheKey, SharedCache
from statsplus_mcp.ops.call_log import log_call, reset_backend_calls
from statsplus_mcp.ops.limits import RateLimiter, caller_uid, limit_reached_output
from statsplus_mcp.resolve import valid_date
from statsplus_mcp.results import ToolOutput, error_result, to_result
from statsplus_mcp.tools import game_logs, matchup, slate, targets
from statsplus_mcp.vocabulary import RANK_SCALE, vocabulary_markdown

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "StatsPlus reports NBA matchup facts from the user's own StatsPlus account; it never predicts. "
    "{ranks} Matchup Scores are labelled on the value (positive favours the player). Name games by teams "
    "and date ('DET @ CHA', 2026-04-10). When a tool returns needs_choice, ask the user which player they "
    "mean. Limits come back as data: say them in the same sentence as the number. The "
    "statsplus://vocabulary resource has the glossary and filter table."
)
RANKS_SHEET = (
    f"Every opponent rank is on one scale: {RANK_SCALE}. To chain a Matchup driver into game logs, pass its "
    "`row`: the game logs then rank the same metric as the Matchup."
)
RANKS_NEAREST = (
    f"Every opponent rank runs {RANK_SCALE}, but a game-log filter can rank a different metric than the "
    "Matchup row it came from: a driver marked `nearest` (with its reason) ranks something else, so the same "
    "team can rank differently in its game logs. Say so whenever you chain one."
)


def instructions(sheet_filters: bool) -> str:
    return _INSTRUCTIONS.format(ranks=RANKS_SHEET if sheet_filters else RANKS_NEAREST)


DateArg = Annotated[str | None, Field(description="Slate date, YYYY-MM-DD (US Eastern). Omit for today.")]
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)

CARDS_DIR = Path(__file__).parent / "cards"


def build_card(name: str) -> str:
    """One self-contained HTML document: the card with the shared CSS and bridge inlined."""

    html = (CARDS_DIR / f"{name}.html").read_text()
    html = html.replace("/*SHARED_CSS*/", (CARDS_DIR / "shared.css").read_text())
    return html.replace("/*BRIDGE_JS*/", (CARDS_DIR / "bridge.js").read_text())


def _default_api() -> StatsPlusAPI:
    return StatsPlusAPI(Settings.from_env(), FirebaseTokenProvider.from_env())


def build_server(
    api_factory: Callable[[], StatsPlusAPI] = _default_api,
    *,
    today: Callable[[], Date] = Date.today,
    sheet_filters: bool | None = None,
    limiter: RateLimiter | None = None,
    cache: SharedCache | None = None,
) -> MCPServer:
    """`sheet_filters` defaults to STATSPLUS_SHEET_FILTERS; it shapes the descriptions, so it is fixed here.

    `limiter` and `cache` default to one process-wide `RateLimiter`/`SharedCache` (env-configured,
    real clock); tests inject their own with a fake clock to control caps and TTLs.
    """

    if sheet_filters is None:
        sheet_filters = Settings.from_env().sheet_filters
    limiter = limiter or RateLimiter()
    cache = cache or SharedCache()
    api_holder: dict[str, StatsPlusAPI] = {}

    def api() -> StatsPlusAPI:
        # Built on first use so the server starts (and lists tools) without credentials.
        if "api" not in api_holder:
            api_holder["api"] = api_factory()
        return api_holder["api"]

    async def call(
        ctx: Context,
        date: str | None,
        *,
        tool: str,
        arguments: dict[str, Any],
        work: Callable[[], Awaitable[ToolOutput]],
        cache_key: CacheKey | None = None,
    ) -> CallToolResult:
        """Tool dispatch (Seam 4): limits -> cache -> run -> log. `cache_key` is set only for the two
        shared-cache tools (get_slate, get_matchup); get_targets and query_game_logs are per-user and
        always run. A capped call never reaches `work()` or the backend."""

        if not valid_date(date):
            return error_result(f"date must be YYYY-MM-DD, got {date!r}.")
        uid = caller_uid()
        started = time.perf_counter()
        reset_backend_calls()
        decision = limiter.allow(uid)
        cache_hit = False
        outcome = "ok"
        output: ToolOutput | None = None
        error_text: str | None = None
        try:
            if not decision.allowed:
                outcome = "limit"
                output = limit_reached_output(decision)
            elif cache_key is not None and (hit := cache.get(cache_key)) is not None:
                cache_hit = True
                output = hit
            else:
                output = await work()
                if cache_key is not None and not output.error:
                    cache.set(cache_key, output, date=date)
        except (ConfigurationError, AuthError) as error:
            outcome = "error"
            error_text = f"StatsPlus is not configured: {error}"
        except EndpointNotAllowed as error:
            outcome = "error"
            error_text = str(error)
        except APIError as error:
            outcome = "error"
            error_text = f"StatsPlus returned an error ({error.status} {error.code}): {error.message}"
        else:
            if output.error:
                outcome = "error"

        latency_ms = (time.perf_counter() - started) * 1000
        if output is None:
            result = error_result(error_text or "StatsPlus error.")
            response_size = len(error_text or "")
        else:
            result = to_result(output, structured=client_supports_apps(ctx))
            response_size = len(output.text) + (len(json.dumps(output.data)) if output.data else 0)
        log_call(
            tool=tool,
            uid=uid,
            arguments=arguments,
            latency_ms=latency_ms,
            response_size=response_size,
            cache_hit=cache_hit,
            outcome=outcome,
        )
        return result

    async def get_slate(ctx: Context, date: DateArg = None) -> CallToolResult:
        return await call(
            ctx,
            date,
            tool="get_slate",
            arguments={"date": date},
            cache_key=("get_slate", date),
            work=lambda: slate.run(api(), date, sheet_filters=sheet_filters),
        )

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
            ctx,
            date,
            tool="get_matchup",
            arguments={"game": game, "date": date, "player": player},
            cache_key=("get_matchup", date, game, player),
            work=lambda: matchup.run(api(), game, date, player, sheet_filters=sheet_filters),
        )

    async def query_game_logs(
        player: Annotated[str, Field(description="Player name, e.g. 'Cade Cunningham'.")],
        ctx: Context,
        vs: Annotated[
            list[game_logs.VsFilter] | None,
            Field(
                description="Opponent filters; each keeps opponents ranked low..high (1 = allows the most) "
                "on a readable `filter` label, or on a Defense Sheet `row` when a Matchup driver carries one."
            ),
        ] = None,
        last_n: Annotated[int | None, Field(ge=1, le=82, description="Keep only his last N games.")] = None,
        season: Annotated[str | None, Field(description="Season as 'YYYY-YY', e.g. '2025-26'.")] = None,
        date: DateArg = None,
        market: Annotated[
            game_logs.Market, Field(description="The stat the question is about (charted). Default PTS.")
        ] = "PTS",
    ) -> CallToolResult:
        # Per-user (game_logs.run resolves the player itself); never put in the shared cache.
        return await call(
            ctx,
            date,
            tool="query_game_logs",
            arguments={
                "player": player,
                "vs": vs,
                "last_n": last_n,
                "season": season,
                "date": date,
                "market": market,
            },
            work=lambda: game_logs.run(
                api(),
                player=player,
                vs=vs,
                last_n=last_n,
                season=season,
                date=date,
                market=market,
                send_date_to=api().settings.send_date_to,
                sheet_filters=sheet_filters,
                today=today,
            ),
        )

    async def get_targets(ctx: Context, date: DateArg = None) -> CallToolResult:
        # Per-user (the caller's own Targets); never put in the shared cache.
        return await call(
            ctx, date, tool="get_targets", arguments={"date": date}, work=lambda: targets.run(api(), date)
        )

    apps = Apps()
    for fn, name, title, description, card in (
        (get_slate, "get_slate", "Slate", slate.description(sheet_filters), "slate"),
        (get_matchup, "get_matchup", "Matchup", matchup.description(sheet_filters), "matchup"),
        (query_game_logs, "query_game_logs", "Game logs", game_logs.description(sheet_filters), "game-logs"),
    ):
        apps.tool(
            resource_uri=f"ui://statsplus/{card}.html",
            name=name,
            title=title,
            description=description,
            annotations=READ_ONLY,
        )(fn)
    for card in ("slate", "matchup", "game-logs"):
        apps.add_html_resource(
            f"ui://statsplus/{card}.html",
            build_card(card),
            name=f"StatsPlus {card} card",
            prefers_border=True,
        )

    # Built after every UI tool is registered on `apps`: MCPServer reads the
    # extension's tools at construction (crf04/statsplus#79).
    server = MCPServer("StatsPlus", instructions=instructions(sheet_filters), extensions=[apps])
    server.add_tool(
        get_targets,
        name="get_targets",
        title="Targets",
        description=targets.DESCRIPTION,
        annotations=READ_ONLY,
    )

    @server.resource(
        "statsplus://vocabulary",
        name="StatsPlus vocabulary",
        description="Glossary, the 1-30 rank scale and how a Matchup row chains into a game-log filter.",
        mime_type="text/markdown",
    )
    def vocabulary() -> str:
        return vocabulary_markdown(sheet_filters)

    return server


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    build_server().run()


if __name__ == "__main__":
    main()
