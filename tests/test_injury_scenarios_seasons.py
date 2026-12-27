"""get_injury_scenarios against a backend that reports every sample per season (crf04/statsplus#485,
crf04/statsplus-mcp#250), in the shape of crf04/statsplus-backend#769's docs/API_DOCUMENTATION.md.

The bodies are built here, not recorded: `scenario` makes one injured player's scenario, `okc_at_por` the
2026-11-10 OKC @ POR answer at production's scale (11 players listed Out, 106 flagged spots). The numbers are
invented; the pooled fields span both seasons, as the backend keeps them for one release.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy

import httpx
import pytest

from fixture_api import FixtureTransport, lines_of, load, size_of, text_of
from parity import missing_from_text
from statsplus_mcp.tools import injury_scenarios

pytestmark = pytest.mark.anyio

DATE = "2026-11-10"
ONE_GAME = {"date": DATE, "game": "OKC @ POR"}
# One named teammate keeps the figures of his rows that are not flagged.
ONE_TEAMMATE = {"date": DATE, "teammate": "OKC Teammate 00"}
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
            "/injury_scenarios": lambda r: httpx.Response(200, json=for_game(body, r)),
        }
    )


def for_game(body, request):
    """The scenarios of the game asked for, all of them when none is or it is not one of the body's."""

    game = request.url.params.get("game_id")
    its = [entry for entry in body["scenarios"] if entry["injured"].get("game_id") == game]
    return {**body, "scenarios": its or body["scenarios"]}


def okc_at_por():
    scenarios = [
        scenario(player, 1000 + i, team, flagged, flag_season=NOW if i % 3 else LAST)
        for i, (player, team, flagged) in enumerate(OKC_AT_POR)
    ]
    return {"date": DATE, "g_league_skipped": 0, "scenarios": scenarios}


# --- one game at production's scale ----------------------------------------------


async def test_okc_at_por_shows_every_players_flagged_spots_within_the_budget(call):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "OKC @ POR"}, via=served(okc_at_por()))

    text = text_of(result)
    assert size_of(result) < 130_000
    assert lines_of(result)[0] == (
        "2026-11-10 Injury Scenarios for OKC @ POR: 11 players listed Questionable, Doubtful or Out, "
        "106 flagged spots."
    )
    assert "Left out" not in text
    assert "too large to show every player or flagged spot" not in text
    # A game this size drops the figures of its rows that are not flagged, never their names.
    assert "Rows that are not flagged are named without figures; call again" in text
    assert "OKC Teammate 04: REB, AST, PRA, 3PM" in next(
        line for line in lines_of(result) if line.startswith("With Cason Wallace out, not flagged (")
    )
    game = result.structured_content["games"][0]
    assert [
        (s["player"], sum(len(t["markets"]) for t in s["flagged_teammates"])) for s in game["scenarios"]
    ] == [(player, flagged) for player, _, flagged in OKC_AT_POR]
    expected = flagged_samples(okc_at_por())
    shown = [line for line in lines_of(result) if ", flagged up on " in line]
    assert len(expected) == len(shown) == 106
    assert all(any(line.startswith(e) for line in shown) for e in expected)
    assert missing_from_text(result.structured_content, text) == []


async def test_a_game_with_more_players_than_fit_stays_within_the_budget(call):
    """40 listed players with 10 flagged spots each: whole players are kept while they fit, and the answer,
    the notices naming the players left out and the limits included, stays within the 130,000 budget."""

    body = {
        "date": DATE,
        "g_league_skipped": 0,
        "scenarios": [
            scenario(
                f"Listed Player {i:02d}",
                2000 + i,
                "OKC" if i % 2 else "POR",
                10,
                flag_season=NOW if i % 3 else LAST,
            )
            for i in range(40)
        ],
    }

    result = await call("get_injury_scenarios", {"date": DATE, "game": "OKC @ POR"}, via=served(body))

    text = text_of(result)
    assert size_of(result) <= 130_000
    game = result.structured_content["games"][0]
    shown = [s["player"] for s in game["scenarios"]]
    left = [p["player"] for p in game["left_out_players"]]
    assert shown + left == [f"Listed Player {i:02d}" for i in range(40)]
    assert left
    assert [line for line in lines_of(result) if line.startswith("Left out for size: ")] == [
        f"Left out for size: {player} (Out), 10 flagged spots; call get_injury_scenarios again with player= for "
        "him."
        for player in left
    ]
    assert missing_from_text(result.structured_content, text) == []


def flagged_samples(body):
    """Each flagged spot's line as far as its two shifts, from the fixture's flag-season entry, in the order
    the answer lists them. A fallback flag's Slate season always has 2 games without him in this fixture."""

    expected = []
    for entry in body["scenarios"]:
        for row in entry["branches"][0]["rows"]:
            if row["kind"] != "scored":
                continue
            flag = next(s for s in row["seasons"] if s["season"] == row["flag_season"])
            if not flag["flagged"]:
                continue
            wo, w, off = flag["without"], flag["baseline"], flag["off_floor"]
            because = "" if row["flag_season"] == NOW else f" because {NOW} has only 2 games without him"
            expected.append(
                f"- {row['market']}, flagged up on {row['flag_season']}{because}: avg {wo['avg']:g} in {wo['games']} "
                f"games without him vs {w['avg']:g} in {w['games']} games with him, +35%; per 36 "
                f"{off['per36']:g} in {off['minutes']} off-floor minutes vs {w['per36']:g} in {w['minutes']} "
                "on-floor minutes, +24%"
            )
    return expected


async def test_no_line_spans_two_seasons(call):
    result = await call("get_injury_scenarios", {"date": DATE, "game": "OKC @ POR"}, via=served(okc_at_por()))

    assert POOLED not in text_of(result)
    assert POOLED not in json.dumps(result.structured_content)


# --- a whole Slate ----------------------------------------------------------------


