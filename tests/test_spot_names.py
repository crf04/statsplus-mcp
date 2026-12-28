"""get_spot with a name that is not exactly in the CourtAI player list (crf04/statsplus#648).

The backend's game logs fuzzy-match such a name without saying whom they picked, so the spot is the closest
match to the typed name, never stated as the player; every other section is read with the typed name, and none
may answer for a different player.
"""

from __future__ import annotations

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import load, text_of
from parity import missing_from_text
from test_card_spot import render, rich_api, words
from test_spot import DATE, POSTED, section_text

pytestmark = pytest.mark.anyio

TYPO = "Cade Cuningham"


def fuzzy_logs(request: httpx.Request) -> httpx.Response:
    """The backend's silent closest match: Cade Cunningham's DET logs for any name."""

    return httpx.Response(200, json=load("game-logs-cade-cunningham.json") | {"posted_line": POSTED})


def exact_rotation(request: httpx.Request) -> httpx.Response:
    """The backend's rotation matches a name exactly, never fuzzily."""

    if request.url.params.get("player_name", "").casefold() != "cade cunningham":
        message = "No player named that has rotation data."
        return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": message}})
    return httpx.Response(200, json=load("rotation-player-ausar-thompson.json"))


def typo_api():
    return rich_api(**{"/games/game_logs": fuzzy_logs, "/games/rotation": exact_rotation})


async def test_a_misspelled_name_gives_the_closest_matchs_spot_never_stated_as_him(call):
    result = await call("get_spot", {"player": TYPO, "date": DATE}, via=typo_api())
    text, data = text_of(result), result.structured_content

    assert not result.is_error, text
    assert data["player"] is None and data["closest_match_to"] == TYPO and data["team"] == "DET"
    assert data["suggestions"] == ["Cade Cunningham"]
    assert 'The closest match to "Cade Cuningham" (DET), PTS, 2026-04-10: four sections' in text
    assert (
        'CourtAI matched this name itself; these logs may be for the closest catalog name, not necessarily "Cade '
        'Cuningham"; CourtAI does not say whom it picked. Do not present this spot as "Cade Cuningham"\'s; ask '
        "the user which player they mean if it matters. Close names in the CourtAI player list: Cade Cunningham."
    ) in text
    assert data["sections"]["game_logs"]["season"]["over_line"] == "8/11"
    # The rotation is read with the typed name and says it has no such player, not someone else's minutes.
    assert (
        "CourtAI has no player Cade Cuningham with rotation data; check the name or use 'Name (TEAM)'."
        in section_text(text, "Minutes and role")
    )
    # No row on the board is his by the typed name: no prices or links are given as his.
    assert "bet_links" not in data["sections"]["lines"]
    assert result.meta["courtai/spot"]["posted"] == []
    assert missing_from_text(data, text) == []


@needs_node
async def test_the_card_titles_a_misspelled_name_as_the_closest_match(call):
    result = await call("get_spot", {"player": TYPO, "date": DATE}, via=typo_api())

    shown = words(render(result, asks=True))
    assert "Closest match to “Cade Cuningham” · Points" in shown
    assert "null" not in shown and "undefined" not in shown
    payload = {"d": result.structured_content, "meta": result.meta}
    asked = run_js(card_scripts("spot"), 'JSON.stringify(asks(input.meta["courtai/spot"], input.d))', payload)
    assert "Show Cade Cuningham's minutes and role over the last 10 games." in asked and "null" not in asked


async def test_a_matchup_for_a_player_on_another_team_is_unavailable(call):
    # The backend's closest match is a DET player; the Matchup's own prefix match for the typed name is CHA's
    # Miles Bridges. That Matchup is not the spot's player's.
    result = await call("get_spot", {"player": "Miles Bridge", "date": DATE}, via=typo_api())
    text, data = text_of(result), result.structured_content

    assert data["team"] == "DET"
    assert data["sections"]["matchup"]["unavailable"] == [
        "get_matchup(game='DET', date='2026-04-10', player='Miles Bridge', market='PTS'): it matched Miles "
        "Bridges (CHA), not a DET player",
        "get_injuries(date='2026-04-10'): the Matchup read did not name his opponent",
    ]
    assert "Miles Bridges" not in section_text(text, "Matchup").replace("Miles Bridges (CHA), not a DET", "")
    assert result.meta["courtai/spot"]["score"] is None
    assert missing_from_text(data, text) == []


async def test_an_unknown_name_answers_with_the_game_logs_not_found(call):
    result = await call("get_spot", {"player": "Xavier Nobody", "date": DATE})

    assert result.structured_content == {"player_not_found": "Xavier Nobody"}
    assert 'CourtAI has no game logs for a player named "Xavier Nobody".' in text_of(result)
