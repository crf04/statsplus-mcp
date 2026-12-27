"""A stale source's coverage gap (crf04/statsplus#623, crf04/statsplus-mcp#383): the `Stale:` line
names the last day the Publication covers, the answer's teams' games it is missing, and NBA.com
tracking when the backend names it as the cause. Without `coverage_gap` the line keeps its age."""

import json
from datetime import UTC, datetime
from itertools import permutations

import pytest

from fixture_api import full_slate
from statsplus_mcp.provenance import block_of, brief_footer_lines, footer_lines, merged, raw_block

NOW = datetime(2026, 12, 27, 17, 0, tzinfo=UTC)
ADVICE = " State this once, in a closing line of any answer that uses them."
SAS_BKN = {"game_id": "0022600427", "date": "2026-12-23", "away": "SAS", "home": "BKN"}
NOP_BKN = {"game_id": "0022600450", "date": "2026-12-26", "away": "NOP", "home": "BKN"}
NOP_ORL = {"game_id": "0022600428", "date": "2026-12-23", "away": "NOP", "home": "ORL"}
DATA_DELAYED = "provider_data_delayed"


def read(stream_key="grouped_shot_types_opponent_season", gap=None, **changes):
    entry = {
        "stream_key": stream_key,
        "publication_id": f"pub-{stream_key}",
        "season": "2026-27",
        "coverage_cutoff": "2026-12-23T09:45:00+00:00",
        "freshness": "stale",
        "age_seconds": 3 * 86400 + 3600,
        **changes,
    }
    if gap is not None:
        entry["coverage_gap"] = gap
    return entry


def gap(missing_games, reason=None):
    return {"through": "2026-12-22", "missing_games": missing_games, "reason": reason}


def received(block):
    return block_of({"provenance": block})


def stale_line(*reads):
    lines = footer_lines(received({"generation": list(reads), "sources": {}}), NOW)
    assert lines[0].startswith("Data as of ")
    return lines[1]


def test_one_missing_game_is_named_by_its_teams():
    assert stale_line(read(gap=gap([SAS_BKN]))) == (
        "Stale: shot-type defense, through Dec 22 (missing SAS @ BKN)." + ADVICE
    )


def test_the_data_delay_reason_follows_the_missing_games():
    assert stale_line(read(gap=gap([SAS_BKN], DATA_DELAYED))) == (
        "Stale: shot-type defense, through Dec 22 (missing SAS @ BKN), NBA.com data delayed." + ADVICE
    )


def test_a_team_that_missed_two_games_dates_every_game():
    assert stale_line(read(gap=gap([SAS_BKN, NOP_BKN]))) == (
        "Stale: shot-type defense, through Dec 22 (missing SAS @ BKN Dec 23, NOP @ BKN Dec 26)." + ADVICE
    )


def test_each_team_missing_one_game_needs_no_dates():
    assert stale_line(read(gap=gap([SAS_BKN, NOP_ORL]))) == (
        "Stale: shot-type defense, through Dec 22 (missing SAS @ BKN, NOP @ ORL)." + ADVICE
    )


@pytest.mark.parametrize("missing", [None, []])
def test_no_named_games_says_only_the_last_day_covered(missing):
    assert stale_line(read(gap=gap(missing))) == "Stale: shot-type defense, through Dec 22." + ADVICE


def test_league_wide_data_delay_still_says_why():
    assert stale_line(read(gap=gap(None, DATA_DELAYED))) == (
        "Stale: shot-type defense, through Dec 22, NBA.com data delayed." + ADVICE
    )


def test_an_unknown_reason_adds_no_words():
    assert stale_line(read(gap=gap([SAS_BKN], "provider_tracking_delayed"))) == (
        "Stale: shot-type defense, through Dec 22 (missing SAS @ BKN)." + ADVICE
    )


def test_an_older_backend_keeps_the_age():
    assert stale_line(read()) == "Stale: shot-type defense (3 days old)." + ADVICE