def whole_slate():
    """Two listed OKC players with one teammate each: Cason Wallace's 8 games without him this season against
    Chet Holmgren's 3, each flagged in PTS and REB, with Wallace's PTS down."""

    entries = [
        scenario("Chet Holmgren", 1001, "OKC", 2, teammates=1, flag_season=NOW),
        scenario("Cason Wallace", 1000, "OKC", 2, teammates=1, flag_season=NOW),
    ]
    for entry, games in zip(entries, (3, 8), strict=True):
        for row in entry["branches"][0]["rows"]:
            if row["kind"] == "scored":
                row["seasons"][0]["without"]["games"] = games
    pts = next(r for r in entries[1]["branches"][0]["rows"] if r["market"] == "PTS")
    pts["seasons"][0]["shift"] = {"full_game": -0.31, "on_off_per36": -0.22}
    return {"date": DATE, "g_league_skipped": 0, "scenarios": entries}


def spot_head(line):
    """A whole-Slate line's teammate and listed player, the way and season it was flagged, and its first market."""

    head, rest = line.removeprefix("- ").split(": ", 1)
    who, way = re.split(r", (?![^(]*\))", head)[:2]
    return who, way, rest.split(" ")[0]


async def test_a_whole_slate_lists_increases_then_declines_with_the_larger_sample_first(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served(whole_slate()))

    lines = lines_of(result)
    assert lines[1].startswith("Each spot line: ")
    assert lines[2] == (
        "OKC @ POR, 2026-11-10: 4 flagged spots (3 up, 1 down); report time 2026-11-10T16:30:00-05:00 for every "
        "player below."
    )
    assert lines[3] == "Every OKC spot below: on/off split missing OKC @ DAL, 2026-10-28."
    lines = lines[2:]
    assert [spot_head(line) for line in lines[2:6]] == [
        ("OKC Teammate 00 with Cason Wallace (OKC, Out)", "up on 2026-27", "REB"),
        ("OKC Teammate 00 with Chet Holmgren (OKC, Out)", "up on 2026-27", "PTS"),
        ("OKC Teammate 00 with Chet Holmgren (OKC, Out)", "up on 2026-27", "REB"),
        ("OKC Teammate 00 with Cason Wallace (OKC, Out)", "down on 2026-27", "PTS"),
    ]
    assert ", 8 vs " in lines[2] and "(+35%)" in lines[2]
    assert "-31%" in lines[5] and "-22%" in lines[5]
    # The other season, rotation and minutes jumps wait for the `game` answer, and the answer says so.
    assert not any("2025-26 as context" in line or line.startswith("Minutes jumps") for line in lines)
    assert (
        "Limit: A whole-Slate answer gives each flagged spot its flag season only; call again with `game=` for "
        "the other season, how many teammates were compared, their rotation, a Questionable or Doubtful player's "
        "plays branch, who started in his place, minutes jumps and which rows are not flagged." in lines
    )
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_one_games_teammate_leads_with_his_increases(call):
    lines = lines_of(await call("get_injury_scenarios", ONE_GAME, via=served(whole_slate())))

    assert [line.split(" on 2026-27")[0] for line in lines if ", flagged " in line and line[0] == "-"] == [
        "- PTS, flagged up",
        "- REB, flagged up",
        "- REB, flagged up",
        "- PTS, flagged down",
    ]


async def test_a_whole_slate_line_keeps_what_its_samples_leave_out(call):
    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served(wallace())))

    spots = [line for line in lines if line.startswith("- ")]
    assert len(spots) == 2
    assert "Every OKC spot below: on/off split missing OKC @ DAL, 2026-10-28." in lines
    for line in spots:
        assert line.endswith("; since 2026-02-10 (45 out).")
    assert lines[1].endswith(
        " 'since 2026-02-10 (45 out)' means only games from that date count, and 45 other games of his for the "
        "team, when the two were not teammates, are left out."
    )


async def test_one_game_lists_the_teammate_with_the_larger_sample_first(call):
    entry = scenario("Cason Wallace", 1000, "OKC", 4, teammates=2, flag_season=NOW)
    for row in entry["branches"][0]["rows"]:
        if row["kind"] == "scored":
            row["seasons"][0]["without"]["games"] = 9 if row["player"] == "OKC Teammate 01" else 4
    body = {"date": DATE, "g_league_skipped": 0, "scenarios": [entry]}

    result = await call("get_injury_scenarios", ONE_GAME, via=served(body))

    listed = result.structured_content["games"][0]["scenarios"][0]["flagged_teammates"]
    assert [t["teammate"] for t in listed] == ["OKC Teammate 01", "OKC Teammate 00"]


async def test_a_whole_slate_shows_the_spots_of_every_game(call):
    slate = slate_with("OKC", "POR")
    other = {**deepcopy(slate["games"][0]), "game_id": "0022600151"}
    other["away_team"]["tricode"], other["home_team"]["tricode"] = "BOS", "NYK"
    slate["games"].append(other)
    second = scenario("Jayson Tatum", 3000, "BOS", 2, teammates=1, flag_season=NOW)
    second["injured"]["game_id"] = "0022600151"
    body = whole_slate()
    body["scenarios"].append(second)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    assert [(g["game"], g["flagged_spots"]) for g in result.structured_content["games"]] == [
        ("OKC @ POR", 4),
        ("BOS @ NYK", 2),
    ]
    assert sum("Jayson Tatum (BOS, Out), " in line for line in lines_of(result) if line[0] == "-") == 2


async def test_a_whole_slate_shows_every_flagged_spot_its_games_do(call):
    body = okc_at_por()
    slate = await call("get_injury_scenarios", {"date": DATE}, via=served(body))
    game = await call("get_injury_scenarios", ONE_GAME, via=served(body))

    one_line = {
        (s["injured"], s["teammate"], s["market"], s["flag_season"])
        for s in slate.structured_content["games"][0]["spots"]
    }
    detailed = {
        (sc["player"], t["teammate"], m["market"], m["flag_season"])
        for sc in game.structured_content["games"][0]["scenarios"]
        for t in sc["flagged_teammates"]
        for m in t["markets"]
    }
    assert len(one_line) == 106
    assert one_line == detailed
    assert sum(line.startswith("- ") for line in lines_of(slate)) == 106


