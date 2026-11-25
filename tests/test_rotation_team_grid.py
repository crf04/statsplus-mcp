"""get_rotation's team grid (crf04/statsplus#504): `team` with `game_logs: true` and no split prints every listed
player's games in the team's last `last_n` games, one line under his own, newest first, with the volume stats a
role read needs. The backend sends them as each `players[]` entry's `game_logs`, in the split's `_side_games`
shape (statsplus-backend app/services/rotation_service.py): a missed game has `box: null`."""

from __future__ import annotations

import json
from datetime import date, timedelta

import httpx
import pytest

from fixture_api import FixtureTransport, strip_opening
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS
from test_rotation_team_games import team_window_team

pytestmark = pytest.mark.anyio

DATES = ["2026-04-12", "2026-04-10", "2026-04-08", "2026-04-06", "2026-04-04"]
LEGEND = (
    "Under each player, his games in DET's last 5 games, newest first (the order CourtAI gives): date, S = started "
    "or B = bench, minutes, PTS/REB/AST, FGA, FG3A, FTA; DNP = he did not play (no box score)."
)
NOT_AVAILABLE = (
    "The game-by-game grid is not available: CourtAI's rotation service does not send each player's games on the "
    "team view yet, so none is printed. query_game_logs reads one player's games."
)


def box(pts: float, reb: float, ast: float, fga: float, fg3a: float, fta: float | None) -> dict:
    """A `_side_games` box score: every counting column the backend sends."""

    return {
        "minutes": 30.0, "PTS": pts, "REB": reb, "AST": ast, "3PM": 2.0, "FGA": fga, "FGM": 7.0, "FG3A": fg3a,
        "FTM": 3.0, "FTA": fta, "OREB": 1.0, "DREB": 4.0, "STL": 1.0, "BLK": 0.0, "TOV": 2.0, "PF": 3.0,
        "PLUS_MINUS": -4.0, "PRA": None if None in (pts, reb, ast) else pts + reb + ast,
    }  # fmt: skip


def played(date: str, started: bool, minutes: float, **stats: float | None) -> dict:
    return {"game_date": date, "started": started, "minutes": minutes, "box": box(**stats)}


def missed(date: str) -> dict:
    return {"game_date": date, "started": False, "minutes": 0.0, "box": None}


def grid_body() -> dict:
    """DET with its grid: Ron Holland II missed the two newest, Bobi Klintman every game, Caris LeVert's oldest
    game has minutes but no game-log row, and Jalen Duren's newest has no free throws reported."""

    body = team_window_team()
    for p in body["players"]:
        p["game_logs"] = [
            played(date, True, 33.5, pts=18.0, reb=7.0, ast=3.0, fga=14.0, fg3a=4.0, fta=5.0)
            for date in DATES
        ]
    games = {p["name"]: p["game_logs"] for p in body["players"]}
    games["Ron Holland II"][:2] = [missed(DATES[0]), missed(DATES[1])]
    games["Ron Holland II"][2] = played(
        DATES[2], False, 16.0, pts=6.0, reb=4.0, ast=1.0, fga=5.0, fg3a=0.0, fta=0.0
    )
    games["Bobi Klintman"][:] = [missed(date) for date in DATES]
    games["Caris LeVert"][4] = {"game_date": DATES[4], "started": True, "minutes": 24.0, "box": None}
    games["Jalen Duren"][0] = played(
        DATES[0], True, 31.2, pts=12.0, reb=13.0, ast=2.0, fga=8.0, fg3a=0.0, fta=None
    )
    return body


def serving(body: dict) -> FixtureTransport:
    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(200, json=body)})


def rotation_queries(via: FixtureTransport) -> list[list[tuple[str, str]]]:
    return [list(r.url.params.multi_items()) for r in via.requests if r.url.path == "/api/games/rotation"]


def text_of(result) -> str:
    return result.content[0].text


GRID = {"team": "DET", "game_logs": True}


