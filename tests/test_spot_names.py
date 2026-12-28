"""get_spot with a name that is not exactly in the CourtAI player list (crf04/statsplus#648).

The backend's game logs match such a name to their closest player without saying whom, and every other section
would look the typed name up for itself. So no spot is built: the answer gives the close names to ask with.
"""

from __future__ import annotations

import httpx
import pytest

from fixture_api import load, text_of
from parity import missing_from_text
from test_card_spot import rich_api
from test_spot import DATE, POSTED

pytestmark = pytest.mark.anyio


def fuzzy_logs(request: httpx.Request) -> httpx.Response:
    """The backend's silent closest match: Cade Cunningham's DET logs for any name."""

    return httpx.Response(200, json=load("game-logs-cade-cunningham.json") | {"posted_line": POSTED})


def no_rotation(request: httpx.Request) -> httpx.Response:
    message = "No player named that has rotation data."
    return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": message}})


# The rotation can name his team before the logs do, or after.
@pytest.mark.parametrize("overrides", [{}, {"/games/rotation": no_rotation}], ids=["rotation", "no-rotation"])
async def test_a_misspelled_name_gives_the_close_names_and_no_spot(call, overrides):
    via = rich_api(**{"/games/game_logs": fuzzy_logs}, **overrides)

    result = await call("get_spot", {"player": "Cade Cuningham", "date": DATE}, via=via)

    assert not result.is_error
    assert text_of(result) == (
        'CourtAI could not confirm which player "Cade Cuningham" is, so there is no spot. Close names: Cade '
        "Cunningham. Ask again with one of them."
    )
    assert result.structured_content == {
        "player_not_found": "Cade Cuningham",
        "suggestions": ["Cade Cunningham"],
    }
    assert "courtai/spot" not in (result.meta or {})
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_name_that_cannot_be_checked_gives_no_spot(call):
    down = {"error": {"code": "unavailable", "message": "Down."}}
    via = rich_api(
        **{"/games/game_logs": fuzzy_logs, "/players": lambda request: httpx.Response(503, json=down)}
    )

    result = await call("get_spot", {"player": "Cade Cunningham", "date": DATE}, via=via)

    assert text_of(result) == (
        'CourtAI could not confirm which player "Cade Cunningham" is, so there is no spot. Check it and ask again.'
    )


async def test_an_unknown_name_answers_with_the_game_logs_not_found(call):
    result = await call("get_spot", {"player": "Xavier Nobody", "date": DATE})

    assert result.structured_content == {"player_not_found": "Xavier Nobody"}
    assert 'CourtAI has no game logs for a player named "Xavier Nobody".' in text_of(result)
