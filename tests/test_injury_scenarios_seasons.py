"""get_injury_scenarios against a backend that reports every sample per season (crf04/statsplus#485,
crf04/statsplus-mcp#250), in the shape of crf04/statsplus-backend#769's docs/API_DOCUMENTATION.md.

The bodies are built here, not recorded: `scenario` makes one injured player's scenario, `okc_at_por` the
2026-11-10 OKC @ POR answer at production's scale (11 players listed Out, 106 flagged spots). The numbers are
invented; the pooled fields span both seasons, as the backend keeps them for one release.
"""

from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-11-10"
NOW, LAST = "2026-27", "2025-26"
POOLED = f"{LAST} to {NOW}"
SCORED = ("PTS", "REB", "AST", "PRA", "3PM")
DAL_OKC = {"game_id": "0022600051", "game_date": "2026-10-28", "matchup": "OKC @ DAL"}


def season(name, seed, *, line, flagged=False, insufficient=False):
    """One season's scored sample; `seed` varies the numbers."""

    without = 2 if insufficient else 3 + seed % 6
    entry = {
        "season": name,
        "baseline": {
            "avg": round(6.36 + seed * 0.37, 2),
            "games": 8 + seed % 40,
            "per36": round(13.56 + seed * 0.21, 2),
            "minutes": 409 + seed * 7,
        },
        "without": {"avg": round(8.61 + seed * 0.29, 2), "games": without},
        "off_floor": {"per36": round(16.83 + seed * 0.13, 2), "minutes": 241 + seed * 5},
        "line": None if line is None else {"beat": min(without, 1 + seed % 4), "of": without},
        "shift": None if insufficient else {"full_game": 0.3538, "on_off_per36": 0.2412},
        "flagged": flagged,
        "limits": ["insufficient"] if insufficient else [],
    }
    return entry


def scored_row(name, pid, market, seed, *, flagged, line=(6.5, "dabble"), flag_season=NOW):
    seasons = [
        season(NOW, seed, line=line, flagged=flagged and flag_season == NOW, insufficient=flag_season != NOW),
        season(
            LAST,
            seed + 3,
            line=line,
            flagged=flagged and flag_season == LAST,
            insufficient=flag_season == NOW,
        ),
    ]
    flag = next(s for s in seasons if s["season"] == flag_season)
    limits = list(flag["limits"]) + ([] if line else ["no_line"])
    row = {
        "player": name,
        "player_id": pid,
        "market": market,
        "kind": "scored",
        "baseline": {
            "avg": 7.12,
            "games": 58,
            "per36": 14.02,
            "minutes": 1700,
            "season_span": POOLED,
            "on_floor_season_span": POOLED,
        },
        "flagged": flagged,
        "limits": limits,
        "on_off_sources": ["statsplus"],
        "on_off_games_missing": [DAL_OKC],
        "without": {"avg": 9.4, "games": 11, "season_span": POOLED},
        "off_floor": {"per36": 17.3, "minutes": 900, "season_span": POOLED},
        "line": None if line is None else {"value": line[0], "source": line[1], "beat": 6, "of": 11},
        "seasons": seasons,
        "flag_season": flag_season,
    }
    if flag["shift"] is not None:
        row["shift"] = {**flag["shift"], "season_span": {"full_game": flag_season, "on_off": flag_season}}
    return row


