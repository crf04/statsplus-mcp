"""A whole-Slate get_injury_scenarios reads the backend one game at a time (crf04/statsplus-mcp#312): the
slate-wide read of a full Slate ran past the client's 20 s timeout, while one game's read takes seconds.

`SlateBackend` is the backend's `/api/injury_scenarios` over a three-game Slate: a slate-wide request times
out, as it did in production, and a `game_id` request answers that game's scenarios and G League skips."""

from __future__ import annotations

import asyncio
from copy import deepcopy

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
SCENARIOS = load("injury-scenarios-2026-04-10.json")["scenarios"]
MILLER, DUREN, CADE = (next(s for s in SCENARIOS if s["injured"]["player"] == name) for name in (
    "Brandon Miller", "Jalen Duren", "Cade Cunningham"
))  # fmt: skip


def game(game_id: str, away: str, home: str, tip: str) -> dict:
    template = load("slate-2026-04-10.json")["games"][0]
    return {
        **template,
        "game_id": game_id,
        "away_team": {**template["away_team"], "tricode": away},
        "home_team": {**template["home_team"], "tricode": home},
        "scheduled_at": f"2026-04-10T{tip}:00+00:00",
    }


# Tip order is not game-id order: the backend lists the Slate's scenarios in tip order, as /games/slate
# lists its games.
GAMES = [
    game("0022501160", "MIA", "ORL", "23:00"),
    game("0022501151", "DET", "CHA", "23:30"),
    game("0022501155", "BOS", "WAS", "23:30"),
]


def on(entry: dict, game_id: str) -> dict:
    entry = deepcopy(entry)
    entry["injured"]["game_id"] = game_id
    return entry


# Per game: its scenarios in the backend's report order, and its G League or two-way skips.
PER_GAME = {
    "0022501160": ([on(MILLER, "0022501160")], 1),
    "0022501151": ([on(CADE, "0022501151")], 0),
    "0022501155": ([on(DUREN, "0022501155")], 2),
}


class SlateBackend(FixtureTransport):
    def __init__(
        self,
        games: list[dict] = GAMES,
        slate_date: str = DATE,
        per_game=PER_GAME,
        *,
        slate_wide: bool = False,
        slow: dict[str, int] | None = None,
    ) -> None:
        slate = {**load("slate-2026-04-10.json"), "slate_date": slate_date, "games": games}
        super().__init__({"/games/slate": lambda r: httpx.Response(200, json=slate)})
        self.games = games
        self.per_game = per_game
        self.slate_wide = slate_wide  # answer the slate-wide read (every game's, in Slate order) instead
        self.slow = slow or {}  # extra yields before a game's reply, to make replies finish out of order
        self.in_flight = 0
        self.most_in_flight = 0

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/injury_scenarios":
            return await super()._handle(request)
        self.requests.append(request)
        game_id = request.url.params.get("game_id")
        if game_id is None and self.slate_wide:
            games = [self.per_game.get(g["game_id"], ([], 0)) for g in self.games]
            body = {
                "date": DATE,
                "g_league_skipped": sum(skipped for _, skipped in games),
                "scenarios": [deepcopy(entry) for scenarios, _ in games for entry in scenarios],
            }
            return httpx.Response(200, json=body)
        if game_id is None:
            raise httpx.ReadTimeout("the slate-wide read took 21.5 s", request=request)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            for _ in range(3 + self.slow.get(game_id, 0)):
                await asyncio.sleep(0)
            scenarios, skipped = self.per_game.get(game_id, ([], 0))
            body = {"date": DATE, "g_league_skipped": skipped, "scenarios": deepcopy(scenarios)}
            return httpx.Response(200, json=body)
        finally:
            self.in_flight -= 1


def lines_of(result) -> list[str]:
    return strip_opening(result.content[0].text).splitlines()


async def test_a_whole_slate_is_read_game_by_game_and_merged_in_tip_order(call):
    backend = SlateBackend()

    result = await call("get_injury_scenarios", {"date": DATE}, via=backend)

    assert not result.is_error
    assert sorted(backend.injury_scenarios_params(), key=lambda p: p["game_id"]) == [
        {"date": DATE, "game_id": "0022501151"},
        {"date": DATE, "game_id": "0022501155"},
        {"date": DATE, "game_id": "0022501160"},
    ]
    data = result.structured_content
    assert (data["date"], data["players"], data["flagged_spots"]) == (DATE, 3, 4)
    # Flagged games lead, each group in the backend's (tip) order; G League skips summed over the games.
    assert [
        (g["game"], g["flagged_spots"], [s["player"] for s in g["scenarios"]]) for g in data["games"]
    ] == [
        ("DET @ CHA", 3, ["Cade Cunningham"]),
        ("BOS @ WAS", 1, ["Jalen Duren"]),
        ("MIA @ ORL", 0, ["Brandon Miller"]),
    ]
    lines = lines_of(result)
    assert (
        lines[0]
        == "2026-04-10 Injury Scenarios: 3 players listed Questionable, Doubtful or Out, 4 flagged spots."
    )
    assert [line for line in lines if ", 2026-04-10: " in line] == [
        "DET @ CHA, 2026-04-10: 3 flagged spots.",
        "BOS @ WAS, 2026-04-10: 1 flagged spot.",
        "MIA @ ORL, 2026-04-10: 0 flagged spots.",
    ]
    assert (
        "Limit: 3 G League or two-way assignments on the report open no scenario; call again with `player=` to "
        "see one."
    ) in lines


