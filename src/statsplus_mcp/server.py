"""Builds the StatsPlus `MCPServer`: seventeen read tools, the creates `save_target` and
`save_filter_set` (crf04/statsplus#255) and `publish_report` (crf04/statsplus#342), the one-Target edit and
delete `update_target` and `delete_target` (crf04/statsplus#600), the watchlist edits
`watch_players` and `unwatch_players` (crf04/statsplus#558), the vocabulary
resource, and the skills under `skills/` over the Skills extension (`skills.py`, crf04/statsplus#523).

SDK traps from crf04/statsplus#79:
- `MCPServer(extensions=[apps])` reads the Apps extension at construction, so a
  UI tool registered afterwards is silently dropped: register every UI tool with
  `apps.tool(...)` before the `MCPServer(...)` call.
- A tool annotated `-> dict` silently gets no structuredContent. Every tool here
  returns a `CallToolResult` built by `results.to_result`.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from datetime import date as Date
from pathlib import Path
from typing import Annotated, Any

from mcp.server.apps import Apps, ResourceCsp, client_supports_apps
from mcp.server.auth.provider import OAuthAuthorizationServerProvider
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata, func_metadata
from mcp_types import CallToolResult, Icon, ImageContent, ToolAnnotations
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from statsplus_mcp import season_choice, web_cards
from statsplus_mcp.api import (
    NEXT_GAME_DAY,
    APIError,
    ConfigurationError,
    EndpointNotAllowed,
    Params,
    Settings,
    StatsPlusAPI,
)
from statsplus_mcp.auth_local import AuthError, FirebaseTokenProvider
from statsplus_mcp.descriptions import DESCRIPTIONS, instructions
from statsplus_mcp.ops.access import request_stamp, was_authorized, watch_account
from statsplus_mcp.ops.cache import CacheKey, SharedCache, eastern_today, normalize_key_text, reset_sources
from statsplus_mcp.ops.call_log import log_call, reset_backend_calls
from statsplus_mcp.ops.caller import web_caller
from statsplus_mcp.ops.limits import InFlight, LimitDecision, RateLimiter, caller_uid, limit_reached_output
from statsplus_mcp.resolve import valid_date
from statsplus_mcp.results import ToolOutput, error_result, to_result
from statsplus_mcp.skills import Skills
from statsplus_mcp.tools import (
    backtest,
    bet_links,
    board,
    defense_ranks,
    game_logs,
    game_logs_players,
    injuries,
    injury_scenarios,
    kalshi_ladder,
    matchup,
    minutes,
    on_off,
    reports,
    rotation,
    save,
    season_stats,
    slate,
    spot,
    target_edit,
    targets,
    watchlist,
)
from statsplus_mcp.vocabulary import StatColumnArg, vocabulary_markdown

logger = logging.getLogger(__name__)


DateArg = Annotated[
    str | None,
    Field(
        description="Slate date, YYYY-MM-DD (US Eastern). Omit for today. If the user names no date and "
        "that Slate has no games (e.g. the offseason), ask the user which date they mean; never guess a "
        "future game's date."
    ),
]
SlateDateArg = Annotated[
    str | None,
    Field(
        description="Slate date, YYYY-MM-DD (US Eastern). Omit for today; when today has no games the "
        "answer is the next game day's Slate (or the last one) and says so. If the user names a date and "
        "that Slate has no games, ask the user which date they mean; never guess a future game's date."
    ),
]
MatchupDateArg = Annotated[
    str | None,
    Field(
        description="Slate date, YYYY-MM-DD (US Eastern), for a `game`; omit for today's Slate, or the next game day's when today has no games (the answer says so). Omit both `date` "
        "and `game`, and pass `opponent`, for an Unscheduled Matchup (no scheduled game needed): use that "
        "whenever the user names an opponent but no game or date. If a Slate has no games, offer the "
        "Unscheduled Matchup or ask the user which date they mean; never guess a future game's date."
    ),
]
BRIEF = (
    "True for the facts only: no reading notes, team context, links or next step. Every number, row and limit "
    "stays."
)
Brief = Annotated[bool, Field(description=BRIEF)]
BoardBrief = Annotated[bool, Field(description=BRIEF + " Pass it again with each cursor.")]
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)

# The three creates (crf04/statsplus#255, crf04/statsplus#342): they write one item to the user's account
# when asked, and never edit or delete.
SAVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)

# The watchlist edits (crf04/statsplus#558) write only the caller's own watchlist, and repeating one changes
# nothing; a removal deletes a watchlist entry. get_changes records the caller's last check on every call but a
# `from_check` re-read, which deletes nothing but makes the next call answer from it.
WATCH = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
UNWATCH = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
CHECK = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)

# update_target and delete_target (crf04/statsplus#600): one saved Target per call, overwritten or deleted, so
# an app that asks before destructive tools asks; repeating either leaves the same end state.
EDIT = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
TargetId = Annotated[
    int,
    Field(ge=1, description="The Target's id: the number at the end of its get_targets link, /targets/<id>."),
]
TargetTitle = Annotated[
    str,
    Field(
        min_length=1,
        description="The Target's title as get_targets gives it; nothing changes unless it is the stored title.",
    ),
]

WatchPlayers = Annotated[
    list[Annotated[str, Field(min_length=1)]],
    Field(
        min_length=1,
        max_length=watchlist.MAX_PLAYERS,
        description="1 to 100 player names, e.g. ['Jayson Tatum']; 'Name (TEAM)' picks between namesakes.",
    ),
]

# A Draft Target's inputs, shared by backtest_draft_target and save_target.
DraftOpponent = Annotated[str, Field(description="The Draft's opponent, e.g. 'OKC' or 'Thunder'.")]
DraftQualifiers = Annotated[
    list[backtest.Qualifier],
    Field(
        min_length=1,
        max_length=10,
        description="1-10 Qualifiers, each a rule a player must meet; he must meet every one. Told apart by "
        "`base`: a Diet share (`shot_zones`, `play_types`, `shot_types`, `assist_locations`: `slice_key`, "
        "`comparator`, `threshold` 0-1), a Position (`position`: `groups`, a non-empty subset of Guard, Wing "
        "and Big; at most one per Target) or a season average (`season_average`: `stat`, `comparator`, "
        "`threshold` 0 to 1000; `stat` a stat column, raw or /36, or a play-by-play stat, raw only, which "
        "is never a column: percent 0-100, xEFG% up to 150, feet, or per game).",
    ),
]
DraftDefender = Annotated[
    backtest.Defender | None,
    Field(description="Condition: keep only the opponent's games by one of its players' minutes."),
]
DraftFromDate = Annotated[
    str | None, Field(description="Condition: keep the opponent's games on or after YYYY-MM-DD.")
]
DraftToDate = Annotated[
    str | None, Field(description="Condition: keep the opponent's games on or before YYYY-MM-DD.")
]
DraftPlayerMinutes = Annotated[
    int | None,
    Field(ge=0, le=48, description="Condition: keep only a player's games of more than N minutes."),
]
DraftColumns = Annotated[
    list[StatColumnArg] | None,
    Field(
        min_length=1,
        description="Stat columns to report; each comes with its raw or /36 twin (PTS -> PTS, PTS/36). "
        "Omit for the Qualifiers' defaults.",
    ),
]
DraftGradedBy = Annotated[
    StatColumnArg | None,
    Field(description="The column players are ordered by; one of `columns`. Default: the first."),
]
DraftSeason = Annotated[
    backtest.Season | None,
    Field(
        description="'2025-26' or '2026-27'; no other season is available. Omit for CourtAI's default season, "
        "the newest it offers, as the web app's Target Lab reads it. A season "
        "before the default is the past season and says nothing about today's players.",
    ),
]
SaveSeason = Annotated[
    backtest.Season | None,
    Field(
        description="'2025-26' or '2026-27'; no other season is available. Used only to find a defender "
        "Condition's player; omit it for CourtAI's published season's roster, 2025-26.",
    ),
]

EvidenceSeason = Annotated[
    backtest.Season | None,
    Field(
        description="The Evidence season: omit it for CourtAI's default, the newest season CourtAI offers up to "
        "the game's or Slate date's season. Pass a season only when the user names "
        "one; the answer says which season it read and names each input still read from an earlier season with "
        "its games. A 2025-26 game cannot be read with 2026-27 evidence, and a season CourtAI does not offer yet "
        "is an error, never another season's numbers.",
    ),
]

# The game-log filters a Saved Filter Set can hold, shared by query_game_logs and save_filter_set.
LogPlayer = Annotated[str, Field(description="Player name, e.g. 'Cade Cunningham'.")]
LogVs = Annotated[
    list[game_logs.VsFilter] | None,
    Field(
        description="Opponent filters; each keeps opponents ranked low..high (30 = allows the most) "
        "on a readable `filter` label, or on a Defense Sheet `row` when a Matchup driver carries one."
    ),
]
LogLastN = Annotated[
    int | None, Field(ge=1, le=game_logs.MAX_LAST_N, description="Keep only his last N games.")
]
LogSeason = Annotated[
    str | None,
    Field(
        description="Season as 'YYYY-YY', e.g. '2025-26'. Omit it for CourtAI's default, the newest season "
        "CourtAI offers up to today's; a season CourtAI does not offer yet is an error."
    ),
]
LogLocation = Annotated[game_logs.Location | None, Field(description="Keep only his 'home' or 'away' games.")]
LogOpponent = Annotated[
    str | None,
    Field(description="Keep only games against this one NBA team, e.g. 'OKC' or 'Thunder'."),
]
# `with` is a Python keyword, so the parameter is `with_` and the tool's property is `with`.
LogWith = Annotated[
    list[str] | None,
    Field(
        alias="with",
        description="Teammate names; keep only games where every one of them also appeared in the "
        "game for his team (game-level, not on-court).",
    ),
]
LogWithout = Annotated[
    list[str] | None,
    Field(
        description="Teammate names; drop games where any of them appeared in the game for his "
        "team (game-level, not on-court)."
    ),
]
LogStats = Annotated[
    list[game_logs.StatFilter] | None,
    Field(
        description="Ranges on his own stat line; keep only games where every one holds, e.g. "
        "[{stat: 'PTS', min: 30}] = 30+ points. Inclusive; FG_PCT is a 0-1 fraction; USG% is PBPStats usage on a 0-100 scale; REB_CHANCES, POTENTIAL_AST and TOUCHES through AVG_SPEED are NBA.com player-tracking stats (null = not tracked yet, never 0); REB_CONV_PCT and AST_CONV_PCT are 0-1 ratios like FG_PCT. "
        + game_logs.PBP_WORDS
    ),
]
LogFromDate = Annotated[str | None, Field(description="Keep only his games on or after YYYY-MM-DD.")]
LogToDate = Annotated[
    str | None,
    Field(description="Keep only his games on or before YYYY-MM-DD; the season averages stop there too."),
]

LogMarket = Annotated[
    game_logs.MarketArg, Field(description="The stat the question is about (charted). Default PTS.")
]
LogMinutes = game_logs.MinutesRange | None
LogLine = Annotated[
    float | None,
    Field(
        ge=0,
        le=game_logs.MAX_LINE,
        allow_inf_nan=False,
        description="The line to count games over for `market`, 0 to 1000 (a game exactly on it is not over); "
        "omit it and the line day's line for `market` is used when there is one, else a game "
        "with a stored sportsbook closing line for `market` is counted against that line, every other game against his season average rounded to 1 decimal.",
    ),
]
LogColumns = Annotated[
    list[game_logs.ColumnArg] | None,
    Field(
        description="More of his stats on every game row and in both averages, beside `market`, PTS, REB, "
        "AST and MIN, e.g. ['FGA', 'FG3A', 'FTA', 'POTENTIAL_AST']: any `market` value, MIN, a tracking stat or a "
        "play-by-play metric (PBP_*, units as in `stats`). A tracking stat not collected for a game reads n/a, and a "
        "play-by-play metric without play-by-play reads no play-by-play, never 0."
    ),
]


def _compact_entry(schema: dict[str, Any]) -> None:
    """Each key as its bare type: the top-level argument states its description and values (the server still
    checks them), and an entry leaves a key out rather than sending null."""

    def bare(prop: dict[str, Any]) -> dict[str, Any]:
        prop = next(t for t in prop.get("anyOf", [prop]) if t.get("type") != "null")
        kept = {k: v for k, v in prop.items() if k not in ("description", "title", "default", "enum")}
        return kept | ({"items": bare(prop["items"])} if "items" in prop else {})

    schema["properties"] = {key: bare(prop) for key, prop in schema["properties"].items()}


class LogEntry(BaseModel):
    """One player's own arguments, each as the top-level one, for this entry only."""

    # Each key is described once, at the top level, since a schema's tokens are paid on every chat.
    model_config = ConfigDict(extra="forbid", title="LogEntry", json_schema_extra=_compact_entry)

    player: LogPlayer
    market: LogMarket | None = None
    line: LogLine = None
    vs: LogVs = None
    last_n: LogLastN = None
    minutes: LogMinutes = None
    location: LogLocation = None
    opponent: LogOpponent = None
    with_: LogWith = None
    without: LogWithout = None
    stats: LogStats = None
    from_date: LogFromDate = None
    to_date: LogToDate = None
    columns: LogColumns = None


