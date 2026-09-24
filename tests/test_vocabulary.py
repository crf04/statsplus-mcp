from __future__ import annotations

import typing

import pytest

from statsplus_mcp import vocabulary as v

# The backend's SUPPORTED_TEAM_FILTERS (statsplus-backend app/models/catalogs.py at c57c4fa).
BACKEND_TEAM_FILTERS = {
    *("OPP_PTS", "OPP_REB", "OPP_AST", "OPP_STOCKS", "OPP_FTA", "OPP_TOV", "OPP_BLK", "OPP_STL"),
    *("OPP_FG3M", "OPP_FG3A", "C&S 3s", "C&S PTS", "C&S 3A", "PU 2s", "PU 3s", "PU PTS", "Less Than 10 ft"),
    *("Transition", "Isolation", "PRBallHandler", "PRRollMan", "OffRebound", "Spotup", "Cut", "Handoff"),
    *("OffScreen", "Misc", "Postup", "TwoPtAssists", "ThreePtAssists", "Arc3Assists", "Corner3Assists"),
    *("AtRimAssists", "ShortMidRangeAssists", "LongMidRangeAssists"),
}


@pytest.mark.parametrize(
    ("ranks", "encoded"),
    [
        ((1, 8), "8"),  # [1, N] -> N: the first N (allow the most)
        ((1, 1), "1"),
        ((1, 30), "30"),
        ((23, 30), "-8"),  # [31 - N, 30] -> -N: the last N (allow the least)
        ((30, 30), "-1"),
        ((2, 30), "-29"),
        ((11, 20), "11,20"),
        ((5, 5), "5,5"),
    ],
)
def test_rank_encoding_matches_the_frontend_and_select_rank(ranks, encoded):
    assert v.encode_rank_range(*ranks) == encoded


@pytest.mark.parametrize("ranks", [(0, 5), (5, 4), (1, 31), (-3, 2)])
def test_rank_encoding_rejects_ranges_off_the_scale(ranks):
    with pytest.raises(ValueError):
        v.encode_rank_range(*ranks)


def test_matchup_rank_flip_puts_allows_the_most_at_one():
    # Matchup rank 1 allows the fewest; on the tools' scale that is 30.
    assert v.flip_matchup_rank(1) == 30
    assert v.flip_matchup_rank(26) == 5
    assert v.flip_matchup_rank(30) == 1
    assert v.flip_matchup_rank(None) is None


def test_filter_enum_covers_exactly_the_backend_team_filters():
    assert {f.token for f in v.OPPONENT_FILTERS} == BACKEND_TEAM_FILTERS
    assert set(typing.get_args(v.FilterLabel)) == set(v.FILTER_BY_LABEL)
    assert len(v.FILTER_BY_LABEL) == len(v.OPPONENT_FILTERS)
    assert not any("zone" in label.lower() for label in v.FILTER_BY_LABEL)


def test_every_matchup_row_maps_to_a_real_filter_label():
    for base, slices in v.SLICE_LABELS.items():
        for slice_key in slices:
            for stat, market in (("PTS", "PTS"), ("FG3M", "3PM"), ("FG3A", "FG3A"), ("FG2A", "FG2A")):
                row = v.filter_for_row(base, slice_key, slice_key if base != "shot_types" else stat, market)
                assert row is not None and row.label in v.FILTER_BY_LABEL, (base, slice_key, stat)
                assert row.exact == (base != "shot_zones")


def test_shot_zone_fallbacks_name_the_nearest_filter():
    row = v.filter_for_row("shot_zones", "Restricted Area", "FGM", "PTS")
    assert row == v.RowFilter("Shot type: Less Than 10 ft", exact=False)


def test_scores_are_labelled_on_the_value():
    assert v.score_label(0.09) == "+9% vs league (favourable)"
    assert v.score_label(-0.04) == "-4% vs league (unfavourable)"
    assert v.score_label(0.0) == "+0% vs league (neutral)"
    assert v.score_label(0.004) == "+0.4% vs league (favourable)"


def test_rank_words_describe_amounts_not_quality():
    words = [
        v.describe_ranks("Play type: PnR ball handler", 1, 8),
        v.describe_ranks("Play type: PnR ball handler", 23, 30),
        v.describe_ranks("Traditional: Turnovers forced", 1, 5),
        v.describe_ranks("Traditional: Points allowed", 11, 20),
    ]
    assert words[0] == "ranked 1–8 of 30 in allowing PnR ball handler (the 8 that allow the most)"
    assert words[1].endswith("(the 8 that allow the least)")
    assert "force the most" in words[2]
    for text in words:
        for judgement in ("weak", "strong", "best", "worst", "soft", "tough"):
            assert judgement not in text


def test_season_for_date():
    assert v.season_for_date("2026-04-10") == "2025-26"
    assert v.season_for_date("2025-10-22") == "2025-26"
    assert v.season_for_date("2000-01-05") == "1999-00"


def test_vocabulary_resource_has_the_rank_scale_table_and_fallbacks():
    text = v.vocabulary_markdown()
    assert v.RANK_SCALE in text
    assert "| Play types | PnR ball handler | Play type: PnR ball handler |" in text
    assert "Restricted area -> Shot type: Less Than 10 ft" in text
    assert "probabilities" in text
