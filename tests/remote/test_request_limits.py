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
