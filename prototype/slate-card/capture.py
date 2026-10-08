"""PROTOTYPE: capture a real Slate + every Matchup + get_slate's structured output into mock/."""
import asyncio, json, os, sys
from pathlib import Path
from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.auth_local import FirebaseTokenProvider
from statsplus_mcp.tools import slate

DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-04-10"
OUT = Path(__file__).parent / "mock"

async def main():
    api = StatsPlusAPI(Settings.from_env(), FirebaseTokenProvider.from_env())
    raw = await api.slate(DATE)
    games = raw.get("games") or []
    matchups = [await api.matchup(str(g["game_id"])) for g in games]
    out = await slate.run(api, DATE, sheet_filters=True)
    await api.aclose()
    (OUT / f"raw-{DATE}.json").write_text(json.dumps({"slate": raw, "matchups": matchups}))
    (OUT / f"tool-{DATE}.json").write_text(json.dumps({"structured": out.data, "lines": out.lines}, default=str))
    print(len(games), "games", len(json.dumps(matchups)) // 1000, "KB matchups")

asyncio.run(main())
