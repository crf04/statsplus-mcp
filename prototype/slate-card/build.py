"""PROTOTYPE: captured payloads -> the richer Slate data the card variants read (mock/slate.json).
Pure selection over backend values, using the server's own helpers."""
import json, sys
from pathlib import Path
from statsplus_mcp.tools.matchup_reading import driver_for, opponent_of, season_window, season_score
from statsplus_mcp.vocabulary import BASES, BASE_LABELS
from statsplus_mcp.resolve import game_label

DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-04-10"
M = Path(__file__).parent / "mock"
raw = json.loads((M / f"raw-{DATE}.json").read_text())
tool = json.loads((M / f"tool-{DATE}.json").read_text())

players = []
games = []
for game, mu in zip(raw["slate"]["games"], raw["matchups"]):
    label = game_label(game)
    games.append({"label": label, "away": game["away_team"]["tricode"], "home": game["home_team"]["tricode"],
                  "scheduled_at": game.get("scheduled_at"), "state": (game.get("status") or {}).get("state")})
    for p in mu.get("players") or []:
        opp = opponent_of(mu, p.get("tricode"))
        win = season_window(p, "PTS")
        score = season_score(win)
        if not score or score["thin"]:
            continue
        comps = {}
        for base, blabel in BASES:
            cell = (win.get("components") or {}).get(base)
            if not cell or cell.get("value") is None:
                continue
            drv = driver_for(p, opp, base, "PTS") if opp else None
            comps[blabel] = {"value": float(cell["value"]), "thin": bool(cell.get("thin")),
                             "driver": drv.as_dict(sheet_filters=True) if drv else None}
        markets = {}
        for mk in ("PTS", "REB", "AST", "3PM", "PRA"):
            s = season_score(season_window(p, mk))
            if s:
                markets[mk] = {"value": s["value"], "thin": s["thin"]}
        mins = [m for m in (p.get("last_10_minutes") or []) if m is not None]
        players.append({"player": p["name"], "team": p["tricode"], "opp": opp["tricode"] if opp else None,
                        "game": label, "home": p["tricode"] == game["home_team"]["tricode"],
                        "season_ppg": p.get("season_scoring"),
                        "l10_minutes": round(sum(mins) / len(mins), 1) if mins else None,
                        "pts": {"value": score["value"], "label": score["label"]},
                        "components": comps, "markets": markets})

players.sort(key=lambda x: -x["pts"]["value"])
data = {**{k: tool["structured"][k] for k in ("date", "game_count", "excluded_thin", "limits", "top")},
        "games": games, "players": players, "player_count": len(players),
        # The live answer's footer, verbatim (capture.py does not render it).
        "data_as_of": json.loads((M / "as-of.json").read_text())}
(M / "slate.json").write_text(json.dumps(data))
(M / "slate.js").write_text("window.SLATE = " + json.dumps(data) + ";")
print(len(players), "scored players;", len(json.dumps(data)) // 1000, "KB")