def one_sample(entry):
    """The scenario with every scored season's games and minutes the same in all of a teammate's markets, as the
    backend sends them."""

    for row in entry["branches"][0]["rows"]:
        if row["kind"] == "scored":
            for season_ in row["seasons"]:
                season_["without"]["games"], season_["baseline"]["games"] = 8, 20
                season_["off_floor"]["minutes"], season_["baseline"]["minutes"] = 400, 300
    return entry


def spot_lines(result):
    return [line for line in lines_of(result) if line.startswith("- ")]


async def test_a_whole_slate_puts_markets_with_one_sample_on_one_line(call):
    """PTS and REB rose on the same games and minutes, so they share a line; AST fell, so it has its own."""

    entry = one_sample(scenario("Cason Wallace", 1000, "OKC", 3, teammates=1, flag_season=NOW))
    markets = {r["market"]: r["seasons"][0] for r in entry["branches"][0]["rows"] if r["kind"] == "scored"}
    for market, avg, base in (("PTS", 20.5, 15.25), ("REB", 6.0, 4.5), ("AST", 2.0, 4.0)):
        markets[market]["without"]["avg"], markets[market]["baseline"]["avg"] = avg, base
        markets[market]["off_floor"]["per36"], markets[market]["baseline"]["per36"] = avg + 1, base + 1
        markets[market]["shift"] = {"full_game": 0.34, "on_off_per36": 0.32}
        markets[market]["line"] = {"beat": 5, "of": 8}
    markets["AST"]["flagged"] = True
    markets["AST"]["shift"] = {"full_game": -0.5, "on_off_per36": -0.4}
    markets["REB"]["line"] = None

    result = await call(
        "get_injury_scenarios",
        {"date": DATE},
        via=served({"date": DATE, "g_league_skipped": 0, "scenarios": [entry]}),
    )

    who = "- OKC Teammate 00 with Cason Wallace (OKC, Out), "
    tail = "."
    assert spot_lines(result) == [
        who + "up on 2026-27, 8 vs 20 games, 400 vs 300 min: "
        "PTS avg 20.5 vs 15.25 (+34%), per 36 21.5 vs 16.25 (+32%), beat 6.5 (dabble) in 5 of 8; "
        "REB avg 6 vs 4.5 (+34%), per 36 7 vs 5.5 (+32%), no line today" + tail,
        who + "down on 2026-27, 8 vs 20 games, 400 vs 300 min: "
        "AST avg 2 vs 4 (-50%), per 36 3 vs 5 (-40%), beat 8.5 (dabble) in 5 of 8" + tail,
    ]
    assert (
        "Limit: 'no line today' means CourtAI has no line for this market today (it does not carry every book)."
        in lines_of(result)
    )


async def test_teammates_and_absences_with_the_same_sample_keep_their_own_lines(call):
    entries = [
        one_sample(scenario(name, pid, "OKC", 4, teammates=2, flag_season=NOW))
        for name, pid in (("Cason Wallace", 1000), ("Chet Holmgren", 1001))
    ]

    result = await call(
        "get_injury_scenarios",
        {"date": DATE},
        via=served({"date": DATE, "g_league_skipped": 0, "scenarios": entries}),
    )

    whos = [spot_head(line)[0] for line in spot_lines(result)]
    assert len(whos) == len(set(whos))
    assert {(s["teammate"], s["injured"]) for s in result.structured_content["games"][0]["spots"]} == {
        tuple(who.removesuffix(" (OKC, Out)").split(" with ")) for who in whos
    }


async def test_players_with_different_report_times_each_keep_their_own(call):
    body = whole_slate()
    body["scenarios"][1]["injured"]["report_time"] = "2026-11-10T17:45:00-05:00"

    text = text_of(await call("get_injury_scenarios", {"date": DATE}, via=served(body)))

    assert "for every player below" not in text
    assert "Chet Holmgren (OKC, Out, report time 2026-11-10T16:30:00-05:00)" in text
    assert "Cason Wallace (OKC, Out, report time 2026-11-10T17:45:00-05:00)" in text


async def test_a_limit_only_one_player_has_stays_with_him(call):
    body = whole_slate()
    body["scenarios"][0]["limits"] = ["stale_report"]

    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served(body)))

    stale = [line.split(" (")[0] for line in lines if "report is stale" in line]
    assert stale == ["Chet Holmgren"]

    body["scenarios"][1]["limits"] = ["stale_report"]
    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served(body)))
    assert [line.split(",")[0] for line in lines if "report is stale" in line] == ["OKC @ POR"]


def full_night(games, players_a_game=4):
    """A Slate of `games` with four listed players each and four flagged spots a player, two up and two down."""

    slate = slate_with("OKC", "POR")
    template = slate["games"][0]
    slate["games"], entries = [], []
    for g in range(games):
        listed = {**deepcopy(template), "game_id": f"00226009{g:02d}"}
        listed["away_team"]["tricode"], listed["home_team"]["tricode"] = f"A{g:02d}", f"H{g:02d}"
        slate["games"].append(listed)
        for n in range(players_a_game):
            entry = one_sample(
                scenario(
                    f"Listed Player {g:02d}-{n}",
                    5000 + 10 * g + n,
                    f"A{g:02d}",
                    4,
                    teammates=8,
                    flag_season=NOW,
                )
            )
            entry["injured"]["game_id"] = listed["game_id"]
            flagged = [
                r
                for r in entry["branches"][0]["rows"]
                if r["kind"] == "scored" and r["seasons"][0]["flagged"]
            ]
            for row in flagged[2:]:
                row["seasons"][0]["shift"] = {"full_game": -0.31, "on_off_per36": -0.22}
            entries.append(entry)
    return {"date": DATE, "g_league_skipped": 0, "scenarios": entries}, slate


# Claude Code showed 50,000 characters of these lines and saved 55,000 to a file (crf04/statsplus#628).
CLAUDE_CODE_SHOWS = 50_000


