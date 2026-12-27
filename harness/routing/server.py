"""A stdio MCP server for the routing eval: the wording in $WORDING over this checkout's real tools.

Read tools answer from the live API through $CACHE, so both wordings see the same answers. A tool that writes
is never run: it returns a fixed sentence. Each call is appended to $CALLS.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import Client

from statsplus_mcp.server import build_server

WORDING = json.loads(Path(os.environ["WORDING"]).read_text())
CACHE = Path(os.environ["CACHE"])
# get_changes reads, but moves the user's last check.
STUBS = {
    "save_target": "Saved the Target: https://courtai.app/targets/1",
    "save_filter_set": "Saved the Filter Set.",
    "update_target": "Updated the Target.",
    "delete_target": "Deleted the Target.",
    "publish_report": "Published: https://courtai.app/reports/r1",
    "watch_players": "Added. Your watchlist holds 1 of 100 players.",
    "unwatch_players": "Removed.",
    "get_changes": "Nothing changed since your last check at 6:02 PM ET.",
}


async def answer(client: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name in STUBS:
        return {"content": [{"type": "text", "text": STUBS[name]}]}
    key = hashlib.sha1(json.dumps([name, arguments], sort_keys=True).encode()).hexdigest()
    kept = CACHE / f"{key}.json"
    if kept.exists():
        return json.loads(kept.read_text())
    result = await client.call_tool(name, arguments)
    text = "\n".join(getattr(part, "text", "") for part in result.content)
    body = {"content": [{"type": "text", "text": text}], "isError": bool(result.is_error)}
    partial = kept.with_suffix(f".{os.getpid()}")
    partial.write_text(json.dumps(body))
    partial.replace(kept)
    return body


async def respond(client: Client, method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "CourtAI", "version": "1"},
            "instructions": WORDING["instructions"],
        }
    if method == "tools/list":
        listed = ("name", "description", "inputSchema", "annotations")
        return {"tools": [{key: tool[key] for key in listed if key in tool} for tool in WORDING["tools"]]}
    if method == "tools/call":
        name, arguments = params["name"], params.get("arguments") or {}
        body = await answer(client, name, arguments)
        with open(os.environ["CALLS"], "a") as calls:
            failed = body.get("isError", False)
            call = {"tool": name, "arguments": arguments, "failed": failed}
            if os.environ.get("RECORD_EVIDENCE") == "1":
                call["result"] = body["content"][0]["text"]
            calls.write(json.dumps(call) + "\n")
        return body
    return {}


async def main() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    out, sys.stdout = sys.stdout, sys.stderr  # only JSON-RPC goes to stdout
    async with Client(build_server()) as client:
        while line := await asyncio.to_thread(sys.stdin.readline):
            message = json.loads(line)
            if "id" not in message:
                continue
            result = await respond(client, message["method"], message.get("params") or {})
            print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), file=out, flush=True)


asyncio.run(main())
