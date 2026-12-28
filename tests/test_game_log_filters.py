"""query_game_logs' minutes, location, opponent and teammate filters (crf04/statsplus#113)."""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from fixture_api import FixtureTransport, all_text_of, load, text_of
from parity import missing_from_text
from statsplus_mcp.tools import game_logs

pytestmark = pytest.mark.anyio

PLAYER = {"player": "Cade Cunningham"}
BASIS = "A teammate counts when he appeared in the game for his team (game-level, not on-court lineups)."


def sent(transport: FixtureTransport) -> list[tuple[str, str]]:
    return transport.game_log_params()[0]


VS = {"filter": "Play type: PnR ball handler", "ranks": [1, 8]}


@pytest.mark.parametrize(
    ("arguments", "send_date_to", "expected", "query"),
    [
        ({}, False, [("player_name", "Cade Cunningham")], b"player_name=Cade+Cunningham"),
        (
            {"last_n": 10, "season": "2024-25"},
            False,
            [("player_name", "Cade Cunningham"), ("season_filter", "2024-25"), ("game_filter", "10")],
            b"player_name=Cade+Cunningham&season_filter=2024-25&game_filter=10",
        ),
        (
            {"vs": [VS], "last_n": 10, "date": "2026-04-10"},
            True,
            [
                ("player_name", "Cade Cunningham"),
                ("game_filter", "10"),
                ("date_to", "2026-04-09"),
                ("teams_against[]", "sheet:play_types:PRBallHandler:PTS"),
                ("rank_filter[]", "23,30"),
                ("line_date", "2026-04-10"),
            ],
            b"player_name=Cade+Cunningham&game_filter=10&date_to=2026-04-09"
            b"&teams_against%5B%5D=sheet%3Aplay_types%3APRBallHandler%3APTS&rank_filter%5B%5D=23%2C30&line_date=2026-04-10",
        ),
    ],
)
async def test_no_new_filter_sends_todays_request(call, transport, arguments, send_date_to, expected, query):
    data = (
        await call("query_game_logs", {**PLAYER, **arguments}, send_date_to=send_date_to)
    ).structured_content
    assert sent(transport) == expected
    request = next(r for r in transport.requests if r.url.path == "/api/games/game_logs")
    assert request.url.query == query
    assert not {"minutes", "location", "opponent", "with", "without", "teammate_basis"} & set(data["applied"])
    assert not any("do not change the season averages" in limit for limit in data["limits"])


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
    assert "The minutes, location and opponent filters do not change the season averages." in data["limits"]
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
        "query_game_logs", {**PLAYER, "with": ["jalen duren", "Jordan Poole"], "without": ["Jaylen Brown"]}
    )
    data, text = result.structured_content, text_of(result)
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("players_on[]", "jalen duren"),
        ("players_on[]", "Jordan Poole"),
        ("players_off[]", "Jaylen Brown"),
    ]
    applied = data["applied"]
    assert applied["with"] == [
        {"name": "Jalen Duren", "name_confirmed": True, "words": "with Jalen Duren"},
        {"name": "Jordan Poole", "name_confirmed": True, "words": "with Jordan Poole"},
    ]
    assert applied["without"] == [
        {"name": "Jaylen Brown", "name_confirmed": True, "words": "without Jaylen Brown"}
    ]
    assert applied["teammate_basis"] == BASIS and BASIS in text
    assert applied["summary"] == "with Jalen Duren; with Jordan Poole; without Jaylen Brown"
    assert "Teammate filter: with Jalen Duren." in text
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
    assert 'Teammate filter: with the closest match to "Jalen Duran".' in text
    assert 'not necessarily "Jalen Duran"' in text
    assert "Close names in the CourtAI player list: Jalen Duren, Jaylen Brown, Jalen Brunson." in text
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
        'CourtAI has no game logs for a teammate named "Jaylin Brun". '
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


