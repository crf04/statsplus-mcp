"""The StatsPlus /api client: authenticated, and held to an allowlist of endpoints.

Only the endpoints the MCP needs can be called, each with its own method. Any other method or path
raises `EndpointNotAllowed` before a request is built, so no tool can reach an admin or unrelated
route even by mistake; `ALLOWED_ENDPOINTS` is the list. The POSTs create (a Target, a Saved Filter Set,
a report), preview a Draft Target without writing, or change the caller's own watchlist and last check.
The only edit and delete are of one saved Target, `PATCH` and `DELETE /user/targets/<id>`
(crf04/statsplus#600), each read first through `GET /user/targets`; nothing is PUT. The usage event is
best-effort and goes through `post_usage_event` only (crf04/statsplus#261). Every request carries
`X-CourtAI-Client: mcp`, so the backend counts it as MCP, not web, traffic.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from statsplus_mcp.envutil import flag
from statsplus_mcp.ops.access import note_authorized, note_waitlisted
from statsplus_mcp.ops.call_log import note_backend_call

logger = logging.getLogger(__name__)

ALLOWED_ENDPOINTS = frozenset(
    {
        ("GET", "/games/slate"),
        ("GET", "/games/matchup"),
        ("GET", "/games/game_logs"),
        ("GET", "/games/game_logs/preview.png"),
        ("GET", "/games/rotation"),
        ("GET", "/games/board"),
        ("GET", "/games/seasons"),
        ("GET", "/matchups/unscheduled"),
        ("GET", "/players"),
        ("GET", "/players/season_stats"),
        ("GET", "/user/targets"),
        ("GET", "/user/targets/resolve"),
        ("GET", "/user/targets/backtests"),
        ("GET", "/user/targets/<id>/backtest"),
        ("GET", "/teams/<tricode>/season-minutes"),
        ("GET", "/teams/defense-ranks"),
        ("GET", "/teams/position-defense"),
        ("GET", "/injuries"),
        ("GET", "/on_off"),
        ("GET", "/injury_scenarios"),
        ("GET", "/user/profile"),
        ("GET", "/user/watchlist"),
        ("GET", "/minutes/slates"),
        ("GET", "/minutes/slates/<date>"),
        ("POST", "/user/targets/preview"),
        ("POST", "/user/targets"),
        ("POST", "/user/saved-filter-sets"),
        ("POST", "/user/reports"),
        ("POST", "/user/watchlist"),
        ("POST", "/user/watchlist/remove"),
        ("POST", "/user/changes"),
        ("PATCH", "/user/targets/<id>"),
        ("DELETE", "/user/targets/<id>"),
        ("POST", "/usage/mcp-tool-calls"),
    }
)
# Endpoints verified (statsplus-backend `require_auth`, which includes the waitlist refusal) to refuse a
# waitlisted account. Only a 2xx from one of these vouches for the caller's account. Everything else
# allowlisted is excluded on purpose: the default `/games/slate` is public, and `/players` and a selected
# season's Slate take optional authentication, which refuses a waitlisted token but lets one through when
# the account lookup fails, so their 200 does not vouch. A new endpoint is ungated until checked.
GATED_ENDPOINTS = frozenset(
    {
        ("GET", "/games/matchup"),
        ("GET", "/games/game_logs"),
        ("GET", "/games/rotation"),
        ("GET", "/games/board"),
        ("GET", "/games/seasons"),
        ("GET", "/matchups/unscheduled"),
        ("GET", "/players/season_stats"),
        ("GET", "/user/targets"),
        ("GET", "/user/targets/resolve"),
        ("GET", "/user/targets/backtests"),
        ("GET", "/user/targets/<id>/backtest"),
        ("GET", "/teams/<tricode>/season-minutes"),
        ("GET", "/injuries"),
        ("GET", "/on_off"),
        ("GET", "/injury_scenarios"),
        ("GET", "/user/profile"),
        ("GET", "/user/watchlist"),
        ("GET", "/minutes/slates"),
        ("GET", "/minutes/slates/<date>"),
        ("POST", "/user/targets/preview"),
        ("POST", "/user/targets"),
        ("POST", "/user/saved-filter-sets"),
        ("POST", "/user/reports"),
        ("POST", "/user/watchlist"),
        ("POST", "/user/watchlist/remove"),
        ("POST", "/user/changes"),
        ("PATCH", "/user/targets/<id>"),
        ("DELETE", "/user/targets/<id>"),
    }
)
# The cheapest read behind that gate, for `confirm_access`: the caller's own profile row.
ACCESS_PROBE = "/user/profile"
CLIENT_HEADER = {"X-CourtAI-Client": "mcp"}
USAGE_PATH = "/usage/mcp-tool-calls"
USAGE_TIMEOUT_SECONDS = 3.0
PREVIEW_PATH = "/games/game_logs/preview.png"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# The backend's brand card, sent as a 200 when it could not draw the data (docs/contracts/game-log-preview.md).
PREVIEW_FALLBACK_CACHE = "public, max-age=60"
_TEMPLATES = (
    (re.compile(r"/teams/[A-Z]{3}/season-minutes"), "/teams/<tricode>/season-minutes"),
    (re.compile(r"/user/targets/[1-9][0-9]*/backtest"), "/user/targets/<id>/backtest"),
    (re.compile(r"/user/targets/[1-9][0-9]*"), "/user/targets/<id>"),
    (re.compile(r"/minutes/slates/[0-9]{4}-[0-9]{2}-[0-9]{2}"), "/minutes/slates/<date>"),
)


def _template(path: str) -> str:
    return next((t for pattern, t in _TEMPLATES if pattern.fullmatch(path)), path)


def endpoint_allowed(method: str, path: str) -> bool:
    return "<" not in path and (method, _template(path)) in ALLOWED_ENDPOINTS


def endpoint_gated(method: str, path: str) -> bool:
    return (method, _template(path)) in GATED_ENDPOINTS


Params = Sequence[tuple[str, str]]


NEXT_GAME_DAY = "next_game_day"


class TokenProvider(Protocol):
    async def token(self) -> str: ...

    def invalidate(self, token: str) -> None:
        """Drop `token` if it is still the cached one; a newer token is kept."""


class EndpointNotAllowed(ValueError):
    """A path outside the allowlist was requested."""


class ConfigurationError(RuntimeError):
    """Required local configuration is missing."""


ACCOUNT_GATE_CODES = frozenset({"rate_limited", "waitlisted"})


class APIError(RuntimeError):
    """The backend returned its documented error shape (or an unreadable failure)."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}
        self.retry_after = retry_after  # seconds, from a 429's Retry-After header

    @property
    def refuses_the_account(self) -> bool:
        """The backend refused this caller, not this one request (crf04/statsplus#157): every other
        call would be refused too, so a fan-out must fail whole instead of answering partly."""

        return self.code in ACCOUNT_GATE_CODES


