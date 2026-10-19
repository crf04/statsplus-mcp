from __future__ import annotations

import pytest

from statsplus_mcp.remote.request_limits import Limit, RequestLimits, client_ip


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _ok_app(scope, receive, send) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def _status(app, path: str, headers: list[tuple[bytes, bytes]] | None = None) -> int:
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": path, "headers": headers or [], "client": ("10.0.0.1", 1234)}
    await app(scope, receive, send)
    return sent[0]["status"]


def test_client_ip_is_the_rightmost_forwarded_entry_not_the_first() -> None:
    scope = {"headers": [(b"x-forwarded-for", b"1.1.1.1, 2.2.2.2, 9.9.9.9")], "client": ("10.0.0.1", 1)}
    assert client_ip(scope) == "9.9.9.9"
    assert client_ip(scope, trusted_proxy_hops=2) == "2.2.2.2"


def test_client_ip_falls_back_to_the_socket_peer() -> None:
    assert client_ip({"headers": [], "client": ("10.0.0.1", 1)}) == "10.0.0.1"


@pytest.mark.anyio
async def test_bucket_refills_over_time() -> None:
    clock = Clock()
    app = RequestLimits(_ok_app, limits={"/token": Limit(burst=2, per_minute=60)}, clock=clock)
    assert [await _status(app, "/token") for _ in range(3)] == [200, 200, 429]
    clock.now += 1  # one token back at 60/min
    assert [await _status(app, "/token") for _ in range(2)] == [200, 429]


@pytest.mark.anyio
async def test_unlisted_paths_are_not_limited() -> None:
    app = RequestLimits(_ok_app, limits={"/token": Limit(burst=1, per_minute=1)})
    assert [await _status(app, "/mcp") for _ in range(5)] == [200] * 5


def _chunked_scope(path: str = "/register") -> dict:
    return {"type": "http", "path": path, "headers": [], "client": ("10.0.0.1", 1)}


async def _post_chunks(app, chunks: list[bytes]) -> tuple[int, list[bytes]]:
    """Feeds `chunks` as a chunked body; returns the status and what the endpoint read."""

    messages = [
        {"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
        for i, chunk in enumerate(chunks)
    ]
    sent: list[dict] = []

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await app(_chunked_scope(), receive, send)
    return sent[0]["status"], app.app.seen


class _BodyRecordingApp:
    def __init__(self) -> None:
        self.seen: list[bytes] = []

    async def __call__(self, scope, receive, send) -> None:
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        self.seen.append(body)
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b""})


@pytest.mark.anyio
@pytest.mark.parametrize("split", [1, 10, 11, 20])
async def test_a_chunked_body_over_the_cap_is_413_even_when_a_valid_prefix_fits(split: int) -> None:
    valid_prefix = b'{"redirect_uris": ["http://localhost/cb"]}'
    body = valid_prefix + b" " * 100  # 143 bytes against a 100-byte cap
    app = RequestLimits(_BodyRecordingApp(), max_body_bytes=100)
    chunks = [body[:split], body[split : split + 60], body[split + 60 :]]
    status, seen = await _post_chunks(app, [c for c in chunks if c])
    assert status == 413
    assert seen == []  # the endpoint never ran


@pytest.mark.anyio
async def test_a_chunked_body_within_the_cap_reaches_the_endpoint_whole() -> None:
    app = RequestLimits(_BodyRecordingApp(), max_body_bytes=100)
    status, seen = await _post_chunks(app, [b'{"a":', b" 1", b"}"])
    assert (status, seen) == (201, [b'{"a": 1}'])


@pytest.mark.anyio
async def test_a_flood_of_distinct_callers_cannot_grow_the_table_or_reset_existing_limits() -> None:
    clock = Clock()
    app = RequestLimits(_ok_app, limits={"/token": Limit(burst=2, per_minute=1)}, clock=clock)

    def headers(ip: str) -> list[tuple[bytes, bytes]]:
        return [(b"x-forwarded-for", ip.encode())]

    # A caller who has spent its burst, then 10,000 other callers, each with a spent bucket.
    assert [await _status(app, "/token", headers("9.9.9.9")) for _ in range(3)] == [200, 200, 429]
    for n in range(9_999):
        await _status(app, "/token", headers(f"10.{n // 256}.{n % 256}.1"))
    assert len(app._buckets) == 10_000

    # The table is full: a new caller is refused, the table does not grow, and the spent caller
    # is still limited rather than evicted into a fresh bucket.
    assert await _status(app, "/token", headers("11.0.0.1")) == 429
    assert len(app._buckets) == 10_000
    assert await _status(app, "/token", headers("9.9.9.9")) == 429

    # Once buckets refill, space is reclaimed and new callers are admitted again.
    clock.now += 3600
    assert await _status(app, "/token", headers("11.0.0.1")) == 200
    assert len(app._buckets) <= 10_000


@pytest.mark.anyio
async def test_a_full_table_is_scanned_at_most_once_per_interval_however_many_requests_overflow() -> None:
    clock = Clock()
    app = RequestLimits(_ok_app, limits={"/token": Limit(burst=1, per_minute=1)}, clock=clock)
    for n in range(10_000):
        await _status(app, "/token", [(b"x-forwarded-for", f"10.{n // 256}.{n % 256}.1".encode())])

    scans = 0

    class CountingDict(dict):
        def items(self):
            nonlocal scans
            scans += 1
            return super().items()

    app._buckets = CountingDict(app._buckets)
    for n in range(50):  # 50 refused newcomers within the same instant
        assert await _status(app, "/token", [(b"x-forwarded-for", f"11.0.0.{n}".encode())]) == 429
    assert scans == 1
    clock.now += 1.5
    await _status(app, "/token", [(b"x-forwarded-for", b"12.0.0.1")])
    assert scans == 2
