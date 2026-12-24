from __future__ import annotations

import typing

import pytest

from statsplus_mcp import vocabulary as v

# The backend's SUPPORTED_TEAM_FILTERS (statsplus-backend app/models/catalogs.py at c57c4fa, plus DRTG from crf04/statsplus#433).
BARE_PLAY_TYPES = {
    *("Transition", "Isolation", "PRBallHandler", "PRRollMan", "OffRebound", "Spotup", "Cut", "Handoff"),
    *("OffScreen", "Misc", "Postup"),
}
BACKEND_TEAM_FILTERS = {
    *("OPP_PTS", "OPP_REB", "OPP_AST", "OPP_STOCKS", "OPP_FTA", "OPP_TOV", "OPP_BLK", "OPP_STL", "DRTG"),
    *("OPP_FG3M", "OPP_FG3A", "C&S 3s", "C&S PTS", "C&S 3A", "PU 2s", "PU 3s", "PU PTS", "Less Than 10 ft"),
    *BARE_PLAY_TYPES,
    *("TwoPtAssists", "ThreePtAssists", "Arc3Assists", "Corner3Assists"),
    *("AtRimAssists", "ShortMidRangeAssists", "LongMidRangeAssists"),
}


@pytest.mark.parametrize(
    ("ranks", "encoded"),
    [
        ((1, 8), "23,30"),
        ((1, 1), "30,30"),
        ((1, 30), "1,30"),
        ((23, 30), "1,8"),  # never "-8": that picks different teams when fewer than 30 are ranked
        ((30, 30), "1,1"),
        ((11, 20), "11,20"),
    ],
)
def test_rank_ranges_are_sent_as_backend_positions_low_high(ranks, encoded):
    assert v.encode_rank_range(*ranks) == encoded


@pytest.mark.parametrize("ranks", [(0, 5), (5, 4), (1, 31), (-3, 2)])
def test_rank_encoding_rejects_ranges_off_the_scale(ranks):
    with pytest.raises(ValueError):
        v.encode_rank_range(*ranks)


def test_matchup_rank_passes_the_backend_rank_through_with_30_allowing_the_most():
    assert v.matchup_rank(1) == 1
    assert v.matchup_rank(26) == 26
    assert v.matchup_rank(30) == 30
    assert v.matchup_rank(None) is None


def test_filter_enum_covers_exactly_the_backend_team_filters():
    # The bare play-type tokens rank points per possession; play types rank their points rows instead
    # (crf04/statsplus#318), the web app's `sheet:play_types:<Key>:PTS`.
    assert {f.token for f in v.OPPONENT_FILTERS} == (BACKEND_TEAM_FILTERS - BARE_PLAY_TYPES) | {
        f"sheet:play_types:{key}:PTS" for key in BARE_PLAY_TYPES
    }
    assert set(typing.get_args(v.FilterLabel)) == set(v.FILTER_BY_LABEL)
    assert len(v.FILTER_BY_LABEL) == len(v.OPPONENT_FILTERS) + 15


SHEET_ROWS = {
    "play_types": ("PTS", "POSS"),
    "shot_types": ("FG2M", "FG2A", "FG3M", "FG3A", "PTS"),
    "shot_zones": ("FGM", "FGA"),
}


def test_every_matchup_row_maps_to_a_real_filter_label():
    for base, slices in v.SLICE_LABELS.items():
        for slice_key in slices:
            for stat in SHEET_ROWS.get(base, (slice_key,)):
                row = v.filter_for_row(base, slice_key, stat)
                assert row is not None and row.label in v.FILTER_BY_LABEL, (base, slice_key, stat)
                assert (row.reason is None) == row.exact