@dataclass(frozen=True)
class Settings:
    base_url: str
    send_date_to: bool = False  # STATSPLUS_GAME_LOGS_DATE_TO: crf04/statsplus-backend#307 is deployed
    sheet_filters: bool = False  # STATSPLUS_SHEET_FILTERS: crf04/statsplus-backend#308 is deployed
    hide_data_age: bool = (
        False  # STATSPLUS_HIDE_DATA_AGE: no as-of footer, e.g. for a demo (crf04/statsplus#143)
    )
    # STATSPLUS_GAME_LOG_IMAGE: a game-log answer carries its chart as a picture where cards do not render
    # (crf04/statsplus#632)
    game_log_image: bool = False
    timeout_seconds: float = 20.0

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            base_url=os.environ.get("STATSPLUS_API_BASE_URL", ""),
            send_date_to=flag("STATSPLUS_GAME_LOGS_DATE_TO"),
            sheet_filters=flag("STATSPLUS_SHEET_FILTERS"),
            hide_data_age=flag("STATSPLUS_HIDE_DATA_AGE"),
            game_log_image=flag("STATSPLUS_GAME_LOG_IMAGE"),
        )


def api_root(base_url: str) -> str:
    """`https://host` or `https://host/api` -> `https://host/api`."""

    root = base_url.strip().rstrip("/")
    if not root:
        raise ConfigurationError("Set STATSPLUS_API_BASE_URL to the CourtAI backend URL.")
    return root if root.endswith("/api") else f"{root}/api"