async def test_a_with_list_sent_as_a_json_string_is_understood(call, transport):
    # Claude Desktop sometimes sends arrays as JSON text.
    await call("query_game_logs", {**PLAYER, "with": '["Jalen Duren"]', "minutes": "[20, 40]"})
    assert ("players_on[]", "Jalen Duren") in sent(transport)
    assert ("minutes_filter", "20,40") in sent(transport)


async def test_an_unknown_teammate_hidden_by_the_backends_short_circuit_is_still_found(call, transport):
    # Tatum shares no game with Cade, so the backend stops before resolving the second name and
    # answers 200 with no games.
    arguments = {**PLAYER, "season": "2025-26", "with": ["Jayson Tatum", "Jaylin Brun"]}
    result = await call("query_game_logs", arguments)
    assert result.structured_content == {
        "teammate_not_found": ["Jaylin Brun"],
        "suggestions": {"Jaylin Brun": ["Jaylen Brown", "Jalen Brunson", "Jalen Duren"]},
    }
    assert transport.game_log_params() == [
        [
            ("player_name", "Cade Cunningham"),
            ("season_filter", "2025-26"),
            ("players_on[]", "Jayson Tatum"),
            ("players_on[]", "Jaylin Brun"),
        ],
        [("player_name", "Jaylin Brun"), ("season_filter", "2025-26")],
    ]


async def test_listed_teammates_need_no_probe_even_when_nobody_shared_a_game(call, transport):
    result = await call("query_game_logs", {**PLAYER, "with": ["Jayson Tatum"]})
    data = result.structured_content
    assert data["games"] == [] and data["applied"]["with"][0]["name"] == "Jayson Tatum"
    assert len(transport.game_log_params()) == 1


async def test_unlisted_teammates_are_probed_with_the_requested_season_after_a_success(call, transport):
    result = await call("query_game_logs", {**PLAYER, "season": "2024-25", "without": ["Jalen Duran"]})
    assert not result.is_error and result.structured_content["games"]
    assert transport.game_log_params()[1] == [("player_name", "Jalen Duran"), ("season_filter", "2024-25")]


async def test_a_teammate_is_not_confirmed_when_the_player_list_cannot_be_read(call, transport):
    down = FixtureTransport(
        {"/players": lambda r: httpx.Response(500, json={"error": {"code": "internal", "message": "down"}})}
    )
    result = await call("query_game_logs", {**PLAYER, "with": ["Jalen Duren"]}, via=down)
    data, text = result.structured_content, text_of(result)
    assert data["applied"]["with"] == [
        {
            "name": None,
            "closest_match_to": "Jalen Duren",
            "name_confirmed": False,
            "words": 'with the closest match to "Jalen Duren"',
            "checked": False,
        }
    ]
    assert (
        'Teammate filter: with the closest match to "Jalen Duren". The CourtAI player list could not be read'
        in text
    )
    assert [dict(p)["player_name"] for p in down.game_log_params()] == ["Cade Cunningham", "Jalen Duren"]


async def test_teammate_names_match_the_player_list_without_accents_or_case(call):
    transport = FixtureTransport(
        {"/games/game_logs": lambda r: httpx.Response(200, json=load("game-logs-cade-cunningham.json"))}
    )
    result = await call("query_game_logs", {**PLAYER, "with": ["nikola jokic"]}, via=transport)
    assert result.structured_content["applied"]["with"] == [
        {"name": "Nikola Jokić", "name_confirmed": True, "words": "with Nikola Jokić"}
    ]
    assert len(transport.game_log_params()) == 1  # confirmed by /players: nothing to probe


async def test_the_season_average_limit_is_true_with_and_without_a_cutoff(call):
    arguments = {**PLAYER, "minutes": [30, 48], "date": "2026-04-10"}
    for send_date_to in (False, True):
        data = (await call("query_game_logs", arguments, send_date_to=send_date_to)).structured_content
        assert "The minutes filter does not change the season averages." in data["limits"]
        assert not any("whole season" in limit for limit in data["limits"])


