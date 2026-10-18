"""The StatsPlus /api client: allowlisted, read-only, authenticated.

Only the read endpoints the MCP needs can be called, each with its own method.
Any other method or path raises `EndpointNotAllowed` before a request is built,
so no tool can reach a write, admin or unrelated route even by mistake. The one
POST, `/user/targets/preview`, backtests a Draft Target and writes nothing
(crf04/statsplus#103). The two saved-Target Backtest reads (`/user/targets/backtests` and
`/user/targets/<id>/backtest`) serve `get_targets` (crf04/statsplus#154). `/games/rotation` serves `get_rotation` (crf04/statsplus#223).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from statsplus_mcp.envutil import flag
from statsplus_mcp.ops.access import note_authorized
from statsplus_mcp.ops.call_log import note_backend_call

ALLOWED_ENDPOINTS = frozenset(
    {
        ("GET", "/games/slate"),
        ("GET", "/games/matchup"),
        ("GET", "/games/game_logs"),
        ("GET", "/games/rotation"),
        ("GET", "/matchups/unscheduled"),
        ("GET", "/players"),
        ("GET", "/user/targets/resolve"),
        ("GET", "/user/targets/backtests"),
        ("GET", "/user/targets/<id>/backtest"),
        ("GET", "/teams/<tricode>/season-minutes"),
        ("GET", "/injuries"),
        ("GET", "/on_off"),
        ("GET", "/injury_scenarios"),
        ("POST", "/user/targets/preview"),
    }
)
# The backend answers these without the waitlist gate (`/players` takes optional authentication), so
# a 2xx from one proves nothing about the account.
UNGATED_PATHS = frozenset({"/players"})
# The cheapest stored read behind the backend's full account gate (`require_auth`: a verified
# token and a non-waitlisted account), for `confirm_access`.
ACCESS_PROBE = ("/teams/OKC/season-minutes", ())
_TEMPLATES = (
    (re.compile(r"/teams/[A-Z]{3}/season-minutes"), "/teams/<tricode>/season-minutes"),
    (re.compile(r"/user/targets/[1-9][0-9]*/backtest"), "/user/targets/<id>/backtest"),
)


def endpoint_allowed(method: str, path: str) -> bool:
    template = next((t for pattern, t in _TEMPLATES if pattern.fullmatch(path)), path)
    return "<" not in path and (method, template) in ALLOWED_ENDPOINTS


Params = Sequence[tuple[str, str]]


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
    timeout_seconds: float = 20.0

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            base_url=os.environ.get("STATSPLUS_API_BASE_URL", ""),
            send_date_to=flag("STATSPLUS_GAME_LOGS_DATE_TO"),
            sheet_filters=flag("STATSPLUS_SHEET_FILTERS"),
            hide_data_age=flag("STATSPLUS_HIDE_DATA_AGE"),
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
            raise _api_error(response)
        if path not in UNGATED_PATHS:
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
                method, path, params=list(params), json=body, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as error:
            raise APIError(
                0, "network_error", f"CourtAI could not be reached ({type(error).__name__})."
            ) from error
        return token, response

    async def confirm_access(self) -> None:
        """Raise the backend's `APIError` unless it lets this caller's account in: one gated read with
        the caller's own token. Sets the authorized mark on success. A 4xx other than 401 means the
        gate was passed and the probe itself failed (e.g. a season not published), so the account
        is let in; 401, 5xx and network failures are re-raised, because the account is unconfirmed."""

        path, params = ACCESS_PROBE
        try:
            await self.get(path, params)
        except APIError as error:
            if error.refuses_the_account or error.status == 401 or not 400 <= error.status < 500:
                raise
            note_authorized()

    # Typed helpers, one per allowlisted endpoint.

    async def slate(self, date: str | None) -> dict[str, Any]:
        return await self.get("/games/slate", [("date", date)] if date else [])

    async def matchup(self, game_id: str) -> dict[str, Any]:
        return await self.get("/games/matchup", [("game_id", game_id)])

    async def unscheduled_matchup(self, params: Params) -> dict[str, Any]:
        return await self.get("/matchups/unscheduled", params)

    async def game_logs(self, params: Params) -> dict[str, Any]:
        return await self.get("/games/game_logs", params)

    async def rotation(self, params: Params) -> dict[str, Any]:
        return await self.get("/games/rotation", params)

    async def players(self) -> list[str]:
        return await self.get("/players")

    async def targets_resolve(self, date: str | None) -> dict[str, Any]:
        return await self.get("/user/targets/resolve", [("date", date)] if date else [])

    async def target_backtests(self) -> dict[str, Any]:
        """Every Target's Backtest the backend's result cache holds, in its default season; a Target
        not held comes back `uncached` (read it with `target_backtest`)."""

        return await self.get("/user/targets/backtests")

    async def target_backtest(self, target_id: int) -> dict[str, Any]:
        """One saved Target's Backtest, in the backend's default season."""

        if isinstance(target_id, bool) or not isinstance(target_id, int):
            raise EndpointNotAllowed(f"A Target id must be an integer, got {target_id!r}.")
        return await self.get(f"/user/targets/{target_id}/backtest")

    async def team_season_minutes(self, tricode: str, season: str | None = None) -> dict[str, Any]:
        return await self.get(f"/teams/{tricode}/season-minutes", [("season", season)] if season else [])

    async def injuries(self, date: str, team: str | None = None) -> dict[str, Any]:
        """The stored official NBA injury report for one US Eastern date (crf04/statsplus#220)."""

        return await self.get("/injuries", [("date", date), *([("team", team)] if team else [])])

    async def injury_scenarios(
        self, date: str, game_id: str | None = None, player: str | None = None
    ) -> dict[str, Any]:
        """The Injury Scenarios built from the stored report for one US Eastern date (crf04/statsplus#220)."""

        params = [("date", date)]
        params += [("game_id", game_id)] if game_id else []
        params += [("player", player)] if player else []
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


def _api_error(response: httpx.Response) -> APIError:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict):
        details = error.get("details")
        return APIError(
            response.status_code,
            str(error.get("code", "error")),
            str(error.get("message", "")),
            details if isinstance(details, dict) else None,
            _retry_after(response),
        )
    return APIError(response.status_code, "http_error", "CourtAI returned an unexpected error.")


def _retry_after(response: httpx.Response) -> int | None:
    """The whole seconds in a `Retry-After` header; None when it is absent or not a non-negative integer."""

    value = response.headers.get("Retry-After", "").strip()
    return int(value) if value.isascii() and value.isdigit() else None