CARDS_DIR = Path(__file__).parent / "cards"
# The Targets and Backtest cards set their tricodes in Barlow Condensed, the web app's display face,
# and the Game-log card its text in Barlow and Barlow Condensed (crf04/statsplus#384), from Google Fonts:
# a card resource must declare those origins for the host's CSP to allow them, and without them the
# card falls back to a system face (crf04/statsplus#154).
# The web app's own brand mark (statsplus-frontend public/), shown by clients that list a connector's icon.
ICONS = [
    Icon(src="https://courtai.app/logo512.png", mime_type="image/png", sizes=["512x512"]),
    Icon(src="https://courtai.app/logo.svg", mime_type="image/svg+xml", sizes=["any"]),
]
FONT_CSP = ResourceCsp(resource_domains=["https://fonts.googleapis.com", "https://fonts.gstatic.com"])
FONT_CARDS = ("targets", "backtest", "game-logs")


def build_card(name: str) -> str:
    """One HTML document: the card with the shared CSS and bridge inlined, and for the Targets and
    Backtest cards the web app's Target record (`record.css`, `record.js`) they share."""

    html = (CARDS_DIR / f"{name}.html").read_text()
    for marker, file in (
        ("/*SHARED_CSS*/", "shared.css"),
        ("/*RECORD_CSS*/", "record.css"),
        ("/*RECORD_JS*/", "record.js"),
        ("/*BRIDGE_JS*/", "bridge.js"),
    ):
        html = html.replace(marker, (CARDS_DIR / file).read_text())
    return html


def _owner_api_factory() -> Callable[[], StatsPlusAPI]:
    """The default `api_factory`: the owner's one `StatsPlusAPI`, built lazily on first use (so the
    server starts and lists tools without credentials) and reused for the life of this server."""

    api: StatsPlusAPI | None = None

    def factory() -> StatsPlusAPI:
        nonlocal api
        if api is None:
            api = StatsPlusAPI(Settings.from_env(), FirebaseTokenProvider.from_env())
        return api

    return factory


# Draft Backtests (`POST /user/targets/preview`) one caller may have at the backend at once, and the longest
# backend Retry-After a Backtest waits out itself, once, before answering with the limit.
PREVIEWS_IN_FLIGHT = 4
PREVIEW_RETRY_SECONDS = 10
# The longest an answer waits for its picture (STATSPLUS_GAME_LOG_IMAGE).
PICTURE_SECONDS = 5.0


def account_gate_text(error: APIError, tool: str | None = None) -> str:
    """The tool result for a `rate_limited` or `waitlisted` answer (crf04/statsplus#157). A rate limit
    says when to try again: a Draft Backtest has already waited out a short limit once, so it asks for
    Drafts one at a time; every other tool never retries by itself."""

    if error.code == "waitlisted":
        return f"Your CourtAI account is on the beta waitlist: {error.message}"
    if tool == "backtest_draft_target":
        wait = f" Retry in {error.retry_after} seconds." if error.retry_after is not None else ""
        return (
            f"CourtAI rate limit reached: {error.message}{wait} Draft Backtests are limited per minute: "
            "run them one at a time, not in parallel."
        )
    wait = f"Retry in {error.retry_after} seconds; this" if error.retry_after is not None else "This"
    return f"CourtAI rate limit reached: {error.message} {wait} connector does not retry automatically."