@dataclass
class StatsPlusAPI:
    settings: Settings
    tokens: TokenProvider
    transport: httpx.AsyncBaseTransport | None = None
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=api_root(self.settings.base_url),
                timeout=self.settings.timeout_seconds,
                transport=self.transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get(self, path: str, params: Params = ()) -> Any:
        return await self._request("GET", path, params=params)

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        return await self._request("POST", path, body=body)

    async def patch(self, path: str, body: dict[str, Any]) -> Any:
        return await self._request("PATCH", path, body=body)

    async def delete(self, path: str) -> Any:
        return await self._request("DELETE", path)

    async def _request(
        self, method: str, path: str, *, params: Params = (), body: dict[str, Any] | None = None
    ) -> Any:
        if not endpoint_allowed(method, path):
            raise EndpointNotAllowed(f"{method} {path!r} is not an allowlisted CourtAI endpoint.")
        # Counted per logical call, not per retry: a 401-triggered re-send below reuses this same
        # count, so ops.call_log's backend_calls reflects work done, not HTTP requests sent
        # (crf04/statsplus-mcp#4's structured tool-call log).
        note_backend_call()
        token, response = await self._send(method, path, params, body)
        if response.status_code == 401:
            # A revoked or expired ID token: refresh once, then give up. Only the
            # token that was refused is dropped, so parallel 401s share one exchange.
            self.tokens.invalidate(token)
            _, response = await self._send(method, path, params, body)
        if response.status_code >= 400:
            error = _api_error(response)
            if error.code == "waitlisted":
                note_waitlisted(error)
            raise error
        if endpoint_gated(method, path):
            note_authorized()
        try:
            return response.json()
        except ValueError as error:
            raise APIError(
                response.status_code, "invalid_response", "CourtAI returned a response that is not JSON."
            ) from error

    async def _send(
        self, method: str, path: str, params: Params, body: dict[str, Any] | None
    ) -> tuple[str, httpx.Response]:
        token = await self.tokens.token()
        try:
            response = await self._http().request(
                method,
                path,
                params=list(params),
                json=body,
                headers={"Authorization": f"Bearer {token}", **CLIENT_HEADER},
            )
        except httpx.HTTPError as error:
            raise APIError(
                0, "network_error", f"CourtAI could not be reached ({type(error).__name__})."
            ) from error
        return token, response

    async def post_usage_event(self, tool: str, outcome: str, latency_ms: float) -> None:
        """Report one tool call (crf04/statsplus#261). Best-effort: bounded by `USAGE_TIMEOUT_SECONDS`,
        sent once (a 401 is not retried), uncounted in the call log's `backend_calls`, and it never raises.
        A refusal, an exception or a timeout is logged as a warning naming the tool, outcome and status or
        exception type, never the token, uid or arguments."""

        body = {"tool": tool, "outcome": outcome, "latency_ms": max(0, round(latency_ms))}
        try:
            _, response = await asyncio.wait_for(
                self._send("POST", USAGE_PATH, (), body), USAGE_TIMEOUT_SECONDS
            )
        except Exception as error:
            logger.warning(
                "usage event not recorded: tool=%s outcome=%s error=%s", tool, outcome, type(error).__name__
            )
            return
        if response.status_code >= 400:
            logger.warning(
                "usage event not recorded: tool=%s outcome=%s status=%s", tool, outcome, response.status_code
            )

    async def confirm_access(self) -> None:
        """Raise the backend's `APIError` unless it lets this caller's account in: one read of the
        caller's own profile with their own token (`require_auth`, waitlist refusal included). Any
        401/403 or other failure leaves the account unconfirmed. The one error that proves the gate
        was passed is `resource_not_found` (404): the profile route takes no input, so it can only
        come from the view, after authentication, when the account has no stored row."""

        try:
            await self.get(ACCESS_PROBE)
        except APIError as error:
            if error.status != 404 or error.code != "resource_not_found":
                raise
            note_authorized()

    # Typed helpers, one per allowlisted endpoint.

    async def slate(
        self, date: str | None, *, follow_next_game_day: bool = False, season: str | None = None
    ) -> dict[str, Any]:
        # get_slate and get_matchup with no date ask for the next game day when today has none
        # (crf04/statsplus#242). An explicit date is sent without `fallback`: the backend rejects the
        # two together. Other tools keep today's Slate. `season` is a Selected Season (crf04/statsplus#330).
        if date:
            return await self.get("/games/slate", [("date", date), *_season(season)])
        fallback = [("fallback", NEXT_GAME_DAY)] if follow_next_game_day else []
        return await self.get("/games/slate", [*fallback, *_season(season)])

    async def matchup(self, game_id: str, season: str | None = None) -> dict[str, Any]:
        return await self.get("/games/matchup", [("game_id", game_id), *_season(season)])

    async def unscheduled_matchup(self, params: Params) -> dict[str, Any]:
        return await self.get("/matchups/unscheduled", params)

    async def game_logs(self, params: Params) -> dict[str, Any]:
        return await self.get("/games/game_logs", params)

    async def game_log_image(self, params: Params) -> bytes | None:
        """The PNG a shared game-log link unfurls to, or None when the backend has no data card for it.
        The route is anonymous, so no token is sent."""

        response = await self._http().get(PREVIEW_PATH, params=list(params), headers=CLIENT_HEADER)
        cache_control = response.headers.get("cache-control")
        if (
            response.status_code == 200
            and cache_control != PREVIEW_FALLBACK_CACHE
            and response.content.startswith(PNG_SIGNATURE)
        ):
            return response.content
        logger.warning("no game-log image: status=%s cache=%s", response.status_code, cache_control)
        return None

    async def rotation(self, params: Params) -> dict[str, Any]:
        return await self.get("/games/rotation", params)

    async def board(self, params: Params) -> dict[str, Any]:
        """Every posted line for one market across a Slate, or the Slate's market index (crf04/statsplus#373)."""

        return await self.get("/games/board", params)

    async def seasons(self) -> dict[str, Any]:
        """The seasons CourtAI offers (`choices`) and its Published Season (`default_season`)."""

        return await self.get("/games/seasons")

    async def players(self) -> list[str]:
        return await self.get("/players")

    async def season_stats(self, season: str) -> dict[str, Any]:
        """Every player's stored regular-season totals for one past season (crf04/statsplus#277)."""

        return await self.get("/players/season_stats", [("season", season)])

    async def targets_resolve(self, date: str | None, season: str | None = None) -> dict[str, Any]:
        return await self.get(
            "/user/targets/resolve", [*([("date", date)] if date else []), *_season(season)]
        )

    async def target_backtests(self, season: str | None = None) -> dict[str, Any]:
        """Every Target's Backtest the backend's result cache holds, in `season` (the backend's default
        when None); a Target not held comes back `uncached` (read it with `target_backtest`)."""

        return await self.get("/user/targets/backtests", _season(season))

    async def target_backtest(self, target_id: int, season: str | None = None) -> dict[str, Any]:
        """One saved Target's Backtest, in `season` (the backend's default when None)."""

        return await self.get(f"/user/targets/{_target_id(target_id)}/backtest", _season(season))

    async def targets(self) -> dict[str, Any]:
        """The caller's saved Targets, newest first, each as stored (`GET /user/targets`)."""

        return await self.get("/user/targets")

    async def update_target(self, target_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        """Edit one saved Target (`PATCH /user/targets/<id>`): each key replaces its whole stored value.
        A write, reached only through `update_target`."""

        return await self.patch(f"/user/targets/{_target_id(target_id)}", changes)

    async def delete_target(self, target_id: int) -> dict[str, Any]:
        """Delete one saved Target (`DELETE /user/targets/<id>`), reached only through `delete_target`."""

        return await self.delete(f"/user/targets/{_target_id(target_id)}")

    async def team_season_minutes(self, tricode: str, season: str | None = None) -> dict[str, Any]:
        return await self.get(f"/teams/{tricode}/season-minutes", [("season", season)] if season else [])

    async def defense_ranks(self, base: str, season: str | None, metric: str | None) -> dict[str, Any]:
        """Every team's rank, % vs league and value for each row of one Defense Sheet Base
        (crf04/statsplus#473); `metric` narrows it to one row, or one stat in every slice."""

        return await self.get(
            "/teams/defense-ranks",
            [("base", base), *_season(season), *([("metric", metric)] if metric else [])],
        )

    async def position_defense(self, split: str, season: str | None, stat: str | None) -> dict[str, Any]:
        """Every team's figures against each position of one split, `group` or `depth`
        (crf04/statsplus#638); `stat` narrows it to that stat's rows."""

        return await self.get(
            "/teams/position-defense",
            [("split", split), *_season(season), *([("stat", stat)] if stat else [])],
        )

    async def injuries(self, date: str, team: str | None = None) -> dict[str, Any]:
        """The stored official NBA injury report for one US Eastern date (crf04/statsplus#220)."""

        return await self.get("/injuries", [("date", date), *([("team", team)] if team else [])])

    async def injury_history(self, params: Params) -> dict[str, Any]:
        """One player's statuses on the stored reports over a date range (crf04/statsplus#494)."""

        return await self.get("/injuries", params)

    async def injury_scenarios(
        self, date: str, game_id: str | None = None, player: str | None = None, teammate: str | None = None
    ) -> dict[str, Any]:
        """The Injury Scenarios built from the stored report for one US Eastern date (crf04/statsplus#220), or
        only one teammate's rows (crf04/statsplus#485)."""

        params = [("date", date)]
        params += [("game_id", game_id)] if game_id else []
        params += [("player", player)] if player else []
        params += [("teammate", teammate)] if teammate else []
        return await self.get("/injury_scenarios", params)

    async def on_off(
        self, team: str, season: str, on: Sequence[int] = (), off: Sequence[int] = ()
    ) -> dict[str, Any]:
        """A team's on/off-floor splits (crf04/statsplus#220): `on` players on the floor together,
        `off` players off it; ids are NBA person ids."""

        params = [("team", team), ("season", season)]
        params += [("on[]", str(i)) for i in on] + [("off[]", str(i)) for i in off]
        return await self.get("/on_off", params)

    async def target_preview(self, draft: dict[str, Any]) -> dict[str, Any]:
        return await self.post("/user/targets/preview", draft)

    async def create_target(self, draft: dict[str, Any]) -> dict[str, Any]:
        """Save one Target (`POST /user/targets`): a write, reached only through `save_target`."""

        return await self.post("/user/targets", draft)

    async def create_saved_filter_set(self, name: str, query_string: str) -> dict[str, Any]:
        """Save one Saved Filter Set (`POST /user/saved-filter-sets`): a write, reached only through
        `save_filter_set`."""

        return await self.post("/user/saved-filter-sets", {"name": name, "query_string": query_string})

    async def create_report(self, body: dict[str, Any]) -> dict[str, Any]:
        """Publish one CourtAI report (`POST /user/reports`, crf04/statsplus#342): a write, reached only
        through `publish_report`, after every card call was rerun."""

        return await self.post("/user/reports", body)

    async def minutes_slates(self) -> dict[str, Any]:
        """Every stored Minutes Slate date, newest first, and the track record over the finished ones
        (crf04/statsplus `docs/contracts/minutes-slates.md` B)."""

        return await self.get("/minutes/slates")

    async def minutes_slate(self, date: str) -> dict[str, Any]:
        """One date's Minutes Slate document as pushed, or `404 not_found` (the same contract, C)."""

        return await self.get(f"/minutes/slates/{date}")

    async def watchlist(self) -> dict[str, Any]:
        """The caller's watchlist (crf04/statsplus#558)."""

        return await self.get("/user/watchlist")

    async def watch(self, players: Sequence[str | int]) -> dict[str, Any]:
        """Add players to the caller's own watchlist, reached only through `watch_players`."""

        return await self.post("/user/watchlist", {"players": list(players)})

    async def unwatch(self, players: Sequence[str | int]) -> dict[str, Any]:
        """Remove players from the caller's own watchlist, reached only through `unwatch_players`."""

        return await self.post("/user/watchlist/remove", {"players": list(players)})

    async def changes(self, date: str, since: str | None, from_check: str | None = None) -> dict[str, Any]:
        """What changed for the caller's watched players since `since` (default the caller's last check),
        which the backend records as the new last check; with `from_check`, that earlier answer again, which
        records nothing (crf04/statsplus#558)."""

        return await self.post(
            "/user/changes",
            {
                "date": date,
                **({"since": since} if since else {}),
                **({"from_check": from_check} if from_check else {}),
            },
        )


def _api_error(response: httpx.Response) -> APIError:
    try:
        body = response.json()
        error = body.get("error")
    except (ValueError, AttributeError):
        body = error = None
    if isinstance(error, dict):
        details = error.get("details")
        return APIError(
            response.status_code,
            str(error.get("code", "error")),
            str(error.get("message", "")),
            details if isinstance(details, dict) else None,
            _retry_after(response),
        )
    if isinstance(error, str) and error:
        # A route that answers `{"error": "<code>", ...}` (season_not_loaded, crf04/statsplus#277): the
        # string is the code and the other keys are its details.
        details = {key: value for key, value in body.items() if key not in ("error", "message")}
        return APIError(
            response.status_code,
            error,
            str(body.get("message", "")),
            details or None,
            _retry_after(response),
        )
    return APIError(response.status_code, "http_error", "CourtAI returned an unexpected error.")


def _retry_after(response: httpx.Response) -> int | None:
    """The whole seconds in a `Retry-After` header; None when it is absent or not a non-negative integer."""

    value = response.headers.get("Retry-After", "").strip()
    return int(value) if value.isascii() and value.isdigit() else None


def _target_id(target_id: int) -> int:
    """A saved Target's id as the backend's `<int:target_id>` takes it: a positive integer, never text."""

    if isinstance(target_id, bool) or not isinstance(target_id, int) or target_id < 1:
        raise EndpointNotAllowed(f"A Target id must be a positive integer, got {target_id!r}.")
    return target_id


def _season(season: str | None) -> Params:
    """A Selected Season's query parameter; none when the caller chose no season, so an omitted-season
    request is sent exactly as before (crf04/statsplus#330 AC1)."""

    return [("season", season)] if season else []
