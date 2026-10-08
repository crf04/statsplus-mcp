"""PROTOTYPE: captured payloads -> the richer Slate data the card variants read (mock/slate.json).
Pure selection over backend values, using the server's own helpers."""
import json, sys
from pathlib import Path
from statsplus_mcp.tools.matchup_reading import driver_for, opponent_of, season_window, season_score
from statsplus_mcp.vocabulary import BASES, BASE_LABELS, slice_label, split_row_key, flip_matchup_rank
from statsplus_mcp.resolve import game_label

DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-04-10"
M = Path(__file__).parent / "mock"
raw = json.loads((M / f"raw-{DATE}.json").read_text())
tool = json.loads((M / f"tool-{DATE}.json").read_text())



def slices_for(player, opp, base, market="PTS"):
    """Every slice of his Diet in this Base, against the opponent's PTS row for that slice
    (driver_for's row rule, applied per slice)."""
    rows = [r for r in (opp.get("defense_sheet") or {}).get(base) or []
            if market in (r.get("markets") or []) and (r.get("season") or {}).get("rank") is not None
            and (r.get("season") or {}).get("percent_vs_league_average") is not None]
    out = []
    for f in (player.get("diet_shares") or {}).get(base) or []:
        se = f.get("season") or {}
        if se.get("share") is None:
            continue
        mine = [r for r in rows if split_row_key(r["key"])[0] == f["key"]]
        scored = [r for r in mine if split_row_key(r["key"])[1] != "POSS"] or mine
        row = max(scored, key=lambda r: abs(r["season"]["percent_vs_league_average"])) if scored else None
        out.append({"key": f["key"], "slice": slice_label(base, f["key"]), "share": se["share"],
                    "league_share": se.get("league_average_share"),
                    "opp_rank": flip_matchup_rank(row["season"]["rank"]) if row else None,
                    "opp_vs_league": row["season"]["percent_vs_league_average"] if row else None})
    return sorted(out, key=lambda x: -x["share"])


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
                             "driver": drv.as_dict(sheet_filters=True) if drv else None,
                             "slices": slices_for(p, opp, base) if opp else []}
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

# Full Matchups for the players the Matchup card variants show: every market, every Base, every slice.
FEATURED = [p["player"] for p in players if p["pts"]["value"] > 0][:8] + [
    "Tyrese Maxey", "Cade Cunningham", "LeBron James", "Anthony Edwards", "Kevin Durant", "Jalen Brunson", "Trae Young"]
full = {}
for game, mu in zip(raw["slate"]["games"], raw["matchups"]):
    for p in mu.get("players") or []:
        if p["name"] not in FEATURED or p["name"] in full:
            continue
        opp = opponent_of(mu, p.get("tricode"))
        markets = []
        for mk in ("PTS", "REB", "AST", "3PM", "PRA", "PR", "PA", "RA", "STL", "BLK"):
            win = season_window(p, mk)
            score = season_score(win)
            if not score:
                continue
            comps = {}
            for base, blabel in BASES:
                cell = (win.get("components") or {}).get(base)
                if not cell or cell.get("value") is None:
                    continue
                drv = driver_for(p, opp, base, mk) if opp else None
                comps[blabel] = {"value": float(cell["value"]), "thin": bool(cell.get("thin")),
                                 "driver": drv.as_dict(sheet_filters=True) if drv else None,
                                 "slices": slices_for(p, opp, base, mk) if base != "traditional" else []}
            markets.append({"market": mk, "score": score, "components": comps})
        mins = [m for m in (p.get("last_10_minutes") or []) if m is not None]
        full[p["name"]] = {"player": p["name"], "team": p["tricode"], "opp": opp["tricode"], "opp_name": opp.get("name"),
                           "game": game_label(game), "home": p["tricode"] == game["home_team"]["tricode"],
                           "season_ppg": p.get("season_scoring"), "last_10_minutes": p.get("last_10_minutes"),
                           "l10_minutes": round(sum(mins) / len(mins), 1) if mins else None, "markets": markets}
data["matchups"] = [full[n] for n in FEATURED if n in full]
(M / "slate.json").write_text(json.dumps(data))
(M / "slate.js").write_text("window.SLATE = " + json.dumps(data) + ";")
print(len(players), "scored players;", len(json.dumps(data)) // 1000, "KB")
