"""query_game_logs with `players` (crf04/statsplus#557): 2-15 players in one call, every filter applied to each, one
summary row per player that is the one his own single-player call states, and his game rows trimmed evenly.

The fixture backend answers each player with his own logs: Cade Cunningham's, with every points figure lowered by a
per-player offset, and honours `last_n` and `location` as the backend does.
"""

from __future__ import annotations

import asyncio
import copy

import httpx
import pytest

from card_js import needs_node, render_root
from fixture_api import (
    MIXED_CLOSING_LINES,
    POSTED_LINE,
    FixtureTransport,
    game_logs_with_closing,
    load,
    size_of,
    text_of,
)
from parity import missing_from_text
from statsplus_mcp.tools import game_logs_players

pytestmark = pytest.mark.anyio

OFFSETS = {"Cade Cunningham": 0, "Jalen Duren": 12, "Ron Holland II": 15}
PLAYERS = list(OFFSETS)
FILTER_SETS = [
    {"last_n": 5, "line": 25.5},
    {"location": "home", "market": "PTS"},
]


def per_player(request: httpx.Request) -> httpx.Response:
    params = request.url.params
    name = params["player_name"]
    if name not in OFFSETS:
        return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": "Not found."}})
    body = copy.deepcopy(load("game-logs-cade-cunningham.json"))
    rows = sorted(body["game_logs"], key=lambda r: r["GAME_DATE"])
    if params.get("location_filter") == "Home":
        rows = [r for r in rows if "vs." in r["MATCHUP"]]
    if "game_filter" in params:
        rows = rows[-int(params["game_filter"]) :]
    for row in rows:
        row["PTS"] -= OFFSETS[name]
    for averages in (*body["averages"], *body["season_averages"]):
        averages["PTS"] = round(averages["PTS"] - OFFSETS[name], 2)
    body["game_logs"] = rows
    return httpx.Response(200, json=body)


@pytest.fixture
def backend() -> FixtureTransport:
    return FixtureTransport({"/games/game_logs": per_player})


def single_summary(data: dict) -> dict:
    """What a single-player call states as his summary, read from its own structured content."""

    chart, display = data["chart_stat"], data["display"]
    return {
        "player": data["player"]["name"],
        "team": data["player"]["team"],
        "games": len(data["games"]),
        "average": data["averages"][chart],
        "season_average": data["season_averages"][chart],
        "line": display["line"],
        "line_source": data["line"]["source"],
        "over_line": display["over_line"],
        "over_line_last5": display["over_line_last5"],
        "over_line_last10": display["over_line_last10"],
    }


@pytest.mark.parametrize("filters", FILTER_SETS)
async def test_each_players_row_is_the_summary_his_own_call_states(call, backend, filters):
    several = (await call("query_game_logs", {"players": PLAYERS, **filters}, via=backend)).structured_content
    rows = [{k: v for k, v in e.items() if k != "rows"} for e in several["players"]]

    singles = [
        single_summary(
            (await call("query_game_logs", {"player": p, **filters}, via=backend)).structured_content
        )
        for p in PLAYERS
    ]
    assert rows == singles
    assert len({r["average"] for r in rows}) == 3  # three players' own logs, not one player's three times


async def test_the_rows_state_each_players_own_numbers(call, backend):
    result = await call("query_game_logs", {"players": PLAYERS, "last_n": 5, "line": 25.5}, via=backend)
    data, text = result.structured_content, text_of(result)

    assert [(e["player"], e["games"], e["average"], e["over_line"]) for e in data["players"]] == [
        ("Cade Cunningham", 5, 29.36, "4/5"),
        ("Jalen Duren", 5, 17.36, "0/5"),
        ("Ron Holland II", 5, 14.36, "0/5"),
    ]
    assert data["players"][1]["rows"][-1] == {
        "date": "2026-04-12",
        "opp": "UTA",
        "home": False,
        "PTS": 21,
        "MIN": 34,
    }
    assert (
        "Jalen Duren (DET): 5 games; PTS average 17.36 (season 13.8); over the line 25.5 (user) in 0/5, "
        "last 5 0/5, last 10 0/5."
    ) in text
    assert missing_from_text(data, text) == []
    # Every player read with the same filters.
    assert [dict(p)["game_filter"] for p in backend.game_log_params()] == ["5", "5", "5"]


