"""get_spot with `ladder` (crf04/statsplus#680): every line Kalshi posts for the player, beside his main line."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from fixture_api import text_of
from parity import missing_from_text
from test_spot import BOARD, DATE, SPOT, board, section_text, spot_api

pytestmark = pytest.mark.anyio

READ_AT = "2026-09-24T15:56:00Z"  # four minutes before the fixture clock
ASKED = SPOT | {"ladder": True}
CADE = {
    "game_id": "0022501151",
    "player_id": 1630595,
    "name": "Cade Cunningham",
    "team": "DET",
    "rungs": [
        {"line": 24.5, "over": -360, "under": 296, "main": False},
        {"line": 27.5, "over": 114, "under": -142, "main": True},
        {"line": 39.5, "over": None, "under": None, "main": False},
    ],
}
MATE = CADE | {
    "player_id": 1,
    "name": "Tobias Harris",
    "rungs": [{"line": 11.5, "over": 101, "under": -121, "main": True}],
}


def laddered(players: list[dict[str, Any]], *, read_at: str | None = READ_AT) -> Any:
    """The board, with `players`' ladders when asked for them."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("ladder") != "true":
            return board(request)
        return httpx.Response(
            200, json=BOARD | {"kalshi_ladder": {"retrieved_at": read_at, "players": players}}
        )

    return respond


async def ask(
    call: Any, responder: Any, arguments: dict[str, Any] = ASKED
) -> tuple[str, dict[str, Any], Any]:
    via = spot_api(**{"/games/board": responder})
    result = await call("get_spot", arguments, via=via)
    assert not result.is_error, text_of(result)
    return text_of(result), result.structured_content, via


async def test_the_ladder_lists_every_line_with_its_prices_and_age(call):
    text, data, via = await ask(call, laddered([MATE, CADE]))

    assert (
        "Kalshi ladder, PTS: every open line Kalshi posts for him, read 4 min ago.\n"
        "- 24.5: Over -360, Under +296\n"
        "- 27.5: Over +114, Under -142 (main line)\n"
        "- 39.5: no Over price, no Under price\n"
        "No price on a side: Kalshi has no offer there, or its two offers are too far apart to quote."
    ) in section_text(text, "Lines")
    assert "11.5" not in section_text(text, "Lines")  # his teammate's
    assert data["sections"]["lines"]["kalshi_ladder"] == {"read_ago": "4 min", "rungs": CADE["rungs"]}
    assert missing_from_text(data, text) == []
    assert text.startswith("Reading: the user asked for his Kalshi ladder")
    assert [r.url.params["team"] for r in via.requests if r.url.path == "/api/games/board"] == ["DET"]


async def test_the_lines_beside_the_ladder_are_the_ones_shown_without_it(call):
    with_it, _, _ = await ask(call, laddered([CADE]))
    without, data, via = await ask(call, laddered([CADE]), SPOT)

    table = next(line for line in without.splitlines() if "Cade Cunningham (Questionable) |" in line)
    assert table in with_it.splitlines()
    assert "ladder" not in without.lower() and "kalshi_ladder" not in data["sections"]["lines"]
    assert not any("ladder" in r.url.params for r in via.requests)


@pytest.mark.parametrize(
    ("responder", "said"),
    [
        pytest.param(
            laddered([MATE]),
            "Kalshi ladder, PTS: Kalshi, read 4 min ago, has no open line for him. A game that has started has none.",
            id="no open line",
        ),
        pytest.param(
            laddered([], read_at=None),
            "Kalshi ladder unavailable: CourtAI has no Kalshi read from the last hour.",
            id="no recent read",
        ),
    ],
)
async def test_a_missing_ladder_says_why(call, responder, said):
    text, data, _ = await ask(call, responder)

    assert said in section_text(text, "Lines")
    assert missing_from_text(data, text) == []


async def test_a_backend_that_does_not_take_ladder_still_answers_the_lines(call):
    def older(request: httpx.Request) -> httpx.Response:
        if "ladder" in request.url.params:
            error = {"code": "invalid_input", "message": "x", "details": {"parameters": ["ladder"]}}
            return httpx.Response(400, json={"error": error})
        return board(request)

    text, _, _ = await ask(call, older)

    assert "Kalshi ladder unavailable: CourtAI does not serve it yet." in section_text(text, "Lines")
    assert "opened 25.5" in section_text(text, "Lines")


async def test_a_failed_board_leaves_no_ladder_claim(call):
    down = lambda r: httpx.Response(503, json={"error": {"code": "unavailable", "message": "x"}})  # noqa: E731
    text, data, _ = await ask(call, down)

    assert "Unavailable, get_board(" in section_text(text, "Lines")
    assert "kalshi_ladder" not in data["sections"]["lines"]


async def test_get_board_never_asks_for_the_ladder(call):
    via = spot_api()
    await call("get_board", {"date": DATE, "market": "PTS", "team": "DET"}, via=via)

    assert via.requests and not any("ladder" in r.url.params for r in via.requests)


async def test_a_player_typed_with_his_team_has_his_ladder_when_his_logs_fail(call):
    down = lambda r: httpx.Response(503, json={"error": {"code": "unavailable", "message": "x"}})  # noqa: E731
    via = spot_api(**{"/games/board": laddered([CADE]), "/games/game_logs": down})
    result = await call("get_spot", ASKED | {"player": "Cade Cunningham (DET)"}, via=via)

    assert "- 27.5: Over +114, Under -142 (main line)" in section_text(text_of(result), "Lines")


async def test_a_client_with_the_card_is_told_to_list_the_ladder_it_lacks(call):
    via = spot_api(**{"/games/board": laddered([CADE])})
    told = text_of(await call("get_spot", ASKED, via=via, apps=True)).splitlines()[1]

    assert "not the Kalshi ladder: list the ladder in full, his main line included" in told