@pytest.mark.parametrize("minutes", [[True, 48], [0, True], ["30", 48], [30.5, 40]])
async def test_minutes_must_be_whole_numbers_not_booleans_or_strings(call, transport, minutes):
    result = await call("query_game_logs", {**PLAYER, "minutes": minutes})
    assert result.is_error
    assert transport.requests == []


async def test_a_teammate_the_player_list_has_with_other_case_and_accents_is_not_probed(call):
    transport = FixtureTransport(
        {"/games/game_logs": lambda r: httpx.Response(200, json=load("game-logs-cade-cunningham.json"))}
    )
    await call("query_game_logs", {**PLAYER, "with": ["nikola jokic"]}, via=transport)
    assert transport.game_log_params() == [
        [("player_name", "Cade Cunningham"), ("players_on[]", "nikola jokic")]
    ]
    assert transport.paths() == ["/api/games/seasons", "/api/games/game_logs", "/api/players"]


# --- stat thresholds and date range (crf04/statsplus#119) -------------------------


async def test_stat_ranges_map_to_self_filters_with_the_web_apps_open_ends(call, transport):
    stats = [
        {"stat": "PTS", "min": 30},
        {"stat": "3PM", "max": 2},
        {"stat": "FG_PCT", "min": 0.5, "max": 0.75},
    ]
    result = await call("query_game_logs", {**PLAYER, "stats": stats})
    data, text = result.structured_content, text_of(result)
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("self_filters[PTS]", "30,999"),
        ("self_filters[FG3M]", "0,2"),
        ("self_filters[FG_PCT]", "0.5,0.75"),
    ]
    assert [s["words"] for s in data["applied"]["stats"]] == [
        "PTS 30 or more",
        "3PM 2 or fewer",
        "FG_PCT 0.5 to 0.75 (inclusive)",
    ]
    assert data["applied"]["summary"] == "PTS 30 or more; 3PM 2 or fewer; FG_PCT 0.5 to 0.75 (inclusive)"
    assert "Stat filter (his own line): PTS 30 or more." in text
    assert "The stat filter does not change the season averages." in data["limits"]
    assert missing_from_text(data, text) == []


async def test_from_and_to_dates_map_to_date_filter_and_date_to(call, transport):
    result = await call("query_game_logs", {**PLAYER, "from_date": "2026-01-01", "to_date": "2026-02-15"})
    data, text = result.structured_content, text_of(result)
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("date_filter", "2026-01-01"),
        ("date_to", "2026-02-15"),
    ]
    applied = data["applied"]
    assert applied["through"] == "2026-02-15"
    assert applied["through_words"] == "through 2026-02-15 (inclusive), to_date"
    assert applied["from_date"] == {"date": "2026-01-01", "words": "from 2026-01-01 (inclusive)"}
    assert "The from_date filter does not change the season averages." in data["limits"]
    assert "The season averages also stop at 2026-02-15 (inclusive), like the logs." in data["limits"]
    assert "Date filter: from 2026-01-01 (inclusive)." in text
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize(
    ("to_date", "send_date_to", "through", "words"),
    [
        (
            "2026-03-01",
            True,
            "2026-03-01",
            "through 2026-03-01 (inclusive), to_date, before the 2026-04-10 Slate",
        ),
        (
            "2026-05-01",
            True,
            "2026-04-09",
            "through 2026-04-09 (inclusive), the day before the 2026-04-10 Slate, earlier than to_date 2026-05-01",
        ),
        ("2026-05-01", False, "2026-05-01", "through 2026-05-01 (inclusive), to_date"),
    ],
)
async def test_the_earlier_of_to_date_and_the_slate_cutoff_is_sent(
    call, transport, to_date, send_date_to, through, words
):
    arguments = {**PLAYER, "date": "2026-04-10", "to_date": to_date}
    data = (await call("query_game_logs", arguments, send_date_to=send_date_to)).structured_content
    assert ("date_to", through) in sent(transport)
    assert [k for k, _ in sent(transport)].count("date_to") == 1
    assert data["applied"]["through"] == through and data["applied"]["through_words"] == words
    no_cutoff = any(limit.startswith("No cutoff") for limit in data["limits"])
    assert no_cutoff == (not send_date_to)