async def test_asked_columns_ride_every_row(call, backend):
    arguments = {"players": PLAYERS, "last_n": 5, "columns": ["FGA", "FG3A"]}
    result = await call("query_game_logs", arguments, via=backend)
    data, text = result.structured_content, text_of(result)

    assert data["players"][0]["rows"][-1] == {
        "date": "2026-04-12",
        "opp": "UTA",
        "home": False,
        "PTS": 33,
        "FGA": 22,
        "FG3A": 7,
        "MIN": 34,
    }
    assert "  2026-04-12 @ UTA: PTS 33, FGA 22, FG3A 7, MIN 34" in text
    assert data["players"][0]["averages"] == {"FGA": 20.55, "FG3A": 6.55}
    assert data["players"][0]["season_averages"] == {"FGA": 20.55, "FG3A": 6.55}
    assert "Asked columns, filtered averages: FGA 20.55 (season 20.55); FG3A 6.55 (season 6.55)." in text
    assert missing_from_text(data, text) == []


async def test_explicit_box_and_companion_stats_survive_a_player_batch(call, backend):
    arguments = {
        "players": PLAYERS,
        "market": "3PM",
        "columns": ["PTS", "AST", "REB", "3PA", "MIN", "PTS", "3PM"],
    }
    result = await call("query_game_logs", arguments, via=backend)
    data, text = result.structured_content, text_of(result)
    duren = data["players"][1]
    assert duren["rows"][-1] == {
        "date": "2026-04-12",
        "opp": "UTA",
        "home": False,
        "3PM": 3,
        "PTS": 21,
        "AST": 11,
        "REB": 5,
        "FG3A": 7,
        "MIN": 34,
    }
    assert duren["averages"] == {"PTS": 17.36, "AST": 9.55, "REB": 5.91, "FG3A": 6.55, "MIN": 35.73}
    assert duren["season_averages"] == {"PTS": 13.8, "AST": 9.1, "REB": 6.2, "FG3A": 6.55, "MIN": 35.1}
    assert "2026-04-12 @ UTA: 3PM 3, PTS 21, AST 11, REB 5, FG3A 7, MIN 34" in text
    assert "PTS 17.36 (season 13.8)" in text
    assert missing_from_text(data, text) == []


async def test_batch_separates_the_game_cutoff_from_each_posted_line(call):
    def quotes(request: httpx.Request) -> httpx.Response:
        body = per_player(request).json()
        if request.url.params["player_name"] == "Cade Cunningham":
            body["posted_line"] = POSTED_LINE
        elif request.url.params["player_name"] == "Jalen Duren":
            body["posted_line"] = {
                **POSTED_LINE,
                "game_date": "2026-09-26",
                "lines": {"PTS": {"value": 14.5, "provider": "draftkings"}},
            }
        return httpx.Response(200, json=body)

    result = await call(
        "query_game_logs",
        {"players": PLAYERS, "to_date": "2026-04-12", "brief": True},
        via=FixtureTransport({"/games/game_logs": quotes}),
    )
    data, text = result.structured_content, text_of(result)
    cade, duren, holland = data["players"]
    assert (cade["line"], cade["line_provider"], cade["line_game_date"]) == (27.5, "PrizePicks", "2026-09-24")
    assert (duren["line"], duren["line_provider"], duren["line_game_date"]) == (
        14.5,
        "DraftKings",
        "2026-09-26",
    )
    assert "line_provider" not in holland and "line_game_date" not in holland
    assert data["through"] == "2026-04-12"
    assert "through 2026-04-12 (inclusive)" in text.splitlines()[0]
    assert "27.5 (posted_line, PrizePicks, 2026-09-24)" in text
    assert "14.5 (posted_line, DraftKings, 2026-09-26)" in text
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize(
    ("closing", "missing"),
    [(True, "no closing line (not counted)"), (False, "no closing line (season average)")],
)
async def test_batch_keeps_each_close_or_explains_what_replaced_it(call, closing, missing):
    result = await call(
        "query_game_logs",
        {"players": PLAYERS, "closing": closing, "date": "2026-04-13"},
        via=game_logs_with_closing(MIXED_CLOSING_LINES),
        send_date_to=True,
    )
    data, text = result.structured_content, text_of(result)
    rows = {g["date"]: g for g in data["players"][0]["rows"]}
    assert rows["2026-04-12"]["closing_line"] == {"value": 30.5, "book": "DraftKings"}
    assert rows["2026-03-18"]["closing_line"] is None
    assert "through 2026-04-12 (inclusive), the day before the 2026-04-13 Slate" in text
    assert "2026-04-12 @ UTA: PTS 33, MIN 34, closing line 30.5 (DraftKings)" in text
    assert f"2026-03-18 vs WAS: PTS 31, MIN 33, {missing}" in text
    assert missing_from_text(data, text) == []


