"""A one-player game-log answer carries its chart as a picture for a client that renders no cards
(STATSPLUS_GAME_LOG_IMAGE, crf04/statsplus#632)."""

from __future__ import annotations

import base64

import httpx
import pytest

from fixture_api import MIXED_CLOSING_LINES, FixtureTransport, game_logs_with_closing

pytestmark = pytest.mark.anyio

PATH = "/games/game_logs/preview.png"
PNG = b"\x89PNG\r\n\x1a\nchart"
ASKED = {"player": "Cade Cunningham", "market": "AST", "line": 9.5, "location": "home"}
NOTE = "A picture of this chart is attached. Show it to the user with the answer."


def data_card(_request: httpx.Request) -> httpx.Response:
    headers = {"content-type": "image/png", "cache-control": "public, max-age=3600"}
    return httpx.Response(200, content=PNG, headers=headers)


def image_requests(transport: FixtureTransport) -> list[httpx.Request]:
    return [r for r in transport.requests if r.url.path == f"/api{PATH}"]


@pytest.fixture(autouse=True)
def flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STATSPLUS_GAME_LOG_IMAGE", "1")


async def test_a_client_without_cards_gets_the_picture_of_the_games_it_asked_about(call) -> None:
    transport = FixtureTransport({PATH: data_card}, provenance="fresh")
    result = await call("query_game_logs", ASKED, apps=False, via=transport)
    text, picture = result.content
    assert NOTE in text.text.split("\n")
    assert (picture.type, picture.mime_type, base64.b64decode(picture.data)) == ("image", "image/png", PNG)
    [request] = image_requests(transport)
    params = dict(request.url.params)
    assert params.pop("season_filter")
    assert params == {
        "player_name": "Cade Cunningham",
        "location_filter": "Home",
        "line_type": "AST",
        "line": "9.5",
    }


@pytest.mark.parametrize(
    ("arguments", "apps"),
    [(ASKED, True), ({**ASKED, "brief": True}, False), ({**ASKED, "line": 1000}, False)],
    ids=["renders cards", "brief", "line the picture cannot draw"],
)
async def test_no_picture_is_asked_for(call, arguments: dict, apps: bool) -> None:
    transport = FixtureTransport({PATH: data_card}, provenance="fresh")
    result = await call("query_game_logs", arguments, apps=apps, via=transport)
    assert [block.type for block in result.content] == ["text"]
    assert NOTE not in result.content[0].text
    assert image_requests(transport) == []


async def test_no_picture_when_the_season_it_would_draw_is_unknown(call) -> None:
    transport = FixtureTransport({PATH: data_card})  # no provenance: the answer cannot name its season
    result = await call("query_game_logs", ASKED, apps=False, via=transport)
    assert [block.type for block in result.content] == ["text"]
    assert image_requests(transport) == []


async def test_no_picture_when_each_game_has_its_own_line(call) -> None:
    transport = game_logs_with_closing(MIXED_CLOSING_LINES)
    transport.overrides[PATH] = data_card
    transport.provenance = "fresh"
    result = await call("query_game_logs", {"player": "Cade Cunningham"}, apps=False, via=transport)
    assert [block.type for block in result.content] == ["text"]
    assert image_requests(transport) == []


async def test_the_flag_is_off_by_default(call, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STATSPLUS_GAME_LOG_IMAGE")
    transport = FixtureTransport({PATH: data_card}, provenance="fresh")
    result = await call("query_game_logs", ASKED, apps=False, via=transport)
    assert [block.type for block in result.content] == ["text"]
    assert image_requests(transport) == []


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("down", request=request)


@pytest.mark.parametrize(
    "answer",
    [
        lambda _: httpx.Response(429, json={"error": {"code": "rate_limited"}}),
        lambda _: httpx.Response(
            200, content=PNG, headers={"content-type": "image/png", "cache-control": "public, max-age=60"}
        ),
        lambda _: httpx.Response(200, html="<p>proxy</p>"),
        unreachable,
    ],
    ids=["rate limited", "brand fallback", "not a picture", "unreachable"],
)
async def test_the_answer_goes_out_without_a_picture_it_could_not_get(call, answer) -> None:
    transport = FixtureTransport({PATH: answer}, provenance="fresh")
    result = await call("query_game_logs", ASKED, apps=False, via=transport)
    assert len(image_requests(transport)) == 1
    assert not result.is_error
    assert [block.type for block in result.content] == ["text"]
    assert "Cade Cunningham" in result.content[0].text
    assert NOTE not in result.content[0].text