async def test_a_to_date_before_the_slate_needs_no_cutoff_warning(call):
    arguments = {**PLAYER, "date": "2026-04-10", "to_date": "2026-03-01"}
    data = (await call("query_game_logs", arguments, send_date_to=False)).structured_content
    assert not any(limit.startswith("No cutoff") for limit in data["limits"])


@pytest.mark.parametrize(
    "extra",
    [
        {"stats": [{"stat": "PTS"}]},
        {"stats": [{"stat": "PTS", "min": 30, "max": 20}]},
        {"stats": [{"stat": "PLUS_MINUS", "min": 5}]},
        {"from_date": "2026-13-01"},
        {"to_date": "Jan 5"},
        {"from_date": "2026-02-01", "to_date": "2026-01-01"},
        {"from_date": ""},
        {"to_date": ""},
        {"stats": [{"stat": "FD_PTS", "max": -1}]},
        {"stats": [{"stat": "PTS", "min": "nan"}]},
    ],
)
async def test_invalid_stat_and_date_filters_are_refused_before_any_api_call(call, transport, extra):
    result = await call("query_game_logs", {**PLAYER, **extra}, send_date_to=True)
    assert result.is_error
    assert transport.requests == []


async def test_a_slate_can_include_the_day_before_as_its_entire_sample(call, transport):
    args = {**PLAYER, "date": "2026-04-10", "from_date": "2026-04-09"}
    result = await call("query_game_logs", args, send_date_to=True)
    assert not result.is_error, text_of(result)
    assert sent(transport)[1:] == [
        ("date_filter", "2026-04-09"),
        ("date_to", "2026-04-09"),
        ("line_date", "2026-04-10"),
    ]


async def test_slate_cutoff_explains_how_to_read_the_result_and_its_posted_line(call, transport):
    args = {**PLAYER, "date": "2026-04-10", "from_date": "2026-04-10", "to_date": "2026-04-10"}
    result = await call("query_game_logs", args, send_date_to=True)
    assert result.is_error
    assert transport.requests == []
    assert "2026-04-09 (the day before the 2026-04-10 Slate)" in text_of(result)
    assert "For game results, use `from_date` and `to_date` without `date`." in text_of(result)
    assert "`line_date` selects a posted line independently." in text_of(result)


async def test_stat_bounds_are_sent_exactly_as_given(call, transport):
    stats = [{"stat": "PTS", "max": 29.9999999}, {"stat": "FG_PCT", "min": 0.3333334}]
    result = await call("query_game_logs", {**PLAYER, "stats": stats})
    assert sent(transport)[1:] == [
        ("self_filters[PTS]", "0,29.9999999"),
        ("self_filters[FG_PCT]", "0.3333334,999"),
    ]
    assert "Stat filter (his own line): PTS 29.9999999 or fewer." in text_of(result)


async def test_usg_pct_filter_sends_the_backend_column_on_a_0_100_scale(call, transport):
    result = await call("query_game_logs", {**PLAYER, "stats": [{"stat": "USG%", "min": 25, "max": 40}]})
    assert sent(transport)[1:] == [("self_filters[USG_PCT]", "25,40")]
    assert result.structured_content["applied"]["stats"][0]["words"] == "USG% 25 to 40 (inclusive)"


async def test_explicit_negative_bounds_reach_the_backend(call, transport):
    result = await call("query_game_logs", {**PLAYER, "stats": [{"stat": "FD_PTS", "min": -5, "max": -1}]})
    assert sent(transport)[1:] == [("self_filters[FD_PTS]", "-5,-1")]
    assert result.structured_content["applied"]["stats"][0]["words"] == "FD_PTS -5 to -1 (inclusive)"


async def test_repeated_ranges_on_one_stat_are_all_sent(call, transport):
    stats = [{"stat": "PTS", "min": 20}, {"stat": "PTS", "max": 35}]
    data = (await call("query_game_logs", {**PLAYER, "stats": stats})).structured_content
    assert sent(transport)[1:] == [("self_filters[PTS]", "20,999"), ("self_filters[PTS]", "0,35")]
    assert data["applied"]["summary"] == "PTS 20 or more; PTS 35 or fewer"