async def test_each_player_has_one_line_of_his_games_under_his_own(call):
    via = serving(grid_body())
    result = await call("get_rotation", GRID, via=via)

    assert not result.is_error, text_of(result)
    assert ("game_logs", "true") in rotation_queries(via)[0]
    lines = strip_opening(text_of(result)).splitlines()
    start = lines.index(LEGEND)
    assert lines[start - 1].startswith("Minute changes are per player")
    assert lines[start + 1].startswith("- Ausar Thompson: recent 31.2 min")
    assert lines[start + 2] == (
        "  Games: 2026-04-12 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5; 2026-04-10 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5; "
        "2026-04-08 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5; 2026-04-06 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5; "
        "2026-04-04 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5"
    )
    assert lines[start + 3].startswith("- Ron Holland II: recent 16.2 min")
    assert lines[start + 4] == (
        "  Games: 2026-04-12 DNP; 2026-04-10 DNP; 2026-04-08 B 16m 6/4/1 FGA 5 FG3A 0 FTA 0; "
        "2026-04-06 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5; 2026-04-04 S 33.5m 18/7/3 FGA 14 FG3A 4 FTA 5"
    )
    by_player = {lines[n].split(":")[0]: lines[n + 1] for n in range(start + 1, len(lines) - 1, 2)}
    assert by_player["- Caris LeVert"].endswith("; 2026-04-04 S 24m, no box score")
    assert by_player["- Jalen Duren"].startswith("  Games: 2026-04-12 S 31.2m 12/13/2 FGA 8 FG3A 0 FTA n/a; ")
    assert by_player["- Bobi Klintman"] == (
        "  Games: 2026-04-12 DNP; 2026-04-10 DNP; 2026-04-08 DNP; 2026-04-06 DNP; 2026-04-04 DNP"
    )
    assert len(by_player) == 8


async def test_the_grid_is_in_the_text_only_and_not_copied_into_the_structured_players(call):
    result = await call("get_rotation", GRID, via=serving(grid_body()))

    assert "game_logs" not in json.dumps(result.meta or {})
    data = result.structured_content
    assert [sorted(p) for p in data["players"]] == [
        ["minutes_change", "name", "recent", "season_summary"] for _ in range(8)
    ]
    assert "grid_left_out" not in data
    assert "game_logs" not in json.dumps(data)
    assert missing_from_text(data, text_of(result)) == []


async def test_brief_prints_the_whole_grid(call):
    full = await call("get_rotation", GRID, via=serving(grid_body()))
    brief = await call("get_rotation", {**GRID, "brief": True}, via=serving(grid_body()))

    grid = [line for line in text_of(full).splitlines() if line.startswith("  Games: ")]
    assert len(grid) == 8
    assert [line for line in text_of(brief).splitlines() if line.startswith("  Games: ")] == grid
    assert LEGEND in text_of(brief)


async def test_without_game_logs_the_team_view_is_unchanged_and_does_not_ask(call):
    body = team_window_team()
    via = serving(body)
    plain = await call("get_rotation", {"team": "DET"}, via=via)

    assert not plain.is_error, text_of(plain)
    assert all(key != "game_logs" for key, _ in rotation_queries(via)[0])
    lines = strip_opening(text_of(plain)).splitlines()
    assert len(lines) == 16
    assert lines[0] == "DET rotation, 2025-26 regular season, last 5 team games with rotation data."
    assert lines[-2:] == [
        "- Tobias Harris: recent 28.6 min per game played over 5 team games (played 5, starts 5, closed 4); "
        "season 28.0 min per game played over 82 team games (played 79, starts 79, closed 48); change +0.6 min",
        "- Bobi Klintman: recent over 5 team games (played 0, starts 0, closed 0), not played; season over 9 team "
        "games (played 0, starts 0, closed 0), not played; no minutes change (no game played on a side)",
    ]
    assert [p["name"] for p in plain.structured_content["players"]][-1] == "Bobi Klintman"
    assert "game_logs" not in json.dumps(plain.structured_content)