@pytest.mark.parametrize("games", [8, 15])
async def test_a_whole_slate_is_short_enough_to_read_and_keeps_every_spot(call, games):
    body, slate = full_night(games)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    data = result.structured_content
    assert len(text_of(result)) < CLAUDE_CODE_SHOWS
    assert "omitted" not in data
    assert (data["players"], data["flagged_spots"]) == (4 * games, 16 * games)
    assert sum(len(g["spots"]) for g in data["games"]) == 16 * games
    assert missing_from_text(data, text_of(result)) == []


async def test_declines_lose_their_averages_before_increases_do_and_no_spot_is_dropped(call, monkeypatch):
    body, slate = full_night(3)

    async def at(limit):
        monkeypatch.setattr(injury_scenarios, "INLINE", limit)
        result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))
        full = {
            way: {" avg " in line for line in spot_lines(result) if f", {way} on " in line}
            for way in ("up", "down")
        }
        note = [line for line in lines_of(result) if "too many flagged spots" in line]
        return result, full, note

    whole, full, note = await at(1_000_000)
    assert (full, note) == ({"up": {True}, "down": {True}}, [])

    size = len(text_of(whole))
    fewer, full, note = await at(size - 1_000)
    assert full == {"up": {True}, "down": {False}}
    assert note == [
        "Limit: This Slate has too many flagged spots to show every figure, so its declines give only the two "
        "shifts; call again with `game=` for the averages and the record against today's line."
    ]

    short, full, note = await at(len(text_of(fewer)) - 1_000)
    assert full == {"up": {False}, "down": {False}}
    assert "so its flagged spots give only the two shifts; call" in note[0]
    assert "PTS +35% / +24%" in text_of(short)

    spots = [[g["spots"] for g in r.structured_content["games"]] for r in (whole, fewer, short)]
    assert spots[0] == spots[1] == spots[2]
    assert [", 8 vs 20 games, 400 vs 300 min: " in line for line in spot_lines(short)] == [True] * len(
        spot_lines(whole)
    )


