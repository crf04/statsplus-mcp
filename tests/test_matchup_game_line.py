"""get_matchup states the game's line from ESPN's scoreboard (crf04/statsplus#493) after the team context:
the favourite and spread, the total, each team's implied total, the provider and when it was read, as posted,
in both views. A backend without `game_context.game_line` adds nothing."""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import GAME_CONTEXT, GAME_LINE, FixtureTransport, load, with_game_context
from parity import missing_from_text

pytestmark = pytest.mark.anyio

GAME = "0022501151"
TEAM_VIEW = {"game": "DET @ CHA", "date": "2026-04-10"}
PLAYER_VIEW = {**TEAM_VIEW, "player": "Cade Cunningham"}
LINE = "Game line: DET -6.5, total 224.5; implied DET 115.5, CHA 109.0; DraftKings via ESPN, read 2026-04-10 17:00 ET."
STRUCTURED = {
    "stored": True,
    "favorite": "DET",
    "spread": -6.5,
    "total": 224.5,
    "implied_totals": [{"team": "DET", "implied_total": 115.5}, {"team": "CHA", "implied_total": 109.0}],
    "provider": "DraftKings",
    "source": "ESPN",
    "read_at": "2026-04-10 17:00 ET",
}
NONE_STORED = "Game line: none stored from ESPN for this game."


def served(game_line=GAME_LINE, context=GAME_CONTEXT) -> FixtureTransport:
    block = deepcopy(context)
    if game_line is not None:
        block["game_line"] = deepcopy(game_line)
    transport = FixtureTransport()
    transport.matchups[GAME] = with_game_context(load(f"matchup-{GAME}.json"), block)
    return transport


def unavailable() -> dict:
    return {
        "status": "unavailable",
        "source": "espn_scoreboard",
        "provider": None,
        "read_at": None,
        "favorite_team_id": None,
        "favorite_tricode": None,
        "spread": None,
        "total": None,
        "teams": [],
    }


@pytest.mark.parametrize(
    ("arguments", "heading"),
    [(TEAM_VIEW, "DET @ CHA Matchup, 2026-04-10 Slate."), (PLAYER_VIEW, "Cade Cunningham (DET) vs CHA:")],
)
async def test_both_views_state_the_line_right_after_the_team_context(call, arguments, heading):
    result = await call("get_matchup", arguments, via=served())
    lines = result.content[0].text.splitlines()

    at = next(n for n, line in enumerate(lines) if line.startswith(heading))
    assert lines[at + 1].startswith("DET (away) context before this game")
    assert lines[at + 6] == LINE
    assert result.structured_content["game_line"] == STRUCTURED
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_the_backend_team_order_does_not_change_the_answer(call):
    line = deepcopy(GAME_LINE)
    line["teams"].reverse()

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert LINE in result.content[0].text.splitlines()
    assert result.structured_content["game_line"] == STRUCTURED


async def test_a_home_favourite_leads_the_implied_totals(call):
    line = deepcopy(GAME_LINE)
    line.update(favorite_team_id=1610612766, favorite_tricode="CHA", spread=-2.5, total=230.5)
    line["teams"][0].update(spread=2.5, implied_total=114.0)
    line["teams"][1].update(spread=-2.5, implied_total=116.5)

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert (
        "Game line: CHA -2.5, total 230.5; implied CHA 116.5, DET 114.0; DraftKings via ESPN, read 2026-04-10 "
        "17:00 ET."
    ) in result.content[0].text.splitlines()
    assert result.structured_content["game_line"]["implied_totals"] == [
        {"team": "CHA", "implied_total": 116.5},
        {"team": "DET", "implied_total": 114.0},
    ]