async def test_the_merged_answer_is_the_slate_wide_answer(call, monkeypatch):
    """The same report read slate-wide (the backend's one body for the whole Slate) and game by game, with the
    first game's reply finishing last: the whole text and structured answer are identical."""

    from statsplus_mcp.tools import injury_scenarios

    per_game = await call("get_injury_scenarios", {"date": DATE}, via=SlateBackend(slow={"0022501160": 20}))
    monkeypatch.setattr(injury_scenarios, "_slate_games", lambda slate, date: [])
    slate_wide = SlateBackend(slate_wide=True)
    whole = await call("get_injury_scenarios", {"date": DATE}, via=slate_wide)

    assert slate_wide.injury_scenarios_params() == [{"date": DATE}]
    assert per_game.content[0].text == whole.content[0].text
    assert per_game.structured_content == whole.structured_content


async def test_games_with_the_same_tip_keep_the_slate_order_not_the_reply_order(call):
    """Two unflagged games tip together; the one /games/slate lists first leads, whichever answers first."""

    per_game = {
        "0022501151": ([on(MILLER, "0022501151")], 0),
        "0022501155": (
            [on(deepcopy(MILLER) | {"injured": {**MILLER["injured"], "player": "Other"}}, "0022501155")],
            0,
        ),
    }
    # The game /games/slate lists first replies last.
    backend = SlateBackend(games=GAMES[1:][::-1], per_game=per_game, slow={"0022501155": 20})

    result = await call("get_injury_scenarios", {"date": DATE}, via=backend)

    assert [g["game"] for g in result.structured_content["games"]] == ["BOS @ WAS", "DET @ CHA"]


async def test_a_full_slate_is_read_at_most_five_games_at_a_time(call):
    games = [game(f"00225013{i:02d}", "ATL", "BKN", "23:00") for i in range(15)]
    backend = SlateBackend(games=games, per_game={})

    result = await call("get_injury_scenarios", {"date": DATE}, via=backend)

    assert not result.is_error
    assert len(backend.injury_scenarios_params()) == 15
    assert backend.most_in_flight == 5


async def test_one_games_unavailable_report_makes_the_whole_answer_unavailable(call):
    class Refusing(SlateBackend):
        async def _handle(self, request):
            if request.url.params.get("game_id") == "0022501155":
                self.requests.append(request)
                body = {"error": {"code": "query_timeout", "message": "The upstream is not available."}}
                return httpx.Response(503, json=body)
            return await super()._handle(request)

    result = await call("get_injury_scenarios", {"date": DATE}, via=Refusing())

    assert not result.is_error
    assert result.structured_content["unavailable"] == "query_timeout"
    assert result.structured_content["games"] == []


@pytest.mark.parametrize(
    ("arguments", "slate_date", "games", "sent"),
    [
        pytest.param({"player": "Cade Cunningham"}, DATE, GAMES, {"date": DATE, "player": "Cade Cunningham"}, id="player"),
        pytest.param({}, "2026-04-11", GAMES, {"date": DATE}, id="another day's slate"),
        pytest.param({}, DATE, [], {"date": DATE}, id="no games"),
    ],
)  # fmt: skip
async def test_other_reads_stay_one_slate_wide_request(call, arguments, slate_date, games, sent):
    class SlateWide(SlateBackend):
        async def _handle(self, request):
            if request.url.path == "/api/injury_scenarios" and "game_id" not in request.url.params:
                self.requests.append(request)
                body = {"date": DATE, "scenarios": [on(CADE, "0022501151")]}
                return httpx.Response(200, json=body)
            return await super()._handle(request)

    backend = SlateWide(games=games, slate_date=slate_date)

    result = await call("get_injury_scenarios", {"date": DATE, **arguments}, via=backend)

    assert backend.injury_scenarios_params() == [sent]
    assert not result.is_error
    data = result.structured_content
    assert (data["players"], data["flagged_spots"], [len(g["scenarios"]) for g in data["games"]]) == (
        1,
        3,
        [1],
    )