async def test_a_backend_that_refuses_game_logs_without_a_split_reads_the_team_view_and_says_so(call):
    requests = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(list(request.url.params.multi_items()))
        if request.url.params.get("game_logs") == "true":
            details = {"parameters": ["game_logs"]}
            message = "The rotation parameters are invalid: game_logs."
            return httpx.Response(
                400, json={"error": {"code": "invalid_input", "message": message, "details": details}}
            )
        return httpx.Response(200, json=team_window_team())

    result = await call(
        "get_rotation", {**GRID, "last_n": 5}, via=FixtureTransport({"/games/rotation": answer})
    )
    plain = await call("get_rotation", {"team": "DET", "last_n": 5}, via=serving(team_window_team()))

    assert not result.is_error, text_of(result)
    assert [("game_logs", "true") in query for query in requests] == [True, False]
    assert text_of(result) == text_of(plain) + "\n" + NOT_AVAILABLE
    assert "  Games: " not in text_of(result)


async def test_a_backend_that_sends_no_player_games_says_the_grid_is_not_available(call):
    result = await call("get_rotation", GRID, via=serving(team_window_team()))

    lines = text_of(result).splitlines()
    assert lines[-1] == NOT_AVAILABLE
    assert not any(line.startswith("  Games: ") for line in lines)


@pytest.mark.parametrize("games", [[], None])
async def test_a_backend_that_sends_no_games_for_any_player_says_the_grid_is_not_available(call, games):
    body = team_window_team()
    for p in body["players"]:
        p["game_logs"] = games
    result = await call("get_rotation", GRID, via=serving(body))

    assert not result.is_error, text_of(result)
    lines = text_of(result).splitlines()
    assert lines[-1] == NOT_AVAILABLE
    assert not any(line.startswith("  Games: ") for line in lines)
    assert "game_logs" not in json.dumps(result.structured_content)


@pytest.mark.parametrize("drop", ["missing", "null"])
async def test_one_player_without_a_games_list_beside_teammates_with_games_says_not_available(call, drop):
    body = grid_body()
    if drop == "missing":
        del body["players"][2]["game_logs"]
    else:
        body["players"][2]["game_logs"] = None
    result = await call("get_rotation", GRID, via=serving(body))

    assert not result.is_error, text_of(result)
    lines = text_of(result).splitlines()
    assert lines[-1] == NOT_AVAILABLE
    assert not any(line.startswith("  Games: ") for line in lines)
    assert "game_logs" not in json.dumps(result.structured_content)


async def test_a_player_with_no_games_reads_none_listed_beside_teammates_with_games(call):
    body = grid_body()
    body["players"][-1]["game_logs"] = []
    result = await call("get_rotation", GRID, via=serving(body))

    lines = text_of(result).splitlines()
    assert lines[lines.index(next(line for line in lines if line.startswith("- Bobi Klintman:"))) + 1] == (
        "  Games: none listed"
    )
    assert NOT_AVAILABLE not in lines


async def test_another_refusal_is_not_retried(call):
    requests = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        details = {"parameters": ["last_n"]}
        return httpx.Response(
            400, json={"error": {"code": "invalid_input", "message": "bad", "details": details}}
        )

    result = await call("get_rotation", GRID, via=FixtureTransport({"/games/rotation": answer}))

    assert result.is_error
    assert len(requests) == 1


