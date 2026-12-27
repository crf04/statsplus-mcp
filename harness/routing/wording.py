"""Print this checkout's wording, the instructions and every tool as a client lists them, as JSON."""

from __future__ import annotations

import asyncio
import json

from mcp import Client

from statsplus_mcp.server import build_server


async def main() -> None:
    async with Client(build_server(lambda: None)) as client:  # listing never calls the API
        tools = [
            t.model_dump(mode="json", by_alias=True, exclude_none=True)
            for t in (await client.list_tools()).tools
        ]
        print(json.dumps({"instructions": client.instructions, "tools": tools}))


asyncio.run(main())
