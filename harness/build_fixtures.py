"""Build real, tool-shaped structuredContent fixtures for the card render harness.

Calls the tool `run()` functions directly against `tests/fixtures` (through
`FixtureTransport`), so the harness renders cards from data shaped exactly
like the real server's `structuredContent` — including the empty and thin
(<5 games) game-log states, which the fixture `/api` cannot produce on its
own since it always serves the same 11-row fixture regardless of the query.
It also writes the Unscheduled Matchup variant of the Matchup card, which the
stdio smoke run (a dated game Matchup) does not produce, and the as-served
variants of each card carrying the as-of footer (`<card>-as-of-<scenario>.json`)
under the fresh, stale and unavailable provenance scenarios (crf04/statsplus#107). For the Targets and
Backtest cards (crf04/statsplus#154) it writes a Target whose Backtest is unavailable, a Draft
Backtest of 15 player-games (the Games list's "Show all"), an empty one, and a defender to choose.

Run: `.venv/bin/python harness/build_fixtures.py`. Writes harness/fixtures/*.json.
"""

from __future__ import annotations

import asyncio
import json
import sys
from copy import deepcopy
from datetime import date as Date
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from mcp import Client

HERE = Path(__file__).parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import APPS  # noqa: E402
from fixture_api import (  # noqa: E402
    MIXED_CLOSING_LINES,
    NOW,
    POSTED_LINE,
    POSTED_LINE_SPLIT,
    REB_CLOSING_LINES,
    TODAY,
    FixtureTransport,
    full_slate,
    game_logs_with_closing,
    load,
    make_api,
    selection_api,
)
from statsplus_mcp.ops.cache import SharedCache  # noqa: E402
from statsplus_mcp.results import ToolOutput, to_result  # noqa: E402
from statsplus_mcp.server import build_server  # noqa: E402
from statsplus_mcp.tools import backtest, game_logs, matchup, rotation, slate, targets  # noqa: E402
from statsplus_mcp.tools.game_logs import VsFilter  # noqa: E402
from test_board import NOW as BOARD_NOW  # noqa: E402
from test_board_record import record, record_api, with_record  # noqa: E402
from test_card_spot import closing_logs, minutes_read, reports, rich_api, without  # noqa: E402
from test_spot import board as spot_board  # noqa: E402
from test_spot import game_logs as spot_logs  # noqa: E402

OUT = HERE / "fixtures"
DATE = "2026-04-10"
GAME = "DET @ CHA"
PLAYER = "Cade Cunningham"
FILTER = [VsFilter(filter="Play type: PnR ball handler", ranks=[1, 8])]


def _write(name: str, output: ToolOutput) -> None:
    """The same {structured, text} shape harness/smoke_stdio.py saves to out/*.json."""

    OUT.mkdir(exist_ok=True)
    payload = {"structured": output.data, "text": output.text, "meta": output.meta}
    (OUT / name).write_text(json.dumps(payload, indent=2) + "\n")


def _write_as_served(name: str, output: ToolOutput) -> None:
    """What the server actually sends: `to_result` adds the as-of footer to the text and
    `provenance`/`data_as_of` to the structured content."""

    result = to_result(output, structured=True, now=NOW)
    OUT.mkdir(exist_ok=True)
    payload = {"structured": result.structured_content, "text": result.content[0].text, "meta": result.meta}
    (OUT / name).write_text(json.dumps(payload, indent=2) + "\n")


def _average(rows: list[dict[str, Any]], keys: list[str]) -> dict[str, float]:
    return {k: round(sum(r[k] for r in rows) / len(rows), 2) for k in keys}


async def _game_logs_with(handler_body: dict[str, Any] | None, **kwargs: Any) -> ToolOutput:
    overrides = {}
    if handler_body is not None:

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=deepcopy(handler_body))

        overrides = {"/games/game_logs": handler}
    api = make_api(FixtureTransport(overrides))
    return await game_logs.run(api, today=lambda: TODAY, **kwargs)


