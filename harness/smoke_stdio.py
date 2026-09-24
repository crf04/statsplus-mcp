"""Drive the real server over real stdio (fixture /api) and save what it serves.

Checks each tool's `_meta.ui`, each card resource's MIME type and `_meta.ui`
on both `resources/list` and `resources/read`, and that structuredContent is
sent only to a client that negotiated MCP Apps. Writes each card's HTML and
tool result to harness/out/ for render.mjs, so screenshots show exactly what
the server serves.

Run: `.venv/bin/python harness/smoke_stdio.py`.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SERVER = ROOT / "tests" / "smoke_server.py"
OUT = HERE / "out"
APPS = {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}
CALLS = {
    "get_slate": {"date": "2026-04-10"},
    "get_matchup": {"game": "DET @ CHA", "player": "Cade Cunningham", "date": "2026-04-10"},
    "query_game_logs": {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}],
        "date": "2026-04-10",
    },
}


def params() -> StdioServerParameters:
    import os

    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT / "tests")])}
    return StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)


async def run(extensions: dict | None) -> None:
    async with stdio_client(params()) as (r, w):
        async with ClientSession(r, w, extensions=extensions) as s:
            await s.initialize()
            tools = {t.name: t for t in (await s.list_tools()).tools}
            listed = {str(x.uri): x for x in (await s.list_resources()).resources}
            print(f"--- client negotiated Apps: {bool(extensions)}")
            for name, args in CALLS.items():
                uri = tools[name].meta["ui"]["resourceUri"]
                content = (await s.read_resource(uri)).contents[0]
                call = await s.call_tool(name, args)
                text = call.content[0].text
                assert content.mime_type == "text/html;profile=mcp-app", content.mime_type
                assert listed[uri].meta == content.meta, (listed[uri].meta, content.meta)
                assert (call.structured_content is not None) == bool(extensions)
                print(
                    f"{name}: {uri} html={len(content.text)}B meta={content.meta} "
                    f"structured={call.structured_content is not None} text={len(text)} chars"
                )
                if extensions:
                    OUT.mkdir(exist_ok=True)
                    card = uri.removeprefix("ui://statsplus/").removesuffix(".html")
                    (OUT / f"{card}.html").write_text(content.text)
                    (OUT / f"{card}.json").write_text(
                        json.dumps({"structured": call.structured_content, "text": text})
                    )
            targets_meta = tools["get_targets"].meta
            assert not targets_meta or "ui" not in targets_meta, "get_targets must carry no card"


asyncio.run(run(APPS))
asyncio.run(run(None))
print("smoke_stdio: ok")