def build_server(
    api_factory: Callable[[], StatsPlusAPI | Awaitable[StatsPlusAPI]] | None = None,
    *,
    today: Callable[[], Date] = Date.today,
    clock: Callable[[], float] = time.time,
    sheet_filters: bool | None = None,
    hide_data_age: bool | None = None,
    game_log_image: bool | None = None,
    limiter: RateLimiter | None = None,
    cache: SharedCache | None = None,
    auth_server_provider: OAuthAuthorizationServerProvider | None = None,
    auth: AuthSettings | None = None,
    json_card_client: Callable[[], Awaitable[bool]] | None = None,
    auth_errors: tuple[type[Exception], ...] = (AuthError,),
    auth_error_text: Callable[[Exception], str] = lambda error: f"CourtAI is not configured: {error}",
    web: web_cards.WebAccess | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> MCPServer:
    """`sheet_filters` defaults to STATSPLUS_SHEET_FILTERS; it shapes the vocabulary, so it is fixed here.
    `hide_data_age` defaults to STATSPLUS_HIDE_DATA_AGE: no as-of footer, card footer or staleness rule.
    `game_log_image` defaults to STATSPLUS_GAME_LOG_IMAGE: a game-log answer carries its chart as a picture
    for a client that renders no cards.

    `limiter` and `cache` default to one process-wide `RateLimiter`/`SharedCache` (env-configured,
    real clock); tests inject their own with a fake clock to control caps and TTLs. `clock` is "now"
    for the as-of footer's ages and season (and the default cache's clock).

    `api_factory` supplies the `StatsPlusAPI` a tool call uses, called fresh on every dispatch (sync or
    async). It defaults to the memoized owner API (stdio); the remote server passes a factory that builds
    one per Firebase-authenticated caller, from their own grant.

    `auth_server_provider`/`auth` are the `MCPServer` OAuth kwargs; the remote server passes its
    Firebase-backed provider and `AuthSettings`, stdio leaves them `None`. `auth_errors`/
    `auth_error_text` let the caller (remote) fold its own auth exception (`RemoteAuthError`) and
    wording into the same sign-in/misconfiguration branch stdio uses for `AuthError`.

    `web` (remote only) adds the web app's Report Builder routes (`web_cards.py`, crf04/statsplus#382),
    which run the card tools as a caller signed in to the web app, on these same limits.

    `sleep` is how a Draft Backtest waits out a short backend rate limit; tests pass a fake.
    """

    if sheet_filters is None:
        sheet_filters = Settings.from_env().sheet_filters
    if hide_data_age is None:
        hide_data_age = Settings.from_env().hide_data_age
    if game_log_image is None:
        game_log_image = Settings.from_env().game_log_image
    limiter = limiter or RateLimiter()
    cache = cache or SharedCache(clock=clock)
    api_factory = api_factory or _owner_api_factory()
    season_rows = season_stats.SeasonRowsCache(clock)
    previews = InFlight(PREVIEWS_IN_FLIGHT)

    async def api() -> StatsPlusAPI:
        if (caller := web_caller()) is not None:
            return caller.api
        result = api_factory()
        return await result if inspect.isawaitable(result) else result

    def api_per_call() -> Callable[[], Awaitable[StatsPlusAPI]]:
        """One tool call's `StatsPlusAPI`, resolved at most once, so its cache key and its work share it."""

        resolved: list[StatsPlusAPI] = []

        async def get() -> StatsPlusAPI:
            if not resolved:
                resolved.append(await api())
            return resolved[0]

        return get

    def defaults(today: str, call_api: Callable[[], Awaitable[StatsPlusAPI]]) -> season_choice.DefaultSeasons:
        """One call's reader of CourtAI's default season (crf04/statsplus#348), `today` being the day a
        page with no date is about."""

        async def read() -> Any:
            return await cache.seasons(await call_api())

        return season_choice.DefaultSeasons(read, today)

    usage_tasks: set[asyncio.Task[None]] = set()  # strong references: a bare task can be collected mid-flight

    async def post_usage(tool: str, outcome: str, latency_ms: float) -> None:
        try:
            await (await api()).post_usage_event(tool, outcome, latency_ms)
        except Exception as error:
            # post_usage_event never raises, so this is the API factory (or token context) failing.
            logger.warning(
                "usage event not recorded: tool=%s outcome=%s error=%s", tool, outcome, type(error).__name__
            )

    def report_usage(tool: str, outcome: str, latency_ms: float) -> None:
        """Fire and forget (crf04/statsplus#261): the result never waits on, or changes with, the post."""

        task = asyncio.create_task(post_usage(tool, outcome, latency_ms))
        usage_tasks.add(task)
        task.add_done_callback(usage_tasks.discard)

    async def chart_image(params: list[tuple[str, str]]) -> bytes | None:
        """A picture is an extra: no failure to get one, and no wait past the deadline, costs the answer."""

        try:
            async with asyncio.timeout(PICTURE_SECONDS):
                return await (await api()).game_log_image(params)
        except Exception as error:
            logger.warning("no game-log image: %s", type(error).__name__)
            return None

    async def call(
        ctx: Context,
        date: str | None,
        *,
        tool: str,
        arguments: dict[str, Any],
        work: Callable[[], Awaitable[ToolOutput]],
        cache_key: Callable[[], Awaitable[CacheKey]] | None = None,
        limited: Callable[[LimitDecision], ToolOutput] = limit_reached_output,
        brief: bool = False,
        usage_name: str | None = None,
    ) -> CallToolResult:
        """Tool dispatch: limits -> cache -> run -> log (crf04/statsplus-mcp#4). `cache_key` is set
        only for the two shared-cache tools (get_slate, get_matchup), and read after the limits, since
        it names the default season the call reads; get_targets and query_game_logs are per-user and
        always run. A capped call never reaches `work()` or the backend. Exactly one log line is
        written per call — including an invalid date and an unexpected exception, which is logged
        with outcome=error and then re-raised unchanged, so a bug still surfaces as it did before
        logging was added. `usage_name` replaces the tool's name in the usage event only, for a kind of
        answer counted apart from the tool's others."""

        uid = caller_uid()
        started = time.perf_counter()
        reset_backend_calls()
        watch_account(cache.access, uid)
        reset_sources()

        def log(*, response_size: int, cache_hit: bool, outcome: str, asks_choice: bool = False) -> None:
            latency_ms = (time.perf_counter() - started) * 1000
            log_call(
                tool=tool,
                uid=uid,
                arguments=arguments,
                latency_ms=latency_ms,
                response_size=response_size,
                cache_hit=cache_hit,
                outcome=outcome,
            )
            # The usage event shares this one exit point, so every path reports exactly once.
            report_usage(
                usage_name or tool,
                "needs_choice" if asks_choice and outcome == "ok" else outcome,
                latency_ms,
            )

        if not valid_date(date):
            error_text = f"date must be YYYY-MM-DD, got {date!r}."
            log(response_size=len(error_text), cache_hit=False, outcome="error")
            return error_result(error_text)

        decision = limiter.allow(uid)
        cache_hit = False
        outcome = "ok"
        output: ToolOutput | None = None
        error_text = None
        try:
            if not decision.allowed:
                outcome = "limit"
                output = limited(decision)
            elif (key := cache_key and await cache_key()) is not None and (hit := cache.get(key)) is not None:
                # The cache is shared, the backend's answer is not: serve a hit only to an account
                # the backend lets in (a waitlisted caller gets what the cold path gives them).
                if not cache.access.allowed(uid):
                    await (await api()).confirm_access()
                    cache.access.grant(request_stamp())
                cache_hit = True
                output = hit
            else:
                output = await work()
                # A result a transient backend problem kept data out of (O1) must not be cached: the
                # next call might not hit the same problem, and caching it (a past date, forever)
                # would keep serving the unavailable data after the backend recovered.
                if key is not None and not output.error and output.unavailable is None:
                    cache.set(key, output, date=date)
        except (ConfigurationError, *auth_errors) as error:
            outcome = "error"
            error_text = auth_error_text(error)
        except EndpointNotAllowed as error:
            outcome = "error"
            error_text = str(error)
        except APIError as error:
            outcome = "error"
            error_text = f"CourtAI returned an error ({error.status} {error.code}): {error.message}"
            if (selected := season_choice.unavailable_text(error)) is not None:
                error_text = selected
            elif (after_game := season_choice.after_game_text(error)) is not None:
                error_text = after_game
            elif error.code == "season_unavailable" and tool == "backtest_draft_target":
                error_text = backtest.season_unavailable_text(error)
            elif error.code == "season_unavailable":
                error_text = f"That season's data is unavailable: {backtest.season_unavailable_cause(error)}"
                # These omit `season` to the published season's roster (crf04/statsplus-mcp#203).
                if tool in ("get_on_off", "save_target") and (
                    pointer := backtest.published_season_pointer(error.details.get("season"))
                ):
                    error_text += f" {pointer}"
            elif error.refuses_the_account:
                error_text = account_gate_text(error, tool)
            if error.code == "rate_limited":
                outcome = "limit"  # the backend's per-minute cap: an honest limit, not a failure
        except Exception:
            log(response_size=0, cache_hit=cache_hit, outcome="error")
            raise
        else:
            if output.error:
                outcome = "error"
            elif output.limited:
                outcome = "limit"
            if was_authorized():
                cache.access.grant(request_stamp())

        if output is None:
            result = error_result(error_text or "CourtAI error.")
            response_size = len(error_text or "")
        else:
            now = datetime.fromtimestamp(clock(), tz=UTC)
            apps = client_supports_apps(ctx)
            # Gemini web currently calls tools without negotiating MCP Apps.
            link_fallback = tool == "query_game_logs" and not apps and not brief
            gemini = (
                output.card
                and (apps or link_fallback)
                and json_card_client is not None
                and await json_card_client()
            )
            if gemini and link_fallback:
                output = game_logs.with_chart_link(output)
            image = None
            if game_log_image and link_fallback and not gemini and output.picture:
                image = await chart_image(output.picture)
            if image is not None:
                output = replace(output, lines=[game_logs.IMAGE_LINE, *output.lines])
            result = to_result(
                output,
                structured=apps,
                now=now,
                data_age=not hide_data_age,
                brief=brief,
                json_card=gemini and apps,
            )
            if image is not None:
                picture = ImageContent(
                    type="image", data=base64.b64encode(image).decode(), mime_type="image/png"
                )
                result = result.model_copy(update={"content": [*result.content, picture]})
            response_size = len(output.text) + (len(json.dumps(output.data)) if output.data else 0)
        log(
            response_size=response_size,
            cache_hit=cache_hit,
            outcome=outcome,
            # A needs_choice result is `ok` data carrying the candidate list (resolve.needs_choice_lines).
            asks_choice=output is not None and "needs_choice" in output.data,
        )
        return result

    async def get_slate(
        ctx: Context,
        date: SlateDateArg = None,
        market: Annotated[
            matchup.MarketArg | None,
            Field(
                description="The market to rank, e.g. 'REB' for rebounds or 'TOV' for turnovers. Omit for "
                "points (PTS). For several markets, use `markets`."
            ),
        ] = None,
        markets: Annotated[
            list[matchup.MarketArg] | None,
            Field(
                min_length=1,
                description="Several markets to scan in one call, e.g. ['PTS', 'REB', 'AST', '3PM']: every player "
                "scored past `min_score` in each, without his Diet.",
            ),
        ] = None,
        min_score: Annotated[
            int | None,
            Field(
                ge=1,
                le=100,
                description="The smallest Matchup Score a scan lists, in percent either way: 6 = +6% or more and "
                f"-6% or less. Default {slate.MIN_SCORE} with `markets`; alone, it scans `market`.",
            ),
        ] = None,
        season: EvidenceSeason = None,
        brief: Brief = False,
    ) -> CallToolResult:
        call_api = api_per_call()
        read = defaults(cache.resolve_date(None), call_api)
        scan = slate.scan_of(market, markets, min_score)
        ranked = scan or market or slate.MARKET

        async def work() -> ToolOutput:
            return await slate.run(
                await call_api(),
                date,
                cache=cache,
                sheet_filters=sheet_filters,
                market=market or slate.MARKET,
                scan=scan,
                season=season,
                defaults=read,
                now=clock,
            )

        async def key() -> CacheKey:
            # A no-date read follows the backend's next-game-day fallback, which moves with the ET
            # day: key it on today's ET date plus the mode, apart from an explicit date's key. A chosen
            # season is its own answer, past dates' hour included (crf04/statsplus#330), and so is each
            # default season (crf04/statsplus#348).
            seasons = (season, await read.for_date(date, season))
            if date:
                return ("get_slate", cache.resolve_date(date), ranked, *seasons)
            return ("get_slate", cache.resolve_date(date), ranked, *seasons, NEXT_GAME_DAY)

        return await call(
            ctx,
            date,
            tool="get_slate",
            arguments={
                "date": date,
                "market": market,
                "markets": markets,
                "min_score": min_score,
                "season": season,
            },
            cache_key=key,
            work=work,
            brief=brief,
        )

    # Each tool a report card can name (crf04/statsplus#342) maps its validated arguments to its run() in
    # one `*_output` function, shared by the tool and by publish_report's rerun of the same call.
    async def get_matchup_output(
        *,
        game,
        date,
        player,
        opponent,
        team,
        market,
        season,
        all_players=False,
        all_players_diets=False,
        call_api=None,
        read=None,
    ) -> ToolOutput:
        call_api = call_api or api_per_call()
        return await matchup.run(
            await call_api(),
            game,
            date,
            player,
            cache=cache,
            opponent=opponent,
            team=team,
            sheet_filters=sheet_filters,
            market=market,
            season=season,
            defaults=read or defaults(cache.resolve_date(None), call_api),
            all_players=all_players,
            all_players_diets=all_players_diets,
            now=clock,
        )

    async def get_matchup(
        ctx: Context,
        game: Annotated[
            str | None,
            Field(
                description="The Slate game by its teams, e.g. 'DET @ CHA' or 'Pistons at Hornets'. Omit it with a "
                "`player` for his team's game, or, with no `date`, for an Unscheduled Matchup against `opponent`."
            ),
        ] = None,
        date: MatchupDateArg = None,
        player: Annotated[
            str | None,
            Field(
                description="Player name. Omit for both teams (or for `team`). Use 'Name (TEAM)' to pick "
                "between namesakes."
            ),
        ] = None,
        opponent: Annotated[
            str | None,
            Field(
                description="The opponent team, e.g. 'CHA' or 'Hornets'. With no `game` and no `date`, gives "
                "an Unscheduled Matchup for `player` or `team` against it."
            ),
        ] = None,
        team: Annotated[
            str | None,
            Field(
                description="A team, e.g. 'DET' or 'Pistons', for an Unscheduled Matchup of that team's players "
                "against `opponent`. Ignored when `player` is given."
            ),
        ] = None,
        market: Annotated[
            matchup.MarketArg | None,
            Field(
                description="With `player`: return only this market's block (his minutes and Diet stay). "
                "With `all_players` and no `player`: narrow the grid to this one market. Omit for every market. "
                "Ignored by the team view without `all_players`; refused with `all_players_diets`."
            ),
        ] = None,
        season: EvidenceSeason = None,
        all_players: Annotated[
            bool,
            Field(
                description="Without `player`: add every listed player's Season Matchup Score in every market "
                "(combos included, low-confidence cells flagged), grouped by team, to the team view. Use it for "
                "all the Matchup Scores in a game, instead of one get_matchup call per player. Ignored with a "
                "`player`."
            ),
        ] = False,
        all_players_diets: Annotated[
            bool,
            Field(
                description="Without `player`: return every listed player's Diet instead of the team view: per "
                "player, grouped by team, his share and the league-average share in every slice of every Base "
                "(whole percents, marked above, below or equal to the league's before rounding), his minutes "
                "averaged over his last 10 games and his injury status. No scores, softest or toughest slices "
                "or Defense Sheet: the team view has those. Use it to find which players lean on a defense's "
                "slices, instead of one get_matchup call per player. Refused with `player`, `all_players` or "
                "`market`."
            ),
        ] = False,
        brief: Brief = False,
    ) -> CallToolResult:
        call_api = api_per_call()
        read = defaults(cache.resolve_date(None), call_api)
        unscheduled = game is None and date is None and bool(opponent)
        # A Slate game's run reads the default; an Unscheduled Matchup reads the Published Season, and a
        # call naming no game is refused before any read.
        reads_default = (
            not unscheduled
            and bool(game or team or opponent or player)
            and not (all_players_diets and matchup.diets_refusal(player, all_players, market))
        )

        async def work() -> ToolOutput:
            return await get_matchup_output(
                game=game,
                date=date,
                player=player,
                opponent=opponent,
                team=team,
                market=market,
                season=season,
                all_players=bool(all_players and not player),
                all_players_diets=all_players_diets,
                call_api=call_api,
                read=read,
            )

        async def key() -> CacheKey:
            return (
                "get_matchup",
                cache.resolve_date(date),
                # A no-date read of a Slate game follows the next game day (an Unscheduled Matchup
                # reads no Slate), so it is keyed apart from an explicit date, as get_slate is.
                NEXT_GAME_DAY if date is None and not unscheduled else None,
                normalize_key_text(game),
                normalize_key_text(player),
                normalize_key_text(opponent),
                normalize_key_text(team),
                # The team view ignores `market` unless it carries the grid, so it must not split the cache.
                market if player or all_players or all_players_diets else None,
                bool(all_players and not player),
                all_players_diets,
                season,
                await read.for_date(date, season) if reads_default else None,
            )

        return await call(
            ctx,
            date,
            tool="get_matchup",
            arguments={
                "game": game,
                "date": date,
                "player": player,
                "opponent": opponent,
                "team": team,
                "market": market,
                "season": season,
                "all_players": all_players,
                "all_players_diets": all_players_diets,
            },
            cache_key=key,
            work=work,
            brief=brief,
        )

    async def query_game_logs_output(*, player=None, players=None, **arguments: Any) -> ToolOutput:
        if (player is None) == (players is None):
            message = "Pass `player` for one player's game logs, or `players` (2 to 15 names) for several; not both."
            return ToolOutput({}, [message], error=True)
        if players is not None:
            # Each entry is read as its own single-player call reads it (crf04/statsplus#557, #634).
            entries = game_logs_players.resolve(players, arguments)
            return await game_logs_players.run(entries, one_player_logs)
        return await one_player_logs(player=player, **arguments)

    async def one_player_logs(**arguments: Any) -> ToolOutput:
        call_api = api_per_call()
        resolved_api = await call_api()
        return await game_logs.run(
            resolved_api,
            **arguments,
            send_date_to=resolved_api.settings.send_date_to,
            sheet_filters=sheet_filters,
            today=today,
            now=clock,
            # The Log Workspace's default: the newest offered season not after today's.
            defaults=defaults(today().isoformat(), call_api),
            players=lambda: cache.players(resolved_api),
        )

    async def query_game_logs(
        ctx: Context,
        player: Annotated[
            str | None,
            Field(description="Player name, e.g. 'Cade Cunningham'. Omit it when passing `players`."),
        ] = None,
        players: Annotated[
            list[str | LogEntry] | None,
            Field(
                min_length=game_logs_players.MIN_PLAYERS,
                max_length=game_logs_players.MAX_PLAYERS,
                description="2 to 15 players instead of `player`: each a name, or an object with that player's own "
                'arguments, e.g. {"player": "Stephon Castle", "market": "AST", "line": 7.5, "without": ["De\'Aaron Fox"]}. '
                "A top-level argument applies to each entry that does not set its own; a top-level `line` only to "
                "entries in the top-level `market`. Repeat a player to ask two things about him. The answer gives one "
                "summary row per entry (games, the market average, games over its line) and its game rows, the newest "
                "kept when they would not fit; an entry that is refused or needs a choice says so, the others still "
                "answer. Never one call per player.",
            ),
        ] = None,
        vs: LogVs = None,
        last_n: LogLastN = None,
        season: LogSeason = None,
        date: DateArg = None,
        market: LogMarket = "PTS",
        minutes: LogMinutes = None,
        location: LogLocation = None,
        opponent: LogOpponent = None,
        with_: LogWith = None,
        without: LogWithout = None,
        stats: LogStats = None,
        from_date: LogFromDate = None,
        to_date: LogToDate = None,
        line: LogLine = None,
        line_date: Annotated[
            str | None,
            Field(
                description="YYYY-MM-DD of the game whose line to count over when the question is about a specific "
                "day's game (a game or Matchup the user named); default: the Slate `date`, else today."
            ),
        ] = None,
        closing: Annotated[
            bool,
            Field(
                description="True to count each game only against its own stored closing line for `market` "
                "(how often he beats his closing line), even when a line is posted; a game without one is not "
                "counted. Not with `line` or `line_date`."
            ),
        ] = False,
        columns: LogColumns = None,
        brief: Brief = False,
    ) -> CallToolResult:
        # Per-user (game_logs.run resolves the player itself); never put in the shared cache.
        async def work() -> ToolOutput:
            return await query_game_logs_output(
                player=player,
                players=players,
                vs=vs,
                last_n=last_n,
                season=season,
                date=date,
                market=market,
                minutes=minutes,
                location=location,
                opponent=opponent,
                with_=with_,
                without=without,
                stats=stats,
                from_date=from_date,
                to_date=to_date,
                line=line,
                line_date=line_date,
                closing=closing,
                columns=columns,
            )

        return await call(
            ctx,
            date,
            tool="query_game_logs",
            arguments={
                "player": player,
                "players": players,
                "vs": vs,
                "last_n": last_n,
                "season": season,
                "date": date,
                "market": market,
                "minutes": minutes,
                "location": location,
                "opponent": opponent,
                "with": with_,
                "without": without,
                "stats": stats,
                "from_date": from_date,
                "to_date": to_date,
                "line": line,
                "line_date": line_date,
                "closing": closing,
                "columns": columns,
            },
            work=work,
            brief=brief,
        )

    # The SDK calls a tool with each argument under its alias, so `with` arrives as a keyword the
    # implementation cannot name; it still advertises the signature (and so the `with` property).
    query_game_logs_impl = query_game_logs

    @functools.wraps(query_game_logs_impl)
    async def query_game_logs(*args: Any, **kwargs: Any) -> CallToolResult:
        if "with" in kwargs:
            kwargs["with_"] = kwargs.pop("with")
        return await query_game_logs_impl(*args, **kwargs)

    async def get_targets(
        ctx: Context,
        date: DateArg = None,
        opponent: Annotated[
            str | None,
            Field(
                description="Only the Targets against this team, in full, e.g. 'MIL' or 'Bucks'. Omit for all."
            ),
        ] = None,
        list_only: Annotated[
            bool,
            Field(
                description="Only each Target's id, title and link, with no Slate or backtest: use it to find "
                "one to change or delete. `date` has no effect."
            ),
        ] = False,
        brief: Brief = False,
    ) -> CallToolResult:
        # Per-user (the caller's own Targets); never put in the shared cache.
        call_api = api_per_call()

        async def work() -> ToolOutput:
            # The Targets page's default: the newest offered season not after the Slate date's.
            return await targets.run(
                await call_api(),
                date,
                defaults(cache.resolve_date(None), call_api),
                opponent=opponent,
                list_only=list_only,
                now=clock,
            )

        arguments = {"date": date, "opponent": opponent, "list_only": list_only}
        return await call(ctx, date, tool="get_targets", arguments=arguments, work=work, brief=brief)

    async def backtest_draft_target(
        ctx: Context,
        opponent: DraftOpponent,
        qualifiers: DraftQualifiers,
        defender: DraftDefender = None,
        from_date: DraftFromDate = None,
        to_date: DraftToDate = None,
        player_minutes: DraftPlayerMinutes = None,
        columns: DraftColumns = None,
        graded_by: DraftGradedBy = None,
        season: DraftSeason = None,
        brief: Brief = False,
    ) -> CallToolResult:
        # Per-user and uncached, like the Lab's previews; nothing is saved (`save_target` saves).
        call_api = api_per_call()

        async def backtest_once() -> ToolOutput:
            return await backtest.run(
                await call_api(),
                opponent=opponent,
                qualifiers=qualifiers,
                defender=defender,
                from_date=from_date,
                to_date=to_date,
                player_minutes=player_minutes,
                columns=columns,
                graded_by=graded_by,
                season=season,
                # The Target Lab's default: the newest offered season not after today's.
                defaults=defaults(cache.resolve_date(None), call_api),
                now=clock,
            )

        async def work() -> ToolOutput:
            # A burst of Drafts is paced, not sent at once, and a short backend limit is waited out once.
            async with previews.hold(caller_uid()):
                try:
                    return await backtest_once()
                except APIError as error:
                    wait = error.retry_after
                    if error.code != "rate_limited" or wait is None or wait > PREVIEW_RETRY_SECONDS:
                        raise
                await sleep(wait)
                return await backtest_once()

        return await call(
            ctx,
            None,
            tool="backtest_draft_target",
            arguments={
                "opponent": opponent,
                "qualifiers": [q.model_dump() for q in qualifiers],
                "defender": defender.model_dump() if defender else None,
                "from_date": from_date,
                "to_date": to_date,
                "player_minutes": player_minutes,
                "columns": columns,
                "graded_by": graded_by,
                "season": season,
            },
            work=work,
            brief=brief,
        )

    async def save_target(
        ctx: Context,
        opponent: DraftOpponent,
        qualifiers: DraftQualifiers,
        defender: DraftDefender = None,
        from_date: DraftFromDate = None,
        to_date: DraftToDate = None,
        player_minutes: DraftPlayerMinutes = None,
        columns: DraftColumns = None,
        graded_by: DraftGradedBy = None,
        season: SaveSeason = None,
        note: Annotated[
            str | None,
            Field(
                max_length=save.MAX_NOTE,
                description=f"A note kept with the Target, up to {save.MAX_NOTE} characters.",
            ),
        ] = None,
    ) -> CallToolResult:
        # A write, per-user and uncached: the one create of a Target, only when the user asks.
        async def work() -> ToolOutput:
            return await save.save_target(
                await api(),
                opponent=opponent,
                qualifiers=qualifiers,
                defender=defender,
                from_date=from_date,
                to_date=to_date,
                player_minutes=player_minutes,
                columns=columns,
                graded_by=graded_by,
                season=season,
                note=note,
            )

        return await call(
            ctx,
            None,
            tool="save_target",
            arguments={
                "opponent": opponent,
                "qualifiers": [q.model_dump() for q in qualifiers],
                "defender": defender.model_dump() if defender else None,
                "from_date": from_date,
                "to_date": to_date,
                "player_minutes": player_minutes,
                "columns": columns,
                "graded_by": graded_by,
                "season": season,
                "note_chars": len(note) if note else None,  # free text stays out of the log
            },
            work=work,
        )

    async def update_target(
        ctx: Context,
        target_id: TargetId,
        title: TargetTitle,
        note: Annotated[
            str | None,
            Field(
                min_length=1,
                max_length=save.MAX_NOTE,
                description=f"The new note, up to {save.MAX_NOTE} characters; it replaces the stored note.",
            ),
        ] = None,
        qualifiers: Annotated[
            list[backtest.Qualifier] | None,
            Field(
                min_length=1,
                max_length=10,
                description="The full new list of 1-10 Qualifiers, as backtest_draft_target takes them; it "
                "replaces every stored Qualifier.",
            ),
        ] = None,
        defender: DraftDefender = None,
        from_date: DraftFromDate = None,
        to_date: DraftToDate = None,
        player_minutes: DraftPlayerMinutes = None,
        columns: Annotated[
            list[StatColumnArg] | None,
            Field(
                min_length=1,
                description="The full new list of stat columns: the stored ones to keep plus any to add; a "
                "new column comes with its raw or /36 twin.",
            ),
        ] = None,
        graded_by: Annotated[
            StatColumnArg | None,
            Field(description="The column players are ordered by; one of the Target's columns."),
        ] = None,
        season: SaveSeason = None,
        clear: Annotated[
            list[target_edit.ClearField] | None,
            Field(
                min_length=1,
                description="Fields to clear, only when the user asks: the note, a Condition, or the stat "
                "columns (back to the web app's defaults).",
            ),
        ] = None,
    ) -> CallToolResult:
        # A write, per-user and uncached: one saved Target, only when the user asks.
        async def work() -> ToolOutput:
            return await target_edit.update_target(
                await api(),
                target_id=target_id,
                title=title,
                note=note,
                qualifiers=qualifiers,
                defender=defender,
                from_date=from_date,
                to_date=to_date,
                player_minutes=player_minutes,
                columns=columns,
                graded_by=graded_by,
                season=season,
                clear=clear,
            )

        return await call(
            ctx,
            None,
            tool="update_target",
            arguments={
                "target_id": target_id,
                "title": title,
                "qualifiers": [q.model_dump() for q in qualifiers] if qualifiers else None,
                "defender": defender.model_dump() if defender else None,
                "from_date": from_date,
                "to_date": to_date,
                "player_minutes": player_minutes,
                "columns": columns,
                "graded_by": graded_by,
                "season": season,
                "clear": clear,
                "note_chars": len(note) if note else None,  # free text stays out of the log
            },
            work=work,
        )

    async def delete_target(ctx: Context, target_id: TargetId, title: TargetTitle) -> CallToolResult:
        # A write, per-user and uncached: one saved Target, only when the user asks.
        async def work() -> ToolOutput:
            return await target_edit.delete_target(await api(), target_id=target_id, title=title)

        return await call(
            ctx, None, tool="delete_target", arguments={"target_id": target_id, "title": title}, work=work
        )

    async def save_filter_set(
        ctx: Context,
        name: Annotated[
            str,
            Field(
                min_length=1,
                max_length=save.MAX_NAME,
                description=f"The Filter Set's name, 1-{save.MAX_NAME} characters; unique in the account.",
            ),
        ],
        player: LogPlayer,
        season: LogSeason = None,
        last_n: LogLastN = None,
        from_date: LogFromDate = None,
        to_date: LogToDate = None,
        vs: LogVs = None,
        minutes: game_logs.MinutesRange | None = None,
        location: LogLocation = None,
        opponent: LogOpponent = None,
        stats: LogStats = None,
        with_: LogWith = None,
        without: LogWithout = None,
    ) -> CallToolResult:
        # A write, per-user and uncached: the one create of a Saved Filter Set, only when the user asks.
        async def work() -> ToolOutput:
            call_api = api_per_call()
            resolved_api = await call_api()
            return await save.save_filter_set(
                resolved_api,
                name=name,
                player=player,
                vs=vs,
                last_n=last_n,
                season=season,
                minutes=minutes,
                location=location,
                opponent=opponent,
                with_=with_,
                without=without,
                stats=stats,
                from_date=from_date,
                to_date=to_date,
                sheet_filters=sheet_filters,
                today=today,
                defaults=defaults(today().isoformat(), call_api),
                players=lambda: cache.players(resolved_api),
            )

        return await call(
            ctx,
            None,
            tool="save_filter_set",
            arguments={
                "name": name,
                "player": player,
                "season": season,
                "last_n": last_n,
                "from_date": from_date,
                "to_date": to_date,
                "vs": vs,
                "minutes": minutes,
                "location": location,
                "opponent": opponent,
                "stats": stats,
                "with": with_,
                "without": without,
            },
            work=work,
        )

    # The SDK calls a tool with each argument under its alias (see query_game_logs).
    save_filter_set_impl = save_filter_set

    @functools.wraps(save_filter_set_impl)
    async def save_filter_set(*args: Any, **kwargs: Any) -> CallToolResult:
        if "with" in kwargs:
            kwargs["with_"] = kwargs.pop("with")
        return await save_filter_set_impl(*args, **kwargs)

    async def get_rotation_output(
        *, player, team, last_n, season, game, date, without, game_logs, with_=None
    ) -> ToolOutput:
        call_api = api_per_call()
        resolved_api = await call_api()
        return await rotation.run(
            resolved_api,
            player,
            team,
            last_n,
            season,
            players=lambda: cache.players(resolved_api),
            game=game,
            date=date,
            without=without,
            with_=with_,
            game_logs=game_logs,
            # query_game_logs' default: the newest offered season not after today's.
            defaults=defaults(today().isoformat(), call_api),
        )

    async def get_rotation(
        ctx: Context,
        player: Annotated[
            str | None,
            Field(
                description="Player name, e.g. 'Ausar Thompson'. Use 'Name (TEAM)' to pick between namesakes."
            ),
        ] = None,
        team: Annotated[
            str | None,
            Field(
                description="A team, e.g. 'DET' or 'Pistons', for its starters and biggest minute changes."
            ),
        ] = None,
        last_n: Annotated[
            int,
            AfterValidator(rotation.last_n_in_range),
            Field(
                # The bounds are stated in the schema and checked by `last_n_in_range`, whose refusal names the
                # range (a pydantic `ge`/`le` refusal names only the bound passed).
                json_schema_extra={"minimum": 1, "maximum": rotation.MAX_LAST_N},
                description="His current team's last N games (default 5, 1-82; `last_n: 82` with `team` for a "
                "whole season): 'N team games' in the answer include games he missed; 'N games' only those whose "
                "box score lists him.",
            ),
        ] = 5,
        season: Annotated[
            str | None,
            Field(
                description="Season as 'YYYY-YY', e.g. '2025-26'. Omit for CourtAI's default season, the one "
                "query_game_logs reads."
            ),
        ] = None,
        game: Annotated[
            str | None,
            Field(
                description="One game's rotation, both teams: the game by its teams, e.g. 'DET @ CHA' or "
                "'Pistons at Hornets'. Needs `date`; cannot be combined with `player` or `team`, and `last_n` and "
                "`season` are ignored."
            ),
        ] = None,
        date: Annotated[
            str | None,
            Field(description="With `game`: the Slate date it is played on, YYYY-MM-DD (US Eastern)."),
        ] = None,
        without: Annotated[
            str | list[str] | None,
            Field(
                description="With `player` or `team`: a player who is out, or a list of them, e.g. ['Cade Cunningham']. "
                "Splits the whole season into games every one of them missed (0 minutes) and games every one "
                "played; `last_n` is ignored and `game` cannot be combined with it."
            ),
        ] = None,
        with_: Annotated[
            str | list[str] | None,
            Field(
                alias="with",
                description="With `player` or `team`: a player who played, or a list of them, e.g. ['Jalen Duren'], "
                "alone or beside `without`. Splits the whole season into the asked games, where every `with` player "
                "played (and every `without` player missed), and the other games; `last_n` is ignored and `game` "
                "cannot be combined with it.",
            ),
        ] = None,
        game_logs: Annotated[
            bool,
            Field(
                description="With `team` alone: every listed player's games in the last `last_n` team games, one line "
                "per player in the text (date, started, minutes, PTS/REB/AST, FGA, FG3A, FTA, DNP). With `team` and "
                "`without` or `with`: the same lines for the asked games under each player's split. With `without` "
                "or `with`, for a script or card: also send each side's games (date, started, minutes, box score) as "
                "the result's `_meta`; a player's answer text is unchanged."
            ),
        ] = False,
        brief: Brief = False,
    ) -> CallToolResult:
        # Per-call: the backend computes the figures, nothing is cached here.
        async def work() -> ToolOutput:
            return await get_rotation_output(
                player=player,
                team=team,
                last_n=last_n,
                season=season,
                game=game,
                date=date,
                without=without,
                with_=with_,
                game_logs=game_logs,
            )

        return await call(
            ctx,
            date,
            tool="get_rotation",
            arguments={
                "player": player,
                "team": team,
                "last_n": last_n,
                "season": season,
                "game": game,
                "date": date,
                "without": without,
                "with": with_,
                "game_logs": game_logs,
            },
            work=work,
            brief=brief,
        )

    # The SDK calls a tool with each argument under its alias (see query_game_logs).
    get_rotation_impl = get_rotation

    @functools.wraps(get_rotation_impl)
    async def get_rotation(*args: Any, **kwargs: Any) -> CallToolResult:
        if "with" in kwargs:
            kwargs["with_"] = kwargs.pop("with")
        return await get_rotation_impl(*args, **kwargs)

    async def get_season_stats(
        ctx: Context,
        player: Annotated[
            str,
            Field(
                description="Player name, e.g. 'Nikola Jokic'; a player no longer in the league resolves too. "
                "Use 'Name (TEAM)' to pick between namesakes."
            ),
        ],
        season: Annotated[
            str, Field(description="A past season as 'YYYY-YY', e.g. '2023-24'. Call once per season.")
        ],
        brief: Brief = False,
    ) -> CallToolResult:
        # A season's rows are held per process (`season_rows`); the answer is built per call.
        async def work() -> ToolOutput:
            resolved_api = await api()
            uid = caller_uid()
            # A held season skips the backend's account gate, so confirm the caller's account first, as a
            # shared-cache hit does in `call`.
            if season_rows.get(season.strip()) is not None and not cache.access.allowed(uid):
                await resolved_api.confirm_access()
                cache.access.grant(request_stamp())
            return await season_stats.run(
                resolved_api, player, season, season_rows, lambda: cache.seasons(resolved_api)
            )

        return await call(
            ctx,
            None,
            tool="get_season_stats",
            arguments={"player": player, "season": season},
            work=work,
            brief=brief,
        )

    async def get_board(
        ctx: Context,
        date: DateArg = None,
        market: Annotated[
            str | None,
            Field(
                description=(
                    "One market, e.g. 'PTS', 'REB', 'FG3A' or 'PRA'. Omit with `game` for that game's every "
                    "market; omit without `game` for the day's market index."
                )
            ),
        ] = None,
        game: Annotated[
            str | None,
            Field(
                description=(
                    "Only this Slate game by its teams, e.g. 'GSW @ LAL' or 'Warriors at Lakers'. Without "
                    "`market`, every market's lines for this game in one call."
                )
            ),
        ] = None,
        team: Annotated[
            str | None, Field(description="Only this team's players, e.g. 'LAL' or 'Lakers'.")
        ] = None,
        sources: Annotated[
            list[str] | None,
            Field(
                description="Only these sources' columns, e.g. ['Dabble', 'DraftKings']. Omit for every source."
            ),
        ] = None,
        only: Annotated[
            board.Only | None,
            Field(
                description="'disagreements' keeps only players whose sources post different lines; omit for all."
            ),
        ] = None,
        cursor: Annotated[
            str | None, Field(description="The cursor the previous page returned; omit for the first page.")
        ] = None,
        no_vig: Annotated[
            bool,
            Field(
                description=(
                    "True prints each cell with both prices with that source's no-vig over and under percent "
                    "beside its odds."
                )
            ),
        ] = False,
        moves: Annotated[
            bool,
            Field(
                description=(
                    "True, with `market`, adds each sportsbook cell's opening and previous line today with their "
                    "times, and the lines each sportsbook pulled today. Sportsbooks only: the DFS and "
                    "prediction-market sources have no line history yet. A cursor keeps it."
                )
            ),
        ] = False,
        record: Annotated[
            bool,
            Field(
                description=(
                    "True, with `market`, answers who keeps going over his line: one table of every player's "
                    "games over that date's line in his last 5, last 10 and season, with his average, highest "
                    "share over first, for the slate, a `game` or a `team` in one call."
                )
            ),
        ] = False,
        brief: BoardBrief = False,
    ) -> CallToolResult:
        # The /games/board payload is shared (`cache.board`), so a scan's pages read it once; the answer is built
        # per call, so each source's age is the call's own.
        async def work() -> ToolOutput:
            resolved_api = await api()
            return await board.run(
                lambda params: cache.board(resolved_api, tuple(params), date=dict(params)["date"]),
                date,
                eastern_today(clock),
                market=market,
                game=game,
                team=team,
                sources=sources,
                only=only,
                cursor=cursor,
                now=datetime.fromtimestamp(clock(), tz=UTC),
                no_vig=no_vig,
                moves=moves,
                record=record,
            )

        return await call(
            ctx,
            date,
            tool="get_board",
            arguments={
                "date": date,
                "market": market,
                "game": game,
                "team": team,
                "sources": sources,
                "only": only,
                "cursor": cursor,
                "no_vig": no_vig,
                "moves": moves,
                "record": record,
            },
            work=work,
            brief=brief,
            # One whole-slate scan replaces many lookups, so it is counted apart (crf04/statsplus#198).
            usage_name="get_board_hit_rates" if record and not game and not team else None,
        )

    async def get_defense_ranks(
        ctx: Context,
        base: Annotated[
            defense_ranks.BaseLabel,
            Field(
                description="The Defense Sheet Base to rank every team in, e.g. 'Shot zones' or 'Play types', "
                "or by position: 'Position groups' (guards, wings, bigs) or 'Five positions' (PG to C)."
            ),
        ],
        metric: Annotated[
            str | None,
            Field(
                description="Only one row: its stat key as the Base names it, e.g. 'FGM' in Shot zones (that stat "
                "in every slice), 'OPP_FTA' in Traditional, 'PTS' in Play types, or its row reference, e.g. "
                "'sheet:shot_zones:Restricted Area:FGM'. A bare stat such as 'FTA' is read as Traditional's "
                "'OPP_FTA'; a metric the Base has no row for is answered with its metrics. Omit for every row, "
                "or a position Base's main stats."
            ),
        ] = None,
        season: Annotated[
            backtest.Season | None,
            Field(
                description="Omit it for CourtAI's default season, the newest season CourtAI offers (2026-27 once "
                "it is offered), as get_matchup reads it. Pass a season only when the user names one; a season "
                "CourtAI does not offer yet is an error, never another season's numbers."
            ),
        ] = None,
        brief: Brief = False,
    ) -> CallToolResult:
        call_api = api_per_call()

        async def work() -> ToolOutput:
            default_season = await defaults(cache.resolve_date(None), call_api).for_date(None, season)
            return await defense_ranks.run(
                await call_api(),
                base,
                season,
                metric,
                sheet_filters=sheet_filters,
                default_season=default_season,
            )

        return await call(
            ctx,
            None,
            tool="get_defense_ranks",
            arguments={"base": base, "metric": metric, "season": season},
            work=work,
            brief=brief,
        )

    async def get_injuries_output(*, date, team, player=None, from_date=None, to_date=None) -> ToolOutput:
        if player is not None or from_date is not None or to_date is not None:
            return await injuries.history(await api(), player, from_date, to_date, date, team)
        return await injuries.run(await api(), date or eastern_today(clock), team)

    async def get_injuries(
        ctx: Context,
        date: DateArg = None,
        team: Annotated[
            str | None,
            Field(description="Only this team's entries, e.g. 'DET' or 'Pistons'. Omit for every team."),
        ] = None,
        player: Annotated[
            str | None,
            Field(
                description="One player's statuses on the stored reports over `from_date` to `to_date` (why he "
                "missed a past game), by full name, e.g. 'Isaiah Jackson', or 'Name (TEAM)' to pick between "
                "namesakes. Pass with `from_date`, not with `date` or `team`."
            ),
        ] = None,
        from_date: Annotated[
            str | None,
            Field(description="With `player`: the first game date, YYYY-MM-DD (US Eastern)."),
        ] = None,
        to_date: Annotated[
            str | None,
            Field(
                description="With `player`: the last game date, YYYY-MM-DD (US Eastern), in `from_date`'s "
                "season. Omit for today."
            ),
        ] = None,
        brief: Brief = False,
    ) -> CallToolResult:
        # Not cached: the stored report is refreshed every 30 minutes on game days.
        async def work() -> ToolOutput:
            return await get_injuries_output(
                date=date, team=team, player=player, from_date=from_date, to_date=to_date
            )

        arguments = {"date": date, "team": team}
        if player is not None or from_date is not None or to_date is not None:
            arguments |= {"player": player, "from_date": from_date, "to_date": to_date}
        return await call(ctx, date, tool="get_injuries", arguments=arguments, work=work, brief=brief)

    async def get_injury_scenarios(
        ctx: Context,
        date: DateArg = None,
        game: Annotated[
            str | None,
            Field(description="Only this Slate game by its teams, e.g. 'DET @ CHA' or 'Pistons at Hornets'."),
        ] = None,
        player: Annotated[
            str | None,
            Field(
                description="Only this injured player's scenario, by name, e.g. 'Cade' or 'Name (TEAM)' to pick between namesakes; resolved against the injury report."
            ),
        ] = None,
        teammate: Annotated[
            str | None,
            Field(
                description="Only this teammate's rows in each scenario of his team, by full name, e.g. "
                "'Alex Caruso', or 'Name (TEAM)' to pick between namesakes."
            ),
        ] = None,
        brief: Brief = False,
    ) -> CallToolResult:
        # Not cached: the backend rebuilds it from the stored report, which is refreshed every 30 minutes.
        async def work() -> ToolOutput:
            return await injury_scenarios.run(
                await api(), date or eastern_today(clock), game, player, teammate
            )

        return await call(
            ctx,
            date,
            tool="get_injury_scenarios",
            arguments={"date": date, "game": game, "player": player, "teammate": teammate},
            work=work,
            brief=brief,
        )

    async def get_on_off_output(*, team, on, off, season) -> ToolOutput:
        call_api = api_per_call()
        return await on_off.run(
            await call_api(),
            team=team,
            on=on,
            off=off,
            season=season,
            # query_game_logs' default: the newest offered season not after today's.
            defaults=defaults(today().isoformat(), call_api),
        )

    async def get_on_off(
        ctx: Context,
        team: Annotated[str, Field(description="The team the splits are for, e.g. 'DEN' or 'Nuggets'.")],
        on: Annotated[
            list[str] | None,
            Field(
                max_length=on_off.MAX_ON,
                description=f"Up to {on_off.MAX_ON} of the team's players who were on the floor together. Use "
                "'Name (TEAM)' to pick between namesakes.",
            ),
        ] = None,
        off: Annotated[
            list[str] | None,
            Field(
                max_length=on_off.MAX_OFF,
                description=f"Up to {on_off.MAX_OFF} of the team's players who were off the floor.",
            ),
        ] = None,
        season: Annotated[
            str | None,
            Field(
                description="Season as 'YYYY-YY', e.g. '2025-26'. Omit for CourtAI's default season, the one "
                "query_game_logs reads."
            ),
        ] = None,
        brief: Brief = False,
    ) -> CallToolResult:
        # Not cached here: the backend caches each split for 24 hours.
        async def work() -> ToolOutput:
            return await get_on_off_output(team=team, on=on, off=off, season=season)

        return await call(
            ctx,
            None,
            tool="get_on_off",
            arguments={"team": team, "on": on, "off": off, "season": season},
            work=work,
            brief=brief,
        )

    async def get_watchlist(ctx: Context) -> CallToolResult:
        async def work() -> ToolOutput:
            return await watchlist.get_watchlist(await api())

        return await call(ctx, None, tool="get_watchlist", arguments={}, work=work)

    async def watch_players(ctx: Context, players: WatchPlayers) -> CallToolResult:
        # A write to the caller's own watchlist, per-user and uncached.
        async def work() -> ToolOutput:
            client = await api()
            return await watchlist.edit_watchlist(client, client.watch, players, eastern_today(clock))

        return await call(ctx, None, tool="watch_players", arguments={"players": players}, work=work)

    async def unwatch_players(ctx: Context, players: WatchPlayers) -> CallToolResult:
        async def work() -> ToolOutput:
            client = await api()
            return await watchlist.edit_watchlist(client, client.unwatch, players, eastern_today(clock))

        return await call(ctx, None, tool="unwatch_players", arguments={"players": players}, work=work)

    async def get_changes(
        ctx: Context,
        since: Annotated[
            str | None,
            Field(
                description="Report changes after this time, ISO 8601 with Z or an offset, e.g. "
                "'2026-12-17T15:00:00Z'. Omit it for since the user's last check (24 hours on the first). At "
                "most 48 hours back."
            ),
        ] = None,
        date: DateArg = None,
        players: Annotated[
            list[Annotated[str, Field(min_length=1)]] | None,
            Field(
                max_length=watchlist.MAX_PLAYERS,
                description="Only these watched players, by name as on the watchlist, e.g. ['Jalen Brunson "
                "(NYK)']. Omit it for every watched player.",
            ),
        ] = None,
        from_check: Annotated[
            str | None,
            Field(
                min_length=1,
                description="An earlier answer's check, as its read_left_out call passes it: re-reads exactly "
                "that answer, its window and its changes, and records nothing. Not with `since`.",
            ),
        ] = None,
    ) -> CallToolResult:
        # Per-user and uncached: each call but a from_check re-read records the caller's last check.
        async def work() -> ToolOutput:
            return await watchlist.get_changes(
                await api(), date or eastern_today(clock), since, players, from_check
            )

        return await call(
            ctx,
            date,
            tool="get_changes",
            arguments={"since": since, "date": date, "players": players, "from_check": from_check},
            work=work,
        )

    async def get_minutes(
        ctx: Context,
        date: Annotated[
            str | None,
            Field(
                description="Slate date, YYYY-MM-DD (US Eastern). Omit for the newest date with CourtAI's "
                "minutes read, which the answer names; if that is not the day the user means, ask the user which "
                "date they mean; never guess a future game's date."
            ),
        ] = None,
        team: Annotated[str | None, Field(description="One team, e.g. 'CHI' or 'Bulls'.")] = None,
        player: Annotated[
            str | None,
            Field(
                description="One player, e.g. 'Coby White': his team, his row first. Use 'Name (TEAM)' to "
                "pick between namesakes."
            ),
        ] = None,
        players: Annotated[
            list[str] | None,
            Field(
                min_length=minutes.MIN_PLAYERS,
                max_length=minutes.MAX_PLAYERS,
                description="2 to 15 player names to compare side by side, from any teams, e.g. ['Coby White', "
                "'Scottie Barnes']. Goes with `date` only. Never one call per player for that.",
            ),
        ] = None,
        game: Annotated[
            str | None,
            Field(
                description="One Slate game's two lineups, by its teams, e.g. 'CHI @ TOR' or 'Bulls at Raptors'. "
                "Goes with `date` only."
            ),
        ] = None,
        without: Annotated[
            str | list[str] | None,
            Field(
                description="Who gains if he sits: a questionable player, or a list of them from one team, e.g. "
                "'Norman Powell'. The answer opens on that case. With `player`, that player's minutes in it."
            ),
        ] = None,
        track_record: Annotated[
            bool,
            Field(
                description="Only how accurate CourtAI's minutes reads have been, over every finished date; with "
                "`date`, that date's score too."
            ),
        ] = False,
        brief: Brief = False,
    ) -> CallToolResult:
        # Per-user and uncached, as the backend serves it only to a signed-in account (require_auth).
        async def work() -> ToolOutput:
            return await minutes.run(
                await api(),
                date,
                team,
                player,
                players=players,
                game=game,
                without=without,
                track_record=track_record,
            )

        return await call(
            ctx,
            date,
            tool="get_minutes",
            arguments={
                "date": date,
                "team": team,
                "player": player,
                "players": players,
                "game": game,
                "without": without,
                "track_record": track_record,
            },
            work=work,
            brief=brief,
        )

    async def get_bet_links(
        ctx: Context,
        picks: Annotated[
            list[bet_links.Pick],
            Field(
                min_length=1,
                max_length=bet_links.MAX_PICKS,
                description="1 to 10 picks the user named, all in one call.",
            ),
        ],
        date: DateArg = None,
        brief: Brief = False,
    ) -> CallToolResult:
        async def work() -> ToolOutput:
            resolved_api = await api()
            # Uncached, as get_spot reads it: a held link could outlive the tip or its hour.
            return await bet_links.run(
                resolved_api.board,
                date or eastern_today(clock),
                picks,
                datetime.fromtimestamp(clock(), tz=UTC),
            )

        return await call(
            ctx,
            date,
            tool="get_bet_links",
            arguments={"picks": picks, "date": date},
            work=work,
            brief=brief,
        )

    async def get_spot(
        ctx: Context,
        player: Annotated[
            str,
            Field(
                description="Player name, e.g. 'Cade Cunningham'. Use 'Name (TEAM)' to pick between namesakes."
            ),
        ],
        market: Annotated[
            matchup.MarketArg,
            Field(description="The market his line is in, e.g. 'PTS' or 'REB'. Default PTS."),
        ] = "PTS",
        date: DateArg = None,
        line: Annotated[
            float | None,
            Field(
                ge=0,
                le=game_logs.MAX_LINE,
                allow_inf_nan=False,
                description="The line to count his games over; omit it for his posted line in `market` that day.",
            ),
        ] = None,
        ladder: Annotated[
            bool,
            Field(
                description="Also list every line Kalshi posts for him in `market` (his Kalshi ladder, its "
                "alternate lines), each with its prices."
            ),
        ] = False,
        brief: Brief = False,
    ) -> CallToolResult:
        # Per-user and uncached, like its reads: each runs as its own tool's call would (crf04/statsplus#557).
        call_api = api_per_call()
        day = date or eastern_today(clock)

        now = datetime.fromtimestamp(clock(), tz=UTC)

        async def read_board(params: Params) -> dict[str, Any]:
            # Uncached: a held bet-slip link could outlive the tip or its hour.
            return await (await call_api()).board(params)

        ladder_read = kalshi_ladder.LadderRead(read_board, now) if ladder else None

        async def board_read(team: str, moves: bool) -> ToolOutput:
            return await board.run(
                ladder_read or read_board,
                date,
                eastern_today(clock),
                market=market,
                game=None,
                team=team,
                sources=None,
                only=None,
                cursor=None,
                now=now,
                moves=moves,
                links=True,
            )

        async def minutes_read() -> minutes.Slate | None:
            return await minutes.read_slate(await call_api(), day)

        reads = spot.Reads(
            game_logs=lambda **extra: one_player_logs(
                player=player, market=market, date=date, vs=None, last_n=None, season=None, **extra
            ),
            rotation=lambda: get_rotation_output(
                player=player,
                team=None,
                last_n=spot.LAST_N,
                season=None,
                game=None,
                date=None,
                without=None,
                game_logs=False,
            ),
            injuries=lambda: get_injuries_output(date=day, team=None),
            minutes=minutes_read,
            board=board_read,
            matchup=lambda team: get_matchup_output(
                game=team,
                date=date,
                player=player,
                opponent=None,
                team=None,
                market=market,
                season=None,
                call_api=call_api,
            ),
            ladder=ladder_read,
        )

        async def work() -> ToolOutput:
            return await spot.run(player, market, date, day, line, reads)

        return await call(
            ctx,
            date,
            tool="get_spot",
            arguments={"player": player, "market": market, "date": date, "line": line, "ladder": ladder},
            work=work,
            brief=brief,
        )

    # publish_report's rerun of a report card call (crf04/statsplus#342): each tool's arguments are validated
    # by the model the SDK builds from the tool's own signature (its defaults, Field bounds and the `with`
    # alias), then passed to the same `*_output` function the tool's call runs.
    reruns = {
        "query_game_logs": (query_game_logs, query_game_logs_output),
        "get_on_off": (get_on_off, get_on_off_output),
        "get_matchup": (get_matchup, get_matchup_output),
        "get_rotation": (get_rotation, get_rotation_output),
        "get_injuries": (get_injuries, get_injuries_output),
    }
    rerun_arguments: dict[str, FuncMetadata] = {}

    def prepare_rerun(tool: str, arguments: dict[str, Any]) -> Callable[[], Awaitable[ToolOutput]]:
        fn, output = reruns[tool]
        if tool not in rerun_arguments:
            rerun_arguments[tool] = func_metadata(fn, skip_names=["ctx"])
        try:
            kwargs = rerun_arguments[tool].validate_arguments(arguments)
        except ValidationError as error:
            raise reports.InvalidArguments(
                "; ".join(f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['msg']}" for e in error.errors())
            ) from error
        if "with" in kwargs:  # the alias, renamed as the tool's own wrapper does
            kwargs["with_"] = kwargs.pop("with")
        kwargs.pop("brief", None)  # text only; a card draws the structured content, which it never changes
        if not valid_date(kwargs.get("date")):  # as `call` checks before running a tool
            raise reports.InvalidArguments(f"date must be YYYY-MM-DD, got {kwargs['date']!r}.")
        return lambda: output(**kwargs)

    async def publish_report(
        ctx: Context,
        report: reports.Report,
        calls: reports.Calls,
        show_author: Annotated[
            bool,
            Field(
                description="Show the author's public CourtAI handle on the page. Default: 'Built by a CourtAI user'."
            ),
        ] = False,
        listed: Annotated[
            bool,
            Field(
                description="List the report in CourtAI's public Research feed under the user's handle, "
                "only when the user asks to share it publicly. Default: unlisted."
            ),
        ] = False,
        notes: Annotated[
            str | None,
            Field(
                description="The user's own notes, exactly as they wrote them, shown on the page as 'Notes "
                "from' the author. Never draft, rewrite or summarise them; leave this out when the user "
                "gives none. Plain text, at most 2,000 characters, no links."
            ),
        ] = None,
    ) -> CallToolResult:
        # A write, per-user and uncached: every card call is rerun as this caller, each on the daily limit.
        async def work() -> ToolOutput:
            uid = caller_uid()
            return await reports.run(
                await api(),
                report=report,
                calls=calls,
                show_author=show_author,
                listed=listed,
                notes=notes,
                cards=card_calls,
                charge_day=lambda count: limiter.charge_day(uid, count),
            )

        return await call(
            ctx,
            None,
            tool="publish_report",
            limited=reports.limit_refusal,  # its own refusal shape, {published: false, limits}
            # Counts only, never the text.
            arguments=reports.log_arguments(report, calls, show_author, listed, notes),
            work=work,
        )

    # The card tools: registered from this table, and publish_report names each call's card from it.
    card_tools = (
        (get_slate, "get_slate", "Slate", "slate"),
        (get_matchup, "get_matchup", "Matchup", "matchup"),
        (query_game_logs, "query_game_logs", "Game logs", "game-logs"),
        (get_targets, "get_targets", "Targets", "targets"),
        # A POST, but a read: the backend backtests the Draft and writes nothing (crf04/statsplus#103).
        (
            backtest_draft_target,
            "backtest_draft_target",
            "Backtest a Draft Target",
            "backtest",
        ),
        (get_on_off, "get_on_off", "On/off splits", "on-off"),
        (get_injuries, "get_injuries", "Injury report", "injuries"),
        (get_rotation, "get_rotation", "Rotation", "rotation"),
        (get_spot, "get_spot", "Player spot", "spot"),
        (get_minutes, "get_minutes", "Minutes read", "minutes"),
        # Only `record: true` draws it (crf04/statsplus#656); every other answer carries no card data.
        (get_board, "get_board", "Posted-lines board", "board"),
        # Only the two position Bases draw it (crf04/statsplus#668).
        (get_defense_ranks, "get_defense_ranks", "Defense ranks", "positions"),
    )
    card_of = {name: card for _, name, _, card in card_tools}
    # Each card's served HTML, built once: the ui:// resource and every report that shows the card.
    card_html = {
        card: build_card(card)
        for card in (
            "slate",
            "matchup",
            "on-off",
            "injuries",
            "rotation",
            "spot",
            "minutes",
            "board",
            "positions",
            *FONT_CARDS,
        )
    }
    apps = Apps()
    for fn, name, title, card in card_tools:
        apps.tool(
            resource_uri=f"ui://statsplus/{card}.html",
            name=name,
            title=title,
            description=DESCRIPTIONS[name],
            annotations=READ_ONLY,
        )(fn)
    card_calls = reports.CardCalls(
        prepare=prepare_rerun,
        card_of=card_of,
        card_html=card_html,
        now=lambda: datetime.fromtimestamp(clock(), tz=UTC),
        data_age=not hide_data_age,
    )
    for card, html in card_html.items():
        apps.add_html_resource(
            f"ui://statsplus/{card}.html",
            html,
            name=f"CourtAI {card} card",
            csp=FONT_CSP if card in FONT_CARDS else None,
            prefers_border=True,
        )

    # Built after every UI tool is registered on `apps`: MCPServer reads the
    # extension's tools at construction (crf04/statsplus#79).
    server = MCPServer(
        "CourtAI",
        title="CourtAI",
        website_url="https://courtai.app",
        icons=ICONS,
        instructions=instructions(hide_data_age),
        extensions=[apps, Skills()],
        auth_server_provider=auth_server_provider,
        auth=auth,
    )

    # This one has no card, so it is registered plainly, after the Apps tools (above).
    server.tool(
        name="get_injury_scenarios",
        title="Injury Scenarios",
        description=DESCRIPTIONS["get_injury_scenarios"],
        annotations=READ_ONLY,
    )(get_injury_scenarios)

    server.tool(
        name="get_season_stats",
        title="Season stats",
        description=DESCRIPTIONS["get_season_stats"],
        annotations=READ_ONLY,
    )(get_season_stats)

    server.tool(
        name="get_bet_links",
        title="Bet slip links",
        description=DESCRIPTIONS["get_bet_links"],
        annotations=READ_ONLY,
    )(get_bet_links)

    for fn, name, title, hints in (
        (get_watchlist, "get_watchlist", "Watchlist", READ_ONLY),
        (watch_players, "watch_players", "Watch players", WATCH),
        (unwatch_players, "unwatch_players", "Stop watching players", UNWATCH),
        (get_changes, "get_changes", "What changed", CHECK),
    ):
        server.tool(name=name, title=title, description=DESCRIPTIONS[name], annotations=hints)(fn)

    # The three creates (crf04/statsplus#255, crf04/statsplus#342) and the Target edit and delete
    # (crf04/statsplus#600) have no card either.
    for fn, name, title in (
        (save_target, "save_target", "Save a Target"),
        (save_filter_set, "save_filter_set", "Save a Filter Set"),
        (publish_report, "publish_report", "Publish a report"),
    ):
        server.tool(name=name, title=title, description=DESCRIPTIONS[name], annotations=SAVE)(fn)

    for fn, name, title in (
        (update_target, "update_target", "Edit a Target"),
        (delete_target, "delete_target", "Delete a Target"),
    ):
        server.tool(name=name, title=title, description=DESCRIPTIONS[name], annotations=EDIT)(fn)

    @server.resource(
        "statsplus://vocabulary",
        name="CourtAI vocabulary",
        description="Glossary, the 1-30 rank scale and how a Matchup row chains into a game-log filter.",
        mime_type="text/markdown",
    )
    def vocabulary() -> str:
        return vocabulary_markdown(sheet_filters, hide_data_age)

    if web is not None:
        web_cards.add_routes(server, web, card_calls, limiter=limiter, access=cache.access)
    return server


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    build_server().run()


if __name__ == "__main__":
    main()
