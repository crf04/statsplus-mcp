"""get_rotation's team results in a team split (crf04/statsplus#635, crf04/statsplus-mcp#393): the backend's
`team_stats` block, keyed by the split's own side names, printed after the starters."""

from __future__ import annotations

import copy

import pytest
from mcp import Client

from fixture_api import lines_of, load, serving, size_of, text_of
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS
from test_rotation_team_grid import played, without_split
from test_rotation_with import team_split

pytestmark = pytest.mark.anyio

BOX = ("PTS", "FGM", "FGA", "FG2M", "FG2A", "FG3M", "FG3A", "FTM", "FTA", "OREB", "DREB", "REB", "AST", "TOV",
       "STL", "BLK", "PF")  # fmt: skip
RATES = ("FG_PCT", "FG2_PCT", "FG3_PCT", "FT_PCT", "EFG_PCT", "TS_PCT", "OREB_PCT", "FG3A_RATE", "FTA_RATE",
         "TOV_PCT")  # fmt: skip


def box(counts: tuple[float, ...], rates: tuple[float | None, ...]) -> dict:
    return dict(zip(BOX, counts, strict=True)) | dict(zip(RATES, rates, strict=True))


DET = box(
    (115.3, 42.5, 88.0, 29.0, 52.5, 13.5, 35.5, 16.8, 21.2, 11.0, 33.5, 44.5, 27.2, 13.8, 8.5, 5.2, 18.7),
    (0.483, 0.552, 0.38, 0.792, 0.56, 0.594, 0.271, 0.403, 0.241, 0.139),
)
OPP = box(
    (110.1, 40.2, 89.5, 27.7, 50.0, 12.5, 39.5, 17.2, 22.0, 10.2, 32.4, 42.6, 24.3, 14.6, 7.9, 4.4, 19.5),
    (0.449, 0.554, 0.316, 0.782, 0.519, 0.556, 0.239, 0.441, 0.246, 0.147),
)
DET_WITH = box(
    (112.0, 41.0, 87.1, 28.4, 51.6, 12.6, 35.5, 17.4, 22.3, 10.8, 32.9, 43.7, 26.0, 14.1, 8.1, 5.0, 19.0),
    (0.471, 0.55, 0.355, 0.78, 0.543, 0.58, 0.262, 0.408, 0.256, 0.143),
)
OPP_WITH = box(
    (111.5, 40.8, 88.8, 28.0, 51.0, 12.8, 37.8, 17.1, 21.9, 10.5, 33.0, 43.5, 25.1, 13.9, 7.6, 4.8, 19.8),
    (0.459, 0.549, 0.339, 0.781, 0.532, 0.566, 0.241, 0.426, 0.247, 0.141),
)


def result(day: str, opp: str, home: bool, pts: int, opp_pts: int, also_out: list[str]) -> dict:
    return {
        "game_date": day, "opponent_tricode": opp, "is_home": home, "points": pts, "opponent_points": opp_pts,
        "result": "W" if pts > opp_pts else "L", "margin": pts - opp_pts, "also_out": also_out,
    }  # fmt: skip


def side(games, missing, wins, losses, ratings, pg, team, opp, results=None) -> dict:
    pace, ortg, drtg, net = ratings
    shown = {
        "games": games, "games_missing": missing, "wins": wins, "losses": losses, "pace": pace,
        "offensive_rating": ortg, "defensive_rating": drtg, "net_rating": net, "possession_games": pg,
        "team": team, "opponent": opp,
    }  # fmt: skip
    return shown if results is None else {**shown, "results": results}


RESULTS = [
    result("2026-02-27", "BOS", False, 112, 104, []),
    result("2026-02-25", "NYK", True, 101, 109, ["Jalen Duren"]),
]


def team_stats(asked: str = "without", other: str = "with") -> dict:
    return {
        asked: side(6, 0, 4, 2, (99.2, 116.4, 110.1, 6.3), 6, DET, OPP, RESULTS),
        other: side(68, 2, 40, 28, (98.0, 113.9, 113.4, 0.5), 66, DET_WITH, OPP_WITH),
    }


def det_without(stats=...) -> dict:
    body = load("rotation-without-team-det.json")
    if stats is not ...:
        body["without"]["team_stats"] = stats
    return body


