"""query_game_logs' minutes, location, opponent and teammate filters (crf04/statsplus#113)."""

from __future__ import annotations

import pytest

from fixture_api import FixtureTransport
from parity import missing_from_text

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
BASIS = "A teammate counts when he appeared in the game for his team (game-level, not on-court lineups)."


def text_of(result) -> str:
    return result.content[0].text


def sent(transport: FixtureTransport) -> list[tuple[str, str]]:
    return transport.game_log_params()[0]


async def test_no_new_filter_sends_todays_request_and_answer(call, transport):
    arguments = {**PLAYER, "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}], "last_n": 10}
    data = (await call("query_game_logs", arguments)).structured_content
    assert [k for k, _ in sent(transport)] == [
        "player_name",
        "game_filter",
        "teams_against[]",
        "rank_filter[]",
    ]
    assert not {"minutes", "location", "opponent", "with", "without", "teammate_basis"} & set(data["applied"])
    assert not any("season averages are the whole season" in limit for limit in data["limits"])


async def test_game_logs_without_any_filter_send_only_the_player(call, transport):
    await call("query_game_logs", PLAYER)
    assert sent(transport) == [("player_name", "Cade Cunningham")]


async def test_minutes_location_and_opponent_map_to_backend_parameters(call, transport):
    result = await call(
        "query_game_logs", {**PLAYER, "minutes": [30, 48], "location": "away", "opponent": " okc "}
    )
    data, text = result.structured_content, text_of(result)
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("minutes_filter", "30,48"),
        ("location_filter", "Away"),
        ("opponent_tricode", "OKC"),
    ]
    applied = data["applied"]
    assert applied["minutes"] == {"low": 30, "high": 48, "words": "played 30-48 minutes (inclusive)"}
    assert applied["location"] == {"value": "away", "words": "away games only"}
    assert applied["opponent"] == {"tricode": "OKC", "words": "against OKC"}
    assert applied["summary"] == "played 30-48 minutes (inclusive); away games only; against OKC"
    assert "Minutes filter: played 30-48 minutes (inclusive)." in text
    assert "Location filter: away games only." in text
    assert "Opponent filter: against OKC." in text
    assert (
        "The season averages are the whole season: the minutes, location, opponent filters do not change them."
        in data["limits"]
    )
    assert missing_from_text(data, text) == []


async def test_home_is_sent_as_Home_and_combines_with_vs(call, transport):
    arguments = {
        **PLAYER,
        "location": "home",
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}],
    }
    data = (await call("query_game_logs", arguments)).structured_content
    keys = [k for k, _ in sent(transport)]
    assert ("location_filter", "Home") in sent(transport) and "teams_against[]" in keys
    assert data["applied"]["summary"].endswith("; home games only")


async def test_teammates_map_to_players_on_and_off_and_state_what_appearing_means(call, transport):
    result = await call(
        "query_game_logs", {**PLAYER, "with": ["jalen duren", "Jayson Tatum"], "without": ["Jaylen Brown"]}
    )
    data, text = result.structured_content, text_of(result)
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("players_on[]", "jalen duren"),
        ("players_on[]", "Jayson Tatum"),
        ("players_off[]", "Jaylen Brown"),
    ]
    applied = data["applied"]
    assert applied["with"] == [
        {"name": "Jalen Duren", "name_confirmed": True, "words": "with Jalen Duren"},
        {"name": "Jayson Tatum", "name_confirmed": True, "words": "with Jayson Tatum"},
    ]
    assert applied["without"] == [
        {"name": "Jaylen Brown", "name_confirmed": True, "words": "without Jaylen Brown"}
    ]
    assert applied["teammate_basis"] == BASIS and BASIS in text
    assert applied["summary"] == "with Jalen Duren; with Jayson Tatum; without Jaylen Brown"
    assert "Teammate filter with: with Jalen Duren." in text
    assert missing_from_text(data, text) == []