def without_split() -> dict:
    """DET without Cade Cunningham in the backend's split shape (crf04/statsplus-backend#812): each side lists
    every player's rows for that side's games, newest first, a game he missed at 0 minutes with no box score."""

    def side(games, played_, starts, minutes, closed, logs):
        return {
            "games": games, "played": played_, "starts": starts, "minutes": minutes, "closed": closed,
            "game_logs": logs,
        }  # fmt: skip

    without_dates = ["2026-04-10", "2026-03-02", "2026-01-15"]
    return {
        "season": "2025-26",
        "team": "DET",
        "without": {
            "absent": ["Cade Cunningham"],
            "games_without": 3,
            "games_with": 70,
            "insufficient": False,
            "starters": [{"name": "Ausar Thompson", "starts_without": 3, "starts_with": 54}],
            "players": [
                {
                    "name": "Ausar Thompson",
                    "without": side(3, 3, 3, 34.2, 2, [
                        played(d, True, 34.2, pts=21.0, reb=6.0, ast=5.0, fga=17.0, fg3a=3.0, fta=6.0)
                        for d in without_dates
                    ]),
                    "with": side(70, 64, 54, 27.1, 40, [
                        played("2026-04-12", True, 30.0, pts=12.0, reb=5.0, ast=2.0, fga=10.0, fg3a=2.0, fta=2.0)
                    ]),
                    "minutes_change": 7.1,
                },
                {
                    "name": "Ron Holland II",
                    "without": side(3, 2, 0, 15.0, 0, [
                        played(without_dates[0], False, 22.5, pts=9.0, reb=4.0, ast=1.0, fga=8.0, fg3a=2.0, fta=1.0),
                        missed(without_dates[1]),
                        played(without_dates[2], False, 22.5, pts=7.0, reb=3.0, ast=0.0, fga=6.0, fg3a=1.0, fta=0.0),
                    ]),
                    "with": side(70, 60, 2, 16.2, 3, [missed("2026-04-12")]),
                    "minutes_change": -1.2,
                },
            ],
        },
    }  # fmt: skip


SPLIT_GRID = {**GRID, "without": "Cade Cunningham"}


async def test_a_without_split_prints_the_games_without_under_each_players_averages(call):
    via = serving(without_split())
    result = await call("get_rotation", SPLIT_GRID, via=via)

    assert not result.is_error, text_of(result)
    assert ("game_logs", "true") in rotation_queries(via)[0]
    lines = strip_opening(text_of(result)).splitlines()
    start = lines.index(
        "Under each player, his games without Cade Cunningham, newest first (the order CourtAI gives): date, S = "
        "started or B = bench, minutes, PTS/REB/AST, FGA, FG3A, FTA; DNP = he did not play (no box score)."
    )
    assert lines[start - 1].startswith("Minutes per game without vs with, each over his own games for DET")
    assert lines[start + 1 :] == [
        "- Ausar Thompson: without 34.2 min over 3 games (played 3, starts 3, closed 2); with 27.1 min over 70 "
        "games (played 64, starts 54, closed 40); change +7.1 min",
        "  Games: 2026-04-10 S 34.2m 21/6/5 FGA 17 FG3A 3 FTA 6; 2026-03-02 S 34.2m 21/6/5 FGA 17 FG3A 3 FTA 6; "
        "2026-01-15 S 34.2m 21/6/5 FGA 17 FG3A 3 FTA 6",
        "- Ron Holland II: without 15.0 min over 3 games (played 2, starts 0, closed 0); with 16.2 min over 70 "
        "games (played 60, starts 2, closed 3); change -1.2 min",
        "  Games: 2026-04-10 B 22.5m 9/4/1 FGA 8 FG3A 2 FTA 1; 2026-03-02 DNP; "
        "2026-01-15 B 22.5m 7/3/0 FGA 6 FG3A 1 FTA 0",
    ]
    games = result.meta["courtai/game_logs"]["players"]
    assert [g["game_date"] for g in games["Ausar Thompson"]["with"]] == ["2026-04-12"]
    assert [g["game_date"] for g in games["Ron Holland II"]["without"]] == [
        "2026-04-10", "2026-03-02", "2026-01-15",
    ]  # fmt: skip


