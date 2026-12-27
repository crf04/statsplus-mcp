"""get_targets for a user with many Targets: found by `opponent` or `list_only` (crf04/statsplus#619), and all of
them in one short answer (crf04/statsplus#621)."""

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
# Claude Code showed an answer of 48,197 characters whole, and replaced one of 50,414 with a file.
CLAUDE_CODE_SHOWS = 50_000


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


async def test_the_maximum_list_of_long_titles_fits_what_claude_code_shows(call):
    stored = load("targets-list.json")["targets"][0]
    clause = "Average Shooting fouls drawn (SFD) ≥ 12.25"
    title = "CHA vs " + ", ".join([clause] * 10)
    many = [{**stored, "id": 100_000 + i, "title": f"{title} {i}"} for i in range(50)]
    transport = FixtureTransport({"/user/targets": lambda r: httpx.Response(200, json={"targets": many})})

    text = text_of(await call("get_targets", {"list_only": True}, via=transport))

    assert "ID 100049: " in text
    assert len(text) < CLAUDE_CODE_SHOWS


# --- every Target in one short answer (crf04/statsplus#621) ----------------------------------------


def resolving(*items: dict, **overrides) -> FixtureTransport:
    body = {**load("targets-resolve-2026-04-10.json"), "targets": list(items)}
    return FixtureTransport({"/user/targets/resolve": lambda r: httpx.Response(200, json=body), **overrides})


async def test_the_default_answer_is_a_line_a_target_with_its_note_and_fits(call):
    result = await call("get_targets", {"date": DATE})

    lines = [line for line in text_of(result).splitlines() if line.startswith(("Target ", "  "))]
    assert lines == [
        f"Target '{CHA}' (https://courtai.app/targets/7): live, DET @ CHA (final). Backtest PTS/36 +6.5 (+26.5%), "
        "hit rate 87%, 15 player-games. Note: Leaks PnR",
        "  Fits: Cade Cunningham (DET) [no line].",
        f"Target '{MIA}' (https://courtai.app/targets/8): idle. Backtest PTS -2.4 (-18.8%), hit rate 33%, "
        "12 player-games.",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_what_the_targets_share_is_said_once(call):
    text = text_of(await call("get_targets", {"date": DATE}))

    assert text.count("Outcomes are box-score proxies") == 1
    assert text.count("Backtest season: 2025-26.") == 1


async def test_one_opponent_still_gives_what_the_short_answer_leaves_out(call):
    short = text_of(await call("get_targets", {"date": DATE}))
    full = text_of(await call("get_targets", {"date": DATE, "opponent": "CHA"}))

    for detail in ("Conditions: CHA games on or after 2026-01-01", "Backtest TS% ", ": rank 26, "):
        assert detail in full and detail not in short


async def test_targets_with_fits_come_first_then_live_then_idle(call):
    cha, idle = load("targets-resolve-2026-04-10.json")["targets"]
    nobody = {**cha, "target": {**cha["target"], "title": "CHA vs nobody"}, "players": []}

    result = await call("get_targets", {"date": DATE}, via=resolving(idle, nobody, cha))

    assert [t["title"] for t in result.structured_content["targets"]] == [CHA, "CHA vs nobody", MIA]
    line = next(line for line in text_of(result).splitlines() if "CHA vs nobody" in line)
    assert " Nobody fits." in line


async def test_fits_that_could_not_be_read_are_never_nobody_fits(call):
    cha, _ = load("targets-resolve-2026-04-10.json")["targets"]
    unread = {
        **cha,
        "players": [],
        "availability": {"status": "unavailable", "unavailable_reason": "player_pool_unavailable"},
    }

    result = await call("get_targets", {"date": DATE}, via=resolving(unread))

    text = text_of(result)
    assert "Fits could not be fully read: no player pool is stored for the game." in text
    assert "Nobody fits" not in text
    assert missing_from_text(result.structured_content, text) == []


async def test_backtests_from_two_seasons_each_name_their_own(call):
    other = {**load("targets-backtest-8.json"), "season": "2024-25"}
    via = FixtureTransport({"/user/targets/8/backtest": lambda r: httpx.Response(200, json=other)})

    result = await call("get_targets", {"date": DATE}, via=via)

    text = text_of(result)
    assert "2025-26 Backtest PTS/36 +6.5" in text and "2024-25 Backtest PTS -2.4" in text
    assert missing_from_text(result.structured_content, text) == []


async def test_a_fit_with_a_posted_line_has_no_mark_and_a_thin_one_says_so(call):
    cha, _ = load("targets-resolve-2026-04-10.json")["targets"]
    cade = cha["players"][0]
    fits = [
        {**cade, "posted_markets": ["PTS"]},
        {**cade, "name": "Marcus Sasser", "thin": True, "posted_markets": ["PTS"]},
    ]

    text = text_of(await call("get_targets", {"date": DATE}, via=resolving({**cha, "players": fits})))

    assert ("  Fits: Cade Cunningham (DET); Marcus Sasser (DET) [low confidence].") in text.splitlines()


async def test_fifty_broad_targets_with_the_longest_notes_fit_what_claude_code_shows(call):
    # Ten players fit each, more than any real Target; an Apps client's text and data fit the result cap too.
    cha, _ = load("targets-resolve-2026-04-10.json")["targets"]
    fits = [
        {**cha["players"][0], "name": f"Shai Gilgeous-Alexander {n}", "position": "Guard"} for n in range(10)
    ]
    many = [
        {**cha, "players": fits, "target": {**cha["target"], "note": f"{i} " + "x" * 277}} for i in range(50)
    ]

    result = await call("get_targets", {"date": DATE}, via=resolving(*many))

    assert not result.is_error
    assert "Note: 49 xxx" in text_of(result)
    assert len(text_of(result)) < CLAUDE_CODE_SHOWS
