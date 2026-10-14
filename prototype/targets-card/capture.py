"""PROTOTYPE: capture the owner's real Targets resolved on a Slate, plus each Target's Backtest
(raw preview body with per-game rows, and backtest_draft_target's structured output) into mock/."""
import asyncio, json, sys
from pathlib import Path
from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.auth_local import FirebaseTokenProvider
from statsplus_mcp.tools import targets, backtest

DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-04-10"
OUT = Path(__file__).parent / "mock"

async def main():
    api = StatsPlusAPI(Settings.from_env(), FirebaseTokenProvider.from_env())
    raw = await api.targets_resolve(DATE)
    tool = await targets.run(api, DATE)
    previews = []
    for item in raw.get("targets") or []:
        t = item["target"]
        draft = {"opponent": t["opponent"], "qualifiers": t["qualifiers"]}
        if t.get("conditions"): draft["conditions"] = t["conditions"]
        if t.get("stat_preferences"): draft["stat_preferences"] = t["stat_preferences"]
        previews.append(await api.target_preview(draft))
    # The same first Target through the real backtest tool, for its structured output.
    t0 = (raw.get("targets") or [{}])[0].get("target")
    bt = None
    if t0:
        Q = {"shot_zones": backtest.ShotZoneQualifier, "play_types": backtest.PlayTypeQualifier,
             "shot_types": backtest.ShotTypeQualifier, "assist_locations": backtest.AssistLocationQualifier}
        qs = [Q[q["base"]](**{k: q[k] for k in ("base", "slice_key", "comparator", "threshold")}) for q in t0["qualifiers"]]
        out = await backtest.run(api, opponent=t0["opponent"], qualifiers=qs)
        bt = {"structured": out.data, "lines": out.lines}
    await api.aclose()
    (OUT / f"raw-{DATE}.json").write_text(json.dumps({"resolve": raw, "previews": previews}))
    (OUT / f"tool-{DATE}.json").write_text(json.dumps({"targets": {"structured": tool.data, "lines": tool.lines}, "backtest": bt}, default=str))
    print(len(previews), "targets;", sum(t["status"] == "live" for t in tool.data["targets"]), "live")

asyncio.run(main())