# --- crf04/statsplus-mcp#63: the `line` parameter -------------------------------------------------
# game-logs-cade-cunningham.json PTS, newest first: 33 28 31 24 36 27 22 30 32 29 31 (11 games).


def logs_with(*, games: int | None = None, season_pts: float | None = None) -> FixtureTransport:
    body = load("game-logs-cade-cunningham.json")
    if games is not None:
        body = {**body, "game_logs": body["game_logs"][:games]}
        if not games:
            body["averages"] = []
    if season_pts is not None:
        body = {**body, "season_averages": [{**body["season_averages"][0], "PTS": season_pts}]}
    return FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})


async def test_a_user_line_counts_games_strictly_over_it_and_a_game_on_the_line_is_not_over(call):
    data = (await call("query_game_logs", {**PLAYER, "line": 28})).structured_content
    assert data["line"]["source"] == "user"
    assert data["line"]["value"] == 28.0
    disp = data["display"]
    # PTS > 28 (the 28-point game is on the line, so not over): 33 31 36 30 32 29 31.
    assert (disp["line"], disp["over_line"], disp["over_line_pct"]) == (28.0, "7/11", 63.6)
    assert (disp["over_line_last5"], disp["over_line_last10"]) == ("3/5", "6/10")


async def test_a_user_line_is_named_with_its_source_in_the_hit_rate_sentence(call):
    result = await call("query_game_logs", {**PLAYER, "line": 27.5})
    sentence = next(s for c in result.content for s in c.text.split("\n") if "over the line 27.5" in s)
    assert "PTS over the line 27.5 (user) in 8/11 games (72.7%), last 5 4/5, last 10 7/10" in sentence


async def test_the_text_names_the_line_exactly_as_counted(call):
    # 26.999999 is not 27: the 27-point game is over it, so the text must not round it to 27.
    result = await call("query_game_logs", {**PLAYER, "line": 26.999999})
    text = all_text_of(result)
    assert "PTS over the line 26.999999 (user) in 9/11 games" in text
    assert "the line you asked for, 26.999999;" in text


async def test_without_a_line_the_season_average_is_the_source_and_the_value(call):
    data = (await call("query_game_logs", PLAYER)).structured_content
    assert (data["line"]["source"], data["line"]["value"]) == ("season_average", 25.8)
    assert data["display"]["over_line"] == "9/11"


async def test_the_season_average_line_is_rounded_to_one_decimal_before_counting(call):
    # 26.96 rounds to 27.0, and the 27-point game is over 26.96 but not over 27.0 (the web app's
    # formatNumber(avg, 1) then `value > line`): 8 of 11, not the 9 an unrounded line gives.
    data = (await call("query_game_logs", PLAYER, via=logs_with(season_pts=26.96))).structured_content
    assert (data["line"]["value"], data["display"]["line"]) == (27.0, 27.0)
    assert data["display"]["over_line"] == "8/11"


async def test_the_season_average_line_rounds_a_binary_tie_up_like_javascript_toFixed(call):
    # 26.25 is exact in binary: toFixed(1) gives "26.3"; Python's round(26.25, 1) gives 26.2.
    data = (await call("query_game_logs", PLAYER, via=logs_with(season_pts=26.25))).structured_content
    assert data["line"]["value"] == 26.3


async def test_a_line_counts_the_last_n_games_the_query_returns(call):
    transport = logs_with(games=10)
    data = (
        await call("query_game_logs", {**PLAYER, "last_n": 10, "line": 27.5}, via=transport)
    ).structured_content
    assert ("game_filter", "10") in sent(transport)
    # The 10 newest: 33 28 31 24 36 27 22 30 32 29; over 27.5 in 7, the newest 5 in 4.
    assert (data["display"]["over_line"], data["display"]["over_line_last5"]) == ("7/10", "4/5")
    assert data["display"]["over_line_last10"] == "7/10"