async def test_a_with_split_prints_the_asked_games_and_not_the_other_side(call):
    body = without_split()
    split = body.pop("without")
    body["split"] = {
        "with": ["Jalen Duren"],
        "without": ["Cade Cunningham"],
        "games_asked": 3,
        "games_other": 70,
        "games_mixed": 2,
        "insufficient": False,
        "starters": [{"name": "Ausar Thompson", "starts_asked": 3, "starts_other": 54}],
        "players": [
            {
                "name": p["name"],
                "asked": {**p["without"], "stats": None},
                "other": {**p["with"], "stats": None},
                "minutes_change": p["minutes_change"],
            }
            for p in split["players"]
        ],
    }
    result = await call("get_rotation", {**SPLIT_GRID, "with": "Jalen Duren"}, via=serving(body))

    assert not result.is_error, text_of(result)
    lines = strip_opening(text_of(result)).splitlines()
    start = lines.index(
        "Under each player, his asked games (with Jalen Duren and without Cade Cunningham), newest first (the "
        "order CourtAI gives): date, S = started or B = bench, minutes, PTS/REB/AST, FGA, FG3A, FTA; DNP = he did "
        "not play (no box score)."
    )
    grid = [line for line in lines[start + 1 :] if line.startswith("  Games: ")]
    assert grid == [
        "  Games: 2026-04-10 S 34.2m 21/6/5 FGA 17 FG3A 3 FTA 6; 2026-03-02 S 34.2m 21/6/5 FGA 17 FG3A 3 FTA 6; "
        "2026-01-15 S 34.2m 21/6/5 FGA 17 FG3A 3 FTA 6",
        "  Games: 2026-04-10 B 22.5m 9/4/1 FGA 8 FG3A 2 FTA 1; 2026-03-02 DNP; "
        "2026-01-15 B 22.5m 7/3/0 FGA 6 FG3A 1 FTA 0",
    ]
    assert lines[start + 1].startswith("- Ausar Thompson: asked 34.2 min over 3 games")
    assert "2026-04-12" not in text_of(result)
    assert result.meta["courtai/game_logs"]["players"]["Ron Holland II"]["other"] == [missed("2026-04-12")]


async def test_a_split_with_no_asked_games_prints_no_grid(call):
    body = {
        "season": "2025-26",
        "team": "DET",
        "without": {
            "absent": ["Cade Cunningham"],
            "games_without": 3,
            "games_with": 70,
            "insufficient": False,
            "starters": [],
            "players": [],
        },
    }
    via = serving(body)
    result = await call("get_rotation", SPLIT_GRID, via=via)

    assert result.meta["courtai/game_logs"] == {"players": {}}
    assert "Under each player" not in text_of(result) and NOT_AVAILABLE not in text_of(result)


def roster(players: int, games: int) -> dict:
    """A team view whose every player played every game with three-digit stats: the widest grid."""

    body = team_window_team()
    template = body["players"][0]
    body["last_n"] = games
    body["players"] = [
        {
            **template,
            "name": f"Player Number{n:02d} Longname-Hyphenated",
            "game_logs": [
                {
                    "game_date": f"2026-{1 + g // 28:02d}-{1 + g % 28:02d}",
                    "started": g % 2 == 0,
                    "minutes": 48.5,
                    "box": box(pts=100.5, reb=100.5, ast=100.5, fga=100.5, fg3a=100.5, fta=100.5),
                }
                for g in range(games)
            ],
        }
        for n in range(players)
    ]
    return body


async def test_an_eighteen_player_twenty_game_grid_is_printed_whole_under_the_result_limit(call):
    result = await call("get_rotation", {**GRID, "last_n": 20}, via=serving(roster(18, 20)))

    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS, size
    dates = [f"2026-{1 + g // 28:02d}-{1 + g % 28:02d}" for g in range(20)]
    grid = [line for line in text_of(result).splitlines() if line.startswith("  Games: ")]
    assert len(grid) == 18
    assert all(
        [cell.split()[0] for cell in line.removeprefix("  Games: ").split("; ")] == dates for line in grid
    )
    assert "game_logs" not in json.dumps(result.structured_content)
    assert "grid_left_out" not in result.structured_content


async def test_a_thirty_player_twenty_game_grid_of_three_digit_stats_is_printed_whole(call):
    result = await call("get_rotation", {**GRID, "last_n": 20}, via=serving(roster(30, 20)))

    assert not result.is_error, text_of(result)
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS, size
    assert len([line for line in text_of(result).splitlines() if line.startswith("  Games: ")]) == 30
    assert "grid_left_out" not in result.structured_content


SEASON_DATES = [(date(2026, 4, 12) - timedelta(days=2 * g)).isoformat() for g in range(82)]  # newest first


