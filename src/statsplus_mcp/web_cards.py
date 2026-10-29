"""The Report Builder's routes (crf04/statsplus#382): the web app previews a Card and publishes a Report with
Cards through this server, as the signed-in user. ADR 0006 in crf04/statsplus says why Cards are drawn only
here; crf04/statsplus `docs/contracts/report-builder-cards.md` is the contract.

A body over its route's cap gets 413 before it is read whole. Both routes take the browser's Firebase ID token
as `Authorization: Bearer`. It is verified then (a missing or invalid one gets 401), the backend's account gate
is passed next (a waitlisted account gets the backend's 403), and every tool call then runs as that user,
through the same code an MCP call runs (`ops.caller`): their token on every backend request, their uid on the
limits. A preview counts one call against the per-minute and daily limits; a publish charges each rerun to the
daily limit, as `publish_report` does. The backend's waitlist, met by any backend request (`ops.access`), forgets
the uid's admission at once, so the shared cache serves them nothing more, and the request answers 403
`waitlisted` whatever else it would have answered. Each request writes one call-log line, as a tool call does.

CORS admits only the web app's origins (`WebAccess.origins`), and only on these two routes.
"""

from __future__ import annotations

import json
import time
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
from statsplus_mcp.ops.access import AccessMemo, request_stamp, waitlisted, watch_account
from statsplus_mcp.ops.cache import read_held_payload, reset_sources
from statsplus_mcp.ops.call_log import log_call, reset_backend_calls
from statsplus_mcp.ops.caller import WebCaller, acting_as
from statsplus_mcp.ops.limits import LimitDecision, RateLimiter, limit_reached_output
from statsplus_mcp.tools import reports

PREVIEW_PATH = "/web/cards/preview"
PUBLISH_PATH = "/web/reports"
PREVIEW_MAX_BYTES = 32 * 1024  # one call's args or Filter Set
# statsplus-backend `REPORT_MAX_REQUEST_BYTES`: the report posted holds this request's report and every card's
# data and HTML besides, so a larger request could never be stored.
PUBLISH_MAX_BYTES = 2 * 1024 * 1024
# A route's budget for each backend read and for get_on_off's re-read, in place of an assistant's 20 s
# (crf04/statsplus-mcp#198): a 15 s PBPStats read, the 2 s slot and a 15 s re-read fit, under the web app's
# 60 s preview timeout. A publish reruns its calls six at a time, so at worst about 32 s per six on/off Cards
# whose comparison is re-read: up to 30 such Cards fit the web app's 180 s publish timeout.
TIMEOUT_SECONDS = 45.0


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


def _account_refusal(refused: list[reports.Refusal]) -> APIError | None:
    """A rerun the backend refused for the account (its rate limit; its waitlist outranks it, in `route`)
    refuses the request as it did."""

    return next((r.backend for r in refused if r.backend is not None and r.backend.refuses_the_account), None)


def _outcome(status: int) -> str:
    return "ok" if status < 400 else "limit" if status == 429 else "error"


