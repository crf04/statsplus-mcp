"""The five tools over an in-process MCP client, against the fixture /api."""

from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qsl

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS
from statsplus_mcp.tools import defense_ranks, matchup

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
CALLS = {
    "get_slate": {"date": DATE},
    "get_matchup": {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"},
    "get_matchup_game": {"game": "DET @ CHA", "date": DATE},
    "get_matchup_unscheduled": {"player": "Cade Cunningham", "opponent": "Charlotte"},
    "get_matchup_unscheduled_team": {"team": "Pistons", "opponent": "Hornets"},
    "query_game_logs": {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}],
        "date": DATE,
    },
    "get_targets": {"date": DATE},
    "get_injuries": {"date": DATE},
    "get_on_off": {"team": "Nuggets", "off": ["Nikola Jokic"]},
    "get_season_stats": {"player": "Nikola Jokic", "season": "2023-24"},
    "get_defense_ranks": {"base": "Shot zones"},
    "get_injury_scenarios": {"date": DATE},
    "get_spot": {"player": "Cade Cunningham", "date": DATE},
    "get_minutes": {},
    "get_watchlist": {},
    "watch_players": {"players": ["Jayson Tatum", "Jalen Brunson", "Jalen Williams", "Nobody Atall"]},
    "unwatch_players": {"players": ["Jayson Tatum", "Luka Doncic", "Jalen Williams", "Nobody Atall"]},
    "get_changes": {"date": "2026-12-17"},
    "update_target": {"target_id": 7, "title": "CHA vs P&R ball handler ≥ 30%", "from_date": "2026-02-01"},
    "delete_target": {"target_id": 7, "title": "CHA vs P&R ball handler ≥ 30%"},
    "backtest_draft_target": {
        "opponent": "OKC",
        "qualifiers": [
            {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
        ],
        "defender": {"name": "Chet Holmgren", "comparator": "under", "minutes": 20},
    },
}


def tool_name(key: str) -> str:
    return "get_matchup" if key.startswith("get_matchup") else key


def text_of(result) -> str:
    return result.content[0].text


# --- every tool -------------------------------------------------------------


SHEET_CALLS = {
    **CALLS,
    "query_game_logs": {
        **CALLS["query_game_logs"],
        "vs": [{"row": "sheet:play_types:PRBallHandler:PTS", "ranks": [1, 8]}],
    },
}


@pytest.mark.parametrize("sheet_filters", [False, True])
@pytest.mark.parametrize("key", list(CALLS))
async def test_every_structured_value_appears_in_the_text(call, key, sheet_filters):
    arguments = (SHEET_CALLS if sheet_filters else CALLS)[key]
    result = await call(tool_name(key), arguments, sheet_filters=sheet_filters, send_date_to=sheet_filters)
    assert not result.is_error, text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


def test_parity_finds_a_number_only_in_its_labelled_context():
    scale = "Opponent ranks: 1-30, 1 = allows the most of the metric."
    assert missing_from_text({"opponent_rank": 30}, scale) == ["$.opponent_rank=30"]
    assert missing_from_text({"opponent_rank": 30}, scale + " CHA ranks 30 in rebounds") == []
    assert missing_from_text({"PTS": 31}, "PTS 3; MIN 31") == ["$.PTS=31"]
    assert missing_from_text({"ranks": [1, 8]}, "the 8 that allow the most, ranks 11-18") == [
        "$.ranks=[1, 8]"
    ]


async def test_parity_catches_a_rank_dropped_from_the_text(call):
    result = await call("get_slate", {"date": DATE})
    text = text_of(result)
    assert missing_from_text(result.structured_content, text) == []
    dropped = text.replace("Isolation 14% (+0.1 SD; CHA ranks 25, +12% vs league)", "Isolation 14%")
    assert dropped != text
    assert any(
        m.startswith("$.top[0].bases[2].slices[1]: no line states all of")
        for m in missing_from_text(result.structured_content, dropped)
    )


def test_parity_checks_each_entry_on_its_own_line():
    drivers = {
        "drivers": [
            {"slice": "Handoff", "filter_match": "nearest", "nearest_reason": "ranks efficiency"},
            {"slice": "Isolation", "filter_match": "nearest", "nearest_reason": "ranks efficiency"},
        ]
    }
    both = "Handoff; nearest filter (ranks efficiency).\nIsolation; nearest filter (ranks efficiency)."
    assert missing_from_text(drivers, both) == []
    # "nearest" and the reason still appear in the text, but not on the Handoff driver's line.
    dropped = "Handoff; filter.\nIsolation; nearest filter (ranks efficiency)."
    assert missing_from_text(drivers, dropped) == [
        "$.drivers[0]: no line states all of ['filter_match', 'nearest_reason', 'slice']"
    ]


@pytest.mark.parametrize("sheet_filters", [False, True])
@pytest.mark.parametrize("key", ["get_matchup", "get_matchup_game", "get_slate"])
async def test_parity_catches_one_drivers_filter_wording_dropped(call, key, sheet_filters):
    result = await call(tool_name(key), SHEET_CALLS[key], sheet_filters=sheet_filters)
    text = text_of(result)
    wording = "exact filter: " if sheet_filters else "nearest filter: "
    assert text.count(wording) > 1  # other entries keep the same wording
    dropped = text.replace(wording, "filter: ", 1)
    assert missing_from_text(result.structured_content, text) == []
    assert any("no line states all of" in m for m in missing_from_text(result.structured_content, dropped))


async def test_parity_catches_one_drivers_nearest_reason_dropped(call):
    result = await call("get_matchup", CALLS["get_matchup"])
    text = text_of(result)
    reason = (
        "(Less Than 10 ft filter ranks 2PT makes allowed per 48; "
        "the Matchup ranked Restricted area field goals made allowed per 48)"
    )
    assert text.count(reason) == 1
    dropped = text.replace(reason, "", 1)
    assert "$.markets[0].drivers[3]: no line" in " ".join(
        missing_from_text(result.structured_content, dropped)
    )


@pytest.mark.parametrize("key", list(CALLS))
async def test_structured_content_only_for_an_apps_client(call, key):
    with_apps = await call(tool_name(key), CALLS[key], apps=True)
    plain = await call(tool_name(key), CALLS[key], apps=False)
    assert with_apps.structured_content is not None
    assert plain.structured_content is None
    assert strip_opening(text_of(plain)) == strip_opening(text_of(with_apps))


@pytest.mark.parametrize("key", list(CALLS))
async def test_results_stay_well_under_the_size_limit(call, key):
    result = await call(tool_name(key), CALLS[key])
    assert not result.is_error, text_of(result)
    assert result.structured_content is not None
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    # An Unscheduled Matchup reads all 15 scoreable markets, as the route sends them, each with the opponent's
    # rank in every slice of his Diet (~35k chars). A Slate lists each ranked player's whole Diet in three
    # Bases (~5k chars each), so up to ten stay under a third.
    # The team view lists both defenses' full Defense Sheets (crf04/statsplus#462): ~52 slices here
    # (~28k chars), ~80 on a production sheet (~40k); its budget is the same third, 50k chars.
    # A Base's every row for all 30 teams (crf04/statsplus#473): 15 shot-zone rows here (~50k chars); a larger
    # Base renders whole rows up to its own budget and names the rest.
    matchup = key in ("get_matchup", "get_matchup_unscheduled", "get_matchup_game")
    if key == "get_defense_ranks":
        assert size < defense_ranks.BUDGET
        return
    assert size < MAX_RESULT_CHARS / (3 if key == "get_slate" or matchup else 5)


@pytest.mark.parametrize("key", list(CALLS))
async def test_game_ids_never_reach_the_model(call, key):
    result = await call(tool_name(key), CALLS[key])
    blob = text_of(result) + json.dumps(result.structured_content)
    assert "0022501151" not in blob and "game_id" not in blob
    # Canonical player ids stay server-side, including the Backtest fixture's players and defender.
    backtest_ids = ("2544", "1628991", "1631096", "0022500584", "0022500120", "0022500333", "0022500900")
    for identity in ("1630595", *backtest_ids, "canonical_id", "player_id"):
        assert identity not in blob


async def test_an_invalid_date_is_refused_before_any_call(call, transport):
    result = await call("get_slate", {"date": "April 10"})
    assert result.is_error
    assert transport.requests == []


async def test_backend_errors_come_back_as_tool_errors(call):
    failing = FixtureTransport(
        {
            "/user/targets/resolve": lambda r: httpx.Response(
                401, json={"error": {"code": "invalid_token", "message": "x"}}
            )
        }
    )
    result = await call("get_targets", {}, via=failing)
    assert result.is_error
    assert "invalid_token" in text_of(result)


async def test_tools_are_read_only_and_describe_what_they_cannot_answer(server_for, transport):
    tools = await server_for(transport).list_tools()
    assert {t.name for t in tools} == {
        "get_slate",
        "get_matchup",
        "query_game_logs",
        "get_targets",
        "backtest_draft_target",
        "get_injuries",
        "get_on_off",
        "get_injury_scenarios",
        "get_rotation",
        "get_season_stats",
        "get_board",
        "get_defense_ranks",
        "get_spot",
        "get_minutes",
        "get_watchlist",
        "watch_players",
        "unwatch_players",
        "get_changes",
        "save_target",
        "save_filter_set",
        "publish_report",
        "update_target",
        "delete_target",
    }
    for tool in tools:
        assert "Cannot answer" in tool.description
        if tool.name == "get_slate":
            assert "bottom 10" in tool.description
            assert "only when the user asks about unfavourable matchups" in tool.description
        assert "picks" in tool.description and "probabilities" in tool.description
        # Only the three creates, the Target edit and delete, the two watchlist edits and get_changes, which
        # records the last check, write (crf04/statsplus#255, #342, #558, #600); test_save.py pins their annotations.
        assert tool.annotations.read_only_hint is (
            tool.name
            not in (
                "save_target",
                "save_filter_set",
                "publish_report",
                "update_target",
                "delete_target",
                "watch_players",
                "unwatch_players",
                "get_changes",
            )
        )
        # A Backtest covers a season and on/off splits a season, not a Slate date (crf04/statsplus#103: no
        # `date` argument). get_rotation takes one only to name a game (`game` + `date`, crf04/statsplus#233).
        # A saved Target or Filter Set is timeless: neither takes a Slate date. A report's date is in its
        # document, and each card call carries its own. Editing or deleting a saved Target takes none either.
        assert ("date" in tool.input_schema["properties"]) is (
            tool.name
            not in (
                "backtest_draft_target",
                "get_on_off",
                "get_season_stats",
                "get_defense_ranks",
                "save_target",
                "save_filter_set",
                "publish_report",
                "update_target",
                "delete_target",
                "get_watchlist",
                "watch_players",
                "unwatch_players",
            )
        )


# --- get_slate --------------------------------------------------------------


def _cade(data):
    return next(e for e in data["top"] if e["player"] == "Cade Cunningham")


def _base(entry, label):
    return next(b for b in entry["bases"] if b["base"] == label)


def _slice(entry, base, label):
    return next(s for s in _base(entry, base)["slices"] if s["slice"] == label)


async def test_slate_shape_and_parallel_matchups(call, transport):
    result = await call("get_slate", {"date": DATE})
    data = result.structured_content
    assert set(data) >= {"date", "games", "game_count", "top", "excluded_thin", "limits", "score_window"}
    assert data["ranking"] == "player"
    assert data["games"] == [
        {
            "label": "DET @ CHA",
            "tip": None,
            "state": "final",
            "injury_counts": {"Out": 2, "Doubtful": 0, "Questionable": 1, "Probable": 0, "Available": 1},
        },
        {"label": "BOS @ WAS", "tip": None, "state": "final", "injury_counts": None},
    ]
    assert transport.paths().count("/api/games/matchup") == 2
    first = data["top"][0]
    assert set(first) == {
        "player",
        "team",
        "opponent",
        "game",
        "home",
        "season_scoring",
        "score",
        "bases",
    }
    assert {k: v for k, v in first.items() if k != "bases"} == {
        "player": "Cade Cunningham",
        "team": "DET",
        "opponent": "CHA",
        "game": "DET @ CHA",
        "home": False,
        "season_scoring": 25.8,
        "score": {"value": 0.08, "label": "+8% vs league (favourable)"},
    }
    assert [b["base"] for b in first["bases"]] == ["Shot types", "Shot zones", "Play types"]
    assert [b["component"] for b in first["bases"]] == [
        {"value": 0.05, "label": "+5% vs league (favourable)", "thin": False},
        {"value": 0.07, "label": "+7% vs league (favourable)", "thin": False},
        {"value": 0.12, "label": "+12% vs league (favourable)", "thin": False},
    ]
    assert [set(b) - {"base", "component", "slices", "driver"} for b in first["bases"]] == [
        {"larger_against"},  # Shot types: Pull-ups 47% x -15% pulls against his +8% score
        set(),
        set(),
    ]
    assert _base(first, "Play types")["driver"] == {
        "slice": "PnR ball handler",
        "metric": "PnR ball handler points allowed per 48",
        "opponent_rank": 26,  # CHA's backend rank passes through (30 = allows the most).
        "vs_league": "+14%",
        "diet_share": "37%",
        "contribution": "+5%",
        "filter": "Play type: PnR ball handler",
        "filter_match": "exact",
    }
    text = text_of(result)
    assert "1. Cade Cunningham (DET away at CHA, DET @ CHA, 25.8 PPG): +8% vs league (favourable)." in text
    assert "5. Jordan Poole (WAS home vs BOS, BOS @ WAS, 20.5 PPG)" in text


