"""PROTOTYPE: call the real server (this checkout's src) over stdio against production and save
what a host receives for each card: the card HTML, structuredContent and the text.
Run: STATSPLUS_* env as in ~/.config/statsplus-mcp/statsplus-mcp-local.sh, then
     /Users/chrisfu/statsplus-mcp-wt/integration/.venv/bin/python prototype/card-fonts/capture.py"""
import asyncio, json, os, sys
from pathlib import Path
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APPS = {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}
CALLS = {
    "slate": ("get_slate", {"date": "2026-04-10"}),
    "matchup": ("get_matchup", {"game": "DET @ CHA", "player": "Cade Cunningham", "date": "2026-04-10"}),
    "game-logs": ("query_game_logs", {"player": "Cade Cunningham",
                                      "vs": [{"filter": "Play type: PnR ball handler", "ranks": [23, 30]}],
                                      "date": "2026-04-10"}),
}

async def main():
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    p = StdioServerParameters(command=sys.executable, args=["-m", "statsplus_mcp"], env=env)
    out = {}
    async with stdio_client(p) as (r, w), ClientSession(r, w, extensions=APPS) as s:
        await s.initialize()
        tools = {t.name: t for t in (await s.list_tools()).tools}
        for card, (name, args) in CALLS.items():
            html = (await s.read_resource(tools[name].meta["ui"]["resourceUri"])).contents[0].text
            call = await s.call_tool(name, args)
            assert not call.is_error, call.content[0].text
            out[card] = {"html": html, "structured": call.structured_content, "text": call.content[0].text,
                         "args": args, "tool": name}
            print(card, len(html), "B html", len(json.dumps(call.structured_content)), "B data")
    (HERE / "mock" / "cards.js").write_text("window.CARDS = " + json.dumps(out) + ";\n")

asyncio.run(main())
