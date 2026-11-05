"""A Log Workspace Filter Set, in the web app's parameter names, as query_game_logs args (crf04/statsplus#382)."""

from __future__ import annotations

import pytest

from statsplus_mcp.filter_set import Unconvertible, query_game_logs_args
from statsplus_mcp.tools.game_logs import VsFilter

# Each web parameter as statsplus-frontend `buildParams` (plus the chart's `line_type` and `line`) writes it,
# and the args an assistant would call query_game_logs with for the same games.
CONVERTS = {
    "player": ({"player_name": "Cade Cunningham"}, {"player": "Cade Cunningham"}),
    "market": ({"line_type": "PTS"}, {"market": "PTS"}),
    "market FG3M is 3PM": ({"line_type": "FG3M"}, {"market": "3PM"}),
    "tracking market": ({"line_type": "REB_CHANCES"}, {"market": "REB_CHANCES"}),
    "typed line": ({"line": "24.5"}, {"line": 24.5}),
    "whole line": ({"line": 30}, {"line": 30}),
    "season": ({"season_filter": "2025-26"}, {"season": "2025-26"}),
    "last N": ({"game_filter": 10}, {"last_n": 10}),
    "last N as text": ({"game_filter": "5"}, {"last_n": 5}),
    "from date": ({"date_filter": "2026-01-02"}, {"from_date": "2026-01-02"}),
    "to date": ({"date_to": "2026-03-01"}, {"to_date": "2026-03-01"}),
    "minutes": ({"minutes_filter": "24,40"}, {"minutes": [24, 40]}),
    "home": ({"location_filter": "Home"}, {"location": "home"}),
    "away": ({"location_filter": "Away"}, {"location": "away"}),
    "both locations": ({"location_filter": "Both"}, {}),
    "opponent": ({"opponent_tricode": "OKC"}, {"opponent": "OKC"}),
    "with": ({"players_on[]": ["Jalen Duren"]}, {"with": ["Jalen Duren"]}),
    "without": ({"players_off[]": ["Jaden Ivey"]}, {"without": ["Jaden Ivey"]}),
    # Positions 1-8 are the 8 teams that allow the most: ranks 23-30.
    "rank count mirrored": (
        {"teams_against[]": ["OPP_PTS"], "rank_filter[]": [8]},
        {"vs": [{"filter": "Traditional: Points allowed", "ranks": [23, 30]}]},
    ),
    "rank range mirrored": (
        {"teams_against[]": ["OPP_REB"], "rank_filter[]": ["21,30"]},
        {"vs": [{"filter": "Traditional: Rebounds allowed", "ranks": [1, 10]}]},
    ),
    "last N positions mirrored": (
        {"teams_against[]": ["OPP_AST"], "rank_filter[]": [-5]},
        {"vs": [{"filter": "Traditional: Assists allowed", "ranks": [1, 5]}]},
    ),
    "play type as its row": (
        {"teams_against[]": ["sheet:play_types:Isolation:PTS"], "rank_filter[]": ["1,10"]},
        {"vs": [{"row": "sheet:play_types:Isolation:PTS", "ranks": [21, 30]}]},
    ),
    "shot zone as its row": (
        {"teams_against[]": ["sheet:shot_zones:Restricted Area:FGM"], "rank_filter[]": ["11,20"]},
        {"vs": [{"row": "sheet:shot_zones:Restricted Area:FGM", "ranks": [11, 20]}]},
    ),
    "shot type label": (
        {"teams_against[]": ["C&S 3s"], "rank_filter[]": [3]},
        {"vs": [{"filter": "Shot type: Catch & shoot 3s", "ranks": [28, 30]}]},
    ),
    "assist location label": (
        {"teams_against[]": ["AtRimAssists", "OPP_TOV"], "rank_filter[]": [10, "5,6"]},
        {
            "vs": [
                {"filter": "Assist location: Rim", "ranks": [21, 30]},
                {"filter": "Traditional: Turnovers forced", "ranks": [25, 26]},
            ]
        },
    ),
    "own stat": ({"self_filters[PTS]": "20,40"}, {"stats": [{"stat": "PTS", "min": 20, "max": 40}]}),
    "own FG3M is 3PM": ({"self_filters[FG3M]": "3,10"}, {"stats": [{"stat": "3PM", "min": 3, "max": 10}]}),
    "own USG_PCT is USG%": (
        {"self_filters[USG_PCT]": "0.25,0.4"},
        {"stats": [{"stat": "USG%", "min": 0.25, "max": 0.4}]},
    ),
    "cleared filters": (
        {
            "player_name": "Cade Cunningham",
            "date_filter": None,
            "opponent_tricode": None,
            "players_on[]": [],
            "teams_against[]": [],
            "rank_filter[]": [],
            "self_filters[PTS]": None,
        },
        {"player": "Cade Cunningham"},
    ),
}