async def test_each_entry_keeps_only_its_own_columns_and_averages(call, backend):
    result = await call(
        "query_game_logs",
        {
            "players": [
                "Cade Cunningham",
                {"player": "Jalen Duren", "market": "3PM", "columns": ["PTS", "3PA"]},
            ],
            "columns": ["AST", "REB"],
        },
        via=backend,
    )
    data, text = result.structured_content, text_of(result)
    cade, duren = data["players"]
    assert cade["averages"] == {"AST": 9.55, "REB": 5.91}
    assert duren["averages"] == {"PTS": 17.36, "FG3A": 6.55}
    assert duren["season_averages"] == {"PTS": 13.8, "FG3A": 6.55}
    assert "2026-04-12 @ UTA: PTS 33, AST 11, REB 5, MIN 34" in text
    assert "2026-04-12 @ UTA: 3PM 3, PTS 21, FG3A 7, MIN 34" in text
    assert missing_from_text(data, text) == []


async def test_a_name_that_needs_a_choice_is_listed_and_the_others_answer(call, backend):
    result = await call("query_game_logs", {"players": ["Cade Cunningham", "Ball"]}, via=backend)
    data, text = result.structured_content, text_of(result)

    assert not result.is_error
    assert data["players"][0]["player"] == "Cade Cunningham" and data["players"][0]["games"] == 11
    assert data["players"][1]["asked"] == "Ball" and data["players"][1]["needs_choice"] is True
    assert "LaMelo Ball" in data["players"][1]["answer"] and "Lonzo Ball" in data["players"][1]["answer"]
    assert '"Ball": ' in text
    assert missing_from_text(data, text) == []


async def test_an_answer_that_cannot_be_parsed_is_that_players_alone(call):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["player_name"] == "Jalen Duren":
            return httpx.Response(200, json=[])
        return per_player(request)

    result = await call(
        "query_game_logs",
        {"players": ["Cade Cunningham", "Jalen Duren"]},
        via=FixtureTransport({"/games/game_logs": handler}),
    )
    data = result.structured_content

    assert not result.is_error
    assert data["players"][0]["player"] == "Cade Cunningham" and data["players"][0]["games"] == 11
    assert data["players"][1] == {
        "asked": "Jalen Duren",
        "answer": "unavailable: CourtAI's answer could not be read.",
    }


async def test_rows_past_the_cap_are_trimmed_evenly_keeping_the_newest(call, backend, monkeypatch):
    monkeypatch.setattr(game_logs_players, "MAX_RESULT_CHARS", game_logs_players.FOOTER_ROOM + 4_500)
    result = await call("query_game_logs", {"players": PLAYERS}, via=backend)
    data, text = result.structured_content, text_of(result)

    kept = [len(e["rows"]) for e in data["players"]]
    assert len(set(kept)) == 1 and 0 < kept[0] < 11
    assert [e["games"] for e in data["players"]] == [11, 11, 11]  # the summary still covers every game
    assert data["players"][0]["rows"][-1]["date"] == "2026-04-12"  # the newest game kept
    assert f"His last {kept[0]} of 11 games, oldest first" in text
    assert missing_from_text(data, text) == []


