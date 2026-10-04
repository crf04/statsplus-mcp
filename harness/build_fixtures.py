"""Build real, tool-shaped structuredContent fixtures for the card render harness.

Calls the tool `run()` functions directly against `tests/fixtures` (through
`FixtureTransport`), so the harness renders cards from data shaped exactly
like the real server's `structuredContent` — including the empty and thin
(<5 games) game-log states, which the fixture `/api` cannot produce on its
own since it always serves the same 11-row fixture regardless of the query.
It also writes the Unscheduled Matchup variant of the Matchup card, which the
stdio smoke run (a dated game Matchup) does not produce, and the as-served
variants of each card carrying the as-of footer (`<card>-as-of-<scenario>.json`)
under the fresh, stale and unavailable provenance scenarios (crf04/statsplus#107).

Run: `.venv/bin/python harness/build_fixtures.py`. Writes harness/fixtures/*.json.
"""

from __future__ import annotations

import asyncio
import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from fixture_api import NOW, TODAY, FixtureTransport, load, make_api  # noqa: E402
from statsplus_mcp.results import ToolOutput, to_result  # noqa: E402
from statsplus_mcp.tools import game_logs, matchup, slate  # noqa: E402
from statsplus_mcp.tools.game_logs import VsFilter  # noqa: E402

OUT = HERE / "fixtures"
DATE = "2026-04-10"
GAME = "DET @ CHA"
PLAYER = "Cade Cunningham"
FILTER = [VsFilter(filter="Play type: PnR ball handler", ranks=[1, 8])]


def _write(name: str, output: ToolOutput) -> None:
    """The same {structured, text} shape harness/smoke_stdio.py saves to out/*.json."""

    OUT.mkdir(exist_ok=True)
    (OUT / name).write_text(json.dumps({"structured": output.data, "text": output.text}, indent=2) + "\n")


def _write_as_served(name: str, output: ToolOutput) -> None:
    """What the server actually sends: `to_result` adds the as-of footer to the text and
    `provenance`/`data_as_of` to the structured content."""

    result = to_result(output, structured=True, now=NOW)
    OUT.mkdir(exist_ok=True)
    payload = {"structured": result.structured_content, "text": result.content[0].text}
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


def _full_slate() -> FixtureTransport:
    """A 15-game Slate whose Matchups each send the QA backend's real ~22,000-character block."""

    body = load("slate-2026-04-10.json")
    body["games"] = [{**body["games"][0], "game_id": f"00225012{i:02d}"} for i in range(15)]
    one = load("matchup-0022501151.json")
    return FixtureTransport(
        {
            "/games/slate": lambda _request: httpx.Response(200, json=deepcopy(body)),
            "/games/matchup": lambda _request: httpx.Response(200, json=deepcopy(one)),
        },
        provenance="qa-full-slate",
    )


async def build() -> None:
    api = make_api(FixtureTransport())

    _write("slate.json", await slate.run(api, DATE, sheet_filters=False))
    _write("matchup.json", await matchup.run(api, GAME, DATE, PLAYER, sheet_filters=False))
    # The Unscheduled Matchup variant (crf04/statsplus-mcp#8), with a typo so the closest-match line shows.
    _write(
        "matchup-unscheduled.json",
        await matchup.run(api, None, None, "Cade Cuningham", opponent="Charlotte", sheet_filters=False),
    )

    common = {
        "player": PLAYER,
        "last_n": None,
        "season": None,
        "market": "PTS",
        "send_date_to": False,
        "sheet_filters": False,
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

    empty_body = {**body, "game_logs": [], "averages": []}
    _write("game-logs-empty.json", await _game_logs_with(empty_body, vs=FILTER, date=DATE, **common))

    # The as-of footer on every card: fresh (one line), stale and unavailable.
    for scenario in ("fresh", "stale", "unavailable"):
        with_block = make_api(FixtureTransport(_coherent_matchups(scenario), provenance=scenario))
        _write_as_served(
            f"slate-as-of-{scenario}.json", await slate.run(with_block, DATE, sheet_filters=False)
        )
        _write_as_served(
            f"matchup-as-of-{scenario}.json",
            await matchup.run(with_block, GAME, DATE, PLAYER, sheet_filters=False),
        )
        _write_as_served(
            f"game-logs-as-of-{scenario}.json",
            await game_logs.run(with_block, today=lambda: TODAY, vs=FILTER, date=DATE, **common),
        )

    # An empty Slate's get_matchup answer: no markets, but the Slate's own as-of footer.
    empty_slate = {"slate_date": "2026-10-28", "games": []}
    empty = FixtureTransport(
        {"/games/slate": lambda _request: httpx.Response(200, json=empty_slate)}, provenance="fresh"
    )
    _write_as_served(
        "matchup-as-of-empty-slate.json",
        await matchup.run(make_api(empty), "CHA @ DET", "2026-10-28", PLAYER, sheet_filters=False),
    )
    # A full 15-game Slate (crf04/statsplus#107 round 2): it must fit the result cap.
    _write_as_served(
        "slate-as-of-full.json", await slate.run(make_api(_full_slate()), DATE, sheet_filters=False)
    )


if __name__ == "__main__":
    asyncio.run(build())