@pytest.mark.parametrize(("filter_set", "args"), CONVERTS.values(), ids=CONVERTS.keys())
def test_each_web_filter_becomes_its_query_game_logs_args(filter_set, args):
    assert query_game_logs_args(filter_set) == args


# statsplus-frontend src/opponentFilters.js OPPONENT_FILTERS: every token the Team Filter offers.
WEB_OPPONENT_TOKENS = [
    "OPP_PTS", "OPP_REB", "OPP_AST", "OPP_STOCKS", "OPP_STL", "OPP_BLK", "OPP_FTA", "OPP_TOV", "DRTG",
    "sheet:shot_zones:Restricted Area:FGM", "sheet:shot_zones:Restricted Area:FGA",
    "sheet:shot_zones:In The Paint (Non-RA):FGM", "sheet:shot_zones:In The Paint (Non-RA):FGA",
    "sheet:shot_zones:Mid-Range:FGM", "sheet:shot_zones:Mid-Range:FGA",
    "sheet:shot_zones:Corner 3:FGM", "sheet:shot_zones:Corner 3:FGA",
    "sheet:shot_zones:Above the Break 3:FGM", "sheet:shot_zones:Above the Break 3:FGA",
    "C&S PTS", "C&S 3s", "C&S 3A", "PU PTS", "PU 2s", "PU 3s", "Less Than 10 ft", "OPP_FG3M", "OPP_FG3A",
    "sheet:shot_types:Catch and Shoot:FG2M", "sheet:shot_types:Catch and Shoot:FG2A",
    "sheet:shot_types:Pullups:FG2A", "sheet:shot_types:Pullups:FG3A", "sheet:shot_types:Less Than 10 ft:FG2A",
    "sheet:play_types:Transition:PTS", "sheet:play_types:Isolation:PTS", "sheet:play_types:Spotup:PTS",
    "sheet:play_types:Handoff:PTS", "sheet:play_types:OffScreen:PTS", "sheet:play_types:Postup:PTS",
    "sheet:play_types:PRBallHandler:PTS", "sheet:play_types:PRRollMan:PTS", "sheet:play_types:Cut:PTS",
    "sheet:play_types:OffRebound:PTS", "sheet:play_types:Misc:PTS",
    "AtRimAssists", "TwoPtAssists", "ThreePtAssists", "Arc3Assists", "Corner3Assists",
    "ShortMidRangeAssists", "LongMidRangeAssists",
]  # fmt: skip


@pytest.mark.parametrize("token", WEB_OPPONENT_TOKENS)
def test_every_team_filter_the_web_app_offers_becomes_a_vs_filter_the_tool_accepts(token):
    [vs] = query_game_logs_args({"teams_against[]": [token], "rank_filter[]": ["1,10"]})["vs"]

    assert VsFilter.model_validate(vs).ranks == [21, 30]
    # Every Defense Sheet row, play types included, goes as its row, never as a `Play type:` label.
    assert ("row" in vs) == token.startswith("sheet:")


