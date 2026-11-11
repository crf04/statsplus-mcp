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
    """A sits row. Its own `flagged`, `limits`, `shift` and samples are the pooled ones (crf04/statsplus-backend#769
    keeps them for one release) and disagree with the flag season's on purpose: the answer reads only the
    season entries."""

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
        "flagged": not flagged,
        "limits": ["on_off_seasons_differ"] + ([] if line else ["no_line"]),
        "on_off_sources": ["statsplus"],
        "on_off_games_missing": [DAL_OKC],
        "without": {"avg": 9.4, "games": 11, "season_span": POOLED},
        "off_floor": {"per36": 17.3, "minutes": 900, "season_span": POOLED},
        "line": None if line is None else {"value": line[0], "source": line[1], "beat": 6, "of": 11},
        "seasons": seasons,
        "flag_season": flag_season,
        "shift": {
            "full_game": 0.0101,
            "on_off_per36": 0.0202,
            "season_span": {"full_game": POOLED, "on_off": POOLED},
        },
    }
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
    assert "too large to show every player or flagged spot" not in text
    game = result.structured_content["games"][0]
    assert [
        (s["player"], sum(len(t["markets"]) for t in s["flagged_teammates"])) for s in game["scenarios"]
    ] == [(player, flagged) for player, _, flagged in OKC_AT_POR]
    assert missing_from_text(result.structured_content, text) == []


async def test_no_line_spans_two_seasons(call):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "OKC @ POR"}, via=served(okc_at_por()))

    assert POOLED not in text_of(result)
    assert POOLED not in json.dumps(result.structured_content)


# --- one scenario, read line by line ------------------------------------------------

WALLACE = "Cason Wallace (OKC, Out, report time 2026-11-10T16:30:00-05:00)"
TEAMMATE = (
    "OKC Teammate 00, with Cason Wallace (Out), 2 flagged markets: rotation 2026-27: starts 0 in 3 games without "
    "him (played 3, 24.9 min a game played) vs starts 1 in 8 games with him (played 7, 16.69 min a game played), "
    "1 game without him has no stored rotation; rotation 2025-26: starts 2 in 9 games without him (played 6, 14.4 "
    "min a game played) vs starts 48 in 72 games with him (played 70, 13.68 min a game played); context 2026-27 "
    "MIN 18.33 with him vs 25.27 without, FGA 5.41 with him vs 8.73 without, StatsPlus usage 17.17% on floor vs "
    "14.23% off floor; context 2025-26 MIN 19.33 with him vs 24.27 without, FGA 6.41 with him vs 7.73 without, "
    "StatsPlus usage 18.17% on floor vs 15.23% off floor; on/off from StatsPlus; 1 game is missing from its "
    "on/off split (no StatsPlus play-by-play): OKC @ DAL, 2026-10-28; games from 2026-02-10 only (45 other OKC "
    "games of his in these seasons came when the two were not teammates and are left out)."
)
PTS_LAST = (
    "- PTS, flagged on 2025-26: avg 9.48 in 6 games without him vs 7.47 in 11 games with him, +35%; per 36 17.22 "
    "in 256 off-floor minutes vs 14.19 in 430 on-floor minutes, +24%; beat 6.5 (dabble) in 4 of 6 games without "
    "him; 2026-27 as context: avg 8.61 in 2 games without him vs 6.36 in 8 games with him; per 36 16.83 in 241 "
    "off-floor minutes vs 13.56 in 409 on-floor minutes; beat it in 1 of 2 games without him; insufficient."
)


def wallace(*, missed=(2, 9), flag_season=LAST, g_league_skipped=0):
    """Cason Wallace's scenario with one teammate, flagged in PTS and REB on `flag_season`, whose games before
    2026-02-10 are outside the pair window."""

    entry = scenario("Cason Wallace", 1000, "OKC", 2, teammates=1, flag_season=flag_season, missed=missed)
    for row in entry["branches"][0]["rows"]:
        row["pair_window"] = {"from": "2026-02-10", "excluded_games": 45}
    entry["replacement_starters"] = []
    entry["minutes_jumps"] = []
    return {"date": DATE, "g_league_skipped": g_league_skipped, "scenarios": [entry]}


async def test_a_flag_names_its_season_and_the_other_season_follows_as_context(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served(wallace()))

    lines = lines_of(result)
    assert lines[1:5] == [
        "OKC @ POR, 2026-11-10: 2 flagged spots.",
        f"{WALLACE}: missed 2 and played 9 of OKC's games in 2026-27, missed 9 and played 73 in 2025-26; branch "
        "sits only; 1 rotation teammate; 5 scored rows: 2 flagged, 0 insufficient, 0 without complete on/off "
        "evidence, 3 not flagged; he starts 8 of his 8 games played in 2026-27, he starts 53 of his 72 games "
        "played in 2025-26.",
        TEAMMATE,
        PTS_LAST,
    ]
    assert (
        "Limit: Each sample is one season's. A spot is flagged on the Slate season when the teammate has at least "
        "3 games without him and 3 with him in it, otherwise on last season, and names that season; the other "
        "season's sample follows as context and is never flagged. A season under 3 games with him or 150 "
        "on-floor minutes has an insufficient baseline and is never flagged." in lines
    )
    assert result.structured_content["games"][0]["scenarios"][0]["flagged_teammates"] == [
        {
            "teammate": "OKC Teammate 00",
            "markets": [{"market": "PTS", "flag_season": LAST}, {"market": "REB", "flag_season": LAST}],
        }
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_pooled_row_fields_are_never_read(call):
    """The row's own `flagged`, `limits`, `shift` and samples are pooled (and the builder makes them disagree):
    the flags, tallies, limits and figures all come from the flag season's entry."""

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(wallace()))

    text = text_of(result)
    assert "+1%" not in text and "+2%" not in text
    assert " 1700 " not in text and "9.4 in 11 games" not in text
    assert "different seasons" not in text
    assert result.structured_content["flagged_spots"] == 2