async def test_player_and_players_together_is_refused(call, backend):
    result = await call("query_game_logs", {"player": "Cade Cunningham", "players": PLAYERS}, via=backend)
    assert result.is_error and "not both" in text_of(result)
    assert backend.game_log_params() == []


@pytest.mark.parametrize("players", [["Cade Cunningham"], [f"Player {n}" for n in range(16)]])
async def test_fewer_than_2_or_more_than_15_players_is_refused(call, backend, players):
    result = await call("query_game_logs", {"players": players}, via=backend)
    assert result.is_error and backend.game_log_params() == []


@needs_node
async def test_the_game_log_card_draws_nothing_for_several_players(call, backend):
    result = await call("query_game_logs", {"players": PLAYERS}, via=backend)
    assert render_root("game-logs", result.structured_content) == ("", "")


class CountingAPI(FixtureTransport):
    """Cade's logs for any name, each game-log read held open briefly, counting how many are open at once."""

    def __init__(self) -> None:
        super().__init__(
            {"/games/game_logs": lambda r: httpx.Response(200, json=load("game-logs-cade-cunningham.json"))}
        )
        self.open = self.most_open = 0

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/games/game_logs":
            return await super()._handle(request)
        self.open += 1
        self.most_open = max(self.most_open, self.open)
        try:
            await asyncio.sleep(0.05)
            return await super()._handle(request)
        finally:
            self.open -= 1


async def test_at_most_4_players_are_read_at_once(call):
    via = CountingAPI()
    names = [
        "Cade Cunningham",
        "Jalen Duren",
        "Ron Holland II",
        "Ausar Thompson",
        "Tobias Harris",
        "Duncan Robinson",
    ]
    result = await call("query_game_logs", {"players": names}, via=via)

    assert len(result.structured_content["players"]) == 6
    assert len(via.game_log_params()) == 6
    assert via.most_open == 4


async def test_a_sign_in_failure_fails_the_call_not_one_player(call):
    from statsplus_mcp.auth_local import AuthError

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["player_name"] == "Jalen Duren":
            raise AuthError("token expired")
        return per_player(request)

    result = await call(
        "query_game_logs",
        {"players": ["Cade Cunningham", "Jalen Duren"]},
        via=FixtureTransport({"/games/game_logs": handler}),
    )

    assert result.is_error
    assert "CourtAI is not configured: token expired" in text_of(result)


# Per-player entries (crf04/statsplus#634): each entry is a name or an object with that player's own arguments.


async def test_each_entry_gives_the_numbers_its_own_single_call_gives(call, backend):
    entries = [
        {"player": "Cade Cunningham", "market": "AST", "line": 7.5, "without": ["Jalen Duren"]},
        {"player": "Jalen Duren", "market": "PTS", "line": 15.5},
        "Ron Holland II",
    ]
    result = await call("query_game_logs", {"players": entries, "last_n": 5}, via=backend)
    data, text = result.structured_content, text_of(result)

    assert not result.is_error, text
    singles = [
        (await call("query_game_logs", {**single, "last_n": 5}, via=backend)).structured_content
        for single in (
            {"player": "Cade Cunningham", "market": "AST", "line": 7.5, "without": ["Jalen Duren"]},
            {"player": "Jalen Duren", "market": "PTS", "line": 15.5},
            {"player": "Ron Holland II"},
        )
    ]
    for entry, single in zip(data["players"], singles, strict=True):
        own = single_summary(single)
        assert {k: entry[k] for k in own} == own
    assert [
        (e["player"], e["market"], e["line"], e["line_source"], e["over_line"]) for e in data["players"]
    ] == [
        ("Cade Cunningham", "AST", 7.5, "user", "5/5"),
        ("Jalen Duren", "PTS", 15.5, "user", "4/5"),
        ("Ron Holland II", "PTS", 10.8, "season_average", "4/5"),
    ]
    assert [e["filters"] for e in data["players"]] == [
        "without Jalen Duren; last 5 games",
        "all games; last 5 games",
        "all games; last 5 games",
    ]
    assert "Cade Cunningham (DET), AST, no cutoff, without Jalen Duren; last 5 games: 5 games;" in text
    assert missing_from_text(data, text) == []
    # Only Cade's read leaves Jalen Duren out; every read keeps the shared last 5.
    params = backend.game_log_params()[:3]
    assert [("players_off[]", "Jalen Duren") in p for p in params] == [True, False, False]
    assert [dict(p)["game_filter"] for p in params] == ["5", "5", "5"]


