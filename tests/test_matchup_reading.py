from __future__ import annotations

import pytest

from statsplus_mcp.tools.matchup_reading import soft_and_tough


def team_with(n: int) -> dict:
    rows = [
        {"key": f"Slice{i}:PTS", "season": {"rank": i + 1, "percent_vs_league_average": 10.0 - i}}
        for i in range(n)
    ]
    return {"defense_sheet": {"play_types": rows}}


@pytest.mark.parametrize("n", range(0, 9))
def test_softest_and_toughest_never_share_a_slice(n):
    softest, toughest = soft_and_tough(team_with(n), count=3)
    soft = [s["slice"] for s in softest]
    tough = [s["slice"] for s in toughest]
    assert not set(soft) & set(tough)
    assert len(soft) == min(3, n - min(3, n // 2))
    assert len(tough) == min(3, n // 2)
    assert len(soft) + len(tough) == min(6, n)
    # Softest allow the most first; toughest allow the least first.
    assert soft == [f"Slice{i}" for i in range(len(soft))]
    assert tough == [f"Slice{n - 1 - i}" for i in range(len(tough))]


def test_exactly_count_slices_split_between_the_ends():
    softest, toughest = soft_and_tough(team_with(3), count=3)
    assert [s["slice"] for s in softest] == ["Slice0", "Slice1"]
    assert [s["slice"] for s in toughest] == ["Slice2"]


def cell(pct: float, rank: int) -> dict:
    return {"season": {"rank": rank, "percent_vs_league_average": pct}}


def test_a_slice_reads_by_its_points_row_not_its_most_extreme_row():
    # crf04/statsplus#461: a slice's FT-trips or 2PT row can sit far from league average while its points
    # row does not; the slice is read (and ranked soft or tough) by its points row.
    team = {
        "defense_sheet": {
            "play_types": [
                {"key": "OffScreen:PTS", **cell(2.0, 15)},
                {"key": "OffScreen:FTT", **cell(162.0, 30)},
                {"key": "Isolation:PTS", **cell(74.0, 30)},
                {"key": "Handoff:PTS", **cell(-1.0, 16)},
                {"key": "Handoff:FTT", **cell(-77.0, 2)},
                {"key": "Misc:FTT", **cell(66.0, 29)},
            ],
            "shot_types": [
                {"key": "Catch and Shoot:PTS", **cell(-5.0, 13)},
                {"key": "Catch and Shoot:FG2M", **cell(-80.0, 1)},
            ],
            "assist_locations": [{"key": "LongMidRangeAssists", **cell(-67.0, 1)}],
        }
    }
    softest, toughest = soft_and_tough(team, count=3)
    assert [(s["slice"], s["metric"], s["opponent_rank"], s["vs_league"]) for s in softest] == [
        ("Isolation", "Isolation points allowed per 48", 30, "+74%"),
        ("Misc", "Misc FT trips allowed per 48", 29, "+66%"),
        ("Off screen", "Off screen points allowed per 48", 15, "+2%"),
    ]
    assert [(s["slice"], s["metric"], s["opponent_rank"], s["vs_league"]) for s in toughest] == [
        ("Long mid-range", "long mid-range assists allowed per 48", 1, "-67%"),
        ("Catch & shoot", "Catch & shoot points allowed per 48", 13, "-5%"),
        ("Handoff", "Handoff points allowed per 48", 16, "-1%"),
    ]
