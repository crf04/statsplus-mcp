"""get_rotation's team grid (crf04/statsplus#504): `team` with `game_logs: true` and no split prints every listed
player's games in the team's last `last_n` games, one line under his own, newest first, with the volume stats a
role read needs. The backend sends them as each `players[]` entry's `game_logs`, in the split's `_side_games`
shape (statsplus-backend app/services/rotation_service.py): a missed game has `box: null`."""

from __future__ import annotations

import json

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


async def test_the_grid_is_structured_with_the_fields_it_prints(call):
    result = await call("get_rotation", GRID, via=serving(grid_body()))

    data = result.structured_content
    holland = next(p for p in data["players"] if p["name"] == "Ron Holland II")
    assert holland["game_logs"][1:3] == [
        {"game_date": "2026-04-10", "started": False, "minutes": 0.0, "box": None},
        {
            "game_date": "2026-04-08",
            "started": False,
            "minutes": 16.0,
            "box": {"PTS": 6.0, "REB": 4.0, "AST": 1.0, "FGA": 5.0, "FG3A": 0.0, "FTA": 0.0},
        },
    ]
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


async def test_a_split_keeps_its_games_in_meta_and_out_of_the_text(call):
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
    result = await call("get_rotation", {**GRID, "without": "Cade Cunningham"}, via=via)

    assert result.meta["courtai/game_logs"] == {"players": {}}
    assert LEGEND not in text_of(result) and NOT_AVAILABLE not in text_of(result)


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
    assert all(
        [g["game_date"] for g in p["game_logs"]] == dates for p in result.structured_content["players"]
    )
    assert "grid_left_out" not in result.structured_content


async def test_a_grid_over_the_size_cap_names_the_players_whose_games_are_left_out(call):
    result = await call("get_rotation", {**GRID, "last_n": 20}, via=serving(roster(30, 20)))

    assert not result.is_error, text_of(result)
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    assert size < MAX_RESULT_CHARS, size
    data = result.structured_content
    printed = [p["name"] for p in data["players"] if "game_logs" in p]
    assert data["grid_left_out"] == [
        f"Player Number{n:02d} Longname-Hyphenated" for n in range(len(printed), 30)
    ]
    assert 18 <= len(printed) < 30
    lines = text_of(result).splitlines()
    assert len([line for line in lines if line.startswith("  Games: ")]) == len(printed)
    assert (
        f"Games left out to fit the size cap ({30 - len(printed)} players): "
        + ", ".join(data["grid_left_out"])
        + ". Ask again with a smaller `last_n`, or read one player's games with query_game_logs."
    ) in lines
    assert missing_from_text(data, text_of(result)) == []