def context_rows(name, pid, seed):
    def pooled_and(market, per_season):
        return {
            "player": name,
            "player_id": pid,
            "market": market,
            "kind": "context",
            "baseline": {"avg": 19.0, "games": 58, "per36": None, "minutes": 1700, "season_span": POOLED},
            "flagged": False,
            "limits": [],
            "seasons": per_season,
        }

    minutes = pooled_and(
        "MIN",
        [
            {
                "season": s,
                "baseline": {"avg": round(18.33 + seed + k, 2), "games": 8, "per36": None, "minutes": 409},
                "without": {"avg": round(25.27 + seed - k, 2), "games": 3},
                "off_floor": None,
                "limits": [],
            }
            for k, s in enumerate((NOW, LAST))
        ],
    )
    minutes["without"] = {"avg": 22.0, "games": 11, "season_span": POOLED}
    minutes["off_floor"] = None
    fga = pooled_and(
        "FGA",
        [
            {
                "season": s,
                "baseline": {"avg": round(5.41 + k, 2), "games": 8, "per36": 10.6, "minutes": 409},
                "without": {"avg": round(8.73 - k, 2), "games": 3},
                "off_floor": {"per36": 12.2, "minutes": 241},
                "limits": [],
            }
            for k, s in enumerate((NOW, LAST))
        ],
    )
    fga["without"] = {"avg": 7.0, "games": 11, "season_span": POOLED}
    fga["off_floor"] = {"per36": 12.0, "minutes": 900, "season_span": POOLED}
    usage = pooled_and(
        "USG",
        [
            {
                "season": s,
                "baseline": {"usage": round(17.17 + k, 2), "minutes": 409},
                "off_floor": {"usage": round(14.23 + k, 2), "minutes": 241},
                "limits": [],
            }
            for k, s in enumerate((NOW, LAST))
        ],
    )
    usage["baseline"] = {"usage": 17.5, "minutes": 1700, "season_span": POOLED}
    usage["off_floor"] = {"usage": 14.0, "minutes": 900, "season_span": POOLED}
    usage["on_off_sources"] = ["statsplus"]
    usage["on_off_games_missing"] = [DAL_OKC]
    return [minutes, fga, usage]


def side(games, played, starts, per_game, per_played):
    return {
        "games": games,
        "played": played,
        "starts": starts,
        "minutes": per_game,
        "minutes_per_game_played": per_played,
        "closed": 0,
    }


def rotation(seed):
    by_season = [
        {
            "season": NOW,
            "without": side(3, 3, seed % 3, 24.9, 24.9),
            "with": side(8, 7, 1, 14.6, 16.69),
            "minutes_change": 10.3,
            "insufficient": False,
            "missing_games": 1,
        },
        {
            "season": LAST,
            "without": side(9, 6, 2, 9.6, 14.4),
            "with": side(72, 70, 48, 13.3, 13.68),
            "minutes_change": -3.7,
            "insufficient": False,
            "missing_games": 0,
        },
    ]
    return {
        "without": side(12, 9, 2, 13.4, 17.87),
        "with": side(80, 77, 49, 13.4, 13.92),
        "minutes_change": 0.0,
        "insufficient": False,
        "seasons": POOLED,
        "missing_games": 1,
        "by_season": by_season,
    }


def scenario(player, pid, team, flagged, *, teammates=14, flag_season=NOW, missed=(3, 9)):
    """An Out player's scenario: `teammates` rotation teammates, the first `flagged` of their scored rows
    (teammate by teammate, two markets each) flagged."""

    rows = []
    names = [f"{team} Teammate {j:02d}" for j in range(teammates)]
    left = flagged
    for j, name in enumerate(names):
        pid_j = pid * 100 + j
        for k, market in enumerate(SCORED):
            flag = left > 0 and k < 2 + j % 2
            left -= flag
            line = None if market == "3PM" else (6.5 + k, "dabble")
            rows.append(
                scored_row(name, pid_j, market, j * 5 + k, flagged=flag, line=line, flag_season=flag_season)
            )
        rows += context_rows(name, pid_j, j)
        for row in rows[-8:]:
            row["rotation"] = rotation(j)
            row["pair_window"] = {"from": "2025-10-21", "excluded_games": 0}
    return {
        "injured": {
            "player": player,
            "player_id": pid,
            "team": team,
            "game_id": "0022600150",
            "status": "Out",
            "reason": "Injury/Illness - Left Knee; Soreness",
            "report_time": "2026-11-10T16:30:00-05:00",
            "seasons": [
                {"season": NOW, "missed": missed[0], "played": 11 - missed[0]},
                {"season": LAST, "missed": missed[1], "played": 82 - missed[1]},
            ],
        },
        "branches": [{"branch": "sits", "rows": rows}],
        "limits": [],
        "rotation_starts": {
            "starts": 61,
            "games": 80,
            "by_season": [
                {"season": NOW, "starts": 8, "games": 8},
                {"season": LAST, "starts": 53, "games": 72},
            ],
        },
        "replacement_starters": [
            {
                "name": names[j],
                "starts_without": 7 - j,
                "games_without": 11,
                "starts_with": 15,
                "games_with": 80,
                "by_season": [
                    {
                        "season": NOW,
                        "starts_without": 2,
                        "games_without": 3,
                        "starts_with": 1,
                        "games_with": 8,
                    },
                    {
                        "season": LAST,
                        "starts_without": 5 - j,
                        "games_without": 8,
                        "starts_with": 14,
                        "games_with": 72,
                    },
                ],
            }
            for j in range(min(7, teammates))
        ],
        "minutes_jumps": [{"name": f"{team} Bench {j}", "rotation": rotation(j)} for j in range(2)],
    }


