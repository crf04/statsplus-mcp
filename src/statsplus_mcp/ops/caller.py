"""A caller signed in through the web app rather than an MCP grant (crf04/statsplus#382).

The web routes (`web_cards.py`) verify the browser's Firebase ID token and then run the same tool code
an MCP call runs. That code finds its caller from the request: `limits.caller_uid` for the limits and the
access memo, and the server's `api()` for the backend client. While a web request runs, both read the
caller set here instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from statsplus_mcp.api import StatsPlusAPI


@dataclass(frozen=True)
class WebCaller:
    uid: str  # from a verified Firebase ID token
    api: StatsPlusAPI  # sends that same token


_WEB_CALLER: ContextVar[WebCaller | None] = ContextVar("statsplus_mcp_web_caller", default=None)


def web_caller() -> WebCaller | None:
    return _WEB_CALLER.get()


@contextmanager
def acting_as(caller: WebCaller) -> Iterator[None]:
    token = _WEB_CALLER.set(caller)
    try:
        yield
    finally:
        _WEB_CALLER.reset(token)
