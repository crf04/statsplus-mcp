from __future__ import annotations

import pytest
from mcp import Client
from mcp.client import advertise

from fixture_api import TODAY, FixtureTransport, make_api
from statsplus_mcp.server import build_server

APPS = advertise("io.modelcontextprotocol/ui", {"mimeTypes": ["text/html;profile=mcp-app"]})


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def transport() -> FixtureTransport:
    return FixtureTransport()


@pytest.fixture
def server_for():
    """build_server over the fixture transport.

    `send_date_to` mirrors STATSPLUS_GAME_LOGS_DATE_TO and `sheet_filters` STATSPLUS_SHEET_FILTERS.
    """

    def build(transport: FixtureTransport, *, send_date_to: bool = False, sheet_filters: bool = False):
        return build_server(
            lambda: make_api(transport, send_date_to=send_date_to, sheet_filters=sheet_filters),
            today=lambda: TODAY,
            sheet_filters=sheet_filters,
        )

    return build


@pytest.fixture
def call(server_for, transport):
    """Call a tool over an in-process MCP client. `apps=True` negotiates MCP Apps."""

    async def run(
        name: str,
        arguments: dict,
        *,
        apps: bool = True,
        send_date_to: bool = False,
        sheet_filters: bool = False,
        via=None,
    ):
        server = server_for(via or transport, send_date_to=send_date_to, sheet_filters=sheet_filters)
        async with Client(server, extensions=[APPS] if apps else None) as client:
            return await client.call_tool(name, arguments)

    return run