@pytest.mark.parametrize("home_first", [False, True])
async def test_a_pickem_says_so_and_lists_the_away_team_first(call, home_first):
    line = deepcopy(GAME_LINE)
    line.update(favorite_team_id=None, favorite_tricode=None, spread=0.0, total=221.0)
    for team in line["teams"]:
        team.update(spread=0.0, implied_total=110.5)
    if home_first:
        line["teams"].reverse()

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert (
        "Game line: pick'em (spread 0.0), total 221.0; implied DET 110.5, CHA 110.5; DraftKings via ESPN, read "
        "2026-04-10 17:00 ET."
    ) in result.content[0].text.splitlines()
    assert result.structured_content["game_line"] == {
        **STRUCTURED,
        "favorite": None,
        "spread": 0.0,
        "total": 221.0,
        "implied_totals": [{"team": "DET", "implied_total": 110.5}, {"team": "CHA", "implied_total": 110.5}],
    }
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_implied_totals_are_rounded_to_one_decimal_alike_in_text_and_data(call):
    line = deepcopy(GAME_LINE)
    line.update(spread=-3.0, total=224.5)
    line["teams"][0].update(spread=-3.0, implied_total=113.75)
    line["teams"][1].update(spread=3.0, implied_total=110.75)

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert (
        "Game line: DET -3.0, total 224.5; implied DET 113.8, CHA 110.8; DraftKings via ESPN, read 2026-04-10 "
        "17:00 ET."
    ) in result.content[0].text.splitlines()
    assert result.structured_content["game_line"]["implied_totals"] == [
        {"team": "DET", "implied_total": 113.8},
        {"team": "CHA", "implied_total": 110.8},
    ]


async def test_a_line_read_days_before_the_game_states_its_read_date_and_time(call):
    line = {**GAME_LINE, "read_at": "2026-04-08T15:05:00+00:00"}

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert "DraftKings via ESPN, read 2026-04-08 11:05 ET." in result.content[0].text
    assert result.structured_content["game_line"]["read_at"] == "2026-04-08 11:05 ET"


@pytest.mark.parametrize("arguments", [TEAM_VIEW, PLAYER_VIEW])
async def test_a_game_with_no_line_says_so_in_one_clause(call, arguments):
    result = await call("get_matchup", arguments, via=served(unavailable()))

    assert result.structured_content["game_line"] == {"stored": False, "source": "ESPN"}
    assert result.content[0].text.splitlines().count(NONE_STORED) == 1
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_the_line_is_stated_when_the_team_context_is_not_stored(call):
    context = {"status": "unavailable", "computed_at": None, "teams": []}

    result = await call("get_matchup", TEAM_VIEW, via=served(context=context))
    lines = result.content[0].text.splitlines()

    at = lines.index(
        "Team context (pace, ratings, last 5, rest): CourtAI has not stored it for this game yet."
    )
    assert lines[at + 1] == LINE
    assert result.structured_content["game_line"] == STRUCTURED


async def test_a_backend_without_the_line_answers_exactly_as_before(call):
    before = await call("get_matchup", TEAM_VIEW, via=served(game_line=None))

    assert "game_line" not in before.structured_content
    assert "Game line" not in before.content[0].text


async def test_a_null_game_context_adds_no_line(call):
    transport = FixtureTransport()
    transport.matchups[GAME] = {**load(f"matchup-{GAME}.json"), "game_context": None}

    result = await call("get_matchup", TEAM_VIEW, via=transport)
    plain = await call("get_matchup", TEAM_VIEW)

    assert result.content[0].text == plain.content[0].text
    assert result.structured_content == plain.structured_content


async def test_a_winter_read_time_is_converted_to_eastern_standard_time(call):
    line = {**GAME_LINE, "read_at": "2026-11-10T22:00:00+00:00"}

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert "DraftKings via ESPN, read 2026-11-10 17:00 ET." in result.content[0].text
    assert result.structured_content["game_line"]["read_at"] == "2026-11-10 17:00 ET"


async def test_the_provider_is_the_one_espn_names(call):
    line = {**GAME_LINE, "provider": "Caesars Sportsbook"}

    result = await call("get_matchup", TEAM_VIEW, via=served(line))

    assert (
        "Game line: DET -6.5, total 224.5; implied DET 115.5, CHA 109.0; Caesars Sportsbook via ESPN, read "
        "2026-04-10 17:00 ET."
    ) in result.content[0].text.splitlines()
    assert result.structured_content["game_line"]["provider"] == "Caesars Sportsbook"
