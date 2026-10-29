"""The Report Builder's routes (crf04/statsplus#382): the web app previews a Card and publishes a Report with
Cards through this server, as the signed-in user. ADR 0006 in crf04/statsplus says why Cards are drawn only
here; crf04/statsplus `docs/contracts/report-builder-cards.md` is the contract.

Both routes take the browser's Firebase ID token as `Authorization: Bearer`. It is verified first (a missing
or invalid one gets 401), the backend's account gate is passed next (a waitlisted account gets the backend's
403), and every tool call then runs as that user, through the same code an MCP call runs (`ops.caller`):
their token on every backend request, their uid on the limits. A preview counts one call against the
per-minute and daily limits; a publish charges each rerun to the daily limit, as `publish_report` does.

CORS admits only the web app's origins (`WebAccess.origins`), and only on these two routes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError, model_validator
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import request_response

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.filter_set import Unconvertible, query_game_logs_args
from statsplus_mcp.ops.access import AccessMemo
from statsplus_mcp.ops.caller import WebCaller, acting_as
from statsplus_mcp.ops.limits import LimitDecision, RateLimiter, limit_reached_output
from statsplus_mcp.tools import reports

PREVIEW_PATH = "/web/cards/preview"
PUBLISH_PATH = "/web/reports"


@dataclass(frozen=True)
class WebAccess:
    """How a browser gets in: the remote server supplies these."""

    verify: Callable[[str], Awaitable[str | None]]  # a Firebase ID token -> its verified uid, or None
    api_for: Callable[[str], StatsPlusAPI]  # a backend client that sends that token
    origins: tuple[str, ...]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PreviewRequest(_Strict):
    tool: Literal[reports.TOOLS]  # type: ignore[valid-type]
    args: dict[str, Any] | None = None
    filter_set: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _one_source(self) -> PreviewRequest:
        if (self.args is None) == (self.filter_set is None):
            raise ValueError("give exactly one of `args` or `filter_set`")
        if self.filter_set is not None and self.tool != "query_game_logs":
            raise ValueError("`filter_set` is for query_game_logs only")
        return self


class PublishRequest(_Strict):
    report: reports.Report
    calls: reports.Calls
    show_author: StrictBool = False
    listed: StrictBool = False


def _error(
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    *,
    retry_after: int | None = None,
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return JSONResponse({"error": error}, status_code=status, headers=headers)


def _invalid(message: str, details: dict[str, Any] | None = None) -> JSONResponse:
    return _error(400, "invalid_input", message, details)


def _validation_words(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in error.errors())


def _refused(refusal: reports.Refusal, *, name_call: bool) -> JSONResponse:
    details = {**(refusal.details or {}), **({"call": refusal.call} if name_call else {})}
    status = 400 if refusal.code == "invalid_input" else 422
    return _error(status, refusal.code, refusal.message, details)


def _rate_limited(decision: LimitDecision, message: str) -> JSONResponse:
    details = {"window": decision.window, "limit": decision.limit}
    return _error(429, "rate_limited", message, details, retry_after=decision.retry_after_seconds)


def _backend_error(error: APIError) -> JSONResponse:
    """The backend's own refusal, passed through with its status and code; a failure to answer is a 502."""

    if error.status == 401:
        return _error(401, "unauthorized", "CourtAI did not accept this sign-in; sign in again.")
    if 400 <= error.status < 500:
        return _error(error.status, error.code, error.message, error.details, retry_after=error.retry_after)
    return _error(502, error.code, f"CourtAI could not answer: {error.message}")


def add_routes(
    server: MCPServer,
    web: WebAccess,
    cards: reports.CardCalls,
    *,
    limiter: RateLimiter,
    access: AccessMemo,
) -> None:
    async def admitted(caller: WebCaller) -> JSONResponse | None:
        """The backend's account gate (signed in, not waitlisted), remembered per uid as a shared-cache hit's."""

        if not access.allowed(caller.uid):
            try:
                await caller.api.confirm_access()
            except APIError as error:
                return _backend_error(error)
            access.grant(caller.uid)
        return None

    async def preview(body: Any, caller: WebCaller) -> Response:
        try:
            asked = PreviewRequest.model_validate(body)
            args = asked.args if asked.filter_set is None else query_game_logs_args(asked.filter_set)
        except ValidationError as error:
            return _invalid(_validation_words(error))
        except Unconvertible as error:
            return _invalid(str(error), {"field": error.field})
        call = reports.Call(id="preview", tool=asked.tool, args=args)
        works, invalid = reports.prepare_calls([call], cards.prepare)
        if invalid:
            return _refused(invalid[0], name_call=False)
        if (refusal := await admitted(caller)) is not None:
            return refusal
        if not (decision := limiter.allow(caller.uid)).allowed:
            return _rate_limited(decision, limit_reached_output(decision).text)
        posted, refused = await reports.run_calls([call], works, cards)
        if refused:
            return _refused(refused[0], name_call=False)
        [entry] = posted
        return JSONResponse(
            {
                "call": {"tool": call.tool, "args": call.args},
                "structured": entry["structured"],
                "meta": entry.get("meta"),
                "card": entry["card"],
                "html": cards.card_html[entry["card"]],
            }
        )

    async def publish(body: Any, caller: WebCaller) -> Response:
        try:
            asked = PublishRequest.model_validate(body)
        except ValidationError as error:
            return _invalid(_validation_words(error))
        if problems := reports.request_problems(asked.report, asked.calls):
            return _invalid("; ".join(problems) + ".", {"problems": problems})
        works, invalid = reports.prepare_calls(asked.calls, cards.prepare)
        if invalid:
            return _refused(invalid[0], name_call=True)
        if (refusal := await admitted(caller)) is not None:
            return refusal
        count = len(asked.calls)
        if count and not (decision := limiter.charge_day(caller.uid, count)).allowed:
            return _rate_limited(decision, reports.day_limit_words(count, decision))
        posted, refused = await reports.run_calls(asked.calls, works, cards)
        if refused:
            return _refused(refused[0], name_call=True)
        report = reports.report_body(
            asked.report, posted, cards.card_html, show_author=asked.show_author, listed=asked.listed
        )
        try:
            created = await caller.api.create_report({**report, "origin": "builder"})
        except APIError as error:
            return _backend_error(error)
        stored = created.get("report") or {}
        return JSONResponse({"report": {"id": stored.get("id"), "url": stored.get("url")}}, status_code=201)

    def route(path: str, handle: Callable[[Any, WebCaller], Awaitable[Response]]) -> None:
        async def endpoint(request: Request) -> Response:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            token = token.strip()
            if scheme.lower() != "bearer" or not token:
                return _error(
                    401, "unauthorized", "Sign in to CourtAI: send a Firebase ID token as a Bearer token."
                )
            if (uid := await web.verify(token)) is None:
                return _error(
                    401, "unauthorized", "The Firebase ID token could not be verified; sign in again."
                )
            try:
                body = await request.json()
            except ValueError:
                return _invalid("The request body must be JSON.")
            caller = WebCaller(uid, web.api_for(token))
            try:
                with acting_as(caller):
                    return await handle(body, caller)
            finally:
                await caller.api.aclose()

        app = CORSMiddleware(
            request_response(endpoint),
            allow_origins=list(web.origins),
            allow_methods=["POST"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Retry-After"],
            max_age=600,
        )
        server.custom_route(path, methods=["POST", "OPTIONS"])(app)

    route(PREVIEW_PATH, preview)
    route(PUBLISH_PATH, publish)
