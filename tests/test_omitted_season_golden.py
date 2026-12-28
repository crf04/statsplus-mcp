"""With no season chosen, every tool answers byte for byte as it did before crf04/statsplus#330.

`tests/fixtures/golden/omitted-season.json` holds each call's text and structured content, recorded
from origin/main before Selected Season wording landed. Regenerate it only for an intended change to
an omitted-season answer: `STATSPLUS_UPDATE_GOLDEN=1 .venv/bin/python -m pytest tests/test_omitted_season_golden.py`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from fixture_api import FixtureTransport
from test_save import SET_ARGUMENTS, TARGET_ARGUMENTS, saved_response
from test_tools import CALLS, tool_name

pytestmark = pytest.mark.anyio

GOLDEN = Path(__file__).parent / "fixtures" / "golden" / "omitted-season.json"
SAVED_TARGET = {"success": True, "target": {"id": 41, "title": "OKC vs Corner 3 ≥ 40%"}}
OMITTED = {
    # get_defense_ranks, get_spot, get_bet_links, get_minutes and the watchlist tools came after crf04/statsplus#330, like
    # get_board (test_defense_ranks.py, test_spot.py, test_minutes.py, test_watchlist.py); the watchlist and
    # the minutes read take no season.
    **{
        key: arguments
        for key, arguments in CALLS.items()
        if key
        not in (
            "get_defense_ranks",
            "get_position_defense",
            "get_spot",
            "get_bet_links",
            "get_minutes",
            "get_watchlist",
            "watch_players",
            "unwatch_players",
            "get_changes",
            "update_target",
            "delete_target",
        )
    },
    "get_rotation_player": {"player": "Ausar Thompson"},
    "get_rotation_team": {"team": "Pistons"},
    "get_rotation_game": {"game": "DET @ CHA", "date": "2026-04-10"},
    "save_filter_set": {key: value for key, value in SET_ARGUMENTS.items() if key != "season"},
    "save_target": {key: value for key, value in TARGET_ARGUMENTS.items() if key != "season"},
}
# Every tool with a stale-source footer; the game-log tools also on a season the calendar has left.
SCENARIOS = {"mixed-pool": list(OMITTED), "past-season": ["query_game_logs", "save_filter_set"]}


def name_of(key: str) -> str:
    return "get_rotation" if key.startswith("get_rotation") else tool_name(key)


def transport(provenance: str | None) -> FixtureTransport:
    return FixtureTransport(
        {
            "/user/saved-filter-sets": saved_response(),
            "/user/targets": lambda request: (
                httpx.Response(201, json=SAVED_TARGET) if request.method == "POST" else None
            ),
        },
        provenance=provenance,
    )


async def answers(call) -> dict[str, dict]:
    recorded = {}
    for scenario, keys in SCENARIOS.items():
        for key in keys:
            result = await call(name_of(key), OMITTED[key], via=transport(scenario))
            recorded[f"{scenario}:{key}"] = {
                "is_error": bool(result.is_error),
                "text": [c.text for c in result.content],
                "structured": result.structured_content,
            }
    return recorded


async def test_every_tool_answers_an_omitted_season_exactly_as_before(call, server_for):
    tools = {t.name for t in await server_for(FixtureTransport()).list_tools()}
    # publish_report takes no season: each card call it reruns answers as that tool does (test_reports.py).
    # get_board takes none either and came after crf04/statsplus#330 (test_board.py), as did get_defense_ranks
    # and the Target edit and delete (test_target_edit.py), whose `season` only finds a new defender.
    assert {name_of(key) for key in OMITTED} == tools - {
        "publish_report",
        "get_board",
        "get_bet_links",
        "get_defense_ranks",
        "get_position_defense",
        "get_spot",
        "get_minutes",
        "get_watchlist",
        "watch_players",
        "unwatch_players",
        "get_changes",
        "update_target",
        "delete_target",
    }

    recorded = await answers(call)
    if os.environ.get("STATSPLUS_UPDATE_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(recorded, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    assert recorded == json.loads(GOLDEN.read_text())