async def test_a_teammates_increases_and_declines_share_a_line(call, monkeypatch):
    entry = one_sample(scenario("Cason Wallace", 1000, "OKC", 2, teammates=1, flag_season=NOW))
    pts = next(r for r in entry["branches"][0]["rows"] if r["market"] == "PTS")
    pts["seasons"][0]["shift"] = {"full_game": -0.31, "on_off_per36": -0.22}
    body = {"date": DATE, "g_league_skipped": 0, "scenarios": [entry]}
    monkeypatch.setattr(injury_scenarios, "INLINE", 1)
    steps = {step: words for step, words in injury_scenarios.SHORT_WORDS.items() if "by_player" not in step}
    monkeypatch.setattr(injury_scenarios, "SHORT_WORDS", steps)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body))

    assert spot_lines(result) == [
        "- OKC Teammate 00 with Cason Wallace (OKC, Out), up and down on 2026-27, 8 vs 20 games, 400 vs 300 min: "
        "REB +35% / +24%; PTS -31% / -22%; on/off split missing OKC @ DAL, 2026-10-28."
    ]
    assert "a teammate's increases and declines on one line; call again with `game=`" in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_at_its_shortest_each_players_spots_follow_him_and_players_without_one_share_a_line(
    call, monkeypatch
):
    both = one_sample(scenario("Cason Wallace", 1000, "OKC", 2, teammates=1, flag_season=NOW))
    pts = next(r for r in both["branches"][0]["rows"] if r["market"] == "PTS")
    pts["seasons"][0]["shift"] = {"full_game": -0.31, "on_off_per36": -0.22}
    down = one_sample(scenario("Isaiah Joe", 2000, "OKC", 1, teammates=1, flag_season=NOW))
    down["branches"][0]["rows"][0]["seasons"][0]["shift"] = {"full_game": -0.31, "on_off_per36": -0.22}
    quiet = [
        scenario(name, pid, "OKC", 0, teammates=1, missed=missed)
        for name, pid, missed in (("Alex Caruso", 3000, (4, 9)), ("Jalen Williams", 4000, (5, 9)))
    ]
    stale = scenario("Luguentz Dort", 5000, "OKC", 0, teammates=1)
    stale["limits"] = ["stale_report"]
    body = {"date": DATE, "g_league_skipped": 0, "scenarios": [*quiet, down, both, stale]}
    monkeypatch.setattr(injury_scenarios, "INLINE", 1)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body))

    lines = lines_of(result)
    start = next(i for i, line in enumerate(lines) if line.startswith("OKC @ POR"))
    assert lines[start + 1 : start + 8] == [
        "Every OKC spot below: on/off split missing OKC @ DAL, 2026-10-28.",
        "Isaiah Joe (OKC, Out): missed 3, played 8 in 2026-27.",
        "- OKC Teammate 00, 2026-27, 8 vs 20 games, 400 vs 300 min: PTS -31% / -22%.",
        "Cason Wallace (OKC, Out): missed 3, played 8 in 2026-27.",
        "- OKC Teammate 00, 2026-27, 8 vs 20 games, 400 vs 300 min: REB +35% / +24%; PTS -31% / -22%.",
        "Luguentz Dort (OKC, Out): missed 3, played 8 in 2026-27; "
        "the injury report is stale (not refreshed for over 45 minutes before "
        "tip-off); say its report time with his status.",
        "No flagged spots, OKC, 2026-27: Alex Caruso (Out, missed 4, played 7); "
        "Jalen Williams (Out, missed 5, played 6).",
    ]
    named = {sc["player"]: sc.get("spots") for sc in result.structured_content["games"][0]["scenarios"]}
    assert named == {
        "Isaiah Joe": [{"teammate": "OKC Teammate 00", "markets": ["PTS"], "flag_season": NOW}],
        "Cason Wallace": [{"teammate": "OKC Teammate 00", "markets": ["REB", "PTS"], "flag_season": NOW}],
        "Luguentz Dort": [],
        "Alex Caruso": None,
        "Jalen Williams": None,
    }
    assert (
        "under the listed player, and the other rows and a listed player's games in a season none of his spots "
        "is flagged on are left out; call again with `game=`"
    ) in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_player_flagged_on_last_season_keeps_that_seasons_games(call, monkeypatch):
    entry = scenario("Cason Wallace", 1000, "OKC", 1, teammates=1, flag_season=LAST)
    monkeypatch.setattr(injury_scenarios, "INLINE", 1)

    result = await call(
        "get_injury_scenarios",
        {"date": DATE},
        via=served({"date": DATE, "g_league_skipped": 0, "scenarios": [entry]}),
    )

    assert (
        "Cason Wallace (OKC, Out): missed 3, played 8 in 2026-27; missed 9, played 73 in 2025-26."
        in lines_of(result)
    )
    listed = result.structured_content["games"][0]["scenarios"][0]
    assert [(e["season"], e["missed"], e["played"]) for e in listed["seasons"]] == [
        (NOW, 3, 8),
        (LAST, 9, 73),
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_player_sent_without_seasons_keeps_his_figures_at_the_shortest(call, monkeypatch):
    old = load("injury-scenarios-rotation-2026-04-10.json")["scenarios"]
    body, slate = full_night(1, 1)
    for entry in old:
        entry["injured"]["game_id"] = body["scenarios"][0]["injured"]["game_id"]
    body["scenarios"] += old
    monkeypatch.setattr(injury_scenarios, "INLINE", 1)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    assert any(
        line.startswith("- A00 Teammate 00 with Listed Player 00-0 (A00, Out), up on 2026-27")
        for line in spot_lines(result)
    )
    for spot in ("Isaiah Stewart REB", "Tobias Harris PTS", "Tobias Harris PRA", "Ausar Thompson REB"):
        assert any(line.startswith(f"{spot}, ") and ": avg " in line for line in lines_of(result)), spot
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize("spread", [False, True])
async def test_a_night_of_fifteen_full_games_keeps_every_game_and_is_short_enough(call, spread):
    """135 players and 607 spots: every team as busy as on the evening of 2026-12-27 (12 games, 101 players, 451
    spots), with a little over two spots a line as there, or (`spread`) five lines each for 50 of the players."""

    body, slate = full_night(15, 9)
    spots, extra = 0, 67
    for n, entry in enumerate(body["scenarios"]):
        for row in entry["branches"][0]["rows"]:
            sample = row["seasons"][0]
            if row["kind"] != "scored":
                continue
            if spread and n < 50:
                sample["flagged"] = row["market"] == "PTS" and row["player"][-1] in "01234"
                extra -= sample["flagged"] and row["player"][-1] == "4"
            elif extra > 0 and row["player"].endswith("00") and row["market"] == "AST":
                sample["flagged"] = True
                extra -= 1
            if sample["flagged"]:
                spots += 1
                up = row["market"] == "PTS"
                sample["shift"] = {"full_game": 0.35 if up else -0.31, "on_off_per36": 0.24 if up else -0.22}
    assert spots == 607

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    data = result.structured_content
    assert len(text_of(result)) < CLAUDE_CODE_SHOWS
    assert len(spot_lines(result)) == (420 if spread else 270)
    assert "omitted" not in data
    assert (len(data["games"]), data["players"], data["flagged_spots"]) == (15, 135, 607)
    spots = [spot for g in data["games"] for sc in g["scenarios"] for spot in sc["spots"]]
    assert sum(len(spot["markets"]) for spot in spots) == 607
    assert missing_from_text(data, text_of(result)) == []


async def test_a_full_night_whose_markets_rarely_share_a_line_is_still_short_enough(call):
    """65 players and 296 spots, as on 2026-12-27, with every teammate's REB down and his PTS up, every on/off
    split stale and missing a game: nothing shares a line until the shortest form."""

    body, slate = full_night(11, 6)
    body["scenarios"].pop()
    spots = 0
    for n, entry in enumerate(body["scenarios"]):
        scored = [r for r in entry["branches"][0]["rows"] if r["kind"] == "scored"]
        if n < 36:
            next(r for r in scored if r["player"].endswith("02") and r["market"] == "PTS")["seasons"][0][
                "flagged"
            ] = True
        for row in scored:
            sample = row["seasons"][0]
            if sample["flagged"]:
                spots += 1
                sample["limits"] = ["on_off_stale"]
                up = row["market"] == "PTS"
                sample["shift"] = {"full_game": 0.35 if up else -0.31, "on_off_per36": 0.24 if up else -0.22}
    assert spots == 296

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    data = result.structured_content
    assert len(text_of(result)) < CLAUDE_CODE_SHOWS
    assert (data["players"], data["flagged_spots"], sum(len(g["spots"]) for g in data["games"])) == (
        65,
        296,
        296,
    )
    assert missing_from_text(data, text_of(result)) == []


async def test_seven_games_of_separate_teammates_with_pair_windows_are_still_short_enough(call):
    """30 players and 296 spots, one flagged market a teammate so no line is shared, half of them with games
    left out from before the two were teammates."""

    body, slate = full_night(7, 5)
    del body["scenarios"][::7]
    left, windows = 296, 150
    for n, entry in enumerate(body["scenarios"]):
        rows = scenario(f"P{n}", 9000 + n, entry["injured"]["team"], 0, teammates=10, flag_season=NOW)[
            "branches"
        ][0]["rows"]
        entry["branches"][0]["rows"] = rows
        for row in rows:
            if row["kind"] == "scored" and row["market"] == "PTS" and left:
                left -= 1
                row["flagged"] = row["seasons"][0]["flagged"] = True
                row["seasons"][0]["shift"] = {"full_game": 0.35, "on_off_per36": 0.24}
                if windows:
                    windows -= 1
                    row["pair_window"] = {"from": "2026-02-10", "excluded_games": 45}
    assert (left, windows) == (0, 0)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    data = result.structured_content
    assert len(text_of(result)) < CLAUDE_CODE_SHOWS
    spots = [spot for g in data["games"] for sc in g["scenarios"] for spot in sc["spots"]]
    assert (len(data["games"]), data["players"], len(spots)) == (7, 30, 296)
    assert all(spot["markets"] == ["PTS"] for spot in spots)
    assert missing_from_text(data, text_of(result)) == []
    assert sum("; since 2026-02-10 (45 out)" in line for line in spot_lines(result)) == 150


async def test_a_note_every_spot_of_a_team_carries_is_said_once_for_the_team(call):
    """OKC's on/off splits all miss one game; only one of the two teammates' is stale."""

    entry = one_sample(scenario("Cason Wallace", 1000, "OKC", 4, teammates=2, flag_season=NOW))
    for row in entry["branches"][0]["rows"]:
        if row["kind"] == "scored" and row["player"] == "OKC Teammate 00":
            row["seasons"][0]["limits"] = ["on_off_stale"]

    result = await call(
        "get_injury_scenarios",
        {"date": DATE},
        via=served({"date": DATE, "g_league_skipped": 0, "scenarios": [entry]}),
    )

    assert lines_of(result).count("Every OKC spot below: on/off split missing OKC @ DAL, 2026-10-28.") == 1
    assert not any("on/off split missing" in line for line in spot_lines(result))
    assert [
        (line.split(" with ")[0], line.count("the on/off split is a stale cached copy"))
        for line in spot_lines(result)
    ] == [("- OKC Teammate 00", 1), ("- OKC Teammate 01", 0)]


async def test_markets_with_different_on_floor_minutes_do_not_share_a_line(call):
    entry = one_sample(scenario("Cason Wallace", 1000, "OKC", 2, teammates=1, flag_season=NOW))
    reb = next(r for r in entry["branches"][0]["rows"] if r["market"] == "REB")
    reb["seasons"][0]["baseline"]["minutes"] = 301

    result = await call(
        "get_injury_scenarios",
        {"date": DATE},
        via=served({"date": DATE, "g_league_skipped": 0, "scenarios": [entry]}),
    )

    assert [
        line.split(" min: ")[0].split(", ")[-1] + " " + spot_head(line)[2] for line in spot_lines(result)
    ] == [
        "400 vs 300 PTS",
        "400 vs 301 REB",
    ]


async def test_figures_give_way_before_a_player_of_one_game_is_left_out(call, monkeypatch):
    body, slate = full_night(1)
    monkeypatch.setattr(injury_scenarios, "INLINE", 1)
    least = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))
    monkeypatch.setattr(injury_scenarios, "INLINE", 44_000)
    monkeypatch.setattr(injury_scenarios, "BUDGET", size_of(least) + 200)

    data = (await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))).structured_content

    assert (data["games"][0]["flagged_spots"], len(data["games"][0]["scenarios"])) == (16, 4)