async def test_a_line_with_zero_games_counts_zero_of_zero(call):
    result = await call("query_game_logs", {**PLAYER, "line": 27.5}, via=logs_with(games=0))
    assert not result.is_error
    data = result.structured_content
    assert (data["line"]["source"], data["line"]["value"]) == ("user", 27.5)
    assert (data["display"]["over_line"], data["display"]["over_line_pct"]) == ("0/0", None)
    assert any("PTS over the line 27.5 (user) in 0/0 games" in c.text for c in result.content)


@pytest.mark.parametrize("line", [-1, -0.1, "-3", "inf", "Infinity", "NaN", "abc", 1000.5, 1.7e308])
async def test_a_negative_or_non_finite_line_is_refused_naming_line(call, transport, line):
    result = await call("query_game_logs", {**PLAYER, "line": line})
    assert result.is_error
    assert "line" in text_of(result)
    assert transport.requests == []


async def test_the_input_schema_describes_line_as_a_non_negative_number(server_for, transport):
    tool = {t.name: t for t in await server_for(transport).list_tools()}["query_game_logs"]
    prop = tool.input_schema["properties"]["line"]
    assert prop["anyOf"][0] == {"maximum": 1000, "minimum": 0, "type": "number"}
    assert "season average rounded to 1 decimal" in prop["description"]
    assert "`line`" in tool.description


@pytest.mark.parametrize("line", [float("inf"), float("nan"), -0.5, 1000.5, 1.7e308])
async def test_run_refuses_a_non_finite_or_negative_line_before_any_request(transport, line):
    from fixture_api import TODAY, make_api

    result = await game_logs.run(
        make_api(transport),
        player="Cade Cunningham",
        vs=None,
        last_n=None,
        season=None,
        date=None,
        market="PTS",
        send_date_to=False,
        today=lambda: TODAY,
        line=line,
        players=make_api(transport).players,
    )
    assert result.error and result.data == {"error": "line"}
    assert "line must be a finite number from 0 to 1000" in result.lines[0]
    assert transport.requests == []


async def test_a_line_of_zero_is_a_user_line_not_an_omitted_one(call):
    data = (await call("query_game_logs", {**PLAYER, "line": 0})).structured_content
    assert (data["line"]["source"], data["line"]["value"]) == ("user", 0.0)
    assert data["display"]["over_line"] == "11/11"  # every game has PTS > 0


async def test_the_largest_allowed_line_is_accepted(call):
    data = (await call("query_game_logs", {**PLAYER, "line": 1000})).structured_content
    assert (data["line"]["value"], data["display"]["over_line"]) == (1000.0, "0/11")


@pytest.mark.parametrize("arguments", [{"line": 27.5}, {}], ids=["user-line", "season-average"])
async def test_zero_games_keep_text_and_structure_in_parity(call, arguments):
    result = await call("query_game_logs", {**PLAYER, **arguments}, via=logs_with(games=0))
    disp = result.structured_content["display"]
    assert disp["per36"] == {} and disp["others"] == {} and disp["raw_change_pct"] is None
    assert (disp["over_line"], disp["over_line_last5"], disp["over_line_last10"]) == ("0/0",) * 3
    text = all_text_of(result)
    assert missing_from_text(result.structured_content, text) == []


# crf04/statsplus-mcp#67: a date in a season the backend has not published must not ask for it.
def _season_games(season: str) -> dict:
    """The backend's game logs for one season: games that differ in date, opponent and points."""

    base = load("game-logs-cade-cunningham.json")
    row = base["game_logs"][0]
    games = {
        "2025-26": [("2026-04-10", "DET @ MIA", 28), ("2026-04-12", "DET @ UTA", 33)],
        "2026-27": [("2026-10-22", "DET vs. ORL", 19), ("2026-10-24", "DET @ NYK", 41)],
    }[season]
    rows = [{**row, "GAME_DATE": d, "MATCHUP": m, "PTS": pts} for d, m, pts in games]
    return {**base, "game_logs": rows}