DET_WITHOUT_LINE = (
    "DET without Cade Cunningham: per game PTS 115.3, FGM 42.5, FGA 88, FG2M 29, FG2A 52.5, FG3M 13.5, FG3A "
    "35.5, FTM 16.8, FTA 21.2, OREB 11, DREB 33.5, REB 44.5, AST 27.2, TOV 13.8, STL 8.5, BLK 5.2, PF 18.7; "
    "from totals FG% 48.3%, 2P% 55.2%, 3P% 38%, FT% 79.2%, eFG% 56%, TS% 59.4%, OREB% 27.1%, 3PA rate 40.3%, "
    "FTA rate 24.1%, TOV% 13.9%."
)
DET_WITH_LINE = (
    "DET with Cade Cunningham: per game PTS 112, FGM 41, FGA 87.1, FG2M 28.4, FG2A 51.6, FG3M 12.6, FG3A 35.5, "
    "FTM 17.4, FTA 22.3, OREB 10.8, DREB 32.9, REB 43.7, AST 26, TOV 14.1, STL 8.1, BLK 5, PF 19; from totals "
    "FG% 47.1%, 2P% 55%, 3P% 35.5%, FT% 78%, eFG% 54.3%, TS% 58%, OREB% 26.2%, 3PA rate 40.8%, FTA rate 25.6%, "
    "TOV% 14.3%."
)
OPP_WITHOUT_LINE = (
    "Opponents without Cade Cunningham: per game PTS 110.1, FGM 40.2, FGA 89.5, FG2M 27.7, FG2A 50, FG3M 12.5, "
    "FG3A 39.5, FTM 17.2, FTA 22, OREB 10.2, DREB 32.4, REB 42.6, AST 24.3, TOV 14.6, STL 7.9, BLK 4.4, PF "
    "19.5; from totals FG% 44.9%, 2P% 55.4%, 3P% 31.6%, FT% 78.2%, eFG% 51.9%, TS% 55.6%, OREB% 23.9%, 3PA "
    "rate 44.1%, FTA rate 24.6%, TOV% 14.7%."
)
OPP_WITH_LINE = (
    "Opponents with Cade Cunningham: per game PTS 111.5, FGM 40.8, FGA 88.8, FG2M 28, FG2A 51, FG3M 12.8, FG3A "
    "37.8, FTM 17.1, FTA 21.9, OREB 10.5, DREB 33, REB 43.5, AST 25.1, TOV 13.9, STL 7.6, BLK 4.8, PF 19.8; "
    "from totals FG% 45.9%, 2P% 54.9%, 3P% 33.9%, FT% 78.1%, eFG% 53.2%, TS% 56.6%, OREB% 24.1%, 3PA rate "
    "42.6%, FTA rate 24.7%, TOV% 14.1%."
)
ALSO_OUT = (
    "also out = teammates not named who average 15 or more minutes in the split's games and had 0 minutes in "
    "that one"
)


