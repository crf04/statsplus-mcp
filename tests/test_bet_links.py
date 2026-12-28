"""get_bet_links (crf04/statsplus#626): the bet-slip links for several named picks in one call, read from the
board's rows, over the 2026-10-29 fixture Slate (BKN @ BOS started, GSW @ LAL scheduled)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from fixture_api import FixtureTransport, board_player, load
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache

pytestmark = pytest.mark.anyio

DATE = "2026-10-29"
NOW = datetime(2026, 10, 29, 23, 0, tzinfo=UTC)
CURRY_PTS = {
    "novig": {"over": "https://novig.example/pts/o", "under": "https://novig.example/pts/u"},
    "fanduel": {"over": "https://fd.example/pts/o", "under": "https://fd.example/pts/u"},
}
LUKA_REB = {"kalshi": {"over": "https://kalshi.example/reb/yes", "under": "https://kalshi.example/reb/no"}}


def points() -> dict[str, Any]:
    body = copy.deepcopy(load("board-2026-10-29-pts.json"))
    for game in body["games"]:
        for row in game["players"]:
            row["bet_links"] = {}
    board_player(body, "Stephen Curry")["bet_links"] = CURRY_PTS
    return body


def rebounds() -> dict[str, Any]:
    body = points()
    body["market"] = "REB"
    luka = board_player(body, "Luka Dončić")
    luka |= {
        "lines": {"kalshi": 8.5},
        "line_prices": {"kalshi": {"over": 104, "under": -118}},
        "book_lines": None,
        "bet_links": LUKA_REB,
    }
    body["games"][1]["players"] = [luka]
    return body


def failed(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, json={"error": {"code": "provider_unavailable", "message": "x"}})


def api(**markets: Any) -> FixtureTransport:
    """The board for each market, given as a body or as a responder."""

    served = {"PTS": points(), "REB": rebounds()} | markets

    def board(request: httpx.Request) -> httpx.Response:
        answer = served[request.url.params["market"]]
        return answer(request) if callable(answer) else httpx.Response(200, json=answer)

    return FixtureTransport({"/games/board": board})


@pytest.fixture
def ask(call):
    async def asked(*picks: dict[str, Any], via: FixtureTransport | None = None, **more: Any):
        cache = {"cache": more.pop("cache")} if "cache" in more else {}
        arguments = {"picks": list(picks), "date": DATE, **more}
        return await call("get_bet_links", arguments, via=via or api(), clock=NOW.timestamp, **cache)

    return asked


def urls(pick: dict[str, Any]) -> list[str]:
    return [link["url"] for link in pick["links"]]


async def test_picks_in_different_markets_return_their_links_in_one_call(ask):
    via = api()
    result = await ask(
        {"player": "Stephen Curry", "market": "PTS", "side": "over", "line": 26.5},
        {"player": "luka doncic", "market": "REB", "side": "under"},
        {"player": "Luka Doncic", "market": "PTS", "side": "over"},
        via=via,
    )
    text, data = result.content[0].text, result.structured_content
    curry, luka, no_link = data["picks"]

    assert curry["links"] == [
        {
            "source": "Novig",
            "side": "over",
            "line": 26.5,
            "price": "-102",
            "url": "https://novig.example/pts/o",
        },
        {
            "source": "FanDuel (New York)",
            "side": "over",
            "line": 26.5,
            "price": "-113",
            "url": "https://fd.example/pts/o",
        },
    ]
    assert [posted["source"] for posted in curry["posted_without_link"]] == [
        "PrizePicks",
        "Underdog",
        "Dabble",
        "DraftKings",
    ]
    assert luka["player"] == "Luka Dončić"
    assert urls(luka) == ["https://kalshi.example/reb/no"]
    assert (no_link["status"], no_link["links"]) == ("no link", [])
    assert no_link["posted_without_link"] == [
        {"source": "PrizePicks", "line": 32.5},
        {"source": "Dabble", "line": 33.5},
        {"source": "DraftKings", "line": 32.5},
    ]
    assert (
        "CourtAI has no link at:\n- PrizePicks posts 32.5\n- Dabble posts 33.5\n- DraftKings posts 32.5"
        in text
    )
    assert "- FanDuel (New York) over 26.5, -113: https://fd.example/pts/o" in text
    assert "pts/u" not in text  # the side he did not name
    assert missing_from_text(data, text) == []
    # One board read per distinct market, though two picks share PTS.
    assert [dict(r.url.params) for r in via.requests if r.url.path == "/api/games/board"] == [
        {"date": DATE, "market": "PTS", "links": "true"},
        {"date": DATE, "market": "REB", "links": "true"},
    ]


async def test_a_pick_without_a_side_links_both(ask):
    data = (await ask({"player": "Luka Doncic", "market": "REB"})).structured_content

    assert urls(data["picks"][0]) == ["https://kalshi.example/reb/yes", "https://kalshi.example/reb/no"]


async def test_a_source_at_another_line_is_marked_and_comes_after_the_asked_line(ask):
    body = points()
    board_player(body, "Stephen Curry")["lines"]["novig"] = 27.5
    result = await ask(
        {"player": "Stephen Curry", "market": "PTS", "side": "over", "line": 26.5}, via=api(PTS=body)
    )
    text, links = result.content[0].text, result.structured_content["picks"][0]["links"]

    assert [(link["source"], link["line"], link.get("different_line")) for link in links] == [
        ("FanDuel (New York)", 26.5, None),
        ("Novig", 27.5, "not the 26.5 asked for"),
    ]
    assert "- Novig over 27.5, -102 (not the 26.5 asked for): https://novig.example/pts/o" in text


async def test_a_source_without_a_link_states_its_line_against_the_asked_line(ask):
    # crf04/statsplus#649: a book that posts another number is never said to post the asked line.
    body = points()
    luka = board_player(body, "Luka Dončić")
    # A labelled line is not that source's line for him; a source can be fresh with one quote stale.
    luka["lines"]["novig"] = 33.5
    luka["line_labels"] = {"novig": "alternate"}
    next(b for b in luka["book_lines"]["books"] if b["book"] == "draftkings")["stale"] = True
    result = await ask(
        {"player": "Luka Doncic", "market": "PTS", "side": "over", "line": 33.5}, via=api(PTS=body)
    )
    text, pick = result.content[0].text, result.structured_content["picks"][0]

    assert pick["posted_without_link"] == [
        {"source": "Dabble", "line": 33.5},
        {"source": "PrizePicks", "line": 32.5, "different_line": "not the 33.5 asked for"},
        {
            "source": "DraftKings",
            "line": 32.5,
            "different_line": "not the 33.5 asked for",
            "stale": "stale, read 2 min ago",
        },
    ]
    assert (
        "CourtAI has no link at:\n"
        "- Dabble posts 33.5\n"
        "- PrizePicks posts 32.5 (not the 33.5 asked for)\n"
        "- DraftKings posts 32.5 (not the 33.5 asked for) (stale, read 2 min ago)"
    ) in text
    assert "Novig" not in text.split("CourtAI has no link at:")[1].split("Data as of")[0]
    assert "his line" not in text
    assert missing_from_text(result.structured_content, text) == []


async def test_picks_that_cannot_be_linked_say_why_and_the_others_still_answer(ask):
    body = points()
    twin = copy.deepcopy(board_player(body, "Stephen Curry")) | {
        "player_id": 7,
        "name": "Seth Curry",
        "team": "LAL",
    }
    body["games"][1]["players"].append(twin)
    result = await ask(
        {"player": "Curry", "market": "PTS"},
        {"player": "Nobody Atall", "market": "PTS"},
        {"player": "Jayson Tatum", "market": "PTS"},
        {"player": "Luka Doncic", "market": "REB"},
        {"player": "Stephen Curry (GSW)", "market": "PTS", "side": "over"},
        via=api(PTS=body, REB=failed),
    )
    text, picks = result.content[0].text, result.structured_content["picks"]

    assert not result.is_error
    assert [p["status"] for p in picks] == [
        "needs_choice",
        "no line",
        "game started",
        "unavailable",
        "linked",
    ]
    assert picks[0]["needs_choice"] == [
        {"name": "Seth Curry", "team": "LAL"},
        {"name": "Stephen Curry", "team": "GSW"},
    ]
    assert "CourtAI has no posted PTS line for that name on 2026-10-29." in text
    assert "His game has started, so CourtAI has no links for it." in text
    assert "CourtAI returned an error (503 provider_unavailable)." in text
    assert missing_from_text(result.structured_content, text) == []


async def test_a_name_two_posted_players_share_is_asked_about_in_every_market(ask):
    # Stephen is posted in PTS only and Seth in REB only: "Curry" must not mean one in each.
    body = points()
    board_player(body, "Stephen Curry").update(player_id=7, name="Seth Curry", bet_links=CURRY_PTS)
    result = await ask(
        {"player": "Curry", "market": "PTS"}, {"player": "Curry", "market": "REB"}, via=api(REB=body)
    )

    assert [p["status"] for p in result.structured_content["picks"]] == ["needs_choice", "needs_choice"]


async def test_a_failed_market_is_stated_even_when_the_other_has_no_games(ask):
    result = await ask(
        {"player": "Stephen Curry", "market": "PTS"},
        {"player": "Luka Doncic", "market": "REB"},
        via=api(PTS={**points(), "games": []}, REB=failed),
    )

    assert [p["status"] for p in result.structured_content["picks"]] == ["no line", "unavailable"]


async def test_links_are_read_again_on_every_call(ask):
    # The backend drops a link at the tip, so an answer held from before it would still offer one.
    held, pick = SharedCache(), {"player": "Stephen Curry", "market": "PTS"}
    await ask(pick, cache=held)
    tipped = points()
    board_player(tipped, "Stephen Curry")["bet_links"] = {}
    again = await ask(pick, via=api(PTS=tipped), cache=held)

    assert again.structured_content["picks"][0]["links"] == []


async def test_every_board_failing_is_an_error(ask):
    result = await ask({"player": "Stephen Curry", "market": "PTS"}, via=api(PTS=failed))

    assert result.is_error


async def test_a_day_without_games_says_so(ask):
    empty = {**points(), "games": []}
    result = await ask({"player": "Stephen Curry", "market": "PTS"}, via=api(PTS=empty))

    assert "The 2026-10-29 slate has 0 games" in result.content[0].text


@pytest.mark.parametrize("count", [0, 11])
async def test_one_to_ten_picks(ask, count):
    result = await ask(*[{"player": "Stephen Curry", "market": "PTS"}] * count)

    assert result.is_error