async def _bounded_body(request: Request, cap: int) -> bytes | None:
    """The whole body, or None as soon as it passes `cap`."""

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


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
    async def admit(caller: WebCaller) -> None:
        """The backend's account gate (signed in, not waitlisted), remembered per uid as a shared-cache hit's."""

        if not access.allowed(caller.uid):
            await caller.api.confirm_access()
            access.grant(request_stamp())

    async def preview(body: Any, caller: WebCaller, logged: dict[str, Any]) -> Response:
        try:
            asked = PreviewRequest.model_validate(body)
            args = asked.args if asked.filter_set is None else query_game_logs_args(asked.filter_set)
        except ValidationError as error:
            return _invalid(_validation_words(error))
        except Unconvertible as error:
            return _invalid(str(error), {"field": error.field})
        logged.update(tool=asked.tool, args=args)
        call = reports.Call(id="preview", tool=asked.tool, args=args)
        works, invalid = reports.prepare_calls([call], cards.prepare)
        if invalid:
            return _refused(invalid[0], name_call=False)
        await admit(caller)
        if not (decision := limiter.allow(caller.uid)).allowed:
            return _rate_limited(decision, limit_reached_output(decision).text)
        posted, refused = await reports.run_calls([call], works, cards, preview=True)
        if (gate := _account_refusal(refused)) is not None:
            raise gate
        if refused:
            return _refused(refused[0], name_call=False)
        [entry] = posted
        unpublishable = entry.get("unpublishable")
        shown: dict[str, Any] = {
            "call": {"tool": call.tool, "args": call.args},
            "structured": entry["structured"],
            "meta": entry.get("meta"),
            "card": entry["card"],
            "html": cards.card_html[entry["card"]],
            "publishable": unpublishable is None,
        }
        if unpublishable is not None:
            shown["unpublishable"] = {"code": unpublishable.code, "message": unpublishable.message}
        return JSONResponse(shown)

    async def publish(body: Any, caller: WebCaller, logged: dict[str, Any]) -> Response:
        try:
            asked = PublishRequest.model_validate(body)
        except ValidationError as error:
            return _invalid(_validation_words(error))
        logged.update(reports.log_arguments(asked.report, asked.calls, asked.show_author, asked.listed))
        if problems := reports.request_problems(asked.report, asked.calls):
            return _invalid("; ".join(problems) + ".", {"problems": problems})
        works, invalid = reports.prepare_calls(asked.calls, cards.prepare)
        if invalid:
            return _refused(invalid[0], name_call=True)
        await admit(caller)
        count = len(asked.calls)
        if count and not (decision := limiter.charge_day(caller.uid, count)).allowed:
            return _rate_limited(decision, reports.day_limit_words(count, decision))
        posted, refused = await reports.run_calls(asked.calls, works, cards)
        if (gate := _account_refusal(refused)) is not None:
            raise gate
        if refused:
            return _refused(refused[0], name_call=True)
        report = reports.report_body(
            asked.report, posted, cards.card_html, show_author=asked.show_author, listed=asked.listed
        )
        created = await caller.api.create_report({**report, "origin": "builder"})
        stored = created.get("report") or {}
        return JSONResponse({"report": {"id": stored.get("id"), "url": stored.get("url")}}, status_code=201)

    def route(
        path: str,
        name: str,
        max_bytes: int,
        handle: Callable[[Any, WebCaller, dict[str, Any]], Awaitable[Response]],
    ) -> None:
        async def endpoint(request: Request) -> Response:
            if (raw := await _bounded_body(request, max_bytes)) is None:
                return _error(
                    413,
                    "payload_too_large",
                    f"The request body is over {max_bytes} bytes.",
                    {"max_bytes": max_bytes},
                )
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
                body = json.loads(raw, parse_constant=_reject_constant)
            except (ValueError, RecursionError):
                return _invalid("The request body must be JSON.")
            caller = WebCaller(uid, web.api_for(token))
            started = time.perf_counter()
            reset_backend_calls()
            reset_sources()
            watch_account(access, uid)
            logged: dict[str, Any] = {}
            try:
                with acting_as(caller):
                    response = await handle(body, caller, logged)
            except APIError as error:
                response = _backend_error(error)
            finally:
                await caller.api.aclose()
            # The waitlist outranks any other answer, wherever a tool caught it.
            if (refusal := waitlisted()) is not None:
                response = _backend_error(refusal)
            log_call(
                tool=name,
                uid=uid,
                arguments=logged,
                latency_ms=(time.perf_counter() - started) * 1000,
                response_size=len(response.body),
                cache_hit=read_held_payload(),
                outcome=_outcome(response.status_code),
            )
            return response

        app = CORSMiddleware(
            request_response(endpoint),
            allow_origins=list(web.origins),
            allow_methods=["POST"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Retry-After"],
            max_age=600,
        )
        server.custom_route(path, methods=["POST", "OPTIONS"])(app)

    route(PREVIEW_PATH, "web_preview", PREVIEW_MAX_BYTES, preview)
    route(PUBLISH_PATH, "web_publish", PUBLISH_MAX_BYTES, publish)
