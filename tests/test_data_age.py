"""The cards' one-line footer value, `data_age` (crf04/statsplus#155): built from the provenance block the
footer is built from, never from the footer's prose. Expected values are read off the scenarios described in
tests/fixtures/README.md: ledger streams cut off 2026-09-23 09:00 UTC, NBA opponent streams 2026-09-23 03:30
UTC (2026-09-22 in US Eastern); `stale` Diets cut off 2026-09-15 and stale game logs 2026-09-09."""

from __future__ import annotations

import re

import pytest

from fixture_api import NOW, FixtureTransport, load
from statsplus_mcp.provenance import STALE_ADVICE, data_age
from statsplus_mcp.server import CARDS_DIR

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("scenario", "route", "expected"),
    [
        # Everything fresh: the oldest date is the opponent streams' Eastern cutoff.
        ("fresh", "matchup", {"as_of": "2026-09-22", "state": "fresh"}),
        # Stale Diets: their cutoff is the oldest, and the footer has a Stale: line.
        ("stale", "matchup", {"as_of": "2026-09-15", "state": "stale"}),
        ("stale", "game_logs", {"as_of": "2026-09-09", "state": "stale"}),
        # Unavailable streams have no date; the Unavailable: line alone makes it stale.
        ("unavailable", "matchup", {"as_of": "2026-09-22", "state": "stale"}),
        ("unavailable", "game_logs", {"as_of": "2026-09-22", "state": "stale"}),
        # A pool with no verdict (status null) is neither stale nor unavailable: the backend gave no label.
        ("mixed-pool", "matchup", {"as_of": "2026-09-22", "state": "fresh"}),
        # The Slate reads no Publication: its date is the oldest source retrieval, the pool's three days ago.
        ("mixed-pool", "slate", {"as_of": "2026-09-21", "state": "stale"}),
        ("fresh", "slate", {"as_of": "2026-09-24", "state": "fresh"}),
    ],
)
def test_data_age_is_the_oldest_date_and_the_backends_verdict(scenario, route, expected):
    assert data_age(load(f"provenance-{scenario}.json")[route], NOW) == expected


def test_no_block_or_an_empty_one_has_no_data_age():
    assert data_age(None, NOW) is None
    assert data_age({"generation": [], "sources": {}}, NOW) is None


def test_the_card_strips_exactly_the_sentence_the_footer_addresses_to_claude():
    bridge = (CARDS_DIR / "bridge.js").read_text()
    assert re.search(r'STALE_ADVICE: "([^"]+)"', bridge).group(1) == STALE_ADVICE


async def test_a_card_result_carries_data_age_beside_its_footer(call):
    stale = await call(
        "query_game_logs", {"player": "Cade Cunningham"}, via=FixtureTransport(provenance="stale")
    )
    assert stale.structured_content["data_age"] == {"as_of": "2026-09-09", "state": "stale"}
    assert stale.structured_content["data_as_of"][1].startswith("Stale: game logs (as of 9/9/2026).")
    # An older backend sends no provenance: no footer and no data age.
    older = await call("query_game_logs", {"player": "Cade Cunningham"}, via=FixtureTransport())
    assert "data_age" not in older.structured_content and "data_as_of" not in older.structured_content
    # STATSPLUS_HIDE_DATA_AGE hides both, so a card shows no data age either.
    hidden = await call(
        "query_game_logs",
        {"player": "Cade Cunningham"},
        via=FixtureTransport(provenance="stale"),
        hide_data_age=True,
    )
    assert "data_age" not in hidden.structured_content
    # The tool text is unchanged: the full footer, the sentence to Claude included.
    assert stale.content[0].text.endswith(STALE_ADVICE)


def test_the_state_is_the_backends_label_never_the_age():
    # A read cut off seven weeks before now, and 400 days old, but labelled fresh stays fresh; a read cut off
    # today and a minute old but labelled stale is stale. Neither its age nor its cutoff decides it.
    read = next(
        r
        for r in load("provenance-fresh.json")["game_logs"]["generation"]
        if r["stream_key"] == "player_game_logs"
    )
    old_but_fresh = {
        "generation": [{**read, "coverage_cutoff": "2026-08-01T09:00:00+00:00", "age_seconds": 400 * 86400}],
        "sources": {"pool": {"status": "fresh", "retrieved_at": "2025-01-01T12:00:00+00:00"}},
    }
    assert data_age(old_but_fresh, NOW) == {"as_of": "2026-08-01", "state": "fresh"}
    new_but_stale = {
        "generation": [
            {**read, "coverage_cutoff": "2026-09-24T09:00:00+00:00", "freshness": "stale", "age_seconds": 60}
        ],
        "sources": {},
    }
    assert data_age(new_but_stale, NOW) == {"as_of": "2026-09-24", "state": "stale"}