def test_sources_with_one_gap_are_named_together_once():
    same = gap([SAS_BKN], DATA_DELAYED)
    assert stale_line(read(gap=same), read("synergy_play_types_opponent_season", gap=same)) == (
        "Stale: play-type defense and shot-type defense, through Dec 22 (missing SAS @ BKN), "
        "NBA.com data delayed." + ADVICE
    )


def test_sources_with_different_gaps_are_split_by_semicolons():
    assert stale_line(
        read(gap=gap([SAS_BKN], DATA_DELAYED)),
        read("synergy_play_types_opponent_season", gap=gap([])),
        read("player_game_logs", age_seconds=15 * 86400),
    ) == (
        "Stale: game logs (15 days old); play-type defense, through Dec 22; "
        "shot-type defense, through Dec 22 (missing SAS @ BKN), NBA.com data delayed." + ADVICE
    )


def test_the_brief_footer_uses_the_same_words():
    block = {"generation": [read(gap=gap([SAS_BKN], DATA_DELAYED))], "sources": {}}
    assert brief_footer_lines(block, NOW) == [
        "Data as of 2026-12-23 at the oldest; stale: shot-type defense, through Dec 22 "
        "(missing SAS @ BKN), NBA.com data delayed."
    ]


def test_the_brief_footer_splits_different_gaps_by_semicolons():
    block = {
        "generation": [
            read(gap=gap([SAS_BKN], DATA_DELAYED)),
            read("player_game_logs", age_seconds=15 * 86400),
        ],
        "sources": {},
    }
    assert brief_footer_lines(block, NOW) == [
        "Data as of 2026-12-23 at the oldest; stale: game logs (15 days old); shot-type defense, through "
        "Dec 22 (missing SAS @ BKN), NBA.com data delayed."
    ]


def test_diets_with_different_gaps_are_named_by_base():
    diets = ["synergy_play_types", "exact_shot_zones", "grouped_shot_types", "player_assist_locations"]
    reads = [read(key, gap=gap([SAS_BKN] if key == "grouped_shot_types" else [])) for key in diets]
    assert stale_line(*reads) == (
        "Stale: play-type Diets, shot-zone Diets and assist-location Diets, through Dec 22; "
        "shot-type Diets, through Dec 22 (missing SAS @ BKN)." + ADVICE
    )


def test_through_is_the_backends_date_never_shifted():
    # A cutoff late on Dec 23 Eastern is Dec 24 in UTC; `through` is still the date as sent.
    late = read(gap=gap([]), coverage_cutoff="2026-12-24T03:30:00+00:00")
    assert stale_line(late) == "Stale: shot-type defense, through Dec 22." + ADVICE


# --- get_slate: one Publication read by several Matchups -----------------------------------------


async def slate(call, reads):
    blocks = [{"generation": rs, "sources": {}} for rs in reads]
    result = await call(
        "get_slate",
        {"date": "2026-04-10"},
        via=full_slate(len(blocks), scenario="fresh", matchup_blocks=blocks),
    )
    assert not result.is_error
    return result.structured_content


@pytest.mark.anyio
async def test_a_slate_lists_a_publication_once_and_names_no_one_games_teams(call):
    one = read(gap=gap([SAS_BKN], DATA_DELAYED), age_seconds=3 * 86400)
    other = read(gap=gap([NOP_ORL], DATA_DELAYED), age_seconds=3 * 86400 + 60)
    data = await slate(call, [[one], [other]])
    assert data["data_as_of"][1] == (
        "Stale: shot-type defense, through Dec 22, NBA.com data delayed." + ADVICE
    )
    assert data["matchup_generation"] == [{**other, "coverage_gap": gap(None, DATA_DELAYED)}]
    assert [g["matchup_provenance"]["generation"] for g in data["games"]] == [[0], [0]]


@pytest.mark.anyio
@pytest.mark.parametrize("others", [[], [SAS_BKN]])
async def test_a_slate_names_no_games_when_only_one_of_its_matchups_does(call, others):
    one = read(gap=gap([SAS_BKN]), age_seconds=3 * 86400)
    other = read(gap=gap(others), age_seconds=3 * 86400 + 60)
    data = await slate(call, [[one], [other]])
    assert data["data_as_of"][1] == "Stale: shot-type defense, through Dec 22." + ADVICE
    assert "game_id" not in json.dumps(data)


@pytest.mark.parametrize("matchup_first", [True, False])
def test_one_players_logs_and_matchup_keep_both_teams_missing_games(matchup_first):
    # get_spot reads his game logs (his team's games) and his Matchup (both teams' games).
    logs = {"generation": [read(gap=gap([SAS_BKN]))], "sources": {}}
    matchup = {"generation": [read(gap=gap([SAS_BKN, NOP_ORL]))], "sources": {}}
    blocks = [matchup, logs] if matchup_first else [logs, matchup]
    assert footer_lines(merged(map(received, blocks)), NOW)[1] == (
        "Stale: shot-type defense, through Dec 22 (missing NOP @ ORL, SAS @ BKN)." + ADVICE
    )


NO_GAP_LINE = "Stale: shot-type defense (3 days old)." + ADVICE


@pytest.mark.parametrize(
    ("gaps", "line"),
    [
        (
            [gap([SAS_BKN]), gap([NOP_ORL]), gap([SAS_BKN, NOP_ORL])],
            "Stale: shot-type defense, through Dec 22 (missing NOP @ ORL, SAS @ BKN)." + ADVICE,
        ),
        ([gap([SAS_BKN]), gap(None), gap([])], "Stale: shot-type defense, through Dec 22." + ADVICE),
        ([gap([SAS_BKN]), None, gap([SAS_BKN])], NO_GAP_LINE),
        (
            [gap([], DATA_DELAYED), gap([]), gap([], DATA_DELAYED)],
            "Stale: shot-type defense, through Dec 22." + ADVICE,
        ),
    ],
    ids=["every game named", "one league-wide", "one without a gap", "causes disagree"],
)
def test_merged_reads_say_the_same_in_any_order(gaps, line):
    blocks = [received({"generation": [read(gap=g)], "sources": {}}) for g in gaps]
    assert {footer_lines(merged(order), NOW)[1] for order in permutations(blocks)} == {line}


@pytest.mark.parametrize(
    "broken",
    [
        42,
        {},
        {**gap([]), "through": "2026-02-31"},
        gap(42),
        gap([{"date": "2026-12-23", "away": "SAS"}]),
        gap([{**SAS_BKN, "home": None}]),
        gap([{**SAS_BKN, "home": "XYZ"}]),
    ],
)
def test_a_gap_that_cannot_be_read_keeps_the_age(broken):
    assert stale_line(read(gap=broken)) == NO_GAP_LINE


def test_a_cause_that_is_not_text_adds_no_words():
    assert stale_line(read(gap=gap([], {}))) == "Stale: shot-type defense, through Dec 22." + ADVICE


def test_an_away_team_that_missed_two_games_dates_them_too():
    nop_det = {"game_id": "0022600460", "date": "2026-12-26", "away": "NOP", "home": "DET"}
    assert stale_line(read(gap=gap([NOP_ORL, nop_det]))) == (
        "Stale: shot-type defense, through Dec 22 (missing NOP @ ORL Dec 23, NOP @ DET Dec 26)." + ADVICE
    )


def test_the_structured_block_carries_the_games_without_their_ids():
    block = raw_block({"provenance": {"generation": [read(gap=gap([SAS_BKN]))], "sources": {}}})
    assert block["generation"][0]["coverage_gap"] == {
        "through": "2026-12-22",
        "missing_games": [{"date": "2026-12-23", "away": "SAS", "home": "BKN"}],
        "reason": None,
    }


def test_season_and_last_15_reads_with_different_gaps_are_told_apart():
    assert stale_line(
        read(gap=gap([SAS_BKN])),
        read("grouped_shot_types_opponent_l15", gap=gap([SAS_BKN], DATA_DELAYED)),
    ) == (
        "Stale: Last 15 shot-type defense, through Dec 22 (missing SAS @ BKN), NBA.com data delayed; "
        "Season shot-type defense, through Dec 22 (missing SAS @ BKN)." + ADVICE
    )
