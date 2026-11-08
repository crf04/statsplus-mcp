"""The web routes' longer budget (crf04/statsplus-mcp#198): a Card preview or publish waits up to 45 s for its
backend reads, so a slow PBPStats re-read still lands; an assistant's tool call keeps 20 s.

Each test runs on test_on_off_slot's loop, whose clock jumps to the next timer, so the reads' latencies are
exact and a 25 s read costs nothing. The comparison read is refused for a busy slot, then re-read 2 s later,
and the re-read takes 25 s: past an assistant's 20 s, inside the web's 45 s.
"""

from __future__ import annotations

import asyncio

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.transport_security import TransportSecuritySettings

from remote.test_app_tool_calls import ISSUER, _firebase_handler, _sign_in_and_get_token
from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401
from remote.test_web_cards import PREVIEW, WEB
from remote.test_web_cards import remote_server as web_server
from statsplus_mcp.api import APIError, Settings, StatsPlusAPI
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.remote.app import build_remote_server
from statsplus_mcp.remote.clients import InMemoryClientStore
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.issued_tokens import InMemoryIssuedTokenStore
from statsplus_mcp.remote.settings import RemoteSettings
from statsplus_mcp.tools import on_off
from test_on_off_slot import HANG, OFF, SEASON, UNAVAILABLE, Splits, VirtualTimeLoop
from test_reports import CALLS

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return ("asyncio", {"loop_factory": VirtualTimeLoop})


@pytest.fixture(autouse=True)
async def tool_clock(monkeypatch):
    """get_on_off's deadline read from the loop's clock, which `time.monotonic`, its default, does not follow."""

    monkeypatch.setitem(on_off.run.__kwdefaults__, "now", asyncio.get_running_loop().time)


def slow_reread(seconds: float) -> Splits:
    return Splits([OFF], [UNAVAILABLE, (seconds, SEASON)])


def comparison(body: dict) -> str:
    """How the Card's comparison came back: `whole`, or `unavailable` when PBPStats did not answer in time."""

    return "unavailable" if body["publishable"] is False else "whole"


async def preview(keypair, transport: Splits) -> tuple[dict, float]:  # noqa: F811
    private_key, public_key = keypair
    app = web_server(public_key, transport).streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    headers = {"Authorization": f"Bearer {_token(private_key, 'key-1', uid='uid-a')}", "Origin": WEB}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ISSUER) as client:
        loop = asyncio.get_running_loop()
        start = loop.time()
        response = await client.post(
            PREVIEW, json={"tool": "get_on_off", "args": CALLS["get_on_off"]}, headers=headers
        )
        assert response.status_code == 200
        return response.json(), loop.time() - start


async def test_a_web_preview_waits_past_twenty_seconds_for_a_slow_reread_and_draws_the_card_whole(keypair):  # noqa: F811
    transport = slow_reread(25.0)

    body, seconds = await preview(keypair, transport)

    assert comparison(body) == "whole"
    assert [(side, at) for side, at in transport.reads] == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert seconds == pytest.approx(27.0, abs=0.5)


async def test_a_web_preview_gives_up_on_a_reread_at_forty_five_seconds(keypair):  # noqa: F811
    transport = Splits([OFF], [UNAVAILABLE, (0.0, HANG)])

    body, seconds = await preview(keypair, transport)

    assert comparison(body) == "unavailable"
    assert seconds == pytest.approx(45.0, abs=0.5)


async def test_an_assistants_tool_call_still_gives_up_on_the_slow_reread_at_twenty_seconds(keypair):  # noqa: F811
    transport = slow_reread(25.0)
    private_key, public_key = keypair
    server = build_remote_server(
        settings=RemoteSettings(
            api_base_url="https://statsplus.test",
            firebase_api_key="web-api-key",
            firebase_project_id=PROJECT_ID,
            database_url="postgresql://unused",
            encryption_key=Fernet.generate_key(),
            issuer_url=ISSUER,
        ),
        grant_store=(grants := InMemoryGrantStore()),
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grants),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        firebase_http_client=httpx.AsyncClient(transport=httpx.MockTransport(_firebase_handler)),
        api_transport=transport,
    )
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    token = await _sign_in_and_get_token(
        app, private_key, uid="uid-a", firebase_refresh_token="firebase-refresh-a"
    )
    http_client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),  # type: ignore[attr-defined]
        base_url=ISSUER,
        headers={"Authorization": f"Bearer {token}"},
    )
    loop = asyncio.get_running_loop()
    async with (
        app.router.lifespan_context(app),
        streamable_http_client(f"{ISSUER}/mcp", http_client=http_client) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        start = loop.time()
        result = await session.call_tool("get_on_off", CALLS["get_on_off"])
        seconds = loop.time() - start

    assert not result.is_error
    assert transport.reads == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert "compared with each player's full season (status unavailable)" in result.content[0].text
    assert seconds == pytest.approx(20.0, abs=0.5)


class SlowSeasons(httpx.AsyncBaseTransport):
    """`/games/seasons` answering 30 s after each request."""

    def __init__(self) -> None:
        self.reads = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.reads += 1
        await asyncio.sleep(30)
        return httpx.Response(200, json={"seasons": []})


class Token:
    async def token(self) -> str:
        return "id-token"

    def invalidate(self, token: str) -> None:
        pass


@pytest.mark.parametrize(("budget", "outcome"), [(20.0, "refused at 20 s"), (45.0, "answered at 29 s")])
async def test_a_call_waiting_on_a_web_routes_shared_read_keeps_its_own_budget(budget, outcome):
    transport = SlowSeasons()
    web = StatsPlusAPI(Settings(base_url="https://statsplus.test", timeout_seconds=45.0), Token(), transport)
    waiter = StatsPlusAPI(
        Settings(base_url="https://statsplus.test", timeout_seconds=budget), Token(), transport
    )
    cache = SharedCache()
    loop = asyncio.get_running_loop()
    leader = asyncio.create_task(cache.seasons(web))
    await asyncio.sleep(1)
    start = loop.time()
    try:
        await cache.seasons(waiter)
        got = f"answered at {loop.time() - start:.0f} s"
    except APIError as error:
        got = f"refused at {loop.time() - start:.0f} s" if error.code == "network_error" else repr(error)

    assert got == outcome
    assert await leader == {"seasons": []}
    assert transport.reads == 1