def _coherent_matchups(scenario: str) -> dict[str, Any]:
    """The fixture Matchups are a past game with no pregame injury snapshot, so their limits say
    "Injuries unavailable", while the fresh and stale provenance scenarios report a fresh injury
    read. Where the scenario has one, give each Matchup an available injury section and that read,
    so a card's limits and its footer agree."""

    injuries = load(f"provenance-{scenario}.json")["matchup"]["sources"].get("injuries") or {}
    if injuries.get("status") not in ("fresh", "stale"):
        return {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = load(f"matchup-{request.url.params['game_id']}.json")
        body["experience"]["sections"]["injuries"] = {
            "status": "available",
            "source": "injury_report",
            "context": None,
            "unavailable_reason": None,
        }
        body["freshness"]["injuries"] = injuries
        return httpx.Response(200, json=body)

    return {"/games/matchup": handler}


async def build() -> None:
    api = make_api(FixtureTransport())

    _write("slate.json", await slate.run(api, DATE, cache=SharedCache(), sheet_filters=False))
    # crf04/statsplus#233: the rotation card's overtime game, which the stdio smoke run (DET @ CHA) is not.
    _write("rotation-player.json", await rotation.run(api, "Ausar Thompson", None, 5, None))
    _write(
        "rotation-ot.json",
        await rotation.run(api, None, None, None, None, game="DET @ OKC", date="2026-03-30"),
    )
    # crf04/statsplus#550: a team's `without` split draws the rotation card's split view.
    _write(
        "rotation-split.json",
        await rotation.run(api, None, "Pistons", None, None, without=["Cade Cunningham"]),
    )
    _write(
        "matchup.json", await matchup.run(api, GAME, DATE, PLAYER, cache=SharedCache(), sheet_filters=False)
    )
    # crf04/statsplus#550: the game-wide Matchup (no player) draws the Matchup card's two-column view.
    _write(
        "matchup-game.json",
        await matchup.run(api, GAME, DATE, None, cache=SharedCache(), sheet_filters=False),
    )
    # crf04/statsplus#457: a scheduled Matchup with posted lines, where AST and TOV have no line in CourtAI's data.
    lined = FixtureTransport()
    lined.matchups["0022501151"] = load("matchup-injuries-0022501151.json")
    _write(
        "matchup-no-line.json",
        await matchup.run(make_api(lined), GAME, DATE, PLAYER, cache=SharedCache(), sheet_filters=False),
    )
    # The Unscheduled Matchup variant (crf04/statsplus-mcp#8), with a typo so the closest-match line shows.
    _write(
        "matchup-unscheduled.json",
        await matchup.run(
            api, None, None, "Cade Cuningham", opponent="Charlotte", cache=SharedCache(), sheet_filters=False
        ),
    )

    common = {
        "player": PLAYER,
        "last_n": None,
        "season": None,
        "market": "PTS",
        "send_date_to": False,
        "sheet_filters": False,
        # The /players list a name is checked against (crf04/statsplus#342), as the server reads it.
        "players": make_api(FixtureTransport()).players,
    }
    _write("game-logs.json", await _game_logs_with(None, vs=FILTER, date=DATE, **common))

    body = load("game-logs-cade-cunningham.json")
    rows = sorted(body["game_logs"], key=lambda r: r["GAME_DATE"])
    thin_rows = rows[-3:]
    thin_body = {
        **body,
        "game_logs": thin_rows,
        "averages": [_average(thin_rows, ["MIN", "PTS", "REB", "AST"])],
    }
    _write("game-logs-thin.json", await _game_logs_with(thin_body, vs=None, date=None, **common))

    # A namesake (crf04/statsplus#155): the card keeps the warning that these are not the MEM player's logs.
    _write(
        "game-logs-namesake.json",
        await _game_logs_with(None, vs=FILTER, date=DATE, **{**common, "player": "Cade Cunningham (MEM)"}),
    )

    # A line the user names (crf04/statsplus-mcp#63): legend "Your line", tally "Over line".
    _write("game-logs-user-line.json", await _game_logs_with(None, vs=None, date=None, line=27.5, **common))

    # Games counted against their own closing lines (crf04/statsplus-mcp#76): a tick per bar, legend "Closing line".
    closing_api = make_api(game_logs_with_closing(MIXED_CLOSING_LINES))
    _write(
        "game-logs-closing.json",
        await game_logs.run(closing_api, today=lambda: TODAY, vs=None, date=None, **common),
    )

    # `closing: true` (crf04/statsplus#429): only games with a close count, over a posted line; the 3 without
    # one are faint bars, and the legend and "Beat close" tally say so.
    reb_closes = {date: {"REB": close} for date, close in REB_CLOSING_LINES.items()}
    only_api = make_api(
        game_logs_with_closing(MIXED_CLOSING_LINES, closing_lines=reb_closes, posted_line=POSTED_LINE)
    )
    _write(
        "game-logs-closing-only.json",
        await game_logs.run(
            only_api, today=lambda: TODAY, vs=None, date=None, closing=True, **{**common, "market": "REB"}
        ),
    )

    # Today's posted line (crf04/statsplus#238): one line across every bar, no closing ticks.
    posted_api = make_api(game_logs_with_closing(MIXED_CLOSING_LINES, posted_line=POSTED_LINE))
    _write(
        "game-logs-posted-line.json",
        await game_logs.run(posted_api, today=lambda: TODAY, vs=None, date=None, **common),
    )

    # Sources that disagree (crf04/statsplus#274): one chip per provider and book, Dabble's 29.5 chosen.
    split_api = make_api(game_logs_with_closing(posted_line=POSTED_LINE_SPLIT))
    _write(
        "game-logs-line-sources.json",
        await game_logs.run(split_api, today=lambda: TODAY, vs=None, date=None, **common),
    )

    # A season chosen by name (crf04/statsplus#330): the card says 2026-27 was chosen, the default, the
    # sample and each trailing input.
    next_season = {
        **thin_body,
        "season_game_count": len(thin_rows),
        "season_context": {"selected_season": "2026-27", "published_season": "2025-26"},
        "provenance": load("provenance-next-season.json")["game_logs"],
    }
    _write_as_served(
        "game-logs-selected-season.json",
        await _game_logs_with(next_season, vs=None, date=None, **{**common, "season": "2026-27"}),
    )

    empty_body = {**body, "game_logs": [], "averages": []}
    _write("game-logs-empty.json", await _game_logs_with(empty_body, vs=FILTER, date=DATE, **common))

    # The as-of footer on every card: fresh (one line), stale and unavailable.
    for scenario in ("fresh", "stale", "unavailable"):
        with_block = make_api(FixtureTransport(_coherent_matchups(scenario), provenance=scenario))
        _write_as_served(
            f"slate-as-of-{scenario}.json",
            await slate.run(with_block, DATE, cache=SharedCache(), sheet_filters=False),
        )
        _write_as_served(
            f"matchup-as-of-{scenario}.json",
            await matchup.run(with_block, GAME, DATE, PLAYER, cache=SharedCache(), sheet_filters=False),
        )
        _write_as_served(
            f"game-logs-as-of-{scenario}.json",
            await game_logs.run(with_block, today=lambda: TODAY, vs=FILTER, date=DATE, **common),
        )

    # An empty Slate's get_matchup answer: no markets, so the card draws nothing, footer included.
    empty_slate = {"slate_date": "2026-10-28", "games": []}
    empty = FixtureTransport(
        {"/games/slate": lambda _request: httpx.Response(200, json=empty_slate)}, provenance="fresh"
    )
    _write_as_served(
        "matchup-as-of-empty-slate.json",
        await matchup.run(
            make_api(empty), "CHA @ DET", "2026-10-28", PLAYER, cache=SharedCache(), sheet_filters=False
        ),
    )
    await _targets_and_backtests()
    await _spots()
    await _minutes()
    await _boards()
    await _positions()

    # A full 15-game Slate (crf04/statsplus#107 round 2): it must fit the result cap.
    _write_as_served(
        "slate-as-of-full.json",
        await slate.run(make_api(full_slate()), DATE, cache=SharedCache(), sheet_filters=False),
    )

    # 2026-27 chosen by name (crf04/statsplus#330): the Slate and Matchup cards say so under the title,
    # with each trailing input's season and team games.
    chosen = make_api(selection_api())
    _write_as_served(
        "slate-selected-season.json",
        await slate.run(chosen, DATE, cache=SharedCache(), sheet_filters=False, season="2026-27"),
    )
    _write_as_served(
        "matchup-selected-season.json",
        await matchup.run(
            chosen, GAME, DATE, PLAYER, cache=SharedCache(), sheet_filters=False, season="2026-27"
        ),
    )
    _write_as_served(
        "matchup-unscheduled-selected-season.json",
        await matchup.run(
            chosen,
            None,
            None,
            PLAYER,
            opponent="CHA",
            cache=SharedCache(),
            sheet_filters=False,
            season="2026-27",
        ),
    )


CORNER_3 = backtest.ShotZoneQualifier(
    base="shot_zones", slice_key="Corner 3", comparator="at_or_above", threshold=0.4
)


def _serving(path: str, body: Any, status: int = 200) -> FixtureTransport:
    return FixtureTransport({path: lambda _request: httpx.Response(status, json=deepcopy(body))})


async def _minutes() -> None:
    """The get_minutes card, as served: a view per kind of question, a finished date and a name to choose."""

    slate = load("minutes-slate-2026-12-14.json")
    slate["games"].append({"away": "NYK", "home": "CHA", "tip_at": "2026-12-14T20:00:00-05:00"})
    slate["teams"] |= load("minutes-slate-2026-12-13.json")["teams"]
    two_games = _serving("/minutes/slates/2026-12-14", slate)
    for name, via, arguments in (
        ("slate", two_games, {}),
        ("player", FixtureTransport(), {"player": "Hawkins"}),
        ("asked", FixtureTransport(), {"player": "Hawkins", "without": "Powell"}),
        ("compare", FixtureTransport(), {"players": ["Coby White", "Hawkins", "Scottie Barnes", "Dosunmu"]}),
        ("without", FixtureTransport(), {"without": "Norman Powell"}),
        ("game", FixtureTransport(), {"game": "CHI @ TOR"}),
        ("final", FixtureTransport(), {"date": "2026-12-13"}),
        ("needs-choice", FixtureTransport(), {"player": "Jordan"}),
    ):
        server = build_server(lambda via=via: make_api(via), today=lambda: TODAY, clock=NOW.timestamp)
        async with Client(server, extensions=[APPS]) as client:
            result = await client.call_tool("get_minutes", arguments)
        payload = {
            "structured": result.structured_content,
            "text": result.content[0].text,
            "meta": result.meta,
        }
        (OUT / f"minutes-{name}.json").write_text(json.dumps(payload, indent=2) + "\n")


async def _spots() -> None:
    """The get_spot card (crf04/statsplus#582), as served: every part, an 82-game season with many sources, closing
    lines, and a name to choose."""

    async def served(name: str, via: FixtureTransport, player: str = PLAYER) -> None:
        server = build_server(lambda: make_api(via), today=lambda: TODAY, clock=NOW.timestamp)
        async with Client(server, extensions=[APPS]) as client:
            result = await client.call_tool("get_spot", {"player": player, "date": DATE})
        payload = {
            "structured": result.structured_content,
            "text": result.content[0].text,
            "meta": result.meta,
        }
        (OUT / name).write_text(json.dumps(payload, indent=2) + "\n")

    roster = reports(
        ("Ausar Thompson", "DET", "Questionable", 26.0),
        ("Jalen Duren", "DET", "Out", 28.0),
        ("Shai Gilgeous-Alexander", "DET", "Out", 33.0),
        ("Tobias Harris", "DET", "Out", 14.0),
        ("Paul Reed", "DET", "Out", 9.9),
        ("Brandon Miller", "CHA", "Out", 32.8),
    )
    missed = without({"Jalen Duren": 4, "Shai Gilgeous-Alexander": 7, "Tobias Harris": 0, "Paul Reed": 5})
    await served("spot-full.json", rich_api(**minutes_read(), **roster, **missed))
    await served("spot-closing.json", rich_api(**{"/games/game_logs": closing_logs}))
    await served("spot-needs-choice.json", FixtureTransport(), "Jalen Williams")

    def season(request: httpx.Request) -> httpx.Response:
        body = json.loads(spot_logs(request).content)
        rows = body["game_logs"]
        days = [Date(2025, 10, 21) + timedelta(days=2 * i) for i in range(82)]
        body["game_logs"] = [
            {**rows[i % len(rows)], "GAME_DATE": day.isoformat()} for i, day in enumerate(days)
        ]
        return httpx.Response(200, json=body)

    def many_books(request: httpx.Request) -> httpx.Response:
        body = json.loads(spot_board(request).content)
        books = body["games"][0]["players"][0]["book_lines"]["books"]
        books += [{**books[0], "book": book} for book in ("fanduel", "betmgm", "betrivers", "pinnacle")]
        return httpx.Response(200, json=body)

    await served("spot-season.json", rich_api(**{"/games/game_logs": season, "/games/board": many_books}))


async def _targets_and_backtests() -> None:
    """The Targets and Backtest cards' edge states, as served (crf04/statsplus#154)."""

    failed = {"error": {"code": "operation_failed", "message": "Failed to backtest the target."}}
    _write_as_served(
        "targets-unavailable.json",
        await targets.run(make_api(_serving("/user/targets/8/backtest", failed, 500)), DATE),
    )
    _write_as_served(
        "targets-as-of-stale.json", await targets.run(make_api(FixtureTransport(provenance="stale")), DATE)
    )
    # The CHA Target's saved Backtest (15 player-games) served as a Draft's preview.
    full = load("targets-backtest-7.json")
    full["target"]["stat_preferences"] = {"columns": ["PTS", "PRA", "PTS/36", "TS%"], "graded_by": "PTS"}
    _write_as_served(
        "backtest-full.json",
        await backtest.run(
            make_api(_serving("/user/targets/preview", full)), opponent="CHA", qualifiers=[CORNER_3]
        ),
    )
    empty = {**load("targets-preview-okc.json"), "players": [], "games_considered": {"played": 12, "kept": 0}}
    _write_as_served(
        "backtest-empty.json",
        await backtest.run(
            make_api(_serving("/user/targets/preview", empty)), opponent="OKC", qualifiers=[CORNER_3]
        ),
    )
    _write_as_served(
        "backtest-needs-choice.json",
        await backtest.run(
            make_api(),
            opponent="OKC",
            qualifiers=[CORNER_3],
            defender=backtest.Defender(name="Williams", comparator="under", minutes=20),
        ),
    )


async def _boards() -> None:
    """The get_board hit rates card's edge states (crf04/statsplus#656), as served, from the record fixture of
    tests/test_board_record.py: one game live and one to come, long names with a status, namesakes, a sample under
    10, no games and one game played, one game, a long stat name, no line, and answers that draw nothing. The full
    slate is real rows from production (not built here: see the pull request)."""

    plain = load("board-2026-10-29-pts.json")

    async def served(name: str, arguments: dict[str, Any], counted: dict[str, Any] | None) -> None:
        via = record_api(plain, counted)
        server = build_server(lambda: make_api(via), today=lambda: TODAY, clock=BOARD_NOW.timestamp)
        async with Client(server, extensions=[APPS]) as client:
            result = await client.call_tool("get_board", {"date": "2026-10-29", **arguments})
        payload = {
            "structured": result.structured_content,
            "text": result.content[0].text,
            "meta": result.meta,
        }
        (OUT / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n")

    record_call = {"market": "PTS", "record": True}
    edges = with_record(plain)
    long_rows = [
        ("Nickeil Alexander-Walker", "Questionable", (4, 5), (8, 10), (21, 30)),
        ("Kentavious Caldwell-Pope", "Doubtful", (1, 5), (2, 10), (9, 31)),
        ("Shai Gilgeous-Alexander", "Probable", (5, 5), (9, 10), (27, 30)),
        ("Giannis Antetokounmpo", "Out", (3, 5), (6, 10), (17, 28)),
        ("Jalen Williams", None, (2, 5), (5, 10), (14, 30)),
        ("Jalen Williams", None, (1, 1), (1, 1), (1, 1)),  # a namesake on the other team, one game played
    ]
    template = edges["games"][1]["players"][0]
    for i, (name, status, *windows) in enumerate(long_rows):
        edges["games"][i % 2]["players"].append(
            template
            | {
                "player_id": 9_000_000 + i,
                "name": name,
                "team": ("BOS", "LAL", "BKN", "GSW", "BKN", "LAL")[i],
                "injury_status": status,
                "record": record(21.5, "dabble", 20.0, *windows),
            }
        )
    await served("board-edges", record_call, edges)
    alone = with_record(plain)
    alone["games"] = alone["games"][1:]
    await served("board-one-game", record_call | {"game": "GSW @ LAL"}, alone)
    await served("board-long-stat", {"market": "PRA", "record": True}, with_record(plain))
    none = deepcopy(plain)
    for game in none["games"]:
        game["players"] = [p | {"record": None} for p in game["players"]]
    await served("board-no-line", record_call, none)
    # Answers an Apps host still mounts the card for, which must draw nothing.
    await served("board-plain", {"market": "PTS"}, with_record(plain))
    await served("board-unavailable", record_call, None)


async def _positions() -> None:
    """The defense by position card with five columns of thirty teams (the fixture /api trims each row to four),
    one of them too thin to read and one team unranked, and a Base that draws nothing."""

    body = load("position-defense-group.json")
    codes = [f"T{n:02d}" for n in range(1, 31)]
    body["split"] = "depth"
    body["rows"] = [
        {
            "position": position,
            "stat": stat,
            "teams": [
                {
                    "tricode": codes[(rank * 7 + shift * 11) % 30],
                    "rank": None if position == "SF" and rank == 30 else rank,
                    "vs_expected": None if position == "SF" and rank == 30 else (rank - 15.5) / 60,
                    "allowed_per_game": 1.1 if (position == "C" and stat == "3PM") or stat == "STL" else 21.4,
                    "games": 33,
                }
                for rank in range(30, 0, -1)
            ],
        }
        for stat in ("PTS", "REB", "AST", "3PM", "PRA", "STL", "FG2A")
        for shift, position in enumerate(("PG", "SG", "SF", "PF", "C", "All"))
    ]
    via = _serving("/teams/position-defense", body)
    for name, arguments in (
        ("five", {"base": "Five positions"}),
        ("thin", {"base": "Five positions", "metric": "3PM"}),
        ("other-base", {"base": "Shot zones"}),
    ):
        server = build_server(lambda: make_api(via), today=lambda: TODAY, clock=NOW.timestamp)
        async with Client(server, extensions=[APPS]) as client:
            result = await client.call_tool("get_defense_ranks", arguments)
        payload = {
            "structured": result.structured_content,
            "text": result.content[0].text,
            "meta": result.meta,
        }
        (OUT / f"positions-{name}.json").write_text(json.dumps(payload, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(build())
