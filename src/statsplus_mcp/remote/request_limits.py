"""Per-IP rate limits and request-body bounds for the unauthenticated OAuth endpoints.

`/register`, `/authorize`, `/login/callback` and `/token` take input from anyone, and each
allocates something (a stored client, a pending login, Firebase calls). This ASGI middleware
meters them with an in-process token bucket per (client IP, path) and bounds their bodies.

Client IP assumption: the server runs behind Railway's edge proxy, which appends the address it
saw to `X-Forwarded-For`. Everything to the left of that last entry is whatever the caller sent,
so the key is the entry `trusted_proxy_hops` from the right (default 1: the right-most entry),
never the first. With no header (direct connection, tests) the socket peer is used. Buckets are
per process: with N replicas an IP's effective allowance is N times the figure here.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass(frozen=True)
class Limit:
    burst: int  # requests allowed at once from a full bucket
    per_minute: float  # steady refill rate


# A sign-in is about four requests (register once, authorize, login callback, token), so these
# are far above a person's pace but cap a script: /register persists a document per call, so it
# is the tightest.
DEFAULT_LIMITS: dict[str, Limit] = {
    "/register": Limit(burst=10, per_minute=2),
    "/authorize": Limit(burst=30, per_minute=30),
    "/login/callback": Limit(burst=20, per_minute=20),
    "/token": Limit(burst=60, per_minute=60),
}
MAX_BODY_BYTES = 32 * 1024
MAX_TRACKED_BUCKETS = 10_000
# Reclaiming refilled buckets scans the table, so a full table does it at most this often.
CLEANUP_INTERVAL_SECONDS = 1.0


def client_ip(scope: Scope, trusted_proxy_hops: int = 1) -> str:
    forwarded: list[str] = []
    for name, value in scope.get("headers", []):
        if name == b"x-forwarded-for":
            forwarded += [part.strip() for part in value.decode("latin-1").split(",") if part.strip()]
    if len(forwarded) >= trusted_proxy_hops:
        return forwarded[-trusted_proxy_hops]
    client = scope.get("client")
    return client[0] if client else "unknown"


class RequestLimits:
    def __init__(
        self,
        app: ASGIApp,
        *,
        limits: dict[str, Limit] | None = None,
        trusted_proxy_hops: int = 1,
        max_body_bytes: int = MAX_BODY_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.limits = DEFAULT_LIMITS if limits is None else limits
        self.trusted_proxy_hops = trusted_proxy_hops
        self.max_body_bytes = max_body_bytes
        self._clock = clock
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}  # -> (tokens, updated)
        self._last_cleanup = float("-inf")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path")
        if scope["type"] != "http" or path not in self.limits:
            await self.app(scope, receive, send)
            return
        retry_after = self._take(client_ip(scope, self.trusted_proxy_hops), path)
        if retry_after is not None:
            await self._refuse(send, 429, "temporarily_unavailable", "too many requests", retry_after)
            return
        body = await self._read_bounded(receive)
        if body is None:
            await self._refuse(send, 413, "invalid_request", "request body too large")
            return
        await self.app(scope, self._replay(body, receive), send)

    def _take(self, ip: str, path: str) -> int | None:
        """Spends one token; returns the seconds to wait if the bucket is empty."""

        limit = self.limits[path]
        rate = limit.per_minute / 60
        now = self._clock()
        known = self._buckets.get((ip, path))
        if known is None and len(self._buckets) >= MAX_TRACKED_BUCKETS:
            # Hard bound. Existing callers keep their (possibly spent) buckets; a new key is
            # admitted only if reclaiming refilled buckets makes room, else it is refused.
            self._forget_full_buckets(now)
            if len(self._buckets) >= MAX_TRACKED_BUCKETS:
                return int(60 / max(limit.per_minute, 1)) + 1
        tokens, updated = known if known is not None else (float(limit.burst), now)
        tokens = min(float(limit.burst), tokens + (now - updated) * rate)
        if tokens < 1:
            self._buckets[(ip, path)] = (tokens, now)
            return max(1, int((1 - tokens) / rate) + 1)
        self._buckets[(ip, path)] = (tokens - 1, now)
        return None

    def _forget_full_buckets(self, now: float) -> None:
        if now - self._last_cleanup < CLEANUP_INTERVAL_SECONDS:
            return
        self._last_cleanup = now
        for key, (tokens, updated) in list(self._buckets.items()):
            limit = self.limits[key[1]]
            if tokens + (now - updated) * limit.per_minute / 60 >= limit.burst:
                del self._buckets[key]

    async def _read_bounded(self, receive: Receive) -> bytes | None:
        """The whole body, or None as soon as it passes the cap (declared or streamed). Buffering
        at most `max_body_bytes` is the point: the endpoint then never sees a truncated body."""

        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":  # disconnect: nothing left to read
                return b"".join(chunks)
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body_bytes:
                return None
            chunks.append(chunk)
            if not message.get("more_body", False):
                return b"".join(chunks)

    @staticmethod
    def _replay(body: bytes, receive: Receive) -> Receive:
        sent = False

        async def replay() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return replay

    @staticmethod
    async def _refuse(
        send: Send, status: int, error: str, description: str, retry_after: int | None = None
    ) -> None:
        body = json.dumps({"error": error, "error_description": description}).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
        if retry_after is not None:
            headers.append((b"retry-after", str(retry_after).encode()))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