def _publishing(season: str, *, freshness: str = "fresh") -> FixtureTransport:
    """A backend that serves `season`'s games and names it, with that `freshness`, in its provenance."""

    read = {"stream_key": "player_game_logs", "season": season, "freshness": freshness}
    body = {**_season_games(season), "provenance": {"generation": [read], "sources": {}}}
    return FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})


OCTOBER_18 = date(2026, 10, 18)


async def _asked(call, published: str, **arguments):
    transport = _publishing(published)
    result = await call(
        "query_game_logs", {**PLAYER, "date": "2026-10-25", **arguments}, via=transport, today=OCTOBER_18
    )
    return sent(transport), result


async def test_a_date_in_an_unpublished_season_asks_for_none_and_labels_the_one_served(call):
    params, result = await _asked(call, "2025-26")
    assert params == [("player_name", "Cade Cunningham"), ("line_date", "2026-10-25")]
    assert result.structured_content["applied"]["season"] == "2025-26"
    assert "game logs, 2025-26," in text_of(result)
    assert [(g["date"], g["opp"], g["PTS"]) for g in result.structured_content["games"]] == [
        ("2026-04-10", "MIA", 28),
        ("2026-04-12", "UTA", 33),
    ]


async def test_a_date_in_a_published_season_is_labelled_with_it(call):
    params, result = await _asked(call, "2026-27")
    assert params == [("player_name", "Cade Cunningham"), ("line_date", "2026-10-25")]
    assert result.structured_content["applied"]["season"] == "2026-27"
    assert [(g["date"], g["opp"], g["PTS"]) for g in result.structured_content["games"]] == [
        ("2026-10-22", "ORL", 19),
        ("2026-10-24", "NYK", 41),
    ]


async def test_an_explicit_season_still_passes_through_before_the_cutover(call):
    params, _ = await _asked(call, "2025-26", season="2024-25")
    assert params == [
        ("player_name", "Cade Cunningham"),
        ("season_filter", "2024-25"),
        ("line_date", "2026-10-25"),
    ]


async def test_a_date_in_an_earlier_season_asks_for_its_own(call):
    transport = _publishing("2026-27")
    await call("query_game_logs", {**PLAYER, "date": "2026-04-10"}, via=transport, today=OCTOBER_18)
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("season_filter", "2025-26"),
        ("line_date", "2026-04-10"),
    ]


async def test_an_unavailable_read_does_not_name_the_season(call):
    """A pinned 2026-27 read refused as window_not_ready still names the 2025-26 pointer; it served nothing."""

    transport = _publishing("2025-26", freshness="unavailable")
    result = await call("query_game_logs", {**PLAYER, "date": "2026-10-25"}, via=transport, today=OCTOBER_18)
    assert result.structured_content["applied"]["season"] == "current season"
    assert "game logs, current season," in text_of(result)


# --- two-point attempts and makes -------------------------------------------------


async def test_two_point_attempts_are_a_chartable_market(call):
    result = await call("query_game_logs", {**PLAYER, "market": "FG2A"})
    data, text = result.structured_content, text_of(result)
    assert data["markets"][0] == "FG2A"
    assert [g["FG2A"] for g in data["games"]] == [14, 14, 14, 14, 12, 14, 16, 13, 14, 14, 15]
    assert data["season_averages"]["FG2A"] == 14.0
    assert (data["line"]["source"], data["line"]["value"]) == ("season_average", 14.0)
    assert data["display"]["over_line"] == "2/11"
    assert missing_from_text(data, text) == []


async def test_two_point_ranges_map_to_self_filters(call, transport):
    stats = [{"stat": "FG2A", "min": 14}, {"stat": "FG2M", "max": 8}]
    await call("query_game_logs", {**PLAYER, "stats": stats})
    assert sent(transport) == [
        ("player_name", "Cade Cunningham"),
        ("self_filters[FG2A]", "14,999"),
        ("self_filters[FG2M]", "0,8"),
    ]