def season_starters(g: int) -> list[str]:
    """Player 04 started the 30 newest games; Player 05 started the 52 before them."""

    return ["Player 00", "Player 01", "Player 02", "Player 03", "Player 04" if g < 30 else "Player 05"]


def season_roster() -> dict:
    """DET's whole season, 82 team games newest first, each with its starters, for 18 players in the backend's
    largest-minute-change order, which here lists the least used first: Player 00 plays 36 minutes a game,
    each next player 2 fewer, down to Player 17 at 2, every game with a two-digit box score."""

    body = team_window_team()
    template = body["players"][0]
    body["last_n"] = 82
    body["games"] = [
        {
            "game_date": day,
            "matchup": "DET @ CHA" if g % 2 == 0 else "DET vs. BOS",
            "starters": season_starters(g),
        }
        for g, day in enumerate(SEASON_DATES)
    ]
    body["players"] = [
        {
            **template,
            "name": f"Player {n:02d}",
            "game_logs": [
                played(
                    day, f"Player {n:02d}" in season_starters(g), 36.0 - 2 * n,
                    pts=18.0, reb=7.0, ast=3.0, fga=14.0, fg3a=4.0, fta=5.0,
                )
                for g, day in enumerate(SEASON_DATES)
            ],
        }
        for n in reversed(range(18))
    ]  # fmt: skip
    return body


async def test_a_whole_season_lists_every_game_newest_first_with_its_starters(call):
    result = await call("get_rotation", {**GRID, "last_n": 82}, via=serving(season_roster()))

    assert not result.is_error, text_of(result)
    lines = strip_opening(text_of(result)).splitlines()
    head = lines.index(
        "Starters are the team's own games: its last 82 games with rotation data, newest first:"
    )
    starters = lines[head + 1 : head + 83]
    assert starters[0] == "- 2026-04-12 DET @ CHA: Player 00, Player 01, Player 02, Player 03, Player 04"
    assert starters[29] == "- 2026-02-13 DET vs. BOS: Player 00, Player 01, Player 02, Player 03, Player 04"
    assert starters[30] == "- 2026-02-11 DET @ CHA: Player 00, Player 01, Player 02, Player 03, Player 05"
    assert starters[81] == "- 2025-11-01 DET vs. BOS: Player 00, Player 01, Player 02, Player 03, Player 05"
    assert [line[2:12] for line in starters] == SEASON_DATES
    assert lines[head + 83].startswith("Minute changes are per player")
    assert [g["game_date"] for g in result.structured_content["games"]] == SEASON_DATES


async def test_a_whole_season_grid_prints_every_players_games(call):
    result = await call("get_rotation", {**GRID, "last_n": 82}, via=serving(season_roster()))

    assert not result.is_error, text_of(result)
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS, size
    data = result.structured_content
    assert "grid_left_out" not in data
    assert "game_logs" not in json.dumps(data)
    assert "game_logs" not in json.dumps(result.meta or {})
    lines = text_of(result).splitlines()
    assert not [line for line in lines if line.startswith("Games left out")]
    under = {
        lines[n - 1].split(":")[0]: lines[n] for n, line in enumerate(lines) if line.startswith("  Games: ")
    }
    assert list(under) == [f"- Player {n:02d}" for n in reversed(range(18))]
    assert under["- Player 00"].startswith(
        "  Games: 2026-04-12 S 36m 18/7/3 FGA 14 FG3A 4 FTA 5; 2026-04-10 S 36m "
    )
    assert under["- Player 17"].endswith("; 2025-11-01 B 2m 18/7/3 FGA 14 FG3A 4 FTA 5")
    assert all(
        [cell[:10] for cell in grid.removeprefix("  Games: ").split("; ")] == SEASON_DATES
        for grid in under.values()
    )
    assert missing_from_text(data, text_of(result)) == []


def oversized_season_roster() -> dict:
    """DET's whole season for 40 players listed least used first: Player 00 plays 40 minutes a game, each next
    player 1 fewer, down to Player 39 at 1. Their text grid alone is wider than the room left under the cap."""

    body = season_roster()
    template = body["players"][0]
    body["players"] = [
        {
            **template,
            "name": f"Player {n:02d}",
            "game_logs": [
                played(day, False, 40.0 - n, pts=18.0, reb=7.0, ast=3.0, fga=14.0, fg3a=4.0, fta=5.0)
                for day in SEASON_DATES
            ],
        }
        for n in reversed(range(40))
    ]
    return body


