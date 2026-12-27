"""Play-by-play season averages in Target Average Qualifiers (crf04/statsplus#563, crf04/statsplus-mcp#322).

The backend's catalogue gains 20 Qualifier-only codes: an Average Qualifier names them, a stat column never does.
"""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PBP_CODES = [
    "xEFG%", "UAST_FG%", "AND1%", "2PT_DIST", "3PT_DIST", "SFD", "2PT_SFD", "3PT_SFD", "AST_PTS",
    "PUTBACK_PTS", "2ND_CH_PTS", "PEN_PTS", "SELF_OREB", "LIVE_TOV", "DEAD_TOV", "BP_TOV", "LB_TOV",
    "BP_STL", "LB_STL", "REC_BLK",
]  # fmt: skip

SFD = {"base": "season_average", "stat": "SFD", "comparator": "at_or_above", "threshold": 5}
UAST = {"base": "season_average", "stat": "UAST_FG%", "comparator": "at_or_above", "threshold": 50}
SHOT_QUALITY = {"base": "season_average", "stat": "xEFG%", "comparator": "at_or_below", "threshold": 1000}


def text_of(result) -> str:
    return result.content[0].text


def _preview(qualifiers: list[dict]) -> FixtureTransport:
    body = load("targets-preview-okc.json")
    body["target"]["qualifiers"] = qualifiers
    body["target"]["title"] = "SFD avg ≥ 5 vs OKC"
    for player in body["players"]:
        player["shares"] = [
            {"base": "season_average", "slice_key": None, "share": None, "league_average_share": None}
            for _ in qualifiers
        ]
    return FixtureTransport({"/user/targets/preview": lambda request: httpx.Response(200, json=body)})


async def test_a_draft_with_play_by_play_averages_is_sent_as_given_and_read_with_labels(call):
    qualifiers = [SFD, UAST, SHOT_QUALITY]
    via = _preview(qualifiers)

    result = await call("backtest_draft_target", {"opponent": "OKC", "qualifiers": qualifiers}, via=via)

    assert not result.is_error, text_of(result)
    assert via.preview_bodies() == [{"opponent": "OKC", "qualifiers": qualifiers, "season": "2025-26"}]
    assert result.structured_content["draft"]["qualifiers"] == [
        {
            "base": "Season average",
            "slice": "Shooting fouls drawn (SFD)",
            "rule": "≥ 5",
            "league_share": None,
        },
        {
            "base": "Season average",
            "slice": "Unassisted FG% (UAST_FG%)",
            "rule": "≥ 50",
            "league_share": None,
        },
        {"base": "Season average", "slice": "Shot quality (xEFG%)", "rule": "≤ 1000", "league_share": None},
    ]
    assert (
        "Qualifiers: Season average Shooting fouls drawn (SFD) ≥ 5; Season average Unassisted FG% (UAST_FG%) "
        "≥ 50; Season average Shot quality (xEFG%) ≤ 1000;"
    ) in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize(
    "draft",
    [
        {"qualifiers": [{**SFD, "threshold": 1000.5}]},
        {"qualifiers": [{**SFD, "stat": "SFD/36"}]},
        {"qualifiers": [SFD], "columns": ["SFD"]},
        {"qualifiers": [SFD], "columns": ["PTS"], "graded_by": "SFD"},
    ],
    ids=["threshold over 1000", "no per-36 variant", "not a column", "not graded_by"],
)
@pytest.mark.parametrize("tool", ["backtest_draft_target", "save_target"])
async def test_a_play_by_play_code_outside_an_average_qualifier_is_refused_before_any_request(
    call, transport, tool, draft
):
    result = await call(tool, {"opponent": "OKC", **draft})

    assert result.is_error
    assert transport.requests == []


async def test_the_average_qualifier_schema_offers_every_play_by_play_code_and_the_columns_none(
    server_for, transport
):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    for name in ("backtest_draft_target", "save_target"):
        schema = tools[name].input_schema
        average = schema["$defs"]["SeasonAverageQualifier"]["properties"]
        assert [code for code in average["stat"]["enum"] if code in PBP_CODES] == PBP_CODES
        assert average["threshold"]["maximum"] == 1000
        columns = json.dumps(schema["properties"]["columns"]) + json.dumps(schema["properties"]["graded_by"])
        assert not any(f'"{code}"' in columns for code in PBP_CODES)
        description = tools[name].description + json.dumps(schema)
        for scale in ("0-100", "up to 150", "feet", "per game"):
            assert scale in description, (name, scale)


async def test_save_target_posts_a_play_by_play_average_and_reads_it_back_with_its_label(call, transport):
    saved = {
        "success": True,
        "target": {
            "id": 41,
            "opponent": "OKC",
            "title": "SFD avg ≥ 5 vs OKC",
            "note": None,
            "conditions": {"from": None, "to": None, "player_minutes": None},
            "stat_preferences": None,
            "qualifiers": [SFD],
            "created_at": "2026-10-19T12:00:00Z",
            "updated_at": "2026-10-19T12:00:00Z",
        },
    }
    via = FixtureTransport({"/user/targets": lambda request: httpx.Response(201, json=saved)})

    result = await call("save_target", {"opponent": "Thunder", "qualifiers": [SFD]}, via=via)

    assert not result.is_error, text_of(result)
    posted = [
        json.loads(r.content)
        for r in via.requests
        if r.method == "POST" and r.url.path == "/api/user/targets"
    ]
    assert posted == [{"opponent": "OKC", "qualifiers": [SFD]}]
    assert text_of(result).splitlines()[0] == (
        "Saved the Target 'SFD avg ≥ 5 vs OKC' (opponent OKC; Qualifiers: Season average Shooting fouls drawn "
        "(SFD) ≥ 5; Conditions: none)."
    )
    assert result.structured_content["target"]["qualifiers"] == [
        {"base": "Season average", "slice": "Shooting fouls drawn (SFD)", "rule": "≥ 5"}
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_get_targets_prints_a_saved_play_by_play_average_with_its_label(call):
    resolve = load("targets-resolve-2026-04-10.json")
    resolve["targets"][0]["target"]["qualifiers"] = [
        {"base": "season_average", "stat": "2PT_DIST", "comparator": "at_or_below", "threshold": 6.5},
        {"base": "season_average", "stat": "REC_BLK", "comparator": "at_or_above", "threshold": 0.4},
    ]
    via = FixtureTransport({"/user/targets/resolve": lambda request: httpx.Response(200, json=resolve)})

    result = await call("get_targets", {"date": "2026-04-10", "opponent": "CHA"}, via=via)

    assert not result.is_error, text_of(result)
    assert result.structured_content["targets"][0]["qualifiers"] == [
        {"base": "Season average", "slice": "2PT distance (2PT_DIST)", "rule": "≤ 6.5"},
        {"base": "Season average", "slice": "Blocks recovered (REC_BLK)", "rule": "≥ 0.4"},
    ]
    assert (
        "Qualifiers: Season average 2PT distance (2PT_DIST) ≤ 6.5; Season average Blocks recovered (REC_BLK) ≥ 0.4)"
    ) in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []
