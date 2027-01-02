"""Three answers that sent the assistant wrong: a surname get_rotation and get_matchup did not know, a `without`
teammate who never shared a team with the player, and a player's injury history asked for without its first date."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, lines_of, load, text_of
from test_matchup_injuries import served

pytestmark = pytest.mark.anyio


def rotation_knowing(full_name: str) -> FixtureTransport:
    """The backend's rotation route: it answers `full_name` and knows no shorter form of it."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("player_name") == full_name:
            return httpx.Response(200, json=load("rotation-player-ausar-thompson.json"))
        error = {"code": "resource_not_found", "message": "The requested player was not found."}
        return httpx.Response(404, json={"error": error})

    players = ["Ausar Thompson", "Amen Thompson", "Cade Cunningham"]
    return FixtureTransport(
        {"/games/rotation": respond, "/players": lambda r: httpx.Response(200, json=players)}
    )


async def test_a_first_name_reads_the_one_player_it_fits_and_says_so(call):
    result = await call("get_rotation", {"player": "Ausar"}, via=rotation_knowing("Ausar Thompson"))

    assert lines_of(result)[0] == '"Ausar" was read as Ausar Thompson.'
    assert result.structured_content["player"]["name"] == "Ausar Thompson"


async def test_a_team_suffix_survives_the_second_read(call):
    via = rotation_knowing("Ausar Thompson")
    await call("get_rotation", {"player": "Ausar (DET)"}, via=via)

    assert [(p["player_name"], p["player_team"]) for p in via.rotation_params()] == [
        ("Ausar", "DET"),
        ("Ausar Thompson", "DET"),
    ]


@pytest.mark.parametrize("tool", ["get_rotation", "get_matchup"])
async def test_a_shared_surname_asks_which_player(call, tool):
    result = await call(tool, {"player": "Thompson"}, via=rotation_knowing("Ausar Thompson"))

    assert text_of(result).splitlines() == [
        '"Thompson" matches 2 players. Ask the user which one they mean:',
        "- Amen Thompson",
        "- Ausar Thompson",
    ]


@pytest.mark.parametrize("tool", ["get_rotation", "get_matchup"])
async def test_a_misspelled_name_gets_the_close_names(call, tool):
    result = await call(tool, {"player": "Ausar Tompsen"}, via=rotation_knowing("Ausar Thompson"))

    assert text_of(result).startswith(
        'CourtAI has no player "Ausar Tompsen" with rotation data. Did you mean: '
    )
    assert "Ausar Thompson" in text_of(result)


async def test_a_misspelled_surname_alone_gets_the_close_names(call):
    result = await call("get_rotation", {"player": "CUNINGHAM"}, via=rotation_knowing("Ausar Thompson"))

    assert text_of(result) == (
        'CourtAI has no player "CUNINGHAM" with rotation data. Did you mean: Cade Cunningham?'
    )


def logs(own: list[str], his: list[str], kept: list[str] = ()) -> FixtureTransport:
    """Cade Cunningham's games `own`, Jayson Tatum's `his`, and the games the `without` filter leaves."""

    body = load("game-logs-cade-cunningham.json")
    row = body["game_logs"][0]

    def rows(games):
        return [{**row, "GAME_DATE": game[:10], "MATCHUP": game[11:]} for game in games]

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("player_name") == "Jayson Tatum":
            games = his
        else:
            games = kept if "players_off[]" in request.url.params else own
        averages = body["averages"] if games else []
        return httpx.Response(200, json={**body, "game_logs": rows(games), "averages": averages})

    return FixtureTransport({"/games/game_logs": respond})


def renamed(respond):
    """The same logs, for a backend that reads "Jayson Tatumx" as Jayson Tatum."""

    def fuzzy(request: httpx.Request) -> httpx.Response:
        return respond(httpx.Request("GET", str(request.url).replace("Tatumx", "Tatum")))

    return fuzzy


NEVER = (
    "Jayson Tatum and Cade Cunningham have not played a game on the same team in 2025-26. 0 games here does not "
    "mean Jayson Tatum played in all of them: `without` counts only games from his time on the team."
)
ASK = {"market": "PTS", "season": "2025-26", "without": ["Jayson Tatum"]}


@pytest.mark.parametrize(
    "his",
    [[], ["2026-01-02 BOS vs. DET"]],
    ids=["he has no games", "he played the same game for the other team"],
)
async def test_no_games_without_a_player_who_was_never_a_teammate_says_why(call, his):
    via = logs(["2026-01-02 DET @ BOS"], his)
    one = await call("query_game_logs", {"player": "Cade Cunningham", **ASK}, via=via)
    several = await call("query_game_logs", {"players": ["Cade Cunningham", "Jalen Duren"], **ASK}, via=via)

    assert f"Limit: {NEVER}" in lines_of(one)
    assert NEVER in text_of(several)


async def test_no_games_without_a_teammate_who_played_them_all_claims_nothing_more(call):
    via = logs(["2026-01-02 DET @ BOS"], ["2026-01-02 DET @ BOS"])
    result = await call("query_game_logs", {"player": "Cade Cunningham", **ASK}, via=via)

    assert "No games match." in lines_of(result)
    assert "on the same team" not in text_of(result)


async def test_the_shared_games_are_read_past_48_minutes(call):
    via = logs(["2026-01-02 DET @ BOS"], [])
    await call("query_game_logs", {"player": "Cade Cunningham", **ASK}, via=via)

    assert [dict(p)["minutes_filter"] for p in via.game_log_params()[1:]] == ["0,100", "0,100"]


async def test_an_unconfirmed_teammate_is_never_named_as_the_one_asked_for(call):
    asked = {**ASK, "without": ["Jayson Tatumx"]}
    via = logs(["2026-01-02 DET @ BOS"], ["2026-01-02 BOS vs. DET"])
    via.overrides["/games/game_logs"] = renamed(via.overrides["/games/game_logs"])
    text = text_of(await call("query_game_logs", {"player": "Cade Cunningham", **asked}, via=via))

    assert 'the closest match to "Jayson Tatumx" and Cade Cunningham have not played' in text
    assert "Jayson Tatumx and" not in text


async def test_an_unconfirmed_player_is_never_named_as_the_one_asked_for(call):
    via = logs(["2026-01-02 DET @ BOS"], [])
    text = text_of(await call("query_game_logs", {"player": "Cade Cuninghamm", **ASK}, via=via))

    assert 'Jayson Tatum and the closest match to "Cade Cuninghamm" have not played' in text


async def test_games_that_match_read_nobody_elses_logs(call):
    via = logs(["2026-01-02 DET @ BOS"], [], kept=["2026-01-02 DET @ BOS"])
    await call("query_game_logs", {"player": "Cade Cunningham", **ASK}, via=via)

    assert len(via.game_log_params()) == 1


async def test_a_players_injury_history_without_a_first_date_says_it_is_missing(call):
    message = "The injuries from_date must use YYYY-MM-DD."
    error = {"code": "invalid_input", "message": message, "details": {"parameters": ["from_date"]}}
    via = FixtureTransport({"/injuries": lambda r: httpx.Response(400, json={"error": error})})
    result = await call("get_injuries", {"player": "Isaiah Jackson"}, via=via)

    assert (
        "Limit: `from_date` is missing: pass the first game date (YYYY-MM-DD) with `player`. For who is listed "
        "on one day, call get_injuries with `team` and no `player`."
    ) in lines_of(result)
    assert "refused" not in text_of(result)


async def test_a_surname_in_get_matchup_still_finds_his_out_listing(call):
    """Duren is Out, so no Matchup row has him: only his full name matches the injury report."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("player_name") != "Jalen Duren":
            return httpx.Response(
                404, json={"error": {"code": "resource_not_found", "message": "Not found."}}
            )
        body = load("rotation-player-ausar-thompson.json")
        return httpx.Response(200, json={**body, "player": {**body["player"], "name": "Jalen Duren"}})

    via = served()
    via.overrides["/games/rotation"] = respond
    result = await call("get_matchup", {"player": "Duren", "date": "2026-04-10"}, via=via)

    assert "Jalen Duren (DET) is listed Out on the official NBA injury report" in text_of(result)