async def test_the_same_player_in_two_markets_gets_two_answers_each_labelled(call, backend):
    entries = [{"player": "Cade Cunningham", "market": "PTS"}, {"player": "Cade Cunningham", "market": "AST"}]
    result = await call("query_game_logs", {"players": entries}, via=backend)
    data, text = result.structured_content, text_of(result)

    assert [(e["player"], e["market"], e["average"]) for e in data["players"]] == [
        ("Cade Cunningham", "PTS", 29.36),
        ("Cade Cunningham", "AST", 9.55),
    ]
    assert data["players"][1]["rows"][-1] == {
        "date": "2026-04-12",
        "opp": "UTA",
        "home": False,
        "AST": 11,
        "MIN": 34,
    }
    assert "Cade Cunningham (DET), PTS, " in text and "Cade Cunningham (DET), AST, " in text
    assert missing_from_text(data, text) == []
    assert len(backend.game_log_params()) == 2


async def test_an_entry_with_its_own_market_never_counts_over_the_top_level_line(call, backend):
    arguments = {"players": [{"player": "Cade Cunningham", "market": "AST"}, "Jalen Duren"], "line": 25.5}
    result = await call("query_game_logs", arguments, via=backend)
    cade, duren = result.structured_content["players"]

    assert (cade["market"], cade["line"], cade["line_source"]) == ("AST", 9.1, "season_average")
    assert (duren["market"], duren["line"], duren["line_source"]) == ("PTS", 25.5, "user")
    alone = await call("query_game_logs", {"player": "Cade Cunningham", "market": "AST"}, via=backend)
    assert cade["over_line"] == alone.structured_content["display"]["over_line"]


async def test_an_entry_in_the_top_level_market_keeps_the_top_level_line(call, backend):
    arguments = {
        "players": [{"player": "Cade Cunningham", "market": "PTS", "last_n": 5}, "Jalen Duren"],
        "line": 25.5,
    }
    result = await call("query_game_logs", arguments, via=backend)

    assert [(e["line"], e["line_source"]) for e in result.structured_content["players"]] == [
        (25.5, "user"),
        (25.5, "user"),
    ]


async def test_entries_identical_after_defaults_are_answered_once(call, backend):
    entries = ["Cade Cunningham", {"player": "Cade Cunningham", "market": "PTS"}, "Jalen Duren"]
    result = await call("query_game_logs", {"players": entries}, via=backend)

    assert [e["player"] for e in result.structured_content["players"]] == ["Cade Cunningham", "Jalen Duren"]
    assert len(backend.game_log_params()) == 2


async def test_one_refused_entry_does_not_stop_the_others(call, backend):
    entries = [{"player": "Cade Cunningham", "line": 20}, "Jalen Duren"]
    result = await call("query_game_logs", {"players": entries, "closing": True}, via=backend)
    data, text = result.structured_content, text_of(result)

    assert not result.is_error, text
    refused, duren = data["players"]
    assert refused == {
        "asked": "Cade Cunningham",
        "market": "PTS",
        "answer": "refused: `closing` counts each game against its own closing line, so it cannot take `line` as "
        "well; pass one or the other.",
    }
    assert duren["player"] == "Jalen Duren" and duren["line_source"] == "closing"
    assert '"Cade Cunningham" (PTS): refused: ' in text
    assert missing_from_text(data, text) == []
    assert len(backend.game_log_params()) == 1