@pytest.mark.parametrize(
    ("base", "slice_key", "stat", "label"),
    [
        ("traditional", "OPP_REB", "OPP_REB", "Traditional: Rebounds allowed"),
        ("assist_locations", "AtRimAssists", "AtRimAssists", "Assist location: Rim"),
        ("shot_types", "Catch and Shoot", "FG3M", "Shot type: Catch & shoot 3s"),
        ("shot_types", "Catch and Shoot", "FG3A", "Shot type: Catch & shoot 3PA"),
        ("shot_types", "Pullups", "FG2M", "Shot type: Pull-up 2s"),
        ("shot_types", "Pullups", "FG3M", "Shot type: Pull-up 3s"),
        ("shot_types", "Less Than 10 ft", "FG2M", "Shot type: Less Than 10 ft"),
        # The :PTS rows (crf04/statsplus#315) are the combined 2*FG2M + 3*FG3M per 48 the points filters rank.
        ("shot_types", "Catch and Shoot", "PTS", "Shot type: Catch & shoot points"),
        ("shot_types", "Pullups", "PTS", "Shot type: Pull-up points"),
        ("play_types", "PRBallHandler", "PTS", "Play type: PnR ball handler"),
    ],
)
def test_a_filter_is_exact_only_when_it_ranks_the_rows_own_metric(base, slice_key, stat, label):
    assert v.filter_for_row(base, slice_key, stat) == v.RowFilter(label, exact=True)


@pytest.mark.parametrize(
    ("base", "slice_key", "stat", "label", "reason"),
    [
        (
            "play_types",
            "PRBallHandler",
            "POSS",
            "Play type: PnR ball handler",
            "PnR ball handler filter ranks PnR ball handler points allowed per 48; "
            "the Matchup ranked possessions allowed per 48",
        ),
        (
            "shot_types",
            "Catch and Shoot",
            "FG2M",
            "Shot type: Catch & shoot points",
            "Catch & shoot points filter ranks 3s and 2s made, as points, allowed per 48; "
            "the Matchup ranked 2PT makes allowed per 48",
        ),
        (
            "shot_types",
            "Catch and Shoot",
            "FG2A",
            "Shot type: Catch & shoot points",
            "Catch & shoot points filter ranks 3s and 2s made, as points, allowed per 48; "
            "the Matchup ranked 2PT attempts allowed per 48",
        ),
        (
            "shot_types",
            "Pullups",
            "FG3A",
            "Shot type: Pull-up 3s",
            "Pull-up 3s filter ranks 3PT makes allowed per 48; the Matchup ranked 3PT attempts allowed per 48",
        ),
        (
            "shot_types",
            "Less Than 10 ft",
            "FG3M",
            "Shot type: Less Than 10 ft",
            "Less Than 10 ft filter ranks 2PT makes allowed per 48; "
            "the Matchup ranked 3PT makes allowed per 48",
        ),
        (
            "shot_types",
            "Less Than 10 ft",
            "PTS",
            "Shot type: Less Than 10 ft",
            "Less Than 10 ft filter ranks 2PT makes allowed per 48; "
            "the Matchup ranked Less Than 10 ft points allowed per 48",
        ),
        (
            "shot_zones",
            "Restricted Area",
            "FGM",
            "Shot type: Less Than 10 ft",
            "Less Than 10 ft filter ranks 2PT makes allowed per 48; "
            "the Matchup ranked Restricted area field goals made allowed per 48",
        ),
        (
            "assist_locations",
            "Assists",
            "Assists",
            "Traditional: Assists allowed",
            "Assists allowed filter ranks assists allowed per 48 (traditional box score); "
            "the Matchup ranked assists (assist locations) allowed per 48",
        ),
    ],
)
def test_a_nearest_filter_says_which_metric_it_ranks_instead(base, slice_key, stat, label, reason):
    assert v.filter_for_row(base, slice_key, stat) == v.RowFilter(label, exact=False, reason=reason)


def test_a_shot_type_points_row_chains_to_its_points_filter_or_its_sheet_row():
    assert v.chain_filter("shot_types", "Catch and Shoot:PTS", sheet_filters=False) == {
        "filter": "Shot type: Catch & shoot points",
        "filter_match": "exact",
    }
    assert v.chain_filter("shot_types", "Less Than 10 ft:PTS", sheet_filters=True) == {
        "row": "sheet:shot_types:Less Than 10 ft:PTS",
        "filter_match": "exact",
    }