async def test_teammate_facts_are_stated_once_for_all_his_markets(call):
    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served(wallace())))

    markets = [line for line in lines if line.startswith("- ")]
    assert [line.split(",")[0] for line in markets] == ["- PTS", "- REB", "- AST", "- PRA", "- 3PM"]
    assert not any(
        word in line for line in markets for word in ("rotation", "context MIN", "games from", "StatsPlus")
    )
    assert sum("games from 2026-02-10 only" in line for line in lines) == 1
    assert "OKC Teammate 00, markets not flagged." in lines


async def test_a_player_who_has_missed_none_this_season_says_so_first(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served(wallace(missed=(0, 9))))

    assert lines_of(result)[2].startswith(
        f"{WALLACE}: missed 0 and played 11 of OKC's games in 2026-27 (he has missed none this season, so every "
        "sample without him is from 2025-26), missed 9 and played 73 in 2025-26; branch sits only;"
    )


async def test_g_league_assignments_skipped_are_counted(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served(wallace(g_league_skipped=2)))

    assert (
        "Limit: 2 G League or two-way assignments on the report open no scenario; call again with `player=` to "
        "see one." in lines_of(result)
    )
    none_skipped = text_of(await call("get_injury_scenarios", {"date": DATE}, via=served(wallace())))
    assert "G League" not in none_skipped


async def test_an_insufficient_baseline_is_counted_insufficient_and_said(call):
    def thin(body):
        row = next(r for r in body["scenarios"][0]["branches"][0]["rows"] if r["market"] == "AST")
        flag = next(s for s in row["seasons"] if s["season"] == row["flag_season"])
        flag["limits"] = ["insufficient_baseline"]
        flag["shift"] = None
        return body

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(thin(wallace())))

    lines = lines_of(result)
    assert (
        "5 scored rows: 2 flagged, 1 insufficient, 0 without complete on/off evidence, 2 not flagged"
        in lines[2]
    )
    assert next(line for line in lines if line.startswith("- AST")).startswith(
        "- AST, not flagged on 2025-26: avg 10.06 in 8 games without him vs 8.21 in 13 games with him; per 36 "
        "17.48 in 266 off-floor minutes vs 14.61 in 444 on-floor minutes; beat 8.5 (dabble) in 2 of 8 games "
        "without him; insufficient baseline (under 3 games with him or under 150 on-floor minutes, so never "
        "flagged); 2026-27 as context:"
    )


# --- one teammate ---------------------------------------------------------------------


async def test_teammate_narrows_the_answer(call):
    body = wallace()
    morant = scenario("Ja Morant", 2000, "POR", 0, teammates=0)
    morant["replacement_starters"] = []
    morant["minutes_jumps"] = []
    body["scenarios"].append(morant)
    via = served(body)

    result = await call(
        "get_injury_scenarios", {"date": DATE, "game": "OKC @ POR", "teammate": "OKC Teammate 00"}, via=via
    )

    assert via.injury_scenarios_params() == [
        {"date": DATE, "game_id": "0022600150", "teammate": "OKC Teammate 00"}
    ]
    lines = lines_of(result)
    assert lines[0] == (
        "2026-11-10 Injury Scenarios for OKC @ POR for teammate OKC Teammate 00: 1 players listed Questionable, "
        "Doubtful or Out, 2 flagged spots."
    )
    assert not any("Ja Morant" in line for line in lines)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_teammate_on_no_listed_players_team_is_said_not_raised(call):
    error = {
        "error": {
            "code": "invalid_input",
            "message": "The injury scenarios teammate is not on a listed player's team.",
            "details": {"parameters": ["teammate"]},
        }
    }
    via = FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(200, json=slate_with("OKC", "POR")),
            "/injury_scenarios": lambda r: httpx.Response(400, json=error),
        }
    )

    result = await call("get_injury_scenarios", {"date": DATE, "teammate": "Alex Carusoo"}, via=via)

    assert not result.is_error
    assert lines_of(result) == [
        "2026-11-10 Injury Scenarios: no teammate Alex Carusoo.",
        'Limit: No player named "Alex Carusoo" is on the team of a player listed Questionable, Doubtful or Out on '
        "2026-11-10. `teammate` takes his full name; call again without it to see every teammate.",
    ]


async def test_description_states_the_season_rule_and_the_skip_rule(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_injury_scenarios")

    assert (
        "Every sample is one season's: a spot is flagged on this season when the teammate has at least 3 games "
        "without and 3 with the injured player in it, otherwise on last season, and the other season's sample "
        "follows as context" in tool.description
    )
    assert (
        "A G League or two-way assignment opens no scenario unless `player` names him; the answer counts those "
        "skipped." in tool.description
    )
    assert "teammate" in tool.input_schema["properties"]
