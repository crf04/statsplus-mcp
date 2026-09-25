"""Start the server as a subprocess and talk to it over real stdio."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from conftest import APPS

pytestmark = pytest.mark.anyio

HERE = Path(__file__).parent


def params() -> StdioServerParameters:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(HERE.parent / "src"), str(HERE)])}
    for name in ("STATSPLUS_FIREBASE_REFRESH_TOKEN", "STATSPLUS_FIREBASE_API_KEY", "STATSPLUS_API_BASE_URL"):
        env.pop(name, None)
    return StdioServerParameters(command=sys.executable, args=[str(HERE / "smoke_server.py")], env=env)


@pytest.mark.parametrize("apps", [True, False])
async def test_stdio_lists_tools_and_resource_and_calls_a_tool(apps):
    async with Client(params(), extensions=[APPS] if apps else None) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {"get_slate", "get_matchup", "query_game_logs", "get_targets"}

        resources = {str(r.uri) for r in (await client.list_resources()).resources}
        assert "statsplus://vocabulary" in resources
        vocabulary = (await client.read_resource("statsplus://vocabulary")).contents[0]
        assert "1 = allows the most" in vocabulary.text

        result = await client.call_tool(
            "get_matchup", {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"}
        )
        assert not result.is_error
        assert "Play type: PnR ball handler" in result.content[0].text
        assert (result.structured_content is not None) == apps


async def test_the_real_entry_point_starts_without_credentials_and_says_what_is_missing():
    base = params()
    real = StdioServerParameters(command=sys.executable, args=["-m", "statsplus_mcp"], env=base.env)
    async with Client(real) as client:
        assert len((await client.list_tools()).tools) == 4
        result = await client.call_tool("get_slate", {"date": "2026-04-10"})
        assert result.is_error
        assert "STATSPLUS_FIREBASE_REFRESH_TOKEN" in result.content[0].text