async def test_every_entry_refused_is_an_error(call, backend):
    entries = [{"player": "Cade Cunningham", "line": 20}, {"player": " "}]
    result = await call("query_game_logs", {"players": entries, "closing": True}, via=backend)

    assert result.is_error
    assert "`closing` counts each game against its own closing line" in text_of(result)
    assert "The entry names no player." in text_of(result)
    assert backend.game_log_params() == []


async def test_an_entry_takes_with(call, backend):
    entries = [{"player": "Cade Cunningham", "with": ["Jalen Duren"]}, "Jalen Duren"]
    result = await call("query_game_logs", {"players": entries}, via=backend)

    assert not result.is_error, text_of(result)
    assert result.structured_content["players"][0]["filters"] == "with Jalen Duren"
    params = backend.game_log_params()
    assert [("players_on[]", "Jalen Duren") in p for p in params] == [True, False]


@pytest.mark.parametrize("entry", [{"player": "Cade Cunningham", "season": "2025-26"}, {"market": "AST"}])
async def test_an_entry_with_an_unknown_or_missing_key_is_refused(call, backend, entry):
    result = await call("query_game_logs", {"players": [entry, "Jalen Duren"]}, via=backend)

    assert result.is_error
    assert backend.game_log_params() == []


async def test_fifteen_mixed_entries_past_the_cap_keep_every_summary(call, backend, monkeypatch):
    markets = ["PTS", "REB", "AST", "FG3M", "PRA"]
    entries = [
        {"player": p, "market": m, "columns": ["FGA", "FG3A", "FTA"]} for p in PLAYERS for m in markets
    ]
    whole = await call("query_game_logs", {"players": entries}, via=backend)
    cap = 30_000
    assert size_of(whole) > cap
    monkeypatch.setattr(game_logs_players, "MAX_RESULT_CHARS", cap)
    result = await call("query_game_logs", {"players": entries}, via=backend)
    data = result.structured_content

    assert not result.is_error, text_of(result)
    assert size_of(result) < cap
    assert [e["games"] for e in data["players"]] == [11] * 15
    assert {len(e["rows"]) for e in data["players"]} != {11}
    assert missing_from_text(data, text_of(result)) == []


async def test_entries_with_their_own_cutoffs_state_them_and_their_limits(call, backend):
    entries = [
        {"player": "Cade Cunningham", "to_date": "2026-02-01"},
        {"player": "Cade Cunningham", "to_date": "2026-03-01"},
    ]
    result = await call("query_game_logs", {"players": entries}, via=backend)
    data, text = result.structured_content, text_of(result)
    first, second = data["players"]

    assert "2026-02-01" in first["through"] and "2026-03-01" in second["through"]
    stop = "The season averages also stop at {} (inclusive), like the logs."
    assert stop.format("2026-02-01") in first["limits"] and stop.format("2026-03-01") in second["limits"]
    assert not [limit for limit in data["limits"] if "season averages also stop" in limit]
    assert text.count(stop.format("2026-02-01")) == 1
    assert missing_from_text(data, text) == []


async def test_a_blank_name_is_refused_and_the_others_answer(call, backend):
    entries = [{"player": " ", "market": "AST"}, "Jalen Duren"]
    result = await call("query_game_logs", {"players": entries}, via=backend)
    blank, duren = result.structured_content["players"]

    assert not result.is_error
    assert blank == {"asked": "", "market": "AST", "answer": "refused: The entry names no player."}
    assert (duren["player"], duren["games"]) == ("Jalen Duren", 11)


async def test_two_identical_entries_get_one_answer(call, backend):
    entries = [{"player": "Cade Cunningham", "market": m} for m in ("FG3M", "3PM")]
    result = await call("query_game_logs", {"players": entries}, via=backend)

    assert not result.is_error, text_of(result)
    assert [(e["player"], e["games"]) for e in result.structured_content["players"]] == [
        ("Cade Cunningham", 11)
    ]
    assert len(backend.game_log_params()) == 1