async def test_a_without_split_prints_the_team_results_after_the_starters(call):
    plain = lines_of(
        await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(det_without()))
    )
    result = await call(
        "get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(det_without(team_stats()))
    )

    assert not result.is_error, text_of(result)
    lines = lines_of(result)
    # After the header, the definition and the five starter lines; the per-player lines follow unchanged.
    assert lines[:8] == plain[:8]
    assert lines[8:16] == [
        "Team results, without vs with Cade Cunningham, from CourtAI's game ledger: without record 4-2 over 6 "
        "games (0 missing from the ledger), 115.3 points for and 110.1 against. "
        "Pace and ratings use only the 6 games with possessions. Pace 99.2, offensive rating 116.4, "
        "defensive rating 110.1, net rating +6.3; with record 40-28 over 68 games (2 missing from the "
        "ledger), 112 points for and 111.5 against. Pace and ratings use only the 66 games with possessions. "
        "Pace 98, offensive rating 113.9, defensive rating 113.4, net rating +0.5.",
        DET_WITHOUT_LINE,
        DET_WITH_LINE,
        OPP_WITHOUT_LINE,
        OPP_WITH_LINE,
        f"Games without Cade Cunningham in the ledger, newest first ({ALSO_OUT}):",
        "- 2026-02-27 DET @ BOS: W 112-104, margin +8; also out: none",
        "- 2026-02-25 DET vs. NYK: L 101-109, margin -8; also out: Jalen Duren",
    ]
    assert lines[16:] == plain[8:]
    assert result.structured_content["without"]["team_stats"] == team_stats()
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_with_split_prints_the_team_results_under_its_own_side_names(call):
    stats = team_stats("asked", "other")
    stats["asked"].update(games=2, wins=1, losses=1, possession_games=2)
    stats["other"].update(games=3, games_missing=1, wins=2, losses=1, possession_games=3)
    body = team_split()
    body["split"]["team_stats"] = stats
    plain = lines_of(
        await call("get_rotation", {"team": "DET", "with": "Jalen Duren", "without": "Cade Cunningham"},
                   via=serving(team_split()))
    )  # fmt: skip

    result = await call(
        "get_rotation",
        {"team": "DET", "with": "Jalen Duren", "without": "Cade Cunningham"},
        via=serving(body),
    )

    assert not result.is_error, text_of(result)
    lines = lines_of(result)
    note = " (insufficient sample: 2 asked games, under the 3 needed; not a finding)"
    assert lines[:5] == plain[:5]
    assert lines[5] == (
        f"Team results, asked vs other games, from CourtAI's game ledger{note}: asked record 1-1 over 2 games (0 missing "
        "from the ledger), 115.3 points for and 110.1 against. "
        "Pace and ratings use only the 2 games with possessions. Pace 99.2, offensive rating 116.4, "
        "defensive rating 110.1, net rating +6.3; other record 2-1 over 3 games (1 missing from the "
        "ledger), 112 points for and 111.5 against. Pace and ratings use only the 3 games with possessions. "
        "Pace 98, offensive rating 113.9, defensive rating 113.4, net rating +0.5."
    )
    assert lines[6].startswith("DET in the asked games: per game PTS 115.3, FGM 42.5,")
    assert lines[7].startswith("DET in the other games: per game PTS 112, FGM 41,")
    assert lines[8].startswith("Opponents in the asked games: per game PTS 110.1,")
    assert lines[9].startswith("Opponents in the other games: per game PTS 111.5,")
    assert lines[10:13] == [
        f"Asked games in the ledger, newest first ({ALSO_OUT}):",
        "- 2026-02-27 DET @ BOS: W 112-104, margin +8; also out: none",
        "- 2026-02-25 DET vs. NYK: L 101-109, margin -8; also out: Jalen Duren",
    ]
    assert lines[13:] == plain[5:]
    assert result.structured_content["split"]["team_stats"] == stats
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize("stats", [..., None], ids=["absent", "null"])
async def test_no_team_stats_leaves_todays_answer_byte_for_byte(call, stats):
    today = await call(
        "get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(det_without())
    )
    result = await call(
        "get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(det_without(stats))
    )

    assert text_of(result) == text_of(today)
    reading = text_of(result).splitlines()[0]
    assert "biggest minute changes in the order given; when stats are stated, name the players" in reading
    assert "record" not in reading and "Team results" not in text_of(result)
    assert result.structured_content == today.structured_content


async def test_a_null_figure_reads_n_a_never_0(call):
    stats = team_stats()
    stats["without"].update(pace=None, offensive_rating=None, net_rating=None)
    stats["without"]["team"] = {**DET, "FT_PCT": None, "TOV_PCT": None, "BLK": None}

    lines = lines_of(
        await call(
            "get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(det_without(stats))
        )
    )

    assert lines[8].startswith(
        "Team results, without vs with Cade Cunningham, from CourtAI's game ledger: without record 4-2 over 6 "
        "games (0 missing from the ledger), 115.3 points for and 110.1 against. "
        "Pace and ratings use only the 6 games with possessions. Pace n/a, offensive rating n/a, "
        "defensive rating 110.1, net rating n/a; with record"
    )
    assert ", BLK n/a, PF 18.7; " in lines[9]
    assert ", FT% n/a, " in lines[9] and lines[9].endswith(", TOV% n/a.")


async def test_a_side_with_no_ledger_games_states_them_missing_and_no_box_score(call):
    nothing = dict.fromkeys(BOX + RATES)
    stats = team_stats()
    stats["without"] = side(0, 6, 0, 0, (None, None, None, None), 0, nothing, nothing, [])

    result = await call(
        "get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(det_without(stats))
    )

    lines = lines_of(result)
    assert lines[8].startswith(
        "Team results, without vs with Cade Cunningham, from CourtAI's game ledger (insufficient sample: 0 games "
        "without, under the 3 needed; not a finding): without record 0-0 over 0 "
        "games (6 missing from the ledger), n/a points for and n/a against. "
        "Pace and ratings use only the 0 games with possessions. Pace n/a, offensive rating n/a, "
        "defensive rating n/a, net rating n/a; with record 40-28"
    )
    assert lines[9:13] == [
        "DET without Cade Cunningham: no games in the ledger, so no box score.",
        DET_WITH_LINE,
        "Opponents without Cade Cunningham: no games in the ledger, so no box score.",
        OPP_WITH_LINE,
    ]
    assert not any(line.startswith("Games without Cade Cunningham in the ledger") for line in lines)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_under_three_games_keeps_the_insufficient_wording_on_the_team_line(call):
    body = det_without(team_stats())
    body["without"].update(insufficient=True, games_without=2)
    body["without"]["team_stats"]["without"].update(games=2, wins=1, losses=1, possession_games=2)

    lines = lines_of(
        await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(body))
    )

    team_line = next(line for line in lines if line.startswith("Team results"))
    assert team_line.startswith(
        "Team results, without vs with Cade Cunningham, from CourtAI's game ledger (insufficient sample: 2 games "
        "without, under the 3 needed; not a finding): without record 1-1 over 2 games (0 missing from the ledger),"
    )