def test_chaining_uses_the_exact_sheet_row_when_row_filters_are_on():
    assert v.chain_filter("play_types", "PRBallHandler:PTS", sheet_filters=True) == {
        "row": "sheet:play_types:PRBallHandler:PTS",
        "filter": "Play type: PnR ball handler",
        "filter_match": "exact",
    }
    assert v.chain_filter("shot_zones", "Restricted Area:FGM", sheet_filters=True)["row"] == (
        "sheet:shot_zones:Restricted Area:FGM"
    )
    off = v.chain_filter("shot_zones", "Restricted Area:FGM", sheet_filters=False)
    assert off["filter_match"] == "nearest" and "row" not in off
    assert v.chain_text(off).startswith("nearest filter: Shot type: Less Than 10 ft (")
    assert "game-log filter" not in v.chain_text(off)


def test_a_play_type_points_row_chains_to_its_points_filter_with_row_filters_off():
    assert v.chain_filter("play_types", "Transition:PTS", sheet_filters=False) == {
        "filter": "Play type: Transition",
        "filter_match": "exact",
    }
    assert v.FILTER_BY_LABEL["Play type: Transition"].token == "sheet:play_types:Transition:PTS"


@pytest.mark.parametrize(
    ("reference", "parsed"),
    [
        ("sheet:play_types:PRBallHandler:PTS", ("play_types", "PRBallHandler:PTS")),
        ("sheet:traditional:OPP_REB", ("traditional", "OPP_REB")),
        ("sheet:shot_zones:In The Paint (Non-RA):FGM", ("shot_zones", "In The Paint (Non-RA):FGM")),
        ("sheet:zones:Corner 3:FGM", None),
        ("sheet:play_types:", None),
        ("play_types:PRBallHandler:PTS", None),
    ],
)
def test_sheet_references_parse_only_known_bases(reference, parsed):
    assert v.parse_sheet_reference(reference) == parsed


def test_shot_zone_fallbacks_name_the_nearest_filter():
    row = v.filter_for_row("shot_zones", "Restricted Area", "FGM")
    assert row is not None and row.label == "Shot type: Less Than 10 ft" and not row.exact


def test_scores_are_labelled_on_the_value():
    assert v.score_label(0.09) == "+9% vs league (favourable)"
    assert v.score_label(-0.04) == "-4% vs league (unfavourable)"
    assert v.score_label(0.004) == "+0.4% vs league (favourable)"


@pytest.mark.parametrize("value", [0.0, 0.0004, -0.0004, -0.0])
def test_a_score_that_rounds_to_zero_reads_neutral(value):
    assert v.score_label(value) == "0% vs league (neutral)"


def test_vs_league_and_score_percentages_share_one_format():
    assert v.vs_league_text(14.95) == v.percent_text(0.1495) == "+15%"
    assert v.vs_league_text(0.65) == v.percent_text(0.0065) == "+0.7%"
    assert v.vs_league_text(0.03) == v.percent_text(0.0003) == "0%"
    assert v.vs_league_text(None) is None


def test_rank_words_describe_amounts_not_quality():
    words = [
        v.describe_ranks("Play type: PnR ball handler", 1, 8),
        v.describe_ranks("Play type: PnR ball handler", 23, 30),
        v.describe_ranks("Traditional: Turnovers forced", 26, 30),
        v.describe_ranks("Traditional: Turnovers forced", 1, 5),
        v.describe_ranks("Traditional: Points allowed", 11, 20),
    ]
    assert words[0] == "ranked 1–8 of 30 in allowing PnR ball handler (the 8 that allow the least)"
    assert words[1].endswith("(the 8 that allow the most)")
    assert "force the most" in words[2]
    assert "force the least" in words[3]
    for text in words:
        for judgement in ("weak", "strong", "best", "worst", "soft", "tough"):
            assert judgement not in text


def test_season_for_date_rolls_over_in_october_like_the_backend():
    assert v.season_for_date("2026-04-10") == "2025-26"
    assert v.season_for_date("2025-10-01") == "2025-26"
    assert v.season_for_date("2025-09-30") == "2024-25"
    assert v.season_for_date("2025-08-15") == "2024-25"
    assert v.season_for_date("2000-01-05") == "1999-00"