async def test_a_teammate_not_exactly_in_the_player_list_is_the_closest_match(call, transport):
    result = await call("query_game_logs", {**PLAYER, "with": ["Jalen Duran"]})
    data, text = result.structured_content, text_of(result)
    assert not result.is_error
    assert data["applied"]["with"] == [
        {
            "name": None,
            "closest_match_to": "Jalen Duran",
            "name_confirmed": False,
            "words": 'with the closest match to "Jalen Duran"',
            "checked": True,
            "suggestions": ["Jalen Duren", "Jaylen Brown", "Jalen Brunson"],
        }
    ]
    assert 'Teammate filter with: with the closest match to "Jalen Duran".' in text
    assert 'not necessarily "Jalen Duran"' in text
    assert "Close names in the StatsPlus player list: Jalen Duren, Jaylen Brown, Jalen Brunson." in text
    assert "with Jalen Duren" not in text
    assert missing_from_text(data, text) == []


async def test_an_unknown_teammate_is_teammate_not_found_never_player_not_found(call, transport):
    result = await call("query_game_logs", {**PLAYER, "with": ["Jaylin Brun"], "without": ["Jalen Duren"]})
    data = result.structured_content
    assert not result.is_error
    assert "player_not_found" not in data
    assert data == {
        "teammate_not_found": ["Jaylin Brun"],
        "suggestions": {"Jaylin Brun": ["Jaylen Brown", "Jalen Brunson", "Jalen Duren"]},
    }
    assert text_of(result) == (
        'StatsPlus has no game logs for a teammate named "Jaylin Brun". '
        "Did you mean: Jaylen Brown, Jalen Brunson, Jalen Duren?"
    )
    # The failed request, then each teammate's own logs (the proof that it was the teammate).
    assert [dict(p)["player_name"] for p in transport.game_log_params()] == [
        "Cade Cunningham",
        "Jaylin Brun",
        "Jalen Duren",
    ]
    assert transport.game_log_params()[1] == [("player_name", "Jaylin Brun")]


async def test_an_unknown_player_with_known_teammates_is_still_player_not_found(call):
    result = await call("query_game_logs", {"player": "Jaylin Brun", "with": ["Jalen Duren"]})
    data = result.structured_content
    assert data["player_not_found"] == "Jaylin Brun"
    assert "teammate_not_found" not in data


async def test_a_partial_player_name_still_retries_with_the_teammate_filters(call, transport):
    result = await call("query_game_logs", {"player": "Cade", "without": ["Jalen Duren"]})
    assert not result.is_error
    assert transport.game_log_params()[-1] == [
        ("player_name", "Cade Cunningham"),
        ("players_off[]", "Jalen Duren"),
    ]


@pytest.mark.parametrize(
    "extra",
    [
        {"minutes": [30, 20]},
        {"minutes": [0, 49]},
        {"minutes": [-1, 10]},
        {"minutes": [30]},
        {"opponent": "XYZ"},
        {"opponent": ""},
        {"location": "neutral"},
        {"with": [" "]},
        {"without": [""]},
        {"with": ["Jalen Duren"], "without": ["jalen duren"]},
    ],
)
async def test_invalid_filters_are_refused_before_any_api_call(call, transport, extra):
    result = await call("query_game_logs", {**PLAYER, **extra})
    assert result.is_error
    assert transport.requests == []


async def test_the_input_schema_exposes_the_new_properties_with_a_with_property(server_for, transport):
    tool = {t.name: t for t in await server_for(transport).list_tools()}["query_game_logs"]
    props = tool.input_schema["properties"]
    assert {"minutes", "location", "opponent", "with", "without"} <= set(props)
    assert "with_" not in props
    assert "prefixItems" not in str(props["minutes"])
    array = props["minutes"]["anyOf"][0]
    assert (array["minItems"], array["maxItems"], array["items"]["minimum"], array["items"]["maximum"]) == (
        2,
        2,
        0,
        48,
    )
    assert props["location"]["anyOf"][0]["enum"] == ["home", "away"]
    assert props["with"]["anyOf"][0]["items"] == {"type": "string"}
    assert "with" not in tool.input_schema.get("required", [])
    for word in ("minutes", "location", "opponent", "`with`", "`without`", "appeared in the game"):
        assert word in tool.description


async def test_a_with_list_sent_as_a_json_string_is_understood(call, transport):
    # Claude Desktop sometimes sends arrays as JSON text.
    await call("query_game_logs", {**PLAYER, "with": '["Jalen Duren"]', "minutes": "[20, 40]"})
    assert ("players_on[]", "Jalen Duren") in sent(transport)
    assert ("minutes_filter", "20,40") in sent(transport)