#: How many of oversized_season_roster's 40 players' grids fit: the most used, Player 00 up.
LEFT_IN = 28


async def test_a_grid_whose_text_alone_passes_the_cap_leaves_out_the_least_used_and_names_them(call):
    result = await call("get_rotation", {**GRID, "last_n": 82}, via=serving(oversized_season_roster()))

    assert not result.is_error, text_of(result)
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS, size
    lines = text_of(result).splitlines()
    printed = [lines[n - 1].split(":")[0] for n, line in enumerate(lines) if line.startswith("  Games: ")]
    assert printed == [f"- Player {n:02d}" for n in reversed(range(LEFT_IN))]
    left_out = [f"Player {n:02d}" for n in reversed(range(LEFT_IN, 40))]
    assert result.structured_content["grid_left_out"] == left_out
    assert (
        f"Games left out to fit the size cap ({40 - LEFT_IN} players): "
        + ", ".join(left_out)
        + ". Ask again with a smaller `last_n`, or read one player's games with query_game_logs."
    ) in lines


def big_without_split() -> dict:
    """DET without Cade Cunningham in 81 of 82 games, 30 players each with every box-score average on both
    sides, listed least used first: Teammate 00 plays 40 minutes a game, each next teammate 1 fewer."""

    body = without_split()
    split = body["without"]
    split.update(games_without=81, games_with=1)
    template = split["players"][0]
    averages = {**box(18.4, 7.2, 3.5, 14.1, 4.2, 5.3), "played": 81, "missing_logs": 0}
    split["players"] = []
    for n in reversed(range(30)):
        minutes = 40.0 - n
        logs = [
            played(day, True, minutes, pts=18.4, reb=7.2, ast=3.5, fga=14.1, fg3a=4.2, fta=5.3)
            for day in SEASON_DATES[1:]
        ]
        split["players"].append(
            {
                **template,
                "name": f"Teammate {n:02d} Longname-Hyphenated",
                "without": {
                    **template["without"], "games": 81, "played": 81, "starts": 81, "minutes": minutes,
                    "game_logs": logs, "stats": averages,
                },
                "with": {**template["with"], "games": 1, "played": 1, "starts": 1, "stats": {**averages, "played": 1}},
            }
        )  # fmt: skip
    return body


async def test_a_long_split_grid_fits_the_result_cap_and_names_the_least_used_left_out(call):
    result = await call("get_rotation", SPLIT_GRID, via=serving(big_without_split()))

    assert not result.is_error, text_of(result)
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS, size
    data = result.structured_content
    left_out = [f"Teammate {n} Longname-Hyphenated" for n in range(29, 19, -1)]
    assert data["grid_left_out"] == left_out
    lines = text_of(result).splitlines()
    assert len([line for line in lines if line.startswith("  Games: ")]) == 20
    assert (
        "Games left out to fit the size cap (10 players): Teammate 29 Longname-Hyphenated, Teammate 28 "
        "Longname-Hyphenated, Teammate 27 Longname-Hyphenated, Teammate 26 Longname-Hyphenated, Teammate 25 "
        "Longname-Hyphenated, Teammate 24 Longname-Hyphenated, Teammate 23 Longname-Hyphenated, Teammate 22 "
        "Longname-Hyphenated, Teammate 21 Longname-Hyphenated, Teammate 20 Longname-Hyphenated. Read one "
        "player's games with query_game_logs."
    ) in lines
    teammate_00 = lines.index(
        next(line for line in lines if line.startswith("- Teammate 00 Longname-Hyphenated:"))
    )
    assert lines[teammate_00 + 1].startswith(
        "  Games: 2026-04-10 S 40m 18.4/7.2/3.5 FGA 14.1 FG3A 4.2 FTA 5.3; "
    )