def test_vocabulary_resource_without_row_filters_marks_nearest_filters():
    text = v.vocabulary_markdown(sheet_filters=False)
    assert v.RANK_SCALE in text
    assert (
        "| Play types | PnR ball handler points allowed per 48 | Play type: PnR ball handler | exact |"
    ) in text
    assert "per possession" not in text
    assert "| Traditional | rebounds allowed per 48 | Traditional: Rebounds allowed | exact |" in text
    assert "Restricted area -> Shot type: Less Than 10 ft" in text
    assert "sheet:<base>" not in text
    assert "probabilities" in text


def test_vocabulary_resource_with_row_filters_explains_the_row_reference():
    text = v.vocabulary_markdown(sheet_filters=True)
    assert "sheet:<base>:<row key>" in text
    assert "nearest" not in text
    assert "probabilities" in text


def test_shares_round_half_up_like_the_web_app():
    # 0.605 * 100 is exactly 60.5 in floating point; Python's round() would give 60, Math.round gives 61.
    assert v.share_text(0.605) == "61%"
    assert v.share_text(0.37) == "37%"
    assert v.share_text(None) is None


def test_thresholds_keep_the_decimal_they_were_typed_with():
    assert v.threshold_text(0.104) == "10.4%"
    assert v.threshold_text(0.4) == "40%"


def test_a_status_label_is_dropped_only_when_it_repeats_the_state():
    assert v.tip_text({"state": "final", "label": "Final"}) is None
    assert v.tip_text({"state": "scheduled", "label": "7:00 PM ET"}) == "7:00 PM ET"
    assert v.tip_text({}) is None


def test_favourable_means_more_of_the_stat_even_for_turnovers():
    # Owner decision (2026-09-24): a favourable TOV score means more turnovers.
    assert v.score_label(0.04) == "+4% vs league (favourable)"
    assert "for TOV, favourable means more turnovers" in v.vocabulary_markdown()


def test_the_glossary_defines_sd_as_his_share_against_the_leagues_distribution():
    text = v.vocabulary_markdown()
    assert (
        "- **SD**: how far his Diet share in a slice sits above (+) or below (-) the league's share, in "
        "standard deviations of the league's distribution of shares in that slice (a z-score from "
        "CourtAI, e.g. +1.6 SD)."
    ) in text


def test_the_glossary_defines_low_confidence_apart_from_a_thin_sample():
    from statsplus_mcp.vocabulary import vocabulary_markdown

    text = vocabulary_markdown()
    assert (
        "- **Low confidence**: a Matchup Score or Fit whose player data in one of its Bases is too slight"
        in text
    )
    assert "- **Thin**: a game-log or Backtest sample with too few games to lean on." in text


@pytest.mark.anyio
async def test_the_server_and_glossary_point_rotation_questions_at_get_rotation(server_for, transport):
    from mcp import Client

    async with Client(server_for(transport)) as c:
        told = c.instructions
        glossary = (await c.read_resource("statsplus://vocabulary")).contents[0].text
    assert (
        "For who starts, when a player plays, how many minutes he has played or whose minutes changed lately, "
        "call get_rotation." in told
    )
    assert "**closed** = on court at the end of the fourth quarter" in glossary


@pytest.mark.anyio
async def test_the_server_tells_the_three_without_questions_apart(server_for, transport):
    from mcp import Client

    async with Client(server_for(transport)) as c:
        told = c.instructions
        tools = {t.name: t.description for t in (await c.list_tools()).tools}
    assert (
        "For how teammates produce while a player is on or off the floor (sits, on the bench), call get_on_off; "
        "for games a player missed, query_game_logs `without`; for who benefits if a player on the day's injury "
        "report sits, get_injury_scenarios." in told
    )
    assert tools["get_on_off"].startswith(
        "Use for how teammates produce while players are on or off the floor"
    )
    assert "(for on/off-floor splits use get_on_off)" in tools["get_rotation"]
