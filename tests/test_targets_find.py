"""Finding a saved Target among many (crf04/statsplus#619): get_targets by `opponent`, or `list_only`."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
CHA = "CHA vs P&R ball handler ≥ 30%"
MIA = "MIA vs Transition ≥ 20%"
CHA_LINE = f"ID 7: {CHA} (https://courtai.app/targets/7)"
MIA_LINE = f"ID 8: {MIA} (https://courtai.app/targets/8)"
# Claude Code cut a 50,414-character answer to its start; this stays well under that.
CLAUDE_CODE_SHOWS = 30_000


def text_of(result) -> str:
    return result.content[0].text


def paths(transport: FixtureTransport) -> list[str]:
    """Every read the call made, without the usage event each call posts."""

    return [r.url.path for r in transport.requests if r.method == "GET"]


async def test_list_only_gives_every_id_title_and_link_and_reads_nothing_else(call, transport):
    result = await call("get_targets", {"list_only": True})

    assert text_of(result).splitlines() == ["Saved Targets: 2.", CHA_LINE, MIA_LINE]
    assert result.structured_content == {
        "saved_targets": [
            {"id": 7, "title": CHA, "url": "https://courtai.app/targets/7"},
            {"id": 8, "title": MIA, "url": "https://courtai.app/targets/8"},
        ]
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []
    assert paths(transport) == ["/api/user/targets"]


@pytest.mark.parametrize("opponent", ["MIA", "Heat", "miami heat"])
async def test_list_only_with_an_opponent_keeps_only_that_teams_targets(call, opponent):
    result = await call("get_targets", {"list_only": True, "opponent": opponent})

    assert text_of(result).splitlines() == ["Saved Targets against MIA: 1.", MIA_LINE]


async def test_an_opponent_narrows_the_full_answer_and_the_backtests_read(call):
    transport = FixtureTransport(
        {"/user/targets/backtests": lambda r: httpx.Response(200, json={"backtests": []})}
    )
    result = await call("get_targets", {"date": DATE, "opponent": "Heat"}, via=transport)

    text = text_of(result)
    assert f"{DATE} Slate: 1 Targets against MIA, 0 live." in text
    assert f"Target '{MIA}'" in text
    assert CHA not in text
    assert [t["title"] for t in result.structured_content["targets"]] == [MIA]
    assert "/api/user/targets/8/backtest" in paths(transport)
    assert "/api/user/targets/7/backtest" not in paths(transport)


@pytest.mark.parametrize("list_only", [False, True])
async def test_an_opponent_with_no_targets_says_so(call, list_only):
    result = await call("get_targets", {"date": DATE, "opponent": "BOS", "list_only": list_only})

    said = "Saved Targets against BOS: 0." if list_only else "The user has no Targets against BOS."
    assert said in text_of(result).splitlines()


async def test_an_unknown_opponent_is_refused_before_any_read(call, transport):
    result = await call("get_targets", {"opponent": "Sonics"})

    assert text_of(result).startswith('"Sonics" does not name one NBA team. Teams: Atlanta Hawks (ATL), ')
    assert paths(transport) == []


async def test_a_full_answer_for_many_targets_opens_with_the_two_ways_to_find_one(call):
    body = load("targets-resolve-2026-04-10.json")
    many = {**body, "targets": body["targets"][:1] * 11}
    transport = FixtureTransport({"/user/targets/resolve": lambda r: httpx.Response(200, json=many)})

    lines = text_of(await call("get_targets", {"date": DATE}, via=transport)).splitlines()

    hint = "To find one, call again with `opponent`, or `list_only` for every title and link."
    assert lines.index(hint) < next(i for i, line in enumerate(lines) if line.startswith("Target '"))


async def test_the_maximum_list_of_long_titles_fits_what_claude_code_shows(call):
    stored = load("targets-list.json")["targets"][0]
    clause = "Average Shooting fouls drawn (SFD) ≥ 12.25"
    title = "CHA vs " + ", ".join([clause] * 10)
    many = [{**stored, "id": 100_000 + i, "title": f"{title} {i}"} for i in range(50)]
    transport = FixtureTransport({"/user/targets": lambda r: httpx.Response(200, json={"targets": many})})

    text = text_of(await call("get_targets", {"list_only": True}, via=transport))

    assert "ID 100049: " in text
    assert len(text) < CLAUDE_CODE_SHOWS
