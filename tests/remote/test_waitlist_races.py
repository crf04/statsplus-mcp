"""A success that finishes after the backend waitlisted its account must not re-admit the account: its
request began before the refusal (review round 3 of crf04/statsplus-mcp#195)."""

from __future__ import annotations

import asyncio

import httpx
import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from remote.test_app_tool_calls import ISSUER, _sign_in_and_get_token, app_and_key  # noqa: F401
from remote.test_firebase import keypair  # noqa: F401
from remote.test_web_cards import PREVIEW, WAITLISTED, Waitlisting, signed_in, web  # noqa: F401
from test_reports import CALLS, DATE

pytestmark = pytest.mark.anyio

MATCHUP = {"tool": "get_matchup", "args": CALLS["get_matchup"]}
WAIT_TEXT = "Your CourtAI account is on the beta waitlist: You are on the waitlist."


class LateSuccess(Waitlisting):
    """`Waitlisting`, except that the next request to `hold` is answered as the fixture answers it then
    and delivered only once `release` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.hold: str | None = None
        self.held = asyncio.Event()
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        if request.url.path == self.hold:
            self.hold = None
            self.held.set()
            await self.release.wait()
        return response

    def paths(self) -> list[str]:
        """The work the calls did: the usage events a tool call posts in the background left out."""

        return [r.url.path for r in self.requests if r.url.path != "/api/usage/mcp-tool-calls"]


@pytest.fixture
def backend() -> LateSuccess:
    return LateSuccess()


@pytest.fixture
def api_calls(backend):
    return backend.requests, backend.handle_async_request


async def test_an_oauth_success_the_waitlist_overtook_does_not_readmit(app_and_key, backend):  # noqa: F811
    app, private_key = app_and_key
    async with app.router.lifespan_context(app):
        token = await _sign_in_and_get_token(
            app, private_key, uid="uid-a", firebase_refresh_token="firebase-refresh-a"
        )

        async def call(tool: str, arguments: dict):
            client = httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),  # type: ignore[attr-defined]
                base_url=ISSUER,
                headers={"Authorization": f"Bearer {token}"},
            )
            async with (
                streamable_http_client(f"{ISSUER}/mcp", http_client=client) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                return await session.call_tool(tool, arguments)

        warm = await call("get_matchup", CALLS["get_matchup"])
        backend.hold = "/api/injuries"
        late = asyncio.create_task(call("get_injuries", {"date": DATE}))
        await asyncio.wait_for(backend.held.wait(), 5)
        backend.waitlisted = True
        refused = await call("get_injuries", {"date": DATE})
        backend.release.set()
        delayed = await late
        start = len(backend.paths())
        cached = await call("get_matchup", CALLS["get_matchup"])

    assert (warm.is_error, delayed.is_error) == (False, False)
    assert (refused.is_error, refused.content[0].text) == (True, WAIT_TEXT)
    assert (cached.is_error, cached.content[0].text) == (True, WAIT_TEXT)
    assert backend.paths()[start:] == ["/api/user/profile"]


async def test_a_web_check_the_waitlist_overtook_does_not_readmit(web, signed_in, backend):  # noqa: F811
    async with web(backend) as client:
        warm = await client.post(PREVIEW, json=MATCHUP, headers=signed_in("uid-b"))
        backend.hold = "/api/user/profile"
        late = asyncio.create_task(client.post(PREVIEW, json=MATCHUP, headers=signed_in()))
        await asyncio.wait_for(backend.held.wait(), 5)
        backend.waitlisted = True
        refused = await client.post(PREVIEW, json=MATCHUP, headers=signed_in())
        backend.release.set()
        delayed = await late
        start = len(backend.paths())
        cached = await client.post(PREVIEW, json=MATCHUP, headers=signed_in())

    assert warm.status_code == 200
    assert (refused.status_code, refused.json()) == (403, WAITLISTED)
    assert (delayed.status_code, delayed.json()) == (403, WAITLISTED)
    assert (cached.status_code, cached.json()) == (403, WAITLISTED)
    assert backend.paths()[start:] == ["/api/user/profile"]