async def test_slate_ranks_players_by_their_blend_and_counts_thin(call):
    data = (await call("get_slate", {"date": DATE})).structured_content
    top = data["top"]
    # Each player once, by his Season PTS Blend, highest first.
    assert [(e["player"], e["score"]["value"]) for e in top] == [
        ("Cade Cunningham", 0.08),
        ("Jaylen Brown", 0.0733),
        ("Jalen Duren", 0.0633),
        ("Jayson Tatum", 0.04),
        ("Jordan Poole", 0.02),
        ("LaMelo Ball", 0.0133),
    ]
    # Favourable only: Miles Bridges' Blend is -0.0033, so he is in the bottom list instead. Ron Holland II's
    # is thin: counted, never listed.
    assert all(e["player"] not in ("Miles Bridges", "Ron Holland II") for e in top)
    assert [(e["player"], e["score"]) for e in data["bottom"]] == [
        ("Miles Bridges", {"value": -0.0033, "label": "-0.3% vs league (unfavourable)"})
    ]
    assert data["excluded_thin"] == 1
    assert "A low-confidence score is excluded from the ranking." in data["limits"]
    assert "rank_in_base" not in json.dumps(top)
    # Points only: Cade's favourable AST component via Assist locations is not a strip.
    assert {b["base"] for e in top for b in e["bases"]} == {"Shot types", "Shot zones", "Play types"}


def _extra_players(transport, blends):
    """Copies of Jalen Duren named "Extra NN" with these Season PTS Blends, added to DET @ CHA."""

    matchup = load("matchup-0022501151.json")
    duren = next(p for p in matchup["players"] if p["name"] == "Jalen Duren")
    for n, blend in enumerate(blends):
        extra = json.loads(json.dumps(duren))
        extra["name"] = f"Extra {n:02d}"
        extra["scores"]["PTS"]["season"]["blend"] = {"value": blend, "thin": False}
        matchup["players"].append(extra)
    transport.matchups["0022501151"] = matchup


async def test_slate_returns_exactly_the_top_ten_players(call):
    transport = FixtureTransport()
    # Twelve favourable players above the fixture's six: Extra 00 (+20%) down to Extra 11 (+9%).
    _extra_players(transport, [round(0.2 - 0.01 * n, 2) for n in range(12)])
    data = (await call("get_slate", {"date": DATE}, via=transport)).structured_content
    assert [e["player"] for e in data["top"]] == [f"Extra {n:02d}" for n in range(10)]
    assert [e["score"]["value"] for e in data["top"]][-1] == 0.11


async def test_slate_returns_exactly_the_bottom_ten_players_least_favourable_first(call):
    transport = FixtureTransport()
    # Twelve unfavourable players below Miles Bridges (-0.33%): Extra 00 (-20%) up to Extra 11 (-9%).
    _extra_players(transport, [round(-0.2 + 0.01 * n, 2) for n in range(12)])
    result = await call("get_slate", {"date": DATE}, via=transport)
    data = result.structured_content
    assert [(e["player"], e["score"]["value"]) for e in data["bottom"]] == [
        (f"Extra {n:02d}", round(-0.2 + 0.01 * n, 2)) for n in range(10)
    ]
    # The top list is unchanged by them.
    assert [e["player"] for e in data["top"]] == [
        "Cade Cunningham",
        "Jaylen Brown",
        "Jalen Duren",
        "Jayson Tatum",
        "Jordan Poole",
        "LaMelo Ball",
    ]
    text = text_of(result)
    heading = (
        "Bottom 10 players by Season points (PTS) Matchup Score, unfavourable only, least favourable first, "
        "with the same per-Base Diet:"
    )
    assert heading in text
    after = text[text.index(heading) :]
    assert "1. Extra 00 (DET away at CHA, DET @ CHA, 12.1 PPG): -20% vs league (unfavourable)." in after
    assert "10. Extra 09 (DET away at CHA, DET @ CHA, 12.1 PPG): -11% vs league (unfavourable)." in after
    assert "Miles Bridges" not in after.split("Limit:", 1)[0]


async def test_slate_says_when_no_score_is_unfavourable(call):
    transport = FixtureTransport()
    matchup = load("matchup-0022501151.json")
    matchup["players"] = [p for p in matchup["players"] if p["name"] != "Miles Bridges"]
    transport.matchups["0022501151"] = matchup
    result = await call("get_slate", {"date": DATE}, via=transport)
    assert result.structured_content["bottom"] == []
    assert "No unfavourable Matchup Scores." in text_of(result)


async def test_slate_excludes_a_zero_score_from_both_lists(call):
    transport = FixtureTransport()
    _extra_players(transport, [0.0])
    data = (await call("get_slate", {"date": DATE}, via=transport)).structured_content
    assert "Extra 00" not in [e["player"] for e in data["top"] + data["bottom"]]
    assert len(data["top"]) == 6 and len(data["bottom"]) == 1 and data["excluded_thin"] == 1


async def test_slate_lists_every_diet_slice_largest_share_first(call):
    cade = _cade((await call("get_slate", {"date": DATE})).structured_content)
    assert _base(cade, "Shot types")["slices"] == [
        {"slice": "Pull-ups", "share": "47%", "sd": "+0.7 SD", "opponent_rank": 4, "vs_league": "-15%"},
        {
            "slice": "Less Than 10 ft",
            "share": "35%",
            "sd": "+0.5 SD",
            "opponent_rank": 22,
            "vs_league": "+8%",
        },
        {
            "slice": "Catch & shoot",
            "share": "18%",
            "sd": "+0.2 SD",
            "opponent_rank": 16,
            "vs_league": "+0.7%",
        },
    ]
    assert [(s["slice"], s["share"]) for s in _base(cade, "Shot zones")["slices"]] == [
        ("Restricted area", "31%"),
        ("Above-break 3", "26%"),
        ("Mid-range", "21%"),
        ("Paint (non-RA)", "18%"),
        ("Corner 3", "4%"),
    ]
    # All eleven play types of his Diet are present, including the 1% and 2% slices.
    assert [(s["slice"], s["share"]) for s in _base(cade, "Play types")["slices"]] == [
        ("PnR ball handler", "37%"),
        ("Isolation", "14%"),
        ("Misc", "14%"),
        ("Transition", "13%"),
        ("Spot up", "8%"),
        ("Handoff", "5%"),
        ("Post up", "3%"),
        ("Cut", "2%"),
        ("Off screen", "2%"),
        ("PnR roll man", "1%"),
        ("Putback", "1%"),
    ]


async def test_slate_picks_each_slices_row_by_the_driver_rule(call):
    cade = _cade((await call("get_slate", {"date": DATE})).structured_content)
    # CHA Misc: the scored PTS row (14th, -1.95%) beats the possessions row (22nd, +8.45%), although the
    # possessions row is further from league average. Its 14th passes through as rank 14.
    assert _slice(cade, "Play types", "Misc") == {
        "slice": "Misc",
        "share": "14%",
        "sd": "+0.1 SD",
        "opponent_rank": 14,
        "vs_league": "-2%",
    }
    # CHA Pull-ups bears on PTS in two scored rows (2PT: 4th, -14.95%; 3PT: 11th, -5.85%): the furthest wins.
    assert _slice(cade, "Shot types", "Pull-ups")["opponent_rank"] == 4
    # CHA Handoff: possessions 12th (-4.55%), points 30th (+18.85%).
    assert _slice(cade, "Play types", "Handoff") == {
        "slice": "Handoff",
        "share": "5%",
        "sd": "-0.1 SD",
        "opponent_rank": 30,
        "vs_league": "+19%",
    }