REFUSED = {
    "playtype rating": ({"playstyle_RTG_min": 80, "playstyle_RTG_max": 120}, "playstyle_RTG_min"),
    "playtype rating stat": ({"self_filters[PLAYTYPE_RTG]": "80,120"}, "self_filters[PLAYTYPE_RTG]"),
    "FanDuel points market": ({"line_type": "FD_PTS"}, "line_type"),
    "no market": ({"line_type": "None"}, "line_type"),
    "per-possession play type": ({"teams_against[]": ["Isolation"], "rank_filter[]": [5]}, "teams_against[]"),
    "rank missing": ({"teams_against[]": ["OPP_PTS"], "rank_filter[]": []}, "rank_filter[]"),
    "no ranked team": ({"teams_against[]": ["OPP_PTS"], "rank_filter[]": ["31,40"]}, "rank_filter[]"),
    "zero rank": ({"teams_against[]": ["OPP_PTS"], "rank_filter[]": [0]}, "rank_filter[]"),
    "one-ended minutes": ({"minutes_filter": "24"}, "minutes_filter"),
    "lower-case location": ({"location_filter": "home"}, "location_filter"),
    "not a parameter": ({"line_date": "2026-04-10"}, "line_date"),
}


@pytest.mark.parametrize(("filter_set", "field"), REFUSED.values(), ids=REFUSED.keys())
def test_a_filter_a_card_cannot_use_is_refused_naming_its_field(filter_set, field):
    with pytest.raises(Unconvertible) as refused:
        query_game_logs_args(filter_set)
    assert refused.value.field == field


# Values of the wrong JSON type for each Filter Set parameter, as a client other than the web app could send.
WRONG_TYPES = {
    "player_name": [7, True, {}, ["Cade Cunningham"]],
    "line_type": [7, True, {}, ["PTS"]],
    "line": [True, {}, [24.5], "many", "NaN", "Infinity"],
    "season_filter": [2025, True, {}, ["2025-26"]],
    "game_filter": [True, {}, [10], "ten", 2.5],
    "date_filter": [20260102, True, {}, ["2026-01-02"]],
    "date_to": [20260301, True, {}, ["2026-03-01"]],
    "minutes_filter": [24, True, {}, [24, 40], "a,b"],
    "location_filter": [{}, ["Home"], True, 1],
    "opponent_tricode": [7, True, {}, ["OKC"]],
    "players_on[]": ["Jalen Duren", True, {}, [7], [["Jalen Duren"]]],
    "players_off[]": ["Jaden Ivey", True, {}, [{}], [None]],
    "self_filters[PTS]": [20, True, {}, [20, 40], "20,forty"],
}


@pytest.mark.parametrize(
    ("field", "value"),
    [(field, value) for field, values in WRONG_TYPES.items() for value in values],
    ids=[f"{field}={value!r}" for field, values in WRONG_TYPES.items() for value in values],
)
def test_a_value_of_the_wrong_type_is_refused_naming_its_field(field, value):
    with pytest.raises(Unconvertible) as refused:
        query_game_logs_args({"player_name": "Cade Cunningham", field: value})
    assert refused.value.field == field


@pytest.mark.parametrize(
    ("teams", "ranks", "field"),
    [
        ({}, [], "rank_filter[]"),
        ("OPP_PTS", [8], "rank_filter[]"),
        (True, [8], "rank_filter[]"),
        (["OPP_PTS"], {}, "rank_filter[]"),
        (["OPP_PTS"], "8", "rank_filter[]"),
        ([7], [8], "teams_against[]"),
        ([{}], [8], "teams_against[]"),
        ([["OPP_PTS"]], [8], "teams_against[]"),
        (["OPP_PTS"], [{}], "rank_filter[]"),
        (["OPP_PTS"], [[8]], "rank_filter[]"),
        (["OPP_PTS"], [True], "rank_filter[]"),
        (["OPP_PTS"], [1.5], "rank_filter[]"),
    ],
)
def test_a_team_filter_of_the_wrong_type_is_refused_naming_its_field(teams, ranks, field):
    with pytest.raises(Unconvertible) as refused:
        query_game_logs_args({"teams_against[]": teams, "rank_filter[]": ranks})
    assert refused.value.field == field