async def test_figures_give_way_before_a_game_is_left_out(call, monkeypatch):
    """Text and structured data together over the result cap: the short lines come before leaving a game out,
    also when the text of the games that fit is short enough."""

    body, slate = full_night(3)
    monkeypatch.setattr(injury_scenarios, "INLINE", 1)
    least = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))
    monkeypatch.setattr(injury_scenarios, "INLINE", 44_000)
    monkeypatch.setattr(injury_scenarios, "BUDGET", size_of(least) + 200)

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(body, slate))

    assert "omitted" not in result.structured_content
    assert len(result.structured_content["games"]) == 3
    assert "too many flagged spots" in text_of(result)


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
    "- PTS, flagged up on 2025-26 because 2026-27 has only 2 games without him: avg 9.48 in 6 games without him vs 7.47 in 11 games with him, +35%; per 36 17.22 "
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
    result = await call("get_injury_scenarios", ONE_GAME, via=served(wallace()))

    lines = lines_of(result)
    assert lines[1:5] == [
        "OKC @ POR, 2026-11-10: 2 flagged spots (2 up, 0 down).",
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

    result = await call("get_injury_scenarios", ONE_GAME, via=served(wallace()))

    text = text_of(result)
    assert "+1%" not in text and "+2%" not in text
    assert " 1700 " not in text and "9.4 in 11 games" not in text
    assert "different seasons" not in text
    assert result.structured_content["flagged_spots"] == 2


async def test_teammate_facts_are_stated_once_for_all_his_markets(call):
    lines = lines_of(await call("get_injury_scenarios", ONE_TEAMMATE, via=served(wallace())))

    markets = [line for line in lines if line.startswith("- ")]
    assert [line.split(",")[0] for line in markets] == ["- PTS", "- REB", "- AST", "- PRA", "- 3PM"]
    assert not any(
        word in line for line in markets for word in ("rotation", "context MIN", "games from", "StatsPlus")
    )
    assert sum("games from 2026-02-10 only" in line for line in lines) == 1
    assert "OKC Teammate 00, markets not flagged." in lines


async def test_a_player_who_has_missed_none_this_season_says_so_first(call):
    result = await call("get_injury_scenarios", ONE_GAME, via=served(wallace(missed=(0, 9))))

    assert lines_of(result)[2].startswith(
        f"{WALLACE}: missed 0 and played 11 of OKC's games in 2026-27 (he has missed none this season, so every "
        "sample without him is from 2025-26), missed 9 and played 73 in 2025-26; branch sits only;"
    )


async def test_g_league_assignments_skipped_are_counted(call):
    result = await call("get_injury_scenarios", ONE_GAME, via=served(wallace(g_league_skipped=2)))

    assert (
        "Limit: 2 G League or two-way assignments on the report open no scenario; call again with `player=` to "
        "see one." in lines_of(result)
    )
    none_skipped = text_of(await call("get_injury_scenarios", ONE_GAME, via=served(wallace())))
    assert "G League" not in none_skipped


async def test_an_insufficient_baseline_is_counted_insufficient_and_said(call):
    def thin(body):
        row = next(r for r in body["scenarios"][0]["branches"][0]["rows"] if r["market"] == "AST")
        flag = next(s for s in row["seasons"] if s["season"] == row["flag_season"])
        flag["limits"] = ["insufficient_baseline"]
        flag["shift"] = None
        return body

    result = await call("get_injury_scenarios", ONE_TEAMMATE, via=served(thin(wallace())))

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


@pytest.mark.parametrize(
    ("without", "with_him", "short"),
    [
        (8, 2, "only 2 games with him"),
        (2, 8, "only 2 games without him"),
        (1, 2, "only 1 game without him and 2 with him"),
    ],
)
async def test_a_fallback_flag_says_which_side_of_this_season_fell_short(call, without, with_him, short):
    body = wallace()
    for row in body["scenarios"][0]["branches"][0]["rows"]:
        if row["kind"] == "scored":
            now = row["seasons"][0]
            now["without"]["games"], now["baseline"]["games"] = without, with_him

    lines = lines_of(await call("get_injury_scenarios", ONE_TEAMMATE, via=served(body)))

    assert next(line for line in lines if line.startswith("- PTS")).startswith(
        f"- PTS, flagged up on 2025-26 because 2026-27 has {short}: avg 9.48 in 6 games without him"
    )
    assert next(line for line in lines if line.startswith("- AST")).startswith(
        "- AST, not flagged on 2025-26: "
    )


async def test_this_seasons_flags_are_listed_before_last_seasons(call):
    body = wallace()
    current = scenario("unused", 999, "OKC", 2, teammates=1, flag_season=NOW)["branches"][0]["rows"]
    for row in current:
        row["player"] = "Current-season teammate"
    body["scenarios"][0]["branches"][0]["rows"] += current

    result = await call("get_injury_scenarios", ONE_GAME, via=served(body))

    assert [line.split(":")[0] for line in lines_of(result) if ", flagged up on " in line] == [
        "- PTS, flagged up on 2026-27",
        "- REB, flagged up on 2026-27",
        "- PTS, flagged up on 2025-26 because 2026-27 has only 2 games without him",
        "- REB, flagged up on 2025-26 because 2026-27 has only 2 games without him",
    ]
    assert [
        t["teammate"] for t in result.structured_content["games"][0]["scenarios"][0]["flagged_teammates"]
    ] == ["Current-season teammate", "OKC Teammate 00"]


def starts(now, last):
    """Wallace's body with his own starts per season set to `now` and `last` (starts, games), the pooled count
    their sum, and OKC Teammate 00 as the one replacement starter."""

    body = wallace()
    entry = body["scenarios"][0]
    entry["rotation_starts"] = {
        "starts": now[0] + last[0],
        "games": now[1] + last[1],
        "by_season": [
            {"season": NOW, "starts": now[0], "games": now[1]},
            {"season": LAST, "starts": last[0], "games": last[1]},
        ],
    }
    entry["replacement_starters"] = scenario("x", 1000, "OKC", 0, teammates=1)["replacement_starters"]
    return body


@pytest.mark.parametrize(
    ("now", "last", "shown"),
    [
        ((8, 8), (10, 72), "2026-27 started 2 of 3 games without him vs 1 of 8 games with him"),
        ((0, 8), (53, 72), "2025-26 started 5 of 8 games without him vs 14 of 72 games with him"),
    ],
)
async def test_started_in_his_place_is_claimed_only_for_a_season_he_was_a_regular_starter(
    call, now, last, shown
):
    lines = lines_of(await call("get_injury_scenarios", ONE_GAME, via=served(starts(now, last))))

    at = lines.index(
        "Started in his place, teammates who started more often without him, most starts without him first:"
    )
    assert lines[at + 1] == f"- OKC Teammate 00: {shown}"


async def test_a_replacement_with_no_season_he_was_a_regular_starter_in_is_not_listed(call):
    body = starts((0, 8), (53, 72))
    starter = body["scenarios"][0]["replacement_starters"][0]
    starter["by_season"] = starter["by_season"][:1]

    lines = lines_of(await call("get_injury_scenarios", ONE_GAME, via=served(body)))

    assert not any(line.startswith("Started in his place") for line in lines)
    assert (
        "No teammate is listed as starting in his place (none started more often without him, or under 3 games "
        "without him)." in lines
    )


@pytest.mark.parametrize(
    ("this_season", "last", "shown"),
    [
        ((0, 3), (10, 72), None),
        ((3, 3), (10, 72), None),
        ((0, 3), (53, 72), "2025-26 started 7 of 9 games without him vs 0 of 72 games with him"),
    ],
)
async def test_started_in_his_place_lists_only_seasons_the_teammate_started_more_often_without_him(
    call, this_season, last, shown
):
    """The backend qualifies a replacement on pooled rates: here only last season's 7 of 9 against 0 of 72
    does, while this season he started 0 of 3 (or all 3) without him against 8 of 8 with him."""

    body = starts((8, 8), last)
    starts_without, games_without = this_season
    body["scenarios"][0]["replacement_starters"][0]["by_season"] = [
        {
            "season": NOW,
            "starts_without": starts_without,
            "games_without": games_without,
            "starts_with": 8,
            "games_with": 8,
        },
        {"season": LAST, "starts_without": 7, "games_without": 9, "starts_with": 0, "games_with": 72},
    ]

    lines = lines_of(await call("get_injury_scenarios", ONE_GAME, via=served(body)))

    assert not any(f"2026-27 started {starts_without} of 3 games without him" in line for line in lines)
    if shown is None:
        assert not any(line.startswith("Started in his place") for line in lines)
        assert (
            "No teammate is listed as starting in his place (none started more often without him, or under 3 "
            "games without him)." in lines
        )
    else:
        at = lines.index(
            "Started in his place, teammates who started more often without him, most starts without him first:"
        )
        assert lines[at + 1] == f"- OKC Teammate 00: {shown}"


async def test_no_replacement_is_claimed_when_he_was_a_regular_starter_in_no_season(call):
    lines = lines_of(await call("get_injury_scenarios", ONE_TEAMMATE, via=served(starts((4, 8), (36, 72)))))

    assert lines[2] == (
        f"{WALLACE}: missed 2 and played 9 of OKC's games in 2026-27, missed 9 and played 73 in 2025-26; branch "
        "sits only; 1 rotation teammate; 5 scored rows: 2 flagged, 0 insufficient, 0 without complete on/off "
        "evidence, 3 not flagged."
    )
    assert lines[3:5] == [TEAMMATE, PTS_LAST]
    assert [line.split(",")[0] for line in lines if line.startswith("- ")] == [
        "- PTS",
        "- REB",
        "- AST",
        "- PRA",
        "- 3PM",
    ]
    text = "\n".join(lines)
    assert "in his place" not in text
    assert "he starts" not in text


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


async def test_a_teammate_with_only_a_minutes_jump_or_a_replacement_start_keeps_those_scenarios(call):
    def bare(player, pid):
        entry = scenario(player, pid, "OKC", 0, teammates=0)
        entry["minutes_jumps"] = []
        return entry

    jumped, replaced, neither = (
        bare("Cason Wallace", 1000),
        bare("Chet Holmgren", 1001),
        bare("Lu Dort", 1002),
    )
    jumped["minutes_jumps"] = [{"name": "OKC Bench 0", "rotation": rotation(0)}]
    replaced["replacement_starters"] = [
        {**scenario("x", 1000, "OKC", 0, teammates=1)["replacement_starters"][0], "name": "OKC Bench 0"}
    ]
    body = {"date": DATE, "g_league_skipped": 0, "scenarios": [jumped, replaced, neither]}

    result = await call("get_injury_scenarios", {"date": DATE, "teammate": "OKC Bench 0"}, via=served(body))

    lines = lines_of(result)
    assert lines[0] == (
        "2026-11-10 Injury Scenarios for teammate OKC Bench 0: 2 players listed Questionable, Doubtful or Out, "
        "0 flagged spots."
    )
    assert (
        "- OKC Bench 0: rotation 2026-27: starts 0 in 3 games without him (played 3, 24.9 min a game played) vs "
        "starts 1 in 8 games with him (played 7, 16.69 min a game played), 1 game without him has no stored "
        "rotation; rotation 2025-26: starts 2 in 9 games without him (played 6, 14.4 min a game played) vs starts "
        "48 in 72 games with him (played 70, 13.68 min a game played)." in lines
    )
    assert (
        "- OKC Bench 0: 2026-27 started 2 of 3 games without him vs 1 of 8 games with him; 2025-26 started 5 of 8 "
        "games without him vs 14 of 72 games with him" in lines
    )
    assert not any("Lu Dort" in line for line in lines)


def namesakes(body, teams=("OKC", "DEN")):
    """A backend that refuses the name two roster players share, with both as candidates, and answers `body`
    when one is named by id."""

    error = {
        "error": {
            "code": "invalid_input",
            "message": "The teammate name matches more than one player.",
            "details": {
                "parameter": "teammate",
                "parameters": ["teammate"],
                "candidates": [
                    {"player_id": 1631114, "name": "Jalen Williams", "team": teams[0]},
                    {"player_id": 1642450, "name": "Jalen Williams", "team": teams[1]},
                ],
            },
        }
    }

    def answer(request):
        if request.url.params["teammate"] == "Jalen Williams":
            return httpx.Response(400, json=error)
        return httpx.Response(200, json=deepcopy(body))

    return FixtureTransport(
        {
            "/games/slate": lambda r: httpx.Response(200, json=slate_with("OKC", "POR")),
            "/injury_scenarios": answer,
        }
    )


async def test_a_name_two_teammates_share_is_a_choice_with_their_teams(call):
    result = await call(
        "get_injury_scenarios", {"date": DATE, "teammate": "Jalen Williams"}, via=namesakes({})
    )

    assert not result.is_error
    assert lines_of(result) == [
        '"Jalen Williams" matches 2 active players with the identical display name. They are flagged, not '
        "resolved: ask the user which one they mean:",
        "- Jalen Williams (DEN)",
        "- Jalen Williams (OKC)",
        "Pass the player as 'Name (TEAM)' where a team tells them apart.",
    ]
    assert result.structured_content["needs_choice"] == [
        {"name": "Jalen Williams", "team": "DEN"},
        {"name": "Jalen Williams", "team": "OKC"},
    ]


async def test_namesakes_on_one_team_are_a_choice_with_their_ids_and_an_id_selects_one(call):
    via = namesakes(wallace(), teams=("OKC", "OKC"))

    choice = await call("get_injury_scenarios", {"date": DATE, "teammate": "Jalen Williams (OKC)"}, via=via)

    assert lines_of(choice) == [
        '"Jalen Williams (OKC)" matches 2 active players with the identical display name. They are flagged, not '
        "resolved: ask the user which one they mean:",
        "- Jalen Williams (OKC, player id 1631114)",
        "- Jalen Williams (OKC, player id 1642450)",
        "Pass the player as 'Name (TEAM)' where a team tells them apart, or as the player id where it does not.",
    ]
    assert choice.structured_content["needs_choice"] == [
        {"name": "Jalen Williams", "team": "OKC", "player_id": 1631114},
        {"name": "Jalen Williams", "team": "OKC", "player_id": 1642450},
    ]

    result = await call("get_injury_scenarios", {"date": DATE, "teammate": "1642450"}, via=via)

    assert [p["teammate"] for p in via.injury_scenarios_params()] == ["Jalen Williams", "1642450"]
    assert lines_of(result)[0] == (
        "2026-11-10 Injury Scenarios for teammate 1642450: 1 players listed Questionable, Doubtful or Out, "
        "2 flagged spots."
    )


async def test_a_namesake_named_with_his_team_is_asked_for_by_id(call):
    via = namesakes(wallace())

    result = await call("get_injury_scenarios", {"date": DATE, "teammate": "Jalen Williams (OKC)"}, via=via)

    assert [p["teammate"] for p in via.injury_scenarios_params()] == ["Jalen Williams", "1631114"]
    assert lines_of(result)[0] == (
        "2026-11-10 Injury Scenarios for teammate Jalen Williams (OKC): 1 players listed Questionable, Doubtful "
        "or Out, 2 flagged spots."
    )
    assert "1631114" not in text_of(result)


async def test_description_states_the_season_rule_and_the_skip_rule(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_injury_scenarios")

    assert "teammate" in tool.input_schema["properties"]