async def test_a_missing_ledger_game_that_leaves_two_makes_the_team_line_insufficient(call):
    body = det_without(team_stats())
    body["without"].update(insufficient=False, games_without=3)
    body["without"]["team_stats"]["without"].update(
        games=2, games_missing=1, wins=1, losses=1, possession_games=2
    )

    lines = lines_of(
        await call("get_rotation", {"team": "DET", "without": "Cade Cunningham"}, via=serving(body))
    )

    team_line = next(line for line in lines if line.startswith("Team results"))
    assert "(insufficient sample: 2 games without, under the 3 needed; not a finding)" in team_line
    assert "without record 1-1 over 2 games (1 missing from the ledger)" in team_line


async def test_a_with_split_counts_its_sample_by_ledger_games(call):
    stats = team_stats("asked", "other")
    stats["asked"].update(games=2, games_missing=1, wins=1, losses=1, possession_games=2)
    body = team_split(asked=3)
    body["split"]["team_stats"] = stats

    lines = lines_of(await call("get_rotation", {"team": "DET", "with": "Jalen Duren"}, via=serving(body)))

    team_line = next(line for line in lines if line.startswith("Team results"))
    assert "(insufficient sample: 2 asked games, under the 3 needed; not a finding)" in team_line


def roster_with_grid(players: int, games: int) -> dict:
    """A team without split whose every player has `games` games without, each a full grid cell, and the team
    block with one result per game: big enough that the grid cannot all fit under the cap."""

    body = without_split()
    template = body["without"]["players"][0]
    days = [f"2026-{1 + g // 28:02d}-{1 + g % 28:02d}" for g in range(games)]
    body["without"]["players"] = [
        {
            **template,
            "name": f"Teammate Number {n:02d}",
            "without": {
                **template["without"],
                "games": games,
                "game_logs": [
                    played(d, True, 34.2, pts=121.0, reb=116.0, ast=115.0, fga=117.0, fg3a=113.0, fta=116.0)
                    for d in days
                ],
            },
        }
        for n in range(players)
    ]
    stats = copy.deepcopy(team_stats())
    stats["without"]["results"] = [
        result(d, "BOS", False, 112, 104, ["Teammate Number 01", "Teammate Number 02"]) for d in days
    ]
    body["without"]["team_stats"] = stats
    return body


async def test_a_full_roster_with_game_logs_drops_grid_rows_before_the_team_block(call):
    result = await call(
        "get_rotation",
        {"team": "DET", "without": "Cade Cunningham", "game_logs": True},
        via=serving(roster_with_grid(30, 82)),
    )

    assert not result.is_error, text_of(result)
    size = size_of(result)
    assert size < MAX_RESULT_CHARS, size
    text = text_of(result)
    assert result.structured_content["grid_left_out"]
    assert "Team results, without vs with Cade Cunningham, from CourtAI's game ledger: " in text
    assert DET_WITHOUT_LINE in text and OPP_WITH_LINE in text
    assert text.count("also out: Teammate Number 01 and Teammate Number 02") == 82


TEAM_READING = (
    "When the user asked how the team plays without or with someone, lead with its record and net rating on each "
    "side, each with its games, and say games missing from the ledger when any are."
)


async def test_both_team_readings_lead_with_the_team_result_and_keep_the_no_differences_rule(call):
    body = team_split()
    body["split"]["team_stats"] = team_stats("asked", "other")
    for arguments, via in (
        ({"team": "DET", "without": "Cade Cunningham"}, serving(det_without(team_stats()))),
        ({"team": "DET", "with": "Jalen Duren"}, serving(body)),
    ):
        reading = text_of(await call("get_rotation", arguments, via=via)).splitlines()[0]
        assert TEAM_READING in reading
        assert "do not compute differences, averages or percentages" in reading


async def test_the_routing_sends_team_and_opponent_splits_to_get_rotation(server_for, transport):
    async with Client(server_for(transport)) as client:
        instructions = client.instructions
        tools = {t.name: t for t in (await client.list_tools()).tools}

    assert "how a team and its opponents do without him: get_rotation with `without`." in instructions
    assert "how a team and its opponents do without someone" in tools["get_rotation"].description
    assert "how do the Spurs play without Wemby?" in tools["get_rotation"].description