def _cha_play_type_rows(transport, keep):
    matchup = load("matchup-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    cha["defense_sheet"]["play_types"] = [r for r in cha["defense_sheet"]["play_types"] if keep(r["key"])]
    transport.matchups["0022501151"] = matchup


async def test_slate_slice_without_an_opponent_row_has_no_rank(call):
    transport = FixtureTransport()
    # CHA reports nothing for Cut, and only possessions (12th, -4.55%) for Handoff.
    _cha_play_type_rows(transport, lambda key: key not in ("Cut:POSS", "Cut:PTS", "Handoff:PTS"))
    result = await call("get_slate", {"date": DATE}, via=transport)
    cade = _cade(result.structured_content)
    assert _slice(cade, "Play types", "Cut") == {
        "slice": "Cut",
        "share": "2%",
        "sd": "-0.2 SD",
        "opponent_rank": None,
        "vs_league": None,
    }
    assert _slice(cade, "Play types", "Handoff") == {
        "slice": "Handoff",
        "share": "5%",
        "sd": "-0.1 SD",
        "opponent_rank": 12,
        "vs_league": "-5%",
    }
    text = text_of(result)
    assert "Cut 2% (-0.2 SD; no opponent row)" in text and "None" not in text
    assert missing_from_text(result.structured_content, text) == []


async def test_slate_carries_a_thin_component_and_says_so(call):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["PTS"]["season"]["components"]["shot_zones"]["thin"] = True
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_slate", {"date": DATE}, via=transport)
    entry = _cade(result.structured_content)
    assert _base(entry, "Shot zones")["component"] == {
        "value": 0.07,
        "label": "+7% vs league (favourable)",
        "thin": True,
    }
    assert _base(entry, "Shot types")["component"]["thin"] is False
    assert "Shot zones +7% vs league (favourable) (low confidence): Restricted area 31%" in text_of(result)


async def test_slate_season_scoring_is_shown_to_one_decimal(call):
    matchup = load("matchup-0022501151.json")
    duren = next(p for p in matchup["players"] if p["name"] == "Jalen Duren")
    duren["season_scoring"] = 12
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["season_scoring"] = None
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_slate", {"date": DATE}, via=transport)
    top = {e["player"]: e for e in result.structured_content["top"]}
    assert top["Jalen Duren"]["season_scoring"] == 12.0 and top["Cade Cunningham"]["season_scoring"] is None
    text = text_of(result)
    assert "Jalen Duren (DET away at CHA, DET @ CHA, 12.0 PPG)" in text
    assert "Cade Cunningham (DET away at CHA, DET @ CHA)" in text
    assert missing_from_text(result.structured_content, text) == []


async def test_slate_names_the_nearest_filter_for_a_shot_zone(call):
    result = await call("get_slate", {"date": DATE})
    cade = _cade(result.structured_content)
    # Above-break 3 26% x +18% outweighs Restricted area 31% x +12%.
    assert _base(cade, "Shot zones")["driver"] == {
        "slice": "Above-break 3",
        "metric": "Above-break 3 field goals made allowed per 48",
        "opponent_rank": 29,
        "vs_league": "+18%",
        "diet_share": "26%",
        "contribution": "+5%",
        "filter": "Traditional: 3s allowed",
        "filter_match": "nearest",
        "nearest_reason": "3s allowed filter ranks 3PT makes allowed per 48; "
        "the Matchup ranked Above-break 3 field goals made allowed per 48",
    }
    assert _base(cade, "Shot types")["larger_against"] == (
        "Pull-ups (47% of his Diet, CHA ranks 4, -15% vs league, contribution -7%) pulls against the +8% score"
    )
    text = text_of(result)
    assert "nearest filter: Traditional: 3s allowed (" in text
    assert (
        "Driving slice Above-break 3 (26% of his Diet, +18% vs league, contribution +5%), opponent ranks 29 in "
    ) in text
    assert (
        "Larger contribution: Pull-ups (47% of his Diet, CHA ranks 4, -15% vs league, contribution -7%) pulls "
        "against the +8% score."
    ) in text
    assert "game-log filter" not in text


async def test_slate_with_sheet_filters_carries_the_exact_row(call):
    result = await call("get_slate", {"date": DATE}, sheet_filters=True)
    top = result.structured_content["top"]
    cade = top[0]
    assert _base(cade, "Play types")["driver"] == {
        "slice": "PnR ball handler",
        "metric": "PnR ball handler points allowed per 48",
        "opponent_rank": 26,
        "vs_league": "+14%",
        "diet_share": "37%",
        "contribution": "+5%",
        "row": "sheet:play_types:PRBallHandler:PTS",
        "filter": "Play type: PnR ball handler",
        "filter_match": "exact",
    }
    assert _base(cade, "Shot zones")["driver"]["row"] == "sheet:shot_zones:Above the Break 3:FGM"
    assert _base(cade, "Shot zones")["driver"]["filter"] == "Shot zone: Above the Break 3 Makes"
    drivers = [b["driver"] for e in top for b in e["bases"]]
    assert all(d["filter_match"] == "exact" for d in drivers)
    assert all(
        "filter" not in d
        for d in drivers
        if not d["row"].startswith(("sheet:shot_zones:", "sheet:play_types:"))
    )
    text = text_of(result)
    assert "nearest" not in text
    assert (
        "Driving slice PnR ball handler (37% of his Diet, +14% vs league, contribution +5%), opponent ranks 26 in "
    ) in text


async def test_slate_fan_out_cancels_siblings_when_auth_fails(call):
    from statsplus_mcp.auth_local import AuthError

    started, finished = [], []

    async def slow(request):
        started.append(request.url.params["game_id"])
        await asyncio.sleep(0.05)
        finished.append(request.url.params["game_id"])

    class Failing(FixtureTransport):
        async def handle_async_request(self, request):
            if request.url.path == "/api/games/matchup":
                if request.url.params["game_id"] == "0022501151":
                    raise AuthError("Firebase token exchange was refused (400 INVALID_REFRESH_TOKEN).")
                await slow(request)
            return await super().handle_async_request(request)

    result = await call("get_slate", {"date": DATE}, via=Failing())
    assert result.is_error
    assert "INVALID_REFRESH_TOKEN" in text_of(result)
    await asyncio.sleep(0.1)
    assert finished == []  # the sibling was cancelled, not left running


async def test_slate_reports_a_non_json_matchup_as_a_limit(call):
    broken = FixtureTransport(
        {"/games/matchup?game_id=0022501152": lambda r: httpx.Response(200, text="<html>gateway</html>")}
    )
    data = (await call("get_slate", {"date": DATE}, via=broken)).structured_content
    assert "Matchup for BOS @ WAS unavailable (invalid_response)." in data["limits"]
    assert data["top"] and all(e["game"] == "DET @ CHA" for e in data["top"])


async def test_slate_reports_a_failed_matchup_as_a_limit(call):
    failing = FixtureTransport(
        {
            "/games/matchup?game_id=0022501152": lambda r: httpx.Response(
                503, json={"error": {"code": "provider_unavailable", "message": "down"}}
            )
        }
    )
    data = (await call("get_slate", {"date": DATE}, via=failing)).structured_content
    assert "Matchup for BOS @ WAS unavailable (provider_unavailable)." in data["limits"]
    assert all(e["game"] == "DET @ CHA" for e in data["top"])


# --- get_matchup --------------------------------------------------------------


async def test_matchup_player_shape(call):
    data = (await call("get_matchup", CALLS["get_matchup"])).structured_content
    assert data["game"] == {"label": "DET @ CHA", "date": DATE, "state": "final"}
    assert data["player"] == {
        "name": "Cade Cunningham",
        "team": "DET",
        "opponent": "CHA",
        "last_10_minutes": [35.0, 36.0, 34.0, 37.0, 35.0, 33.0, 36.0, 38.0, 35.0, 34.0],
    }
    assert data["bases"] == ["Shot types", "Shot zones", "Play types", "Assist locations", "Traditional"]
    assert [m["market"] for m in data["markets"]] == ["PTS", "REB", "AST", "3PM", "PRA", "TOV"]
    pts = data["markets"][0]
    assert pts["season"] == {"value": 0.08, "label": "+8% vs league (favourable)", "thin": False}
    assert pts["last15"] is None
    assert pts["components"] == {
        "Shot types": {"value": 0.05, "thin": False},
        "Shot zones": {"value": 0.07, "thin": False},
        "Play types": {"value": 0.12, "thin": False},
        "Assist locations": None,
        "Traditional": None,
    }
    assert pts["drivers"][0] == {
        "base": "Play types",
        "slice": "PnR ball handler",
        "metric": "PnR ball handler points allowed per 48",
        "opponent_rank": 26,
        "vs_league": "+14%",
        "diet_share": "37%",
        "contribution": "+5%",
        "filter": "Play type: PnR ball handler",
        "filter_match": "exact",
    }
    assert [(d["base"], d["slice"]) for d in pts["drivers"]] == [
        ("Play types", "PnR ball handler"),
        ("Play types", "Isolation"),
        ("Shot zones", "Above-break 3"),
        ("Shot zones", "Restricted area"),
    ]
    tov = next(m for m in data["markets"] if m["market"] == "TOV")
    # A defensive market's one Traditional component is its score (no Blend is sent).
    assert tov["season"]["value"] == 0.04
    assert any("hindsight" in limit for limit in data["limits"])


async def test_matchup_driver_text_names_a_nearest_filter_and_its_reason(call):
    text = text_of(await call("get_matchup", CALLS["get_matchup"]))
    assert "exact filter: Play type: PnR ball handler (ranks the same Season metric)" in text
    assert (
        "nearest filter: Shot type: Less Than 10 ft (Less Than 10 ft filter ranks 2PT makes allowed per 48; "
        "the Matchup ranked Restricted area field goals made allowed per 48)"
    ) in text
    assert "game-log filter" not in text


async def test_matchup_with_sheet_filters_chains_on_the_exact_row(call):
    result = await call("get_matchup", CALLS["get_matchup"], sheet_filters=True)
    pts = result.structured_content["markets"][0]
    assert pts["drivers"][0]["row"] == "sheet:play_types:PRBallHandler:PTS"
    assert pts["drivers"][0]["filter"] == "Play type: PnR ball handler"
    assert pts["drivers"][0]["filter_match"] == "exact" and "nearest_reason" not in pts["drivers"][0]
    assert "exact filter: Play type: PnR ball handler or row sheet:play_types:PRBallHandler:PTS" in text_of(
        result
    )
    game = (await call("get_matchup", CALLS["get_matchup_game"], sheet_filters=True)).structured_content
    assert all(s["row"].startswith("sheet:") for t in game["teams"] for s in t["opponent_softest"])


async def test_matchup_ranks_pass_through_with_30_allowing_the_most(call):
    data = (await call("get_matchup", CALLS["get_matchup"])).structured_content
    matchup = load("matchup-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    raw = {row["key"]: row["season"]["rank"] for rows in cha["defense_sheet"].values() for row in rows}
    reb = next(m for m in data["markets"] if m["market"] == "REB")
    assert reb["drivers"][0]["opponent_rank"] == raw["OPP_REB"] == 9
    assert data["markets"][0]["drivers"][0]["opponent_rank"] == raw["PRBallHandler:PTS"] == 26


async def test_last15_the_card_shows_only_when_it_disagrees_the_text_always(call):
    matchup = load("matchup-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["PTS"]["last_15"] = {
        "components": {"shot_zones": {"value": -0.03, "thin": True}},
        "blend": {"value": -0.03, "thin": True},
        "missing_inputs": [],
    }
    cade["scores"]["AST"]["last_15"] = {
        "components": {"assist_locations": {"value": 0.02, "thin": False}},
        "blend": {"value": 0.02, "thin": False},
        "missing_inputs": [],
    }
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", CALLS["get_matchup"], via=transport)
    markets = {m["market"]: m for m in result.structured_content["markets"]}
    assert markets["PTS"]["last15"] == {"value": -0.03, "label": "-3% vs league (unfavourable)", "thin": True}
    assert markets["AST"]["last15"] is None  # agrees with Season, so the card leaves it out
    assert markets["AST"]["last15_agrees"] == {
        "value": 0.02,
        "label": "+2% vs league (favourable)",
        "thin": False,
    }
    assert "Last 15 disagrees: -3% vs league (unfavourable) [low confidence]" in text_of(result)
    assert "Last 15 agrees: +2% vs league (favourable)" in text_of(result)  # the text states it either way


async def test_matchup_ambiguous_player_returns_needs_choice(call):
    result = await call("get_matchup", {"game": "BOS @ WAS", "date": DATE, "player": "Jay"})
    assert not result.is_error
    assert result.structured_content["needs_choice"] == [
        {"name": "Jaylen Brown", "team": "BOS"},
        {"name": "Jayson Tatum", "team": "BOS"},
    ]
    assert "markets" not in result.structured_content
    assert "Ask the user" in text_of(result)


async def test_matchup_unknown_game_lists_the_slate(call):
    result = await call("get_matchup", {"game": "LAL @ SAS", "date": DATE})
    assert result.structured_content["game_candidates"] == ["DET @ CHA", "BOS @ WAS"]


async def test_matchup_without_player_shape(call):
    data = (await call("get_matchup", CALLS["get_matchup_game"])).structured_content
    assert [t["team"] for t in data["teams"]] == ["DET", "CHA"]
    det = data["teams"][0]
    assert det["opponent"] == "CHA"
    assert len(det["top_scores"]) == 5
    assert det["top_scores"][0] == {
        "player": "Cade Cunningham",
        "market": "AST",
        "season": {"value": 0.1, "label": "+10% vs league (favourable)", "thin": False},
    }
    assert det["excluded_thin"] == 2
    assert len(det["opponent_softest"]) == 3 and len(det["opponent_toughest"]) == 3
    soft = [s["opponent_rank"] for s in det["opponent_softest"]]
    tough = [s["opponent_rank"] for s in det["opponent_toughest"]]
    assert min(soft) > max(tough)  # softest allow the most, so they sit at the high end of 1-30
    assert set(det["opponent_softest"][0]) >= {
        "base",
        "slice",
        "metric",
        "opponent_rank",
        "vs_league",
        "filter",
    }
    slices = [(s["base"], s["slice"]) for s in det["opponent_softest"] + det["opponent_toughest"]]
    assert len(slices) == len(set(slices))


# --- get_matchup: Unscheduled Matchup ------------------------------------------

UNSCHEDULED = CALLS["get_matchup_unscheduled"]


async def test_unscheduled_player_and_opponent_without_a_date_call_the_new_route(call, transport):
    result = await call("get_matchup", UNSCHEDULED)
    assert not result.is_error, text_of(result)
    assert "/api/games/slate" not in transport.paths() and "/api/games/matchup" not in transport.paths()
    assert transport.unscheduled_params() == [{"player_name": "Cade Cunningham", "opponent": "CHA"}]


@pytest.mark.parametrize(
    "arguments",
    [
        {**UNSCHEDULED, "date": DATE},
        {"game": "DET @ CHA", "player": "Cade Cunningham", "opponent": "CHA", "date": DATE},
        {"game": "DET @ CHA", "player": "Cade Cunningham"},
    ],
)
async def test_a_date_or_a_game_keeps_the_dated_matchup(call, transport, arguments):
    result = await call("get_matchup", arguments)
    assert not result.is_error, text_of(result)
    assert transport.unscheduled_params() == []
    assert "/api/games/slate" in transport.paths()
    assert result.structured_content["game"]["label"] == "DET @ CHA"
    assert "mode" not in result.structured_content


async def test_unscheduled_first_line_names_it_and_its_as_of_date(call):
    result = await call("get_matchup", UNSCHEDULED)
    first = strip_opening(text_of(result)).splitlines()[0]
    assert first.startswith("Unscheduled Matchup (no scheduled game), data as of 2026-04-14")
    assert "Cade Cunningham (DET) vs CHA" in first
    data = result.structured_content
    assert data["mode"] == "unscheduled"
    assert data["as_of"] == {
        "season": "2025-26",
        "season_defense": "2026-04-14",
        "last_15_defense": None,
        "player_diets": "2026-04-14",
    }
    assert "game" not in data


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_unscheduled_drivers_chain_like_the_game_matchups(call, transport, sheet_filters):
    unscheduled = await call("get_matchup", UNSCHEDULED, sheet_filters=sheet_filters)
    game = await call("get_matchup", CALLS["get_matchup"], sheet_filters=sheet_filters)
    # The fixture is the same Defense Sheet and Diet, so each market both carry drives the same way.
    game_drivers = {m["market"]: m["drivers"] for m in game.structured_content["markets"]}
    unscheduled_drivers = {m["market"]: m["drivers"] for m in unscheduled.structured_content["markets"]}
    assert {m: unscheduled_drivers[m] for m in game_drivers} == game_drivers
    driver = unscheduled.structured_content["markets"][0]["drivers"][0]
    link = {"row": driver["row"]} if sheet_filters else {"filter": driver["filter"]}
    logs = await call(
        "query_game_logs",
        {"player": "Cade Cunningham", "vs": [{**link, "ranks": [1, 8]}]},
        sheet_filters=sheet_filters,
    )
    assert not logs.is_error, text_of(logs)


async def test_unscheduled_ranks_pass_through_with_30_allowing_the_most(call):
    data = (await call("get_matchup", UNSCHEDULED)).structured_content
    cha = load("matchup-unscheduled-cade-cunningham-cha.json")["teams"][0]
    raw = {row["key"]: row["season"]["rank"] for rows in cha["defense_sheet"].values() for row in rows}
    assert data["markets"][0]["drivers"][0]["opponent_rank"] == raw["PRBallHandler:PTS"] == 26
    reb = next(m for m in data["markets"] if m["market"] == "REB")
    assert reb["drivers"][0]["opponent_rank"] == raw["OPP_REB"]


@pytest.mark.parametrize("key", ["get_matchup_unscheduled", "get_matchup_unscheduled_team"])
async def test_unscheduled_ids_never_reach_the_model(call, key):
    result = await call("get_matchup", CALLS[key])
    blob = text_of(result) + json.dumps(result.structured_content)
    body = load("matchup-unscheduled-det-cha.json")
    for player in body["players"]:
        assert str(player["canonical_id"]) not in blob
        assert str(player["team_id"]) not in blob
    for team in body["teams"]:
        assert str(team["team_id"]) not in blob
    assert "canonical_id" not in blob and "player_id" not in blob and "team_id" not in blob


async def test_unscheduled_closest_match_player_is_disclosed(call, transport):
    result = await call("get_matchup", {"player": "Cade Cuningham", "opponent": "CHA"})
    assert transport.unscheduled_params() == [{"player_name": "Cade Cunningham", "opponent": "CHA"}]
    data = result.structured_content
    assert data["player"]["name"] == "Cade Cunningham"
    assert data["player"]["closest_match_to"] == "Cade Cuningham"
    first = strip_opening(text_of(result)).splitlines()[0]
    assert 'the closest match to "Cade Cuningham"' in first
    # As game logs do: a limit that it is not the name asked for, and close names to choose from.
    assert data["suggestions"] == ["Cade Cunningham"]
    assert "Close names in the CourtAI player list: Cade Cunningham." in text_of(result)
    assert (
        'Limit: "Cade Cuningham" is not a name in the CourtAI player list; this is the Matchup of the '
        'closest name, Cade Cunningham. Do not present it as "Cade Cuningham"\'s Matchup; ask the user which '
        "player they mean if it matters."
    ) in text_of(result)


async def test_unscheduled_exact_name_is_not_disclosed(call):
    result = await call("get_matchup", {"player": "cade cunningham", "opponent": "CHA"})
    assert "closest_match_to" not in result.structured_content["player"]
    assert "closest match" not in text_of(result)


async def test_unscheduled_ambiguous_player_returns_needs_choice(call, transport):
    result = await call("get_matchup", {"player": "Ball", "opponent": "DET"})
    assert result.structured_content["needs_choice"] == [{"name": "LaMelo Ball"}, {"name": "Lonzo Ball"}]
    assert transport.unscheduled_params() == []
    assert "Ask the user" in text_of(result)


async def test_unscheduled_unknown_player_offers_close_names(call, transport):
    result = await call("get_matchup", {"player": "Jalen Brunswick", "opponent": "CHA"})
    assert transport.unscheduled_params() == []
    assert result.structured_content["player_not_found"] == "Jalen Brunswick"
    assert "Jalen Brunson" in result.structured_content["suggestions"]
    assert "no current-season Diet" in text_of(result)


async def test_unscheduled_player_without_a_diet_is_not_a_neutral_matchup(call, transport):
    def players(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[*load("players.json"), "Jalen Brunswick"])

    via = FixtureTransport({"/players": players})
    result = await call("get_matchup", {"player": "Jalen Brunswick", "opponent": "CHA"}, via=via)
    assert not result.is_error, text_of(result)
    data = result.structured_content
    assert data["player_not_found"] == "Jalen Brunswick" and "markets" not in data
    assert "Jalen Brunson" in data["suggestions"]
    text = text_of(result)
    assert "Jalen Brunswick has no current-season Diet in CourtAI" in text
    assert "not a neutral matchup" in text


async def test_unscheduled_player_not_on_the_named_team_says_so(call, transport):
    result = await call("get_matchup", {"player": "Cade Cunningham (BOS)", "opponent": "CHA"})
    assert transport.unscheduled_params() == [
        {"player_name": "Cade Cunningham", "player_team": "BOS", "opponent": "CHA"}
    ]
    assert result.structured_content["player_not_found"] == "Cade Cunningham (BOS)"
    assert "No Cade Cunningham on BOS's current-season roster" in text_of(result)


async def test_unscheduled_unknown_player_team_lists_the_team_names(call):
    def route(_request: httpx.Request) -> httpx.Response:
        error = {
            "code": "resource_not_found",
            "message": "The requested team was not found.",
            "details": {"reason": "team_not_found"},
        }
        return httpx.Response(404, json={"error": error})

    via = FixtureTransport({"/matchups/unscheduled": route})
    result = await call("get_matchup", {"player": "Cade Cunningham (XYZ)", "opponent": "CHA"}, via=via)
    assert result.structured_content["team_not_found"] == "XYZ"
    assert "Charlotte Hornets (CHA)" in text_of(result)


async def test_unscheduled_unknown_opponent_lists_the_team_names(call, transport):
    result = await call("get_matchup", {"player": "Cade Cunningham", "opponent": "Seattle"})
    assert transport.requests == []
    assert "Charlotte Hornets (CHA)" in text_of(result)
    assert len(result.structured_content["valid_teams"]) == 30


async def test_matchup_without_a_game_or_an_opponent_is_an_error(call, transport):
    result = await call("get_matchup", {"player": "Cade Cunningham"})
    assert result.is_error
    assert transport.requests == []


async def test_unscheduled_team_mode_shows_that_team_against_the_opponent(call, transport):
    result = await call("get_matchup", CALLS["get_matchup_unscheduled_team"])
    assert transport.unscheduled_params() == [{"team": "DET", "opponent": "CHA"}]
    data = result.structured_content
    assert data["mode"] == "unscheduled"
    assert [t["team"] for t in data["teams"]] == ["DET"]
    det = data["teams"][0]
    assert det["opponent"] == "CHA" and len(det["top_scores"]) == 5
    assert det["top_scores"][0]["player"] == "Cade Cunningham"
    assert len(det["opponent_softest"]) == 3 and len(det["opponent_toughest"]) == 3
    text = text_of(result)
    assert (
        strip_opening(text)
        .splitlines()[0]
        .startswith("Unscheduled Matchup (no scheduled game), data as of 2026-04-14: DET vs CHA")
    )
    assert data["participants_basis"] == "every current-season roster player with a Diet (Athlete Catalog)"
    assert "Players: every current-season roster player with a Diet (Athlete Catalog)." in text


@pytest.mark.parametrize("key", ["get_matchup_unscheduled", "get_matchup_unscheduled_team"])
async def test_unscheduled_says_the_per_game_parts_do_not_apply(call, key):
    text = text_of(await call("get_matchup", CALLS[key]))
    assert (
        "Not applicable to an unscheduled matchup (no game): injuries, posted lines, participants and "
        "head-to-head rows."
    ) in text
    assert "Last 15 defense unavailable (the provider has no such window)" in text


def _unscheduled_with(change) -> FixtureTransport:
    """The route's player-mode body, changed by `change(body)`, for any unscheduled request."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = load("matchup-unscheduled-cade-cunningham-cha.json")
        change(body)
        return httpx.Response(200, json=body)

    return FixtureTransport({"/matchups/unscheduled": handler})


def _offseason(body) -> None:
    body["experience"]["sections"]["season_defense"]["context"] = "completed_season"


async def test_unscheduled_offseason_is_the_completed_season_not_hindsight(call):
    result = await call("get_matchup", UNSCHEDULED, via=_unscheduled_with(_offseason))
    text = text_of(result)
    assert "Limit: Defense and Diets are the completed 2025-26 season, the latest data." in text
    assert "hindsight" not in text.casefold()
    # The first line, not only a trailing limit, tells Claude what to say.
    first = strip_opening(text).splitlines()[0]
    assert "vs CHA, completed 2025-26 season (Season defense" in first
    assert (
        "In your answer, call this an Unscheduled Matchup and say its data is the completed 2025-26 season; "
        "it is not a game, a projection or a prediction." in first
    )


async def test_unscheduled_latest_windows_are_not_called_a_completed_season(call):
    text = text_of(await call("get_matchup", UNSCHEDULED))
    assert "completed" not in text and "hindsight" not in text.casefold()
    assert (
        "say its data is the 2025-26 season; it is not a game, a projection or a prediction."
        in (strip_opening(text).splitlines()[0])
    )


async def test_unscheduled_heading_states_every_as_of_date(call):
    first = strip_opening(text_of(await call("get_matchup", UNSCHEDULED))).splitlines()[0]
    assert (
        "2025-26 season (Season defense 2026-04-14, Last 15 defense none, player Diets 2026-04-14)" in first
    )


async def test_unscheduled_as_of_falls_back_when_a_window_is_missing(call):
    def dated(body) -> None:
        body["as_of"].update(season_defense=None, last_15_defense="2026-04-12", player_diets="2026-04-13")

    result = await call("get_matchup", UNSCHEDULED, via=_unscheduled_with(dated))
    first = strip_opening(text_of(result)).splitlines()[0]
    assert first.startswith("Unscheduled Matchup (no scheduled game), data as of 2026-04-13:")
    assert "Season defense none, Last 15 defense 2026-04-12, player Diets 2026-04-13)" in first


async def test_unscheduled_text_carries_no_backend_tokens(call):
    for key in ("get_matchup_unscheduled", "get_matchup_unscheduled_team"):
        text = text_of(await call("get_matchup", CALLS[key]))
        assert re.findall(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b", text) == [], key


def _two_jalen_williams(transport_calls: list) -> FixtureTransport:
    """/players lists two identical names; the route refuses one without `player_team`."""

    def players(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["Jalen Williams", "Jalen Williams", "Cade Cunningham"])

    def route(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        transport_calls.append(params)
        if "player_team" not in params:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "invalid_input",
                        "message": "The player_name matches more than one player; narrow it with player_team.",
                        "details": {
                            "parameter": "player_name",
                            "parameters": ["player_name"],
                            "candidates": [
                                {"name": "Jalen Williams", "team": "OKC"},
                                {"name": "Jalen Williams", "team": "PHX"},
                                {"name": "Jalen Williams", "team": None},
                            ],
                        },
                    }
                },
            )
        body = load("matchup-unscheduled-cade-cunningham-cha.json")
        body["players"][0].update(name="Jalen Williams", tricode=params["player_team"])
        return httpx.Response(200, json=body)

    return FixtureTransport({"/players": players, "/matchups/unscheduled": route})


async def test_unscheduled_namesakes_come_back_as_a_choice_by_team(call):
    sent: list = []
    result = await call(
        "get_matchup", {"player": "Jalen Williams", "opponent": "CHA"}, via=_two_jalen_williams(sent)
    )
    assert not result.is_error, text_of(result)
    assert sent == [{"player_name": "Jalen Williams", "opponent": "CHA"}]
    assert result.structured_content["needs_choice"] == [
        {"name": "Jalen Williams"},
        {"name": "Jalen Williams", "team": "OKC"},
        {"name": "Jalen Williams", "team": "PHX"},
    ]
    text = text_of(result)
    assert "- Jalen Williams (OKC)" in text and "- Jalen Williams (PHX)" in text
    assert "- Jalen Williams\n" in text  # a candidate the catalog names no team for
    assert "Name (TEAM)" in text


async def test_unscheduled_namesake_error_details_stay_server_side(call):
    result = await call(
        "get_matchup", {"player": "Jalen Williams", "opponent": "CHA"}, via=_two_jalen_williams([])
    )
    blob = text_of(result) + json.dumps(result.structured_content)
    assert set(result.structured_content) == {"needs_choice", "reason"}
    for backend_only in ("candidates", "parameters", "player_name", "narrow it with player_team"):
        assert backend_only not in blob


async def test_a_namesake_error_in_team_mode_raises_as_a_backend_error(call):
    def route(_request: httpx.Request) -> httpx.Response:
        details = {"parameter": "team", "candidates": [{"name": "X", "team": "DET"}]}
        error = {"code": "invalid_input", "message": "Unexpected.", "details": details}
        return httpx.Response(400, json={"error": error})

    via = FixtureTransport({"/matchups/unscheduled": route})
    result = await call("get_matchup", CALLS["get_matchup_unscheduled_team"], via=via)
    assert result.is_error
    assert "CourtAI returned an error (400 invalid_input): Unexpected." in text_of(result)


async def test_unscheduled_name_with_a_team_sends_player_team(call):
    sent: list = []
    result = await call(
        "get_matchup", {"player": "Jalen Williams (okc)", "opponent": "CHA"}, via=_two_jalen_williams(sent)
    )
    assert not result.is_error, text_of(result)
    assert sent == [{"player_name": "Jalen Williams", "player_team": "OKC", "opponent": "CHA"}]
    player = result.structured_content["player"]
    assert (player["name"], player["team"], player["opponent"]) == ("Jalen Williams", "OKC", "CHA")


def sent_params(transport: FixtureTransport) -> list[tuple[str, str]]:
    request = next(r for r in transport.requests if r.url.path == "/api/games/game_logs")
    return parse_qsl(request.url.query.decode())


async def test_game_logs_shape_and_oldest_first(call):
    data = (await call("query_game_logs", CALLS["query_game_logs"])).structured_content
    assert data["player"] == {"name": "Cade Cunningham", "team": "DET", "name_confirmed": True}
    assert data["markets"] == ["PTS", "REB", "AST"] and data["chart_stat"] == "PTS"
    dates = [g["date"] for g in data["games"]]
    assert dates == sorted(dates)
    # Only real backend columns: there is no win/loss or score column to show.
    assert set(data["games"][0]) == {"date", "opp", "home", "opp_rank", "MIN", "PTS", "REB", "AST"}
    assert data["games"][0] == {
        "date": "2025-11-21",
        "opp": "WAS",
        "home": False,
        "opp_rank": None,
        "MIN": 38,
        "PTS": 31,
        "REB": 6,
        "AST": 10,
    }
    backend = load("game-logs-cade-cunningham.json")
    # Averages pass through from the backend; nothing is recomputed.
    assert data["averages"] == {
        "games": 11,
        **{k: backend["averages"][0][k] for k in ("MIN", "PTS", "REB", "AST")},
    }
    assert data["season_averages"] == {
        "games": 64,
        **{k: backend["season_averages"][0][k] for k in ("MIN", "PTS", "REB", "AST")},
    }
    applied = data["applied"]
    assert applied["filters"] == [
        {
            "filter": "Play type: PnR ball handler",
            "metric": "PnR ball handler points allowed per 48",
            "words": "ranked 1–8 of 30 in allowing PnR ball handler (the 8 that allow the least)",
            "ranks": [1, 8],
        }
    ]
    # A date in the calendar season is left to the backend, which names the season it served in its
    # provenance; this fixture sends none.
    assert applied["season"] == "current season"
    assert applied["rankings_as_of"] == "2026-09-24"
    assert "CHA" in applied["teams_matched"]


@pytest.mark.parametrize(
    ("ranks", "encoded"), [([1, 8], "23,30"), ([23, 30], "1,8"), ([11, 20], "11,20"), ([1, 30], "1,30")]
)
async def test_game_logs_send_backend_positions_as_low_high(call, transport, ranks, encoded):
    arguments = {
        **CALLS["query_game_logs"],
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": ranks}],
    }
    await call("query_game_logs", arguments)
    params = sent_params(transport)
    assert ("teams_against[]", "sheet:play_types:PRBallHandler:PTS") in params
    assert ("rank_filter[]", encoded) in params
    assert not any(v.startswith("-") for k, v in params if k == "rank_filter[]")  # never "-8"


async def test_a_play_type_filter_ranks_points_allowed_never_points_per_possession(call, transport):
    arguments = {**CALLS["query_game_logs"], "vs": [{"filter": "Play type: Transition", "ranks": [21, 30]}]}

    result = await call("query_game_logs", arguments)

    assert [v for k, v in sent_params(transport) if k == "teams_against[]"] == [
        "sheet:play_types:Transition:PTS"
    ]
    assert result.structured_content["applied"]["filters"][0]["metric"] == "Transition points allowed per 48"
    assert "Transition points allowed per 48" in text_of(result)
    assert "per possession" not in text_of(result)


async def test_game_logs_send_several_filters_in_order(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [
            {"filter": "Play type: PnR ball handler", "ranks": [1, 8]},
            {"filter": "Shot type: Less Than 10 ft", "ranks": [23, 30]},
        ],
        "last_n": 20,
    }
    await call("query_game_logs", arguments)
    params = sent_params(transport)
    assert [v for k, v in params if k == "teams_against[]"] == [
        "sheet:play_types:PRBallHandler:PTS",
        "Less Than 10 ft",
    ]
    assert [v for k, v in params if k == "rank_filter[]"] == ["23,30", "1,8"]
    assert ("game_filter", "20") in params


@pytest.mark.parametrize("ranks", [[8, 1], [0, 5], [1, 31]])
async def test_game_logs_reject_ranks_off_the_scale(call, transport, ranks):
    arguments = {"player": "Cade Cunningham", "vs": [{"filter": "Play type: Cut", "ranks": ranks}]}
    result = await call("query_game_logs", arguments)
    assert result.is_error
    assert "/api/games/game_logs" not in transport.paths()


async def test_game_logs_reject_filters_outside_the_enum(call):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Shot zone: Restricted area", "ranks": [1, 8]}],
    }
    assert (await call("query_game_logs", arguments)).is_error


async def test_date_to_off_claims_no_cutoff(call, transport):
    result = await call("query_game_logs", CALLS["query_game_logs"], send_date_to=False)
    data = result.structured_content
    assert "date_to" not in dict(sent_params(transport))
    assert data["applied"]["through"] is None
    assert data["applied"]["through_words"] == "no cutoff"
    assert any("No cutoff: games on and after 2026-04-10 are included" in limit for limit in data["limits"])
    assert "through 2026-" not in text_of(result)


async def test_date_to_on_stops_the_day_before_the_slate(call, transport):
    result = await call("query_game_logs", CALLS["query_game_logs"], send_date_to=True)
    data = result.structured_content
    assert ("date_to", "2026-04-09") in sent_params(transport)
    assert ("date_to", DATE) not in sent_params(transport)
    assert data["applied"]["through"] == "2026-04-09"
    assert (
        data["applied"]["through_words"]
        == "through 2026-04-09 (inclusive), the day before the 2026-04-10 Slate"
    )
    assert data["applied"]["through_words"] in text_of(result)
    assert not any("No cutoff" in limit for limit in data["limits"])
    assert not any(
        "Season averages cover" in limit or "including games after" in limit for limit in data["limits"]
    )
    assert data["line"]["note"] == (
        "No posted line is used, so the chart line is his season average rounded to 1 decimal through 2026-04-09 (inclusive), "
        "as the web app draws it."
    )
    assert data["line"]["note"] in text_of(result)


async def test_date_to_crosses_a_month_boundary(call, transport):
    arguments = {**CALLS["query_game_logs"], "date": "2026-03-01"}
    data = (await call("query_game_logs", arguments, send_date_to=True)).structured_content
    assert ("date_to", "2026-02-28") in sent_params(transport)
    assert data["applied"]["through"] == "2026-02-28"


async def test_an_impossible_date_is_an_error(call, transport):
    result = await call("query_game_logs", {"player": "Cade Cunningham", "date": "2026-02-30"})
    assert result.is_error
    assert "/api/games/game_logs" not in transport.paths()


async def test_game_logs_without_a_date_send_no_cutoff_or_season(call, transport):
    data = (
        await call("query_game_logs", {"player": "Cade Cunningham"}, send_date_to=True)
    ).structured_content
    params = dict(sent_params(transport))
    assert "date_to" not in params and "season_filter" not in params
    assert data["applied"]["through"] is None
    assert data["applied"]["season"] == "current season"


async def test_game_logs_display_arithmetic_matches_the_web_app(call):
    # Expected values are hard-coded from the web-app formulas (MetricsDashboardRow.getChange,
    # PerformanceAverages' getStatColor/getComparisonIcon) applied by hand to the
    # game-logs-cade-cunningham.json fixture's averages/season_averages (filtered MIN 35.73,
    # PTS 29.36, REB 5.91, AST 9.55; season MIN 35.1, PTS 25.8, REB 6.2, AST 9.1), not
    # re-derived from the tool's own output. This must not re-implement the tool's formula:
    # a re-implementation that also rounds per-36 before computing change/direction would
    # reproduce the same bug it's meant to catch (crf04/statsplus-mcp round-2 review RC1).
    data = (await call("query_game_logs", CALLS["query_game_logs"])).structured_content
    display = data["display"]
    averages, season = data["averages"], data["season_averages"]
    assert (averages["MIN"], averages["PTS"], averages["REB"], averages["AST"]) == (35.73, 29.36, 5.91, 9.55)
    assert (season["MIN"], season["PTS"], season["REB"], season["AST"]) == (35.1, 25.8, 6.2, 9.1)

    # Per-36 values shown by the card/text: rounded to 1 dp for display, same as the web app's
    # formatNumber(..., 1) in PerformanceAverages / MetricsDashboardRow.
    assert display["per36"]["PTS"] == 29.6  # 29.36 / 35.73 * 36 = 29.58186... -> 29.6
    assert display["season_per36"]["PTS"] == 26.5  # 25.8 / 35.1 * 36 = 26.46153... -> 26.5
    assert display["per36"]["REB"] == 6.0  # 5.91 / 35.73 * 36 = 5.95465... -> 6.0
    assert display["season_per36"]["REB"] == 6.4  # 6.2 / 35.1 * 36 = 6.35897... -> 6.4
    assert display["per36"]["AST"] == 9.6  # 9.55 / 35.73 * 36 = 9.62216... -> 9.6
    assert display["season_per36"]["AST"] == 9.3  # 9.1 / 35.1 * 36 = 9.33333... -> 9.3

    # The chart line is his season average (25.8), not the filtered one (29.36): the two lines differ,
    # and some games fall between them, so the over count tells them apart.
    assert any(season["PTS"] < g["PTS"] <= averages["PTS"] for g in data["games"])
    assert display["line"] == 25.8
    over = sum(g["PTS"] > 25.8 for g in data["games"])
    assert over != sum(g["PTS"] > averages["PTS"] for g in data["games"])
    assert display["over_line"] == f"{over}/{len(data['games'])}"
    assert data["line"]["source"] == "season_average"
    assert data["line"]["note"] == (
        "No posted line is used, so the chart line is his season average rounded to 1 decimal, as the web app draws it."
    )

    # Card-only facts (crf04/statsplus#91 amendment): the same arithmetic MetricsDashboardRow and
    # PerformanceAverages do in the browser, computed from the UNROUNDED per-36 value (the web
    # app's getPer36Value/calculatePer36 are never rounded before getChange/getComparisonIcon).
    assert display["raw_change_pct"] == 13.8  # (29.36 - 25.8) / 25.8 * 100 = 13.798... -> 13.8
    # per36_change_pct from unrounded 29.58186.../26.46153...: 11.8, NOT 11.7 (the rounded-first
    # value 29.6/26.5 would give). This is the exact value the round-2 review's fixture caught.
    assert display["per36_change_pct"] == 11.8
    over_num, over_den = (int(x) for x in display["over_line"].split("/"))
    assert display["over_line_pct"] == (round(over_num / over_den * 100, 1) if over_den else None)

    reb_entry, ast_entry = display["others"]["REB"], display["others"]["AST"]
    assert (reb_entry["current"], reb_entry["season"]) == (6.0, 6.4)
    # direction from unrounded 5.95465.../6.35897... = 0.9364 ratio -> "down" (< 0.95)
    assert reb_entry["direction"] == "down"
    assert (ast_entry["current"], ast_entry["season"]) == (9.6, 9.3)
    # direction from unrounded 9.62216.../9.33333... = 1.0309 ratio -> "flat" (between 0.95, 1.05)
    assert ast_entry["direction"] == "flat"

    min_entry = display["others"]["MIN"]
    assert min_entry["current"] == averages["MIN"]
    assert min_entry["season"] == season["MIN"]
    # PerformanceAverages' allStats excludes MIN, so the web app never assigns it a direction.
    assert min_entry["direction"] is None


def test_direction_uses_the_unrounded_ratio_not_a_rounded_one():
    # Review round 3 (optional item): current=5.229, previous=5.469 have a raw ratio of
    # 5.229/5.469 = 0.9561... -> "flat" (>= 0.95). Rounding each to 1 dp first (5.2/5.5 =
    # 0.9455...) crosses below 0.95 -> "down". `_direction` must be called with the unrounded
    # per-36 values (as `_display` already does), never with values rounded for display first;
    # this fails if a future change starts rounding its inputs before comparing the ratio.
    from statsplus_mcp.tools.game_logs import _direction

    current, previous = 5.229, 5.469
    assert _direction(current, previous) == "flat"
    assert _direction(round(current, 1), round(previous, 1)) == "down"


def test_over_line_counts_a_missing_stat_as_under_and_as_a_game():
    # ChartComponent's overLineCount uses numericOrZero(log[lineType]) > line, over gameLogs.length
    # games — a game with no reported chart stat is neither excluded from the denominator nor
    # skipped; it counts as under the line (crf04/statsplus-mcp round-2 review RC3).
    from statsplus_mcp.tools.game_logs import _display

    averages = {"MIN": 30.0, "PTS": 20.0, "REB": 5.0, "AST": 5.0}
    season = {"MIN": 30.0, "PTS": 14.0, "REB": 5.0, "AST": 5.0}  # the line is the season's 14, not 20
    games = [
        {"date": "2026-01-01", "PTS": 25},  # over
        {"date": "2026-01-02", "PTS": None},  # missing -> counts as 0 (under), still a game
        {"date": "2026-01-03", "PTS": 15},  # over the season line (14), under the filtered one (20)
    ]
    disp = _display("PTS", averages, season, games, ["PTS", "REB", "AST"], 14.0)
    assert disp["line"] == 14.0
    assert disp["over_line"] == "2/3"


async def test_game_logs_let_the_backend_resolve_the_name(call, transport):
    # A full name goes straight to the backend; /players is never a gate, only a check afterwards.
    result = await call("query_game_logs", {"player": "Cade Cunningham"})
    assert not result.is_error
    assert transport.game_log_params()[0][0] == ("player_name", "Cade Cunningham")
    assert transport.paths() == ["/api/games/seasons", "/api/games/game_logs", "/api/players"]


NAME_DISCLOSURE = "CourtAI matched this name itself; these logs may be for the closest catalog name"


async def test_game_logs_exact_name_is_not_disclosed(call, transport):
    # Case and accents aside, an exact /players name is the player the logs belong to.
    result = await call("query_game_logs", {"player": "cade cunningham"})
    data, text = result.structured_content, text_of(result)
    assert transport.resolved == ["Cade Cunningham"]
    assert data["player"] == {"name": "Cade Cunningham", "team": "DET", "name_confirmed": True}
    assert "suggestions" not in data
    assert NAME_DISCLOSURE not in text and "closest match" not in text
    assert strip_opening(text).startswith("Cade Cunningham (DET) game logs")


async def test_game_logs_typo_resolved_by_the_backend_is_disclosed(call, transport):
    result = await call("query_game_logs", {"player": "Jalen Brunsen"})
    data, text = result.structured_content, text_of(result)
    assert not result.is_error and data["games"]
    assert transport.resolved == ["Jalen Brunson"]  # the backend picked the closest catalog name, silently
    assert data["player"] == {
        "name": None,
        "closest_match_to": "Jalen Brunsen",
        "team": "DET",
        "name_confirmed": False,
        "identity_warning": "CourtAI matched this name itself; these logs may be for the closest catalog name, "
        'not necessarily "Jalen Brunsen"',
    }
    assert any(limit.startswith(NAME_DISCLOSURE) for limit in data["limits"])
    assert data["suggestions"] == ["Jalen Brunson", "Jalen Duren", "Jaylen Brown"]
    assert strip_opening(text).startswith('Game logs for the closest match to "Jalen Brunsen" (DET)')
    assert f"{NAME_DISCLOSURE}, not necessarily" in text
    assert "Close names in the CourtAI player list: Jalen Brunson, Jalen Duren, Jaylen Brown." in text
    assert "Jalen Brunsen (" not in text  # never presented as the player the logs belong to
    assert missing_from_text(data, text) == []


async def test_game_logs_typo_closer_to_another_player_is_never_attributed(call, transport):
    # Meant Jaylen Brown, but "Bruson" is closer to Brunson: the backend returns Brunson's logs.
    result = await call("query_game_logs", {"player": "Jaylen Bruson"})
    data, text = result.structured_content, text_of(result)
    assert transport.resolved == ["Jalen Brunson"]
    assert data["player"]["name"] is None and data["player"]["closest_match_to"] == "Jaylen Bruson"
    assert data["suggestions"][:2] == ["Jalen Brunson", "Jaylen Brown"]
    assert f"Limit: {NAME_DISCLOSURE}" in text
    for name in ("Jaylen Bruson", "Jalen Brunson", "Jaylen Brown"):
        assert f"{name} (DET) game logs" not in text
    assert missing_from_text(data, text) == []


async def test_game_logs_disclose_a_name_when_players_cannot_be_read(call):
    down = FixtureTransport(
        {"/players": lambda r: httpx.Response(503, json={"error": {"code": "unavailable", "message": "x"}})}
    )
    result = await call("query_game_logs", {"player": "Cade Cunningham"}, via=down)
    data = result.structured_content
    assert not result.is_error and data["games"]
    assert data["player"]["name"] is None and "suggestions" not in data
    assert any(limit.startswith(NAME_DISCLOSURE) and "could not be read" in limit for limit in data["limits"])


async def test_game_logs_disclose_a_player_missing_from_the_players_list(call):
    # /players lists only current-season players with play-type Diet facts; the backend knows more,
    # but the MCP cannot tell an exact catalog name from a fuzzy match, so it discloses.
    backend = FixtureTransport({"/players": lambda r: httpx.Response(200, json=[])})
    result = await call("query_game_logs", {"player": "Jalen Duren", "season": "2024-25"}, via=backend)
    data = result.structured_content
    assert not result.is_error and data["games"]
    assert data["player"]["closest_match_to"] == "Jalen Duren"
    assert any(limit.startswith(NAME_DISCLOSURE) for limit in data["limits"])


async def test_game_logs_ambiguous_player_returns_needs_choice(call, transport):
    result = await call("query_game_logs", {"player": "Ball"})
    assert result.structured_content == {
        "needs_choice": [{"name": "LaMelo Ball"}, {"name": "Lonzo Ball"}],
        "reason": "ambiguous",
    }
    assert "Ask the user" in text_of(result)
    # The backend was asked once, reported not found, and /players only offered the choice.
    assert [p[0] for p in transport.game_log_params()] == [("player_name", "Ball")]
    assert transport.paths()[-1] == "/api/players"


async def test_game_logs_retry_a_partial_name_that_names_one_player(call, transport):
    data = (await call("query_game_logs", {"player": "Cade"})).structured_content
    assert [p[0] for p in transport.game_log_params()] == [
        ("player_name", "Cade"),
        ("player_name", "Cade Cunningham"),
    ]
    assert data["player"]["name"] == "Cade Cunningham" and data["player"]["name_confirmed"]
    assert '"Cade" was read as Cade Cunningham.' in data["limits"]


async def test_game_logs_unknown_player_offers_suggestions(call, transport):
    result = await call("query_game_logs", {"player": "Jaylin Brun"})
    data = result.structured_content
    assert not result.is_error
    assert transport.resolved == [None]  # below the backend's 0.8 cutoff
    assert data["player_not_found"] == "Jaylin Brun"
    assert data["suggestions"][:2] == ["Jaylen Brown", "Jalen Brunson"]  # closest first, from /players
    assert f"Did you mean: {', '.join(data['suggestions'])}?" in text_of(result)
    assert "games" not in data


async def test_game_logs_a_listed_player_without_logs_is_not_suggested_to_himself(call):
    no_logs = FixtureTransport(
        {
            "/games/game_logs": lambda r: httpx.Response(
                404, json={"error": {"code": "resource_not_found", "message": "No logs."}}
            )
        }
    )
    result = await call("query_game_logs", {"player": "Jalen Duren", "season": "2024-25"}, via=no_logs)
    data, text = result.structured_content, text_of(result)
    assert data == {"player_not_found": "Jalen Duren", "in_player_list": True, "season": "2024-25"}
    assert text == (
        "Jalen Duren is in the CourtAI player list, but CourtAI has no game logs for them in 2024-25."
    )
    assert "Did you mean" not in text


async def test_game_logs_a_traded_player_is_not_called_a_namesake(call):
    def traded(request: httpx.Request) -> httpx.Response:
        body = load("game-logs-cade-cunningham.json")
        rows = sorted(body["game_logs"], key=lambda r: r["GAME_DATE"])
        for index, row in enumerate(rows):
            team = "DAL" if index < len(rows) // 2 else "LAL"
            row["MATCHUP"] = " ".join([team, *row["MATCHUP"].split()[1:]])
        body["game_logs"] = rows
        return httpx.Response(200, json=body)

    via = FixtureTransport({"/games/game_logs": traded})
    data = (await call("query_game_logs", {"player": "Cade Cunningham (DAL)"}, via=via)).structured_content
    assert data["player"]["team"] == "LAL"  # his latest team
    assert not any("namesake" in limit for limit in data["limits"])
    # A team he never played for in these rows still names the namesake limit.
    data = (await call("query_game_logs", {"player": "Cade Cunningham (MEM)"}, via=via)).structured_content
    assert any("not the MEM one; a namesake cannot be selected" in limit for limit in data["limits"])


async def test_game_logs_identical_names_are_resolved_by_the_backend(call):
    # Two current players share a display name. The backend picks the one active that
    # season; the MCP cannot select a namesake, so it passes the name through and says so
    # when a team suffix asked for the other one.
    duplicate = FixtureTransport(
        {"/players": lambda r: httpx.Response(200, json=["Cade Cunningham", "Cade Cunningham"])}
    )
    result = await call("query_game_logs", {"player": "Cade Cunningham (MEM)"}, via=duplicate)
    data = result.structured_content
    assert "needs_choice" not in data
    assert duplicate.game_log_params()[0][0] == ("player_name", "Cade Cunningham")
    assert any("not the MEM one" in limit for limit in data["limits"])


async def test_an_invalid_season_is_an_error(call, transport):
    result = await call("query_game_logs", {"player": "Cade Cunningham", "season": "2025"})
    assert result.is_error
    assert "2025-26" in text_of(result)
    assert "/api/games/game_logs" not in transport.paths()


async def test_game_logs_say_what_the_backend_does_not_report(call):
    result = await call("query_game_logs", CALLS["query_game_logs"])
    data = result.structured_content
    assert all(g["opp_rank"] is None for g in data["games"])
    assert any("does not report the matched teams he did not face" in x for x in data["limits"])
    assert "None" not in text_of(result)


async def test_season_averages_carry_the_backend_season_game_count(call):
    result = await call("query_game_logs", CALLS["query_game_logs"])
    data = result.structured_content
    assert data["season_averages"]["games"] == 64
    assert not any("no game count" in x for x in data["limits"])
    assert "Season averages (CourtAI, 64 games): " in text_of(result)


async def test_game_logs_row_filters_are_refused_while_off(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"row": "sheet:play_types:PRBallHandler:PTS", "ranks": [1, 8]}],
    }
    result = await call("query_game_logs", arguments, sheet_filters=False)
    assert result.is_error
    assert "not enabled" in text_of(result)
    assert "/api/games/game_logs" not in transport.paths()


async def test_game_logs_send_a_sheet_row_straight_through(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [
            {"row": "sheet:play_types:PRBallHandler:PTS", "ranks": [1, 8]},
            {"filter": "Traditional: Rebounds allowed", "ranks": [11, 20]},
        ],
        "date": DATE,
    }
    result = await call("query_game_logs", arguments, sheet_filters=True)
    params = sent_params(transport)
    assert [v for k, v in params if k == "teams_against[]"] == [
        "sheet:play_types:PRBallHandler:PTS",
        "OPP_REB",
    ]
    assert [v for k, v in params if k == "rank_filter[]"] == ["23,30", "11,20"]
    first = result.structured_content["applied"]["filters"][0]
    assert first == {
        "row": "sheet:play_types:PRBallHandler:PTS",
        "metric": "PnR ball handler points allowed per 48",
        "words": "ranked 1–8 of 30 in PnR ball handler points allowed per 48 (the 8 that allow the least)",
        "ranks": [1, 8],
    }
    assert "Filter row sheet:play_types:PRBallHandler:PTS (ranks PnR ball handler points" in text_of(result)


# crf04/statsplus#311: the web app's 15 Defense Sheet Team Filters, label -> exact `sheet:` token.
SHEET_LABELS = {
    "Shot zone: Restricted Area Makes": "sheet:shot_zones:Restricted Area:FGM",
    "Shot zone: Restricted Area Attempts": "sheet:shot_zones:Restricted Area:FGA",
    "Shot zone: Paint (Non-RA) Makes": "sheet:shot_zones:In The Paint (Non-RA):FGM",
    "Shot zone: Paint (Non-RA) Attempts": "sheet:shot_zones:In The Paint (Non-RA):FGA",
    "Shot zone: Mid-Range Makes": "sheet:shot_zones:Mid-Range:FGM",
    "Shot zone: Mid-Range Attempts": "sheet:shot_zones:Mid-Range:FGA",
    "Shot zone: Corner 3 Makes": "sheet:shot_zones:Corner 3:FGM",
    "Shot zone: Corner 3 Attempts": "sheet:shot_zones:Corner 3:FGA",
    "Shot zone: Above the Break 3 Makes": "sheet:shot_zones:Above the Break 3:FGM",
    "Shot zone: Above the Break 3 Attempts": "sheet:shot_zones:Above the Break 3:FGA",
    "Shot type: Catch & Shoot 2s": "sheet:shot_types:Catch and Shoot:FG2M",
    "Shot type: Catch & Shoot 2PA": "sheet:shot_types:Catch and Shoot:FG2A",
    "Shot type: Pull-Up 2PA": "sheet:shot_types:Pullups:FG2A",
    "Shot type: Pull-Up 3PA": "sheet:shot_types:Pullups:FG3A",
    "Shot type: Inside 10 ft 2PA": "sheet:shot_types:Less Than 10 ft:FG2A",
}


@pytest.mark.parametrize(("label", "token"), list(SHEET_LABELS.items()))
async def test_game_logs_send_each_sheet_label_as_its_exact_token(call, transport, label, token):
    arguments = {"player": "Cade Cunningham", "vs": [{"filter": label, "ranks": [21, 30]}]}
    result = await call("query_game_logs", arguments, sheet_filters=True)
    assert not result.is_error, text_of(result)
    params = sent_params(transport)
    assert [v for k, v in params if k == "teams_against[]"] == [token]
    assert [v for k, v in params if k == "rank_filter[]"] == ["1,10"]


async def test_a_shot_zone_label_filters_without_a_row(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Shot zone: Restricted Area Makes", "ranks": [21, 30]}],
        "market": "REB",
    }
    result = await call("query_game_logs", arguments, sheet_filters=True)
    assert [v for k, v in sent_params(transport) if k == "teams_against[]"] == [
        "sheet:shot_zones:Restricted Area:FGM"
    ]
    assert result.structured_content["applied"]["filters"] == [
        {
            "filter": "Shot zone: Restricted Area Makes",
            "metric": "Restricted area field goals made allowed per 48",
            "words": "ranked 21–30 of 30 in allowing Restricted Area Makes (the 10 that allow the most)",
            "ranks": [21, 30],
        }
    ]
    assert "Restricted Area Makes" in text_of(result) and "sheet:" not in text_of(result)


async def test_play_type_volume_labels_are_no_longer_offered(call, transport):
    from statsplus_mcp.vocabulary import FILTER_BY_LABEL

    # Founder, 2026-10-23: the 11 sheet:play_types:<PlayType>:POSS labels were removed (crf04/statsplus#311).
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Play type volume: Isolation Possessions", "ranks": [21, 30]}],
    }
    result = await call("query_game_logs", arguments, sheet_filters=True)
    assert result.is_error
    assert "/api/games/game_logs" not in transport.paths()
    assert not any("Possessions" in label for label in FILTER_BY_LABEL)


async def test_sheet_labels_are_refused_while_sheet_filters_are_off(call, transport):
    arguments = {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Shot zone: Restricted Area Makes", "ranks": [21, 30]}],
    }
    result = await call("query_game_logs", arguments, sheet_filters=False)
    assert result.is_error
    assert "not enabled" in text_of(result)
    assert "/api/games/game_logs" not in transport.paths()


def _shot_zone_drivers(data):
    """Every dict in a result that chains on a shot-zone Defense Sheet row."""

    if isinstance(data, dict):
        if str(data.get("row", "")).startswith("sheet:shot_zones:"):
            yield data
        for value in data.values():
            yield from _shot_zone_drivers(value)
    elif isinstance(data, list):
        for value in data:
            yield from _shot_zone_drivers(value)


async def test_a_matchup_shot_zone_driver_chains_through_its_readable_filter(call, transport):
    result = await call("get_matchup", CALLS["get_matchup"], sheet_filters=True)
    driver = next(
        d
        for d in _shot_zone_drivers(result.structured_content)
        if d["row"] == "sheet:shot_zones:Restricted Area:FGM"
    )
    assert driver["filter"] == "Shot zone: Restricted Area Makes"
    assert (
        "exact filter: Shot zone: Restricted Area Makes or row sheet:shot_zones:Restricted Area:FGM"
        in text_of(result)
    )
    arguments = {"player": "Cade Cunningham", "vs": [{"filter": driver["filter"], "ranks": [21, 30]}]}
    await call("query_game_logs", arguments, sheet_filters=True)
    assert [v for k, v in sent_params(transport) if k == "teams_against[]"] == [driver["row"]]


async def test_vocabulary_and_instructions_name_the_sheet_labels(server_for, transport):
    from statsplus_mcp.vocabulary import vocabulary_markdown

    resource = vocabulary_markdown(sheet_filters=True)
    for label in SHEET_LABELS:
        assert f"- {label}: " in resource, label
    assert (
        "('Shot zone: Restricted Area Makes', ranks [21, 30])"
        in server_for(transport, sheet_filters=True).instructions
    )


async def test_the_shot_zone_filters_are_described_by_setting(server_for, transport):
    on = {t.name: t.description for t in await server_for(transport, sheet_filters=True).list_tools()}
    off = {t.name: t.description for t in await server_for(transport, sheet_filters=False).list_tools()}
    for tools in (on, off):
        assert "Shot zones have only nearest filters" not in tools["query_game_logs"]
    assert "'Shot zone: Restricted Area Makes' (no `row` needed)" in on["query_game_logs"]
    assert "need Defense Sheet row filters, which this server has off" in off["query_game_logs"]


@pytest.mark.parametrize(
    "item",
    [
        {"row": "play_types:PRBallHandler:PTS", "ranks": [1, 8]},
        {"row": "sheet:zones:Corner 3:FGM", "ranks": [1, 8]},
        {"filter": "Play type: Cut", "row": "sheet:play_types:Cut:PTS", "ranks": [1, 8]},
        {"ranks": [1, 8]},
        {"filter": "Play type: Cut", "ranks": [1, 8, 9]},
        {"filter": "Play type: Cut", "ranks": [4]},
    ],
)
async def test_game_logs_reject_malformed_vs_items(call, transport, item):
    result = await call("query_game_logs", {"player": "Cade Cunningham", "vs": [item]}, sheet_filters=True)
    assert result.is_error
    assert "/api/games/game_logs" not in transport.paths()


async def test_the_ranks_schema_is_a_plain_two_item_array(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}
    schema = json.dumps(tools["query_game_logs"].input_schema)
    assert "prefixItems" not in schema
    defs = tools["query_game_logs"].input_schema["$defs"]["VsFilter"]["properties"]["ranks"]
    assert defs["type"] == "array" and defs["minItems"] == 2 and defs["maxItems"] == 2
    assert defs["items"] == {"maximum": 30, "minimum": 1, "type": "integer"}


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_descriptions_and_instructions_follow_the_sheet_filter_setting(
    server_for, transport, sheet_filters
):
    server = server_for(transport, sheet_filters=sheet_filters)
    tools = {t.name: t.description for t in await server.list_tools()}
    chaining = " ".join(tools[name] for name in ("get_slate", "get_matchup", "query_game_logs"))
    instructions = server.instructions
    if sheet_filters:
        assert "row" in tools["query_game_logs"] and "sheet:" in tools["query_game_logs"]
        assert "nearest" not in chaining and "one scale" in instructions
    else:
        assert "nearest" in tools["get_matchup"] and "nearest" in tools["query_game_logs"]
        assert "sheet:" not in chaining
        assert "one scale" not in instructions and "nearest" in instructions


# --- get_targets ------------------------------------------------------------------


async def test_targets_shape(call):
    data = (await call("get_targets", {"date": DATE})).structured_content
    assert data["date"] == DATE and data["live_count"] == 1
    live, idle = data["targets"]
    assert live["status"] == "live" and live["game"]["label"] == "DET @ CHA"
    assert live["qualifiers"] == [{"base": "Play types", "slice": "PnR ball handler", "rule": "≥ 30%"}]
    assert live["fits"] == [
        {
            "name": "Cade Cunningham",
            "team": "DET",
            "thin": False,
            "posted_markets": [],
            "shares": [{"slice": "PnR ball handler", "share": "37%", "league_average": "32%"}],
        }
    ]
    pts = next(
        m for m in live["context"][0]["metrics"] if m["metric"] == "PnR ball handler points allowed per 48"
    )
    assert pts["opponent_rank"] == 26  # the Matchup's rank, passed through
    assert idle["status"] == "idle" and idle["game"] is None and idle["fits"] == []


# --- shapes met in the live /api (crf04/statsplus-mcp#5 live checks) --------


async def test_a_driver_never_names_a_row_the_backend_left_unmeasured(call):
    # Live: CHA's "Less Than 10 ft" 3PT row had a rank but no % vs league, and the
    # 3PM driver printed "(None vs league)". A driver comes from a measured row only.
    matchup = load("matchup-0022501151.json")
    cha = next(t for t in matchup["teams"] if t["tricode"] == "CHA")
    for row in cha["defense_sheet"]["shot_types"]:
        if row["key"] == "Pullups:FG3M":  # his top shot-types slice, the row bearing on 3PM
            row["season"]["percent_vs_league_average"] = None
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["3PM"]["season"]["components"]["shot_types"]["value"] = 0.06
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_matchup", CALLS["get_matchup"], via=transport)
    three = next(m for m in result.structured_content["markets"] if m["market"] == "3PM")
    shot_types = next(d for d in three["drivers"] if d["base"] == "Shot types")
    assert shot_types["vs_league"] is not None
    assert shot_types["slice"] != "Pull-ups"
    assert "None" not in text_of(result)
    slate = await call("get_slate", CALLS["get_slate"], via=transport)
    assert "None" not in text_of(slate)


async def test_a_defensive_market_is_not_presented_as_a_season_blend(call):
    # The backend sends no Blend for TOV, STL, BLK and STKS; the web app's Score Matrix shows "—" there.
    result = await call("get_matchup", CALLS["get_matchup"])
    data = result.structured_content
    tov = next(m for m in data["markets"] if m["market"] == "TOV")
    assert tov["season"]["value"] == 0.04
    assert tov["season"]["no_blend_component"] == "Traditional"
    assert "no_blend_component" not in data["markets"][0]["season"]
    assert "TOV: Season no Blend; Traditional +4% vs league (favourable)." in text_of(result)
    assert any("no Blend for defensive markets" in limit for limit in data["limits"])
    game = await call("get_matchup", CALLS["get_matchup_game"])
    top = [s for t in game.structured_content["teams"] for s in t["top_scores"] if s["market"] == "TOV"]
    assert top and all(s["season"]["no_blend_component"] == "Traditional" for s in top)
    assert any("no Blend for defensive markets" in limit for limit in game.structured_content["limits"])


def test_a_driver_without_a_percent_says_so_rather_than_none():
    driver = {
        "base": "Shot types",
        "slice": "Pull-ups",
        "metric": "Pull-ups 3PT makes allowed per 48",
        "opponent_rank": 6,
        "vs_league": None,
        "diet_share": "40%",
        "filter": "Shot type: Pull-up 3s",
        "filter_match": "exact",
    }
    text = matchup._driver_text(driver, "CHA")
    assert "(% vs league not reported)" in text and "None" not in text


async def test_a_filter_line_states_its_rank_range_once(call):
    result = await call("query_game_logs", CALLS["query_game_logs"])
    line = next(x for x in text_of(result).splitlines() if x.startswith("Filter "))
    assert line.count("1–8") + line.count("1-8") == 1


async def test_a_final_game_states_its_status_once(call):
    slate = await call("get_slate", CALLS["get_slate"])
    assert slate.structured_content["games"][0] == {
        "label": "DET @ CHA",
        "tip": None,
        "state": "final",
        "injury_counts": {"Out": 2, "Doubtful": 0, "Questionable": 1, "Probable": 0, "Available": 1},
    }
    assert "DET @ CHA (final;" in text_of(slate) and "Final (final)" not in text_of(slate)
    targets = await call("get_targets", CALLS["get_targets"])
    assert "(final)" in text_of(targets) and "final, Final" not in text_of(targets)


def _targets_with(threshold: float, share: float):
    body = load("targets-resolve-2026-04-10.json")
    live = body["targets"][0]
    live["target"]["qualifiers"][0]["threshold"] = threshold
    live["players"][0]["shares"][0]["share"] = share
    return FixtureTransport({"/user/targets/resolve": lambda request: httpx.Response(200, json=body)})


async def test_targets_spell_thresholds_and_shares_as_the_web_app_does(call):
    # Web: a threshold keeps the decimal it was typed with (formatShare), an observed
    # share is Math.round to the whole percent (formatObservedShare), halves rounding up.
    result = await call("get_targets", CALLS["get_targets"], via=_targets_with(0.104, 0.605))
    live = result.structured_content["targets"][0]
    assert live["qualifiers"][0]["rule"] == "≥ 10.4%"
    assert live["fits"][0]["shares"][0]["share"] == "61%"
    whole = await call("get_targets", CALLS["get_targets"], via=_targets_with(0.3, 0.37))
    assert whole.structured_content["targets"][0]["qualifiers"][0]["rule"] == "≥ 30%"


async def test_targets_name_opponent_metrics_in_words(call):
    result = await call("get_targets", CALLS["get_targets"])
    metrics = [m["metric"] for m in result.structured_content["targets"][0]["context"][0]["metrics"]]
    assert metrics == [
        "PnR ball handler possessions allowed per 48",
        "PnR ball handler points allowed per 48",
    ]
    assert "PRBallHandler" not in text_of(result)


async def test_recent_form_and_line_questions_route_to_game_logs_before_the_web(server_for, transport):
    # "Has Brunson gone over his line recently" was once answered from a web search alone.
    from statsplus_mcp.server import instructions

    tools = {t.name: t for t in await server_for(transport).list_tools()}
    description = tools["query_game_logs"].description
    assert description.startswith(
        "Use for any question about how a player has played recently or whether he went over a number, "
        "including 'has he gone over his line lately?': call this before searching the web."
    )
    assert (
        "A line the user names wins. With none named, when the player has a posted line for the charted "
        "stat in today's game (or, when he does not play today, his next game within 7 days), every game is "
        "counted over that one line (the answer names it, its day, provider and game). Otherwise a game "
        "CourtAI stored a sportsbook closing line for in the charted stat is counted against that line (the "
        "book is named) and every other game against his season average; say how many games had a real line. "
        "`closing` true counts each game only against its own closing line, even with a posted line, and "
        "leaves out games without one."
    ) in description
    assert (
        "whether he went over a number or his line, call query_game_logs before searching the web"
        in instructions(sheet_filters=False)
    )


def test_the_server_instructions_say_favourable_tov_means_more_turnovers():
    from statsplus_mcp.server import instructions

    assert "for TOV, favourable means more turnovers" in instructions(sheet_filters=False)


@pytest.mark.parametrize("ranks", [[1, 1], [8, 8], [30, 30]])
@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_a_single_rank_filter_keeps_parity(call, ranks, sheet_filters):
    # A one-team range reads "rank 8 of 30", not "ranked 8–8 of 30".
    vs = SHEET_CALLS if sheet_filters else CALLS
    arguments = {**vs["query_game_logs"], "vs": [{**vs["query_game_logs"]["vs"][0], "ranks": ranks}]}
    result = await call("query_game_logs", arguments, sheet_filters=sheet_filters)
    assert not result.is_error, text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []
    # The singular spelling states only a one-team range, and only its own rank.
    assert missing_from_text({"ranks": [8, 9]}, "rank 8 of 30") == ["$.ranks=[8, 9]"]
    assert missing_from_text({"ranks": [8, 8]}, "rank 18 of 30") == ["$.ranks=[8, 8]"]


async def test_no_description_says_positive_favours_the_player(server_for, transport):
    # "Favours the player" reads as good for him; a favourable TOV score means more turnovers.
    for tool in await server_for(transport).list_tools():
        assert "favours the player" not in tool.description, tool.name


# Live Desktop run (2026-09-24): asked about Cade's matchup with no date, Claude guessed
# get_matchup(date="2026-10-28", game="CHA @ DET"), got an empty Slate and called it the offseason.
NO_DATE_GUESSING = "Do not guess another date"


def _empty_slate():
    body = {"slate_date": "2026-10-28", "games": []}
    return FixtureTransport({"/games/slate": lambda request: httpx.Response(200, json=body)})


@pytest.mark.parametrize(
    "name, arguments",
    [("get_slate", {"date": "2026-10-28"}), ("get_matchup", {"game": "CHA @ DET", "date": "2026-10-28"})],
)
async def test_an_empty_slate_asks_for_a_date_instead_of_inviting_a_guess(call, name, arguments):
    result = await call(name, arguments, via=_empty_slate())
    assert not result.is_error
    assert NO_DATE_GUESSING in text_of(result)
    assert "past Slates, such as last season's, can be read by date" in text_of(result)
    # The Unscheduled Matchup answers "how does he match up against X" with no date at all.
    assert "Unscheduled Matchup" in text_of(result)
    assert "`opponent` and no `date` or `game`" in text_of(result)
    assert "In your answer, say there are no games and end by offering an Unscheduled Matchup" in text_of(
        result
    )


async def test_a_game_with_no_date_off_the_slate_retries_as_unscheduled(call):
    # "Pistons at Hornets" with no date: today's Slate has no such game, so Claude must retry
    # as an Unscheduled Matchup rather than stop and offer one.
    text = text_of(await call("get_matchup", {"game": "Pistons at Hornets"}, via=_empty_slate()))
    assert "call get_matchup again with `opponent` and `player` (or `team`), and no `game` or `date`" in text
    dated = text_of(
        await call("get_matchup", {"game": "CHA @ DET", "date": "2026-10-28"}, via=_empty_slate())
    )
    assert "call get_matchup again" not in dated


async def test_the_date_argument_says_not_to_guess_a_future_game(server_for, transport):
    for tool in await server_for(transport).list_tools():
        if tool.name in (
            "backtest_draft_target",
            "get_on_off",
            "get_rotation",
            "get_season_stats",
            "get_defense_ranks",
            "save_target",
            "save_filter_set",
            "publish_report",
            "get_watchlist",
            "watch_players",
            "unwatch_players",
            "update_target",
            "delete_target",
        ):
            continue
        date = tool.input_schema["properties"]["date"]["description"]
        assert "ask the user which date" in date and "never guess" in date, tool.name


async def test_get_matchup_offers_the_unscheduled_matchup_in_its_arguments(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_matchup")
    properties = tool.input_schema["properties"]
    assert "game" not in tool.input_schema.get("required", [])
    assert {"opponent", "team"} <= set(properties)
    assert "Unscheduled Matchup" in properties["date"]["description"]
    assert "Unscheduled Matchup" in tool.description


# --- get_targets Conditions and stat preferences (crf04/statsplus#119) ------------


async def test_targets_state_conditions_and_preferences_in_words(call, transport):
    result = await call("get_targets", CALLS["get_targets"])
    data, text = result.structured_content, text_of(result)
    live, idle = data["targets"]
    assert live["conditions"] == [
        "CHA games on or after 2026-01-01",
        "CHA games where Miles Bridges played at least 25 minutes (a game he missed counts as 0)",
        "a player's games of more than 10 minutes (narrows Backtests only, not these Fits: a future game's "
        "minutes are unknown)",
    ]
    assert live["stat_preferences"] == {"columns": ["PTS/36", "TS%"], "graded_by": "PTS/36"}
    assert idle["conditions"] == [] and idle["stat_preferences"] is None
    assert "Conditions: CHA games on or after 2026-01-01; CHA games where Miles Bridges" in text
    assert "stat preferences: columns PTS/36, TS%, graded_by PTS/36" in text
    assert "1628970" not in text and "1628970" not in json.dumps(data)
    assert transport.paths().count("/api/teams/CHA/season-minutes") == 1
    assert "/api/teams/MIA/season-minutes" not in transport.paths()
    assert missing_from_text(data, text) == []


async def test_a_defender_the_roster_cannot_name_is_unnamed_with_a_limit(call):
    failing = FixtureTransport(
        {
            "/teams/CHA/season-minutes": lambda r: httpx.Response(
                503, json={"error": {"code": "season_unavailable", "message": "no season"}}
            )
        }
    )
    result = await call("get_targets", CALLS["get_targets"], via=failing)
    data, text = result.structured_content, text_of(result)
    assert not result.is_error
    assert data["targets"][0]["conditions"][1].startswith(
        "CHA games where a defender (name not available) played at least 25 minutes"
    )
    limit = "A defender Condition's player could not be named from the opponent's roster."
    assert limit in data["limits"] and f"Limit: {limit}" in text
    assert "1628970" not in text


def _targets_with_conditions(conditions: dict) -> FixtureTransport:
    body = load("targets-resolve-2026-04-10.json")
    extra = json.loads(json.dumps(body["targets"][0]))
    extra["target"].update(id=9, title="CHA second", conditions=conditions, stat_preferences=None)
    body["targets"].append(extra)
    return FixtureTransport({"/user/targets/resolve": lambda request: httpx.Response(200, json=body)})


async def test_target_conditions_spell_every_field_and_share_one_roster_read(call):
    transport = _targets_with_conditions(
        {
            "defender": {"player_id": 4242, "comparator": "under", "minutes": 0},
            "from": None,
            "to": "2026-03-31",
            "player_minutes": 0,
        }
    )
    result = await call("get_targets", CALLS["get_targets"], via=transport)
    data, text = result.structured_content, text_of(result)
    assert data["targets"][2]["conditions"] == [
        "CHA games on or before 2026-03-31",
        "CHA games where a defender (name not available) played fewer than 0 minutes "
        "(a game he missed counts as 0)",
        "a player's games of more than 0 minutes (narrows Backtests only, not these Fits: a future game's "
        "minutes are unknown)",
    ]
    assert "A defender Condition's player could not be named from the opponent's roster." in data["limits"]
    assert "4242" not in text and "4242" not in json.dumps(data)
    assert transport.paths().count("/api/teams/CHA/season-minutes") == 1
    assert missing_from_text(data, text) == []


async def test_slate_states_each_slices_usage_sd_with_its_rank(call):
    text = text_of(await call("get_slate", {"date": DATE}))
    assert "Pull-ups 47% (+0.7 SD; CHA ranks 4, -15% vs league)" in text


# --- get_slate without a date follows the next game day (crf04/statsplus#242) ------------------


def _slate_reply(slate_date: str, fallback: str | None, games: bool = True):
    def handler(_request):
        body = load("slate-2026-04-10.json")
        body = {**body, "slate_date": slate_date, "fallback": fallback}
        if not games:
            body["games"] = []
        return httpx.Response(200, json=body)

    return handler


def _slate_params(transport) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/slate"]


@pytest.mark.parametrize(
    ("slate_date", "fallback", "sentence"),
    [
        (
            "2026-10-20",
            "next_game_day",
            "Today has no games; this is the next game day, 2026-10-20 (fallback: next_game_day).",
        ),
        (
            "2026-04-12",
            "previous_game_day",
            "Today has no games and none is scheduled ahead; this is the last game day, 2026-04-12 (fallback: previous_game_day).",
        ),
    ],
)
async def test_slate_without_a_date_asks_for_the_next_game_day_and_says_which_day_it_got(
    call, transport, slate_date, fallback, sentence
):
    transport.overrides["/games/slate"] = _slate_reply(slate_date, fallback)
    result = await call("get_slate", {})
    assert _slate_params(transport) == [{"fallback": "next_game_day"}]
    assert result.structured_content["date"] == slate_date
    assert result.structured_content["fallback"] == fallback
    lines = [
        line for line in text_of(result).splitlines() if line.startswith(("Today has no games", slate_date))
    ]
    assert lines[0].startswith(sentence)
    assert missing_from_text(result.structured_content, text_of(result)) == []
    assert lines[1].startswith(f"{slate_date} Slate: ")


async def test_slate_without_a_date_is_silent_when_today_has_games(call, transport):
    transport.overrides["/games/slate"] = _slate_reply("2026-04-10", None)
    result = await call("get_slate", {})
    assert _slate_params(transport) == [{"fallback": "next_game_day"}]
    assert result.structured_content["fallback"] is None
    assert any(line.startswith("2026-04-10 Slate: ") for line in text_of(result).splitlines())
    assert "Today has no games" not in text_of(result)


async def test_slate_with_a_date_sends_no_fallback(call, transport):
    await call("get_slate", {"date": DATE})
    assert _slate_params(transport) == [{"date": DATE}]


@pytest.mark.parametrize("fallback", ["next_game_day", "previous_game_day"])
async def test_matchup_without_a_date_states_the_fallback_it_resolved_through(call, transport, fallback):
    transport.overrides["/games/slate"] = _slate_reply("2026-10-20", fallback)
    result = await call("get_matchup", {"game": "DET @ CHA"})
    assert _slate_params(transport) == [{"fallback": "next_game_day"}]
    assert f"(fallback: {fallback})" in text_of(result)
    assert "2026-10-20" in text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []
