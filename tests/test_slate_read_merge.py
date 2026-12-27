"""How get_slate merges the Publication reads its games' Matchups reported.

Copies of one Publication merge to its least fresh copy (the backend's
verdict first, then the oldest or unreported age); an unavailable read never
merges with an available one; distinct Publications of one stream stay apart.
"""

import pytest

from fixture_api import full_slate, load

pytestmark = pytest.mark.anyio
DATE = "2026-04-10"
SOURCES = (
    " Sources outside Publications: schedule retrieved 4 hours ago, "
    "player pool retrieved 2 hours ago, injuries retrieved 1 hour ago."
)


def read(**changes):
    base = next(
        r for r in load("provenance-fresh.json")["matchup"]["generation"] if r["stream_key"] == "player_per36"
    )
    return {**base, **changes}


async def slate(call, reads):
    blocks = [{"generation": rs, "sources": {}} for rs in reads]
    result = await call(
        "get_slate",
        {"date": DATE},
        via=full_slate(len(blocks), scenario="fresh", matchup_blocks=blocks),
    )
    assert not result.is_error
    footer = result.structured_content["data_as_of"]
    assert result.content[0].text.splitlines()[-len(footer) :] == footer
    return result.structured_content


async def test_one_publication_read_twice_keeps_the_older_days_warning(call):
    first = read(freshness="stale", age_seconds=86400)
    second = read(freshness="stale", age_seconds=172800)
    data = await slate(call, [[first], [second]])
    assert data["data_as_of"] == [
        "Data as of the 2026-09-23 per-36 rates." + SOURCES,
        "Stale: per-36 rates (as of 9/23/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]
    assert data["matchup_generation"] == [second]


@pytest.mark.parametrize("missing_first", [False, True])
async def test_unavailable_and_available_same_publication_are_both_visible(call, missing_first):
    available = read()
    unavailable = read(freshness="unavailable")
    copies = [unavailable, available] if missing_first else [available, unavailable]
    data = await slate(call, [[copy] for copy in copies])
    assert data["data_as_of"] == [
        "Data as of the 2026-09-23 per-36 rates." + SOURCES,
        "Unavailable: per-36 rates.",
    ]
    assert data["matchup_generation"] == copies
    assert [g["matchup_provenance"]["generation"] for g in data["games"]] == [[0], [1]]


async def test_footer_keeps_distinct_publication_cutoffs_of_one_stream(call):
    first = read()
    corrected = read(publication_id="corrected-per36", coverage_cutoff="2026-09-22T09:00:00+00:00")
    data = await slate(call, [[first], [corrected]])
    assert data["data_as_of"] == [
        "Data as of the 2026-09-23 per-36 rates, and the 2026-09-22 per-36 rates." + SOURCES,
    ]
    assert data["matchup_generation"] == [first, corrected]


async def test_oldest_read_replaces_in_place_without_repointing_other_games(call):
    first = read()
    other = read(stream_key="player_game_logs", publication_id="pub-game-logs")
    older = read(age_seconds=first["age_seconds"] + 1)
    data = await slate(call, [[first, other], [older]])
    entries = data["matchup_generation"]
    assert entries == [older, other]
    assert [
        [entries[i]["publication_id"] for i in g["matchup_provenance"]["generation"]] for g in data["games"]
    ] == [[first["publication_id"], "pub-game-logs"], [first["publication_id"]]]


@pytest.mark.parametrize("unreported", [None, "unknown"])
async def test_unreported_age_remains_the_least_fresh_copy(call, unreported):
    first = read(freshness="stale", age_seconds=172800)
    second = read(freshness="stale", age_seconds=unreported)
    data = await slate(call, [[first], [second]])
    assert data["matchup_generation"] == [second]
    assert data["data_as_of"] == [
        "Data as of the 2026-09-23 per-36 rates." + SOURCES,
        "Stale: per-36 rates (as of 9/23/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]


async def test_freshness_label_beats_a_larger_reported_age(call):
    first = read(freshness="fresh", age_seconds=259200)
    second = read(freshness="stale", age_seconds=86400)
    data = await slate(call, [[first], [second]])
    assert data["matchup_generation"] == [second]
    assert data["data_as_of"] == [
        "Data as of the 2026-09-23 per-36 rates." + SOURCES,
        "Stale: per-36 rates (as of 9/23/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]
