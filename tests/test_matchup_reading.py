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
