"""PROTOTYPE: captured payloads -> mock/targets.js, the slim data the card variants read.
Pure selection over backend values: the Target, its Slate game and fits (get_targets' structured
output), and its Backtest's per-game rows (the preview body the web app's record is drawn from)."""
import json, sys
from pathlib import Path

DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-04-10"
M = Path(__file__).parent / "mock"
raw = json.loads((M / f"raw-{DATE}.json").read_text())
tool = json.loads((M / f"tool-{DATE}.json").read_text())

out = []
for item, shown, bt in zip(raw["resolve"]["targets"], tool["targets"]["structured"]["targets"], raw["previews"]):
    t = item["target"]
    scoring = {p["name"]: p.get("season_scoring") for p in item.get("players") or []}
    g = item.get("game")
    out.append({
        "id": t["id"], "title": t["title"], "opponent": t["opponent"], "note": t.get("note"),
        "qualifiers": shown["qualifiers"], "conditions": shown["conditions"],
        "raw_conditions": t.get("conditions"),
        "columns": (t.get("stat_preferences") or {}).get("columns") or bt["stat_columns"],
        "graded_by": (t.get("stat_preferences") or {}).get("graded_by") or bt["stat_columns"][0],
        "game": g and {"away": g["away"]["tricode"], "home": g["home"]["tricode"], "game_id": g["game_id"],
                       "scheduled_at": g.get("scheduled_at"), "state": (g.get("status") or {}).get("state")},
        "context": shown["context"],
        "fits": [{**f, "season_scoring": scoring.get(f["name"])} for f in shown["fits"]],
        "backtest": {
            "season": bt["season"], "season_reason": bt.get("season_reason"), "proxy": bt["proxy"],
            "games_considered": bt.get("games_considered"), "today_count": (bt.get("today") or {}).get("count"),
            "players": [{"name": p["name"], "tricode": p["tricode"], "season_games": p["season_games"],
                         "season_totals": p.get("season_totals"), "season_averages": p.get("season_averages"),
                         "shares": p.get("shares"),
                         "games": [{"game_date": x["game_date"], "matchup": x.get("matchup"), "line": x.get("line"), "stats": x.get("stats")}
                                   for x in p["games"]]} for p in bt["players"]],
        },
    })
data = {"date": DATE, "targets": out, "limits": tool["targets"]["structured"]["limits"],
        "backtest_tool": tool["backtest"]}
(M / "targets.js").write_text("window.TARGETS = " + json.dumps(data) + ";")
print(len(out), "targets;", len(json.dumps(data)) // 1000, "KB")