# Production's 2026-11-10 OKC @ POR: each Out player and his flagged spots.
OKC_AT_POR = [
    ("Cason Wallace", "OKC", 11),
    ("Chet Holmgren", "OKC", 14),
    ("Jalen Williams", "OKC", 22),
    ("Jaylin Williams", "OKC", 8),
    ("Nikola Topic", "OKC", 16),
    ("Thomas Sorber", "OKC", 0),
    ("Ja Morant", "POR", 16),
    ("Jayson Kent", "POR", 4),
    ("John Tonje", "POR", 0),
    ("Shaedon Sharpe", "POR", 15),
    ("Vit Krejci", "POR", 0),
]


def slate_with(away, home):
    slate = load("slate-2026-04-10.json")
    template = slate["games"][0]
    slate["slate_date"] = DATE
    slate["games"] = [
        {
            **template,
            "game_id": "0022600150",
            "away_team": {**template["away_team"], "tricode": away},
            "home_team": {**template["home_team"], "tricode": home},
        }
    ]
    return slate


def served(body, slate=None) -> FixtureTransport:
    return FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(200, json=slate or slate_with("OKC", "POR")),
            "/injury_scenarios": lambda r: httpx.Response(200, json=deepcopy(body)),
        }
    )


def okc_at_por():
    scenarios = [
        scenario(player, 1000 + i, team, flagged, flag_season=NOW if i % 3 else LAST)
        for i, (player, team, flagged) in enumerate(OKC_AT_POR)
    ]
    return {"date": DATE, "g_league_skipped": 0, "scenarios": scenarios}


def text_of(result) -> str:
    return result.content[0].text


def lines_of(result) -> list[str]:
    return strip_opening(text_of(result)).splitlines()


# --- one game at production's scale ----------------------------------------------


async def test_okc_at_por_shows_every_players_flagged_spots_within_the_budget(call):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "OKC @ POR"}, via=served(okc_at_por()))

    text = text_of(result)
    assert len(text) + len(json.dumps(result.structured_content)) < 130_000
    assert lines_of(result)[0] == (
        "2026-11-10 Injury Scenarios for OKC @ POR: 11 players listed Questionable, Doubtful or Out, "
        "106 flagged spots."
    )
    assert "Left out" not in text
    assert "too large" not in text
    game = result.structured_content["games"][0]
    assert [
        (s["player"], sum(len(t["markets"]) for t in s["flagged_teammates"])) for s in game["scenarios"]
    ] == [(player, flagged) for player, _, flagged in OKC_AT_POR]
    assert missing_from_text(result.structured_content, text) == []


async def test_no_line_spans_two_seasons(call):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "OKC @ POR"}, via=served(okc_at_por()))

    assert POOLED not in text_of(result)
    assert POOLED not in json.dumps(result.structured_content)
