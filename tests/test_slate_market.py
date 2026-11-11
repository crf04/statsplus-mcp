"""get_slate ranks one named market (crf04/statsplus#412): its Season Matchup Score, the Bases it has a
component in, and the per-game Matchups read once across markets."""

from __future__ import annotations

import copy
import json
import re

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, full_slate, load
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.results import MAX_RESULT_CHARS

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"


def text_of(result) -> str:
    return result.content[0].text


async def test_a_named_pts_market_answers_exactly_as_an_omitted_one(call):
    omitted = await call("get_slate", {"date": DATE})
    named = await call("get_slate", {"date": DATE, "market": "PTS"})
    assert named.structured_content == omitted.structured_content
    assert text_of(named) == text_of(omitted)
    assert omitted.structured_content["market"] == "PTS"


async def test_reb_ranks_by_the_season_reb_score_with_its_components_and_diet(call):
    matchup = load("matchup-rebound-types-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["scores"]["REB"]["season"]["components"]["rebound_types"] = {"value": -0.03, "thin": False}
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    result = await call("get_slate", {"date": DATE, "market": "REB"}, via=transport)
    data = result.structured_content
    assert data["market"] == "REB"
    # Ron Holland II's +11% is thin: counted, never listed.
    assert [(e["player"], e["score"]["value"]) for e in data["top"]] == [
        ("Jalen Duren", 0.09),
        ("Miles Bridges", 0.02),
        ("Jaylen Brown", 0.01),
    ]
    assert data["excluded_thin"] == 1
    assert [(e["player"], e["score"]["value"]) for e in data["bottom"]] == [("Cade Cunningham", -0.05)]
    # No points context outside the points market.
    assert all("season_scoring" not in e for e in data["top"] + data["bottom"])
    assert data["bottom"][0]["bases"] == [
        {
            "base": "Traditional",
            "component": {"value": -0.05, "label": "-5% vs league (unfavourable)", "thin": False},
            "slices": [],
            "driver": {
                "slice": "Rebounds",
                "metric": "rebounds allowed per 48",
                "opponent_rank": 9,
                "vs_league": "-8%",
                "diet_share": None,
                "filter": "Traditional: Rebounds allowed",
                "filter_match": "exact",
            },
        },
        {
            "base": "Rebound types",
            "component": {"value": -0.03, "label": "-3% vs league (unfavourable)", "thin": False},
            "slices": [
                {
                    "slice": "DREB off 3PT misses",
                    "share": "38%",
                    "sd": "+0.8 SD",
                    "opponent_rank": 27,
                    "vs_league": "+5%",
                },
                {
                    "slice": "DREB off 2PT misses",
                    "share": "34%",
                    "sd": "-0.9 SD",
                    "opponent_rank": 7,
                    "vs_league": "-11%",
                },
                {
                    "slice": "OREB off 2PT misses",
                    "share": "10%",
                    "sd": "+0.2 SD",
                    "opponent_rank": 6,
                    "vs_league": "-20%",
                },
                {
                    "slice": "OREB off 3PT misses",
                    "share": "8%",
                    "sd": "+0.6 SD",
                    "opponent_rank": 10,
                    "vs_league": "-11%",
                },
                {
                    "slice": "DREB off FT misses",
                    "share": "6%",
                    "sd": "-0.2 SD",
                    "opponent_rank": 13,
                    "vs_league": "-4%",
                },
                {
                    "slice": "OREB off FT misses",
                    "share": "4%",
                    "sd": "+0.2 SD",
                    "opponent_rank": 4,
                    "vs_league": "-28%",
                },
            ],
            # His largest slice (38% at +5%) pulls against his -5% score; 34% at -11% moved it most.
            "driver": {
                "slice": "DREB off 2PT misses",
                "metric": "defensive rebounds off two-point misses allowed per 48",
                "opponent_rank": 7,
                "vs_league": "-11%",
                "diet_share": "34%",
                "contribution": "-4%",
                "filter": "Traditional: Rebounds allowed",
                "filter_match": "nearest",
                "nearest_reason": "Rebounds allowed filter ranks rebounds allowed per 48; the Matchup ranked "
                "defensive rebounds off two-point misses allowed per 48",
            },
        },
    ]
    text = text_of(result)
    assert (
        "Top 3 players by Season REB Matchup Score, favourable only (1 low-confidence score(s) excluded)."
        in text
    )
    assert "1. Jalen Duren (DET away at CHA, DET @ CHA): +9% vs league (favourable)." in text
    assert (
        "   Traditional +9% vs league (favourable): Rebounds, CHA ranks 9 in rebounds allowed per 48 "
        "(-8% vs league); exact filter: Traditional: Rebounds allowed (ranks the same Season metric)."
    ) in text
    assert "PPG" not in text and "points (PTS)" not in text
    assert missing_from_text(data, text) == []


async def test_a_one_base_defensive_market_ranks_by_its_single_component(call):
    result = await call("get_slate", {"date": DATE, "market": "TOV"})
    data = result.structured_content
    # TOV has no Blend: Cade's one Traditional component is his score, and more turnovers is favourable.
    assert [(e["player"], e["score"]) for e in data["top"]] == [
        ("Cade Cunningham", {"value": 0.04, "label": "+4% vs league (favourable)"})
    ]
    assert data["bottom"] == []
    assert [(b["base"], b["component"]["value"]) for b in data["top"][0]["bases"]] == [("Traditional", 0.04)]
    assert data["top"][0]["bases"][0]["driver"]["metric"] == "turnovers forced per 48"
    text = text_of(result)
    assert (
        "Top 1 players by Season TOV Matchup Score, favourable only (0 low-confidence score(s) excluded)."
        in text
    )
    assert "No unfavourable Matchup Scores." in text
    assert missing_from_text(data, text) == []


async def test_a_player_with_a_blk_score_but_no_blk_line_ranks_for_blk(call):
    matchup = load("matchup-injuries-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    assert "BLK" not in cade["posted_markets"]
    cade["scores"]["BLK"] = {
        "season": {"components": {"traditional": {"value": 0.06, "thin": False}}, "missing_inputs": []},
        "last_15": {"components": {}, "missing_inputs": ["team_defense:traditional"]},
    }
    transport = FixtureTransport()
    transport.matchups["0022501151"] = matchup
    data = (await call("get_slate", {"date": DATE, "market": "BLK"}, via=transport)).structured_content
    assert [(e["player"], e["score"]) for e in data["top"]] == [
        ("Cade Cunningham", {"value": 0.06, "label": "+6% vs league (favourable)"})
    ]


async def test_two_markets_on_one_date_read_each_games_matchup_once(call, transport):
    cache = SharedCache()
    reb = (await call("get_slate", {"date": DATE, "market": "REB"}, cache=cache)).structured_content
    ast = (await call("get_slate", {"date": DATE, "market": "AST"}, cache=cache)).structured_content
    # Each market is its own answer, built from the one read of each game.
    assert [e["player"] for e in reb["top"]] == ["Jalen Duren", "Miles Bridges", "Jaylen Brown"]
    assert [e["player"] for e in ast["top"]] == ["Cade Cunningham", "Jordan Poole", "LaMelo Ball"]
    game_ids = [r.url.params["game_id"] for r in transport.requests if r.url.path == "/api/games/matchup"]
    assert sorted(game_ids) == ["0022501151", "0022501152"]


@needs_node
async def test_the_card_titles_the_ranked_market(call):
    html = render_card("slate", (await call("get_slate", {"date": DATE, "market": "REB"})).structured_content)
    assert '<div class="sub">Season REB Matchup Score · each bar is his Diet in that Base</div>' in html
    assert "ppg" not in html
    # Traditional has no Diet, so it draws no strip.
    assert '<div class="strip">' not in html


@needs_node
async def test_a_card_with_no_scores_still_names_the_ranked_market(call):
    result = await call("get_slate", {"date": DATE, "market": "STL"})
    assert result.structured_content["top"] == result.structured_content["bottom"] == []
    html = render_card("slate", result.structured_content)
    assert '<div class="sub">Season STL Matchup Score</div>' in html
    assert "2 games, but no scores that are not low confidence or exactly 0." in html


def six_base_slate() -> FixtureTransport:
    """The 15-game Slate with every player carrying Cade's whole Diet in every Base and a PRA component in
    all six Bases (Rebound types included, as the backend documents for PR/RA/PRA), half of them negative so
    both lists fill to ten."""

    source = load("matchup-rebound-types-0022501151.json")
    cade = next(p for p in source["players"] if p["name"] == "Cade Cunningham")
    transport = full_slate()
    original = transport.overrides["/games/matchup"]

    def enriched(request: httpx.Request) -> httpx.Response:
        body = original(request).json()
        body["teams"] = copy.deepcopy(source["teams"])
        for index, player in enumerate(body["players"]):
            player["diet_shares"] = copy.deepcopy(cade["diet_shares"])
            player["scores"] = copy.deepcopy(cade["scores"])
            player["scores"]["PRA"]["season"]["components"]["rebound_types"] = {"value": 0.03, "thin": False}
            if index % 2:
                for window in player["scores"]["PRA"].values():
                    if window.get("blend"):
                        window["blend"]["value"] = -window["blend"]["value"]
                    for cell in (window.get("components") or {}).values():
                        if cell and cell.get("value") is not None:
                            cell["value"] = -cell["value"]
        return httpx.Response(200, json=body)

    transport.overrides["/games/matchup"] = enriched
    return transport


async def test_a_six_base_market_on_a_full_slate_cuts_each_diet_to_fit_the_result_cap(call):
    result = await call("get_slate", {"date": DATE, "market": "PRA"}, via=six_base_slate())
    assert not result.is_error, text_of(result)
    data = result.structured_content
    assert len(text_of(result)) + len(json.dumps(data)) < MAX_RESULT_CHARS
    assert (len(data["top"]), len(data["bottom"])) == (10, 10)
    assert [b["base"] for b in data["top"][0]["bases"]] == [
        "Shot types",
        "Shot zones",
        "Play types",
        "Assist locations",
        "Traditional",
        "Rebound types",
    ]
    # His largest slices only, largest share first; the driving slice is still named.
    play_types = data["top"][0]["bases"][2]
    assert [s["slice"] for s in play_types["slices"]] == ["PnR ball handler", "Isolation"]
    assert play_types["driver"]["slice"] == "PnR ball handler"
    limit = (
        "To keep the result within its size limit, each Base lists only his 2 largest Diet slices; 400 of 600 "
        "slices are left out (get_matchup lists his whole Diet)."
    )
    assert limit in data["limits"]
    text = text_of(result)
    assert limit in text
    assert "Each Base lists his 2 largest Diet slices, largest share first" in text
    assert (
        "   Play types +7% vs league (favourable): PnR ball handler 37% (+0.5 SD; CHA ranks 26, +14% vs league); "
        "Isolation 14% (+0.1 SD; CHA ranks 25, +12% vs league). Driving slice PnR ball handler (37% of his Diet, "
        "+14% vs league, contribution +5%)"
    ) in text


def six_publication_slate() -> FixtureTransport:
    """six_base_slate whose games read six different Publications of every stream (only `publication_id`
    differs), so the Slate's Matchup reads list 90 entries and one slice per Base still passes the cap."""

    transport = six_base_slate()
    original = transport.overrides["/games/matchup"]

    def published(request: httpx.Request) -> httpx.Response:
        body = original(request).json()
        cohort = int(request.url.params["game_id"][-2:]) % 6
        for index, read in enumerate(body["provenance"]["generation"]):
            read["publication_id"] = f"00000000-0000-0000-{index:04d}-{cohort:012d}"
        return httpx.Response(200, json=body)

    transport.overrides["/games/matchup"] = published
    return transport


async def test_a_slate_too_large_at_one_slice_names_fewer_players_to_fit_the_result_cap(call):
    result = await call("get_slate", {"date": DATE, "market": "PRA"}, via=six_publication_slate())
    assert not result.is_error, text_of(result)
    data = result.structured_content
    assert len(text_of(result)) + len(json.dumps(data)) < MAX_RESULT_CHARS
    assert len(data["matchup_generation"]) == 90
    assert data["diet_slices"] == 1
    assert (len(data["top"]), len(data["bottom"])) == (7, 7)
    limit = (
        "To keep the result within its size limit, each list names only its first 7 players; 3 favourable and "
        "3 unfavourable players are left out (get_matchup lists every player in one game)."
    )
    assert limit in data["limits"]
    assert limit in text_of(result)
    assert "Top 7 players by Season PRA Matchup Score" in text_of(result)


@needs_node
async def test_a_trimmed_diet_draws_each_kept_slice_at_its_share_beside_the_rest_of_his_diet(call):
    html = render_card(
        "slate",
        (await call("get_slate", {"date": DATE, "market": "PRA"}, via=six_base_slate())).structured_content,
    )
    strip = html.split('<span class="bl">Play</span><div class="seg">', 1)[1].split("</div>", 1)[0]
    widths = [float(w) for w in re.findall(r'style="flex:([\d.]+)', strip)]
    # PnR ball handler 37%, Isolation 14%, then the 49% of his Diet left out.
    assert widths == [37, 14, 49]
    assert widths[0] / sum(widths) == 0.37
    assert (
        '<span class="rest" style="flex:49" data-tip="Other slices: 49% of his Diet, not listed"><i>other 49%</i></span>'
        in strip
    )
    assert "<span>· his 2 largest slices per Base; blank = the rest of his Diet</span>" in html
