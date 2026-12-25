"""save_target and save_filter_set: the connector's only writes (crf04/statsplus-mcp#118, crf04/statsplus#255)."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from statsplus_mcp.web_app import canonical_query_string

pytestmark = pytest.mark.anyio

CORNER_3 = {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
SAVES = {"save_target", "save_filter_set", "publish_report"}

TARGET_ARGUMENTS = {
    "opponent": "Thunder",
    "qualifiers": [CORNER_3],
    "defender": {"name": "Chet Holmgren", "comparator": "under", "minutes": 20},
    "from_date": "2026-01-01",
    "to_date": "2026-03-31",
    "player_minutes": 10,
    "columns": ["PTS", "3PA"],
    "graded_by": "3PA",
    "season": "2025-26",
    "note": "Watch the corner.",
}
# What the backend must receive for TARGET_ARGUMENTS: the opponent's tricode, the defender's id, each
# column beside its /36 twin, the season and the note.
TARGET_BODY = {
    "opponent": "OKC",
    "qualifiers": [CORNER_3],
    "conditions": {
        "from": "2026-01-01",
        "to": "2026-03-31",
        "player_minutes": 10,
        "defender": {"player_id": 1631096, "comparator": "under", "minutes": 20},
    },
    "stat_preferences": {"columns": ["PTS", "PTS/36", "3PA", "3PA/36"], "graded_by": "3PA"},
    "season": "2025-26",
    "note": "Watch the corner.",
}
SAVED_TARGET = {
    "success": True,
    "target": {
        "id": 41,
        "opponent": "OKC",
        "title": "OKC vs Corner 3 ≥ 40%",
        "note": "Watch the corner.",
        "conditions": TARGET_BODY["conditions"],
        "stat_preferences": TARGET_BODY["stat_preferences"],
        "qualifiers": [CORNER_3],
        "created_at": "2026-10-19T12:00:00Z",
        "updated_at": "2026-10-19T12:00:00Z",
    },
}

SET_ARGUMENTS = {
    "name": "Cade vs bigs",
    "player": "Cade Cunningham",
    "season": "2025-26",
    "last_n": 10,
    "from_date": "2026-01-01",
    "to_date": "2026-03-31",
    "vs": [
        {"filter": "Traditional: Rebounds allowed", "ranks": [23, 30]},
        {"filter": "Traditional: Points allowed", "ranks": [19, 26]},
    ],
    "minutes": [20, 40],
    "location": "home",
    "opponent": "okc",
    "stats": [{"stat": "PTS", "min": 20, "max": 60}, {"stat": "3PM", "min": 3}],
    "with": ["Jalen Duren"],
    "without": ["Lonzo Ball", "Ron Holland II"],
}
# What the web app's own encoder (statsplus-frontend src/filterUtils.js `filterSetToSearchParams`, with
# `date_to` right after `date_filter` as crf04/statsplus-frontend#265 adds it) writes for the Filter Set
# SET_ARGUMENTS describes. Produced by running that encoder on this Filter Set, not by this server's code.
SET_QUERY = (
    "player_name=Cade+Cunningham&season_filter=2025-26&minutes_filter=20%2C40&date_filter=2026-01-01"
    "&date_to=2026-03-31&location_filter=Home&game_filter=10&opponent_tricode=OKC"
    "&players_on%5B%5D=Jalen+Duren&players_off%5B%5D=Lonzo+Ball&players_off%5B%5D=Ron+Holland+II"
    "&teams_against%5B%5D=OPP_REB&teams_against%5B%5D=OPP_PTS&rank_filter%5B%5D=1%2C8"
    "&rank_filter%5B%5D=5%2C12&self_filters%5BFG3M%5D=3%2C999&self_filters%5BPTS%5D=20%2C60"
)


def text_of(result) -> str:
    return result.content[0].text


def creates(transport: FixtureTransport, path: str) -> list[dict]:
    return [json.loads(r.content) for r in transport.requests if r.method == "POST" and r.url.path == path]


def saving(path: str, status: int, body: dict) -> FixtureTransport:
    return FixtureTransport({path: lambda request: httpx.Response(status, json=body)})


def refusal(status: int, code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def saved_response():
    return lambda request: httpx.Response(201, json=saved_set())


def saved_set(name: str = "Cade vs bigs") -> dict:
    return {"success": True, "saved_filter_set": {"id": 9, "name": name, "query_string": SET_QUERY}}


# --- annotations ---------------------------------------------------------------


# The watchlist (crf04/statsplus#558): two idempotent edits of the caller's own list, a removal deleting an
# entry, and get_changes, which records the last check on every call, so it writes and is not idempotent.
# update_target and delete_target (crf04/statsplus#600): one saved Target overwritten or deleted per call.
EDITS = {"update_target", "delete_target"}
WATCHLIST_HINTS = {
    "watch_players": (False, False, True),
    "unwatch_players": (False, True, True),
    "get_changes": (False, False, False),
}


async def test_only_the_creates_the_target_edits_and_the_watchlist_edits_can_write(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    assert {name for name, t in tools.items() if t.annotations.read_only_hint is False} == SAVES | EDITS | {
        "watch_players",
        "unwatch_players",
        "get_changes",
    }
    for name, tool in tools.items():
        hints = tool.annotations
        if name in EDITS:
            assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == (
                False,
                True,
                True,
            )
        elif name in WATCHLIST_HINTS:
            assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == WATCHLIST_HINTS[
                name
            ]
        elif name in SAVES:
            assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == (
                False,
                False,
                False,
            )
            assert hints.open_world_hint is True
        else:
            assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == (
                True,
                False,
                True,
            )


async def test_save_filter_set_takes_no_market_line_or_slate_date(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    properties = tools["save_filter_set"].input_schema["properties"]
    assert set(properties) == {
        "name",
        "player",
        "season",
        "last_n",
        "from_date",
        "to_date",
        "vs",
        "minutes",
        "location",
        "opponent",
        "stats",
        "with",
        "without",
    }
    assert set(tools["save_filter_set"].input_schema["required"]) == {"name", "player"}
    assert set(tools["save_target"].input_schema["properties"]) == {
        "opponent",
        "qualifiers",
        "defender",
        "from_date",
        "to_date",
        "player_minutes",
        "columns",
        "graded_by",
        "season",
        "note",
    }


# --- save_target -----------------------------------------------------------------


async def test_save_target_posts_the_draft_the_backtest_would_send_with_its_note(call, transport):
    via = saving("/user/targets", 201, SAVED_TARGET)

    result = await call("save_target", TARGET_ARGUMENTS, via=via)

    assert not result.is_error
    assert [(r.method, r.url.path) for r in via.requests] == [
        ("GET", "/api/teams/OKC/season-minutes"),
        ("POST", "/api/user/targets"),
    ]
    assert creates(via, "/api/user/targets") == [TARGET_BODY]
    assert text_of(result).splitlines() == [
        "Saved the Target 'OKC vs Corner 3 ≥ 40%' (opponent OKC; Qualifiers: Shot zones Corner 3 ≥ 40%; "
        "Conditions: OKC games from 2026-01-01 to 2026-03-31; OKC games where Chet Holmgren played under 20 "
        "minutes; only appearances of more than 10 minutes).",
        "Stat columns: PTS, PTS/36, 3PA, 3PA/36; graded by 3PA.",
        "Note: Watch the corner.",
        "Open it in the web app: https://courtai.app/targets/41",
    ]
    assert result.structured_content["url"] == "https://courtai.app/targets/41"
    assert result.structured_content["saved"] is True


async def test_save_target_sends_only_what_was_given(call, transport):
    via = saving("/user/targets", 201, {**SAVED_TARGET, "target": {**SAVED_TARGET["target"], "note": None}})

    await call("save_target", {"opponent": "OKC", "qualifiers": [CORNER_3]}, via=via)

    assert creates(via, "/api/user/targets") == [{"opponent": "OKC", "qualifiers": [CORNER_3]}]


async def test_save_target_takes_two_pointers_made_as_a_stat_column(call, transport):
    via = saving("/user/targets", 201, SAVED_TARGET)

    result = await call(
        "save_target", {"opponent": "OKC", "qualifiers": [CORNER_3], "columns": ["FG2M"]}, via=via
    )

    assert not result.is_error
    assert creates(via, "/api/user/targets") == [
        {
            "opponent": "OKC",
            "qualifiers": [CORNER_3],
            "stat_preferences": {"columns": ["FG2M"], "graded_by": "FG2M"},
        }
    ]


async def test_save_target_and_the_backtest_build_the_same_draft(call, transport):
    arguments = {key: value for key, value in TARGET_ARGUMENTS.items() if key != "note"}
    save_via = saving("/user/targets", 201, SAVED_TARGET)
    backtest_via = FixtureTransport()

    await call("save_target", arguments, via=save_via)
    await call("backtest_draft_target", arguments, via=backtest_via)

    assert (
        creates(save_via, "/api/user/targets")
        == backtest_via.preview_bodies()
        == [{key: value for key, value in TARGET_BODY.items() if key != "note"}]
    )


@pytest.mark.parametrize(
    ("status", "code", "message", "sentence"),
    [
        (
            409,
            "operation_conflict",
            "A target for that opponent already has those qualifiers.",
            "You already have a Target for OKC with these Qualifiers; nothing new was saved.",
        ),
        (
            409,
            "operation_conflict",
            "An account may hold at most 50 targets.",
            "Your account holds the maximum 50 Targets; delete one in the web app to save another.",
        ),
        (
            400,
            "invalid_input",
            "season must be one of the supported seasons.",
            "season must be one of the supported seasons.",
        ),
    ],
)
async def test_save_target_reports_a_refusal_as_data_and_saves_nothing(
    call, transport, status, code, message, sentence
):
    via = saving("/user/targets", status, refusal(status, code, message))

    result = await call("save_target", {"opponent": "OKC", "qualifiers": [CORNER_3]}, via=via)

    assert not result.is_error
    assert text_of(result) == sentence
    assert result.structured_content["saved"] is False
    assert result.structured_content["limits"] == [sentence]


async def test_save_target_refuses_a_note_over_280_characters_before_any_request(call, transport):
    result = await call("save_target", {**TARGET_ARGUMENTS, "note": "x" * 281})

    assert result.is_error
    assert transport.requests == []


async def test_an_account_gate_answer_stays_a_tool_error(call, transport):
    via = saving("/user/targets", 403, refusal(403, "waitlisted", "You are on the waitlist."))

    result = await call("save_target", {"opponent": "OKC", "qualifiers": [CORNER_3]}, via=via)

    assert result.is_error
    assert "waitlist" in text_of(result)


# --- save_filter_set ----------------------------------------------------------------


async def test_save_filter_set_posts_the_query_string_the_web_app_writes(call, transport):
    via = saving("/user/saved-filter-sets", 201, saved_set())

    result = await call("save_filter_set", SET_ARGUMENTS, via=via)

    assert not result.is_error
    assert creates(via, "/api/user/saved-filter-sets") == [
        {"name": "Cade vs bigs", "query_string": SET_QUERY}
    ]
    # The check that resolved the player asked for the same filters, and never for a line or a Slate cutoff.
    asked = dict(via.game_log_params()[0])
    assert "line_date" not in asked and "date_to" in asked
    assert text_of(result).splitlines() == [
        'Saved the Filter Set "Cade vs bigs": Cade Cunningham\'s game logs; season 2025-26; '
        "ranked 23–30 of 30 in allowing Rebounds allowed (the 8 that allow the most); "
        "ranked 19–26 of 30 in allowing Points allowed (between the ends); "
        "played 20-40 minutes (inclusive); home games only; against OKC; with Jalen Duren; "
        "without Lonzo Ball; without Ron Holland II; PTS 20 to 60 (inclusive); 3PM 3 or more; "
        "from 2026-01-01 (inclusive); through 2026-03-31 (inclusive); last 10 games.",
        f"Open in the Log Workspace: https://courtai.app/?{SET_QUERY}",
        "Limit: A Saved Filter Set holds filters only: not the charted market, a line, a line date or a Slate "
        "date. Open the link in the Log Workspace; there is no link for one set.",
    ]


async def test_save_filter_set_never_sends_the_slate_cutoff_even_when_it_is_enabled(call, transport):
    via = saving("/user/saved-filter-sets", 201, saved_set("Plain"))

    await call("save_filter_set", {"name": "Plain", "player": "Cade Cunningham"}, via=via, send_date_to=True)

    assert creates(via, "/api/user/saved-filter-sets") == [
        {"name": "Plain", "query_string": "player_name=Cade+Cunningham"}
    ]


async def test_save_filter_set_saves_a_play_type_as_its_points_filter(call, transport):
    query = (
        "player_name=Cade+Cunningham&teams_against%5B%5D=sheet%3Aplay_types%3ATransition%3APTS"
        "&rank_filter%5B%5D=1%2C8"
    )
    via = saving(
        "/user/saved-filter-sets",
        201,
        {"success": True, "saved_filter_set": {"id": 9, "name": "Transition", "query_string": query}},
    )
    arguments = {
        "name": "Transition",
        "player": "Cade Cunningham",
        "vs": [{"filter": "Play type: Transition", "ranks": [23, 30]}],
    }

    await call("save_filter_set", arguments, via=via)

    assert creates(via, "/api/user/saved-filter-sets") == [{"name": "Transition", "query_string": query}]


@pytest.mark.parametrize(
    ("status", "code", "message", "sentence"),
    [
        (
            409,
            "operation_conflict",
            "A saved filter set with that name already exists.",
            'A Saved Filter Set named "Cade vs bigs" already exists; pick another name.',
        ),
        (
            409,
            "operation_conflict",
            "An account may hold at most 100 saved filter sets.",
            "Your account holds the maximum 100 Saved Filter Sets.",
        ),
        (
            400,
            "invalid_input",
            "query_string must be at most 2048 characters.",
            "query_string must be at most 2048 characters.",
        ),
    ],
)
async def test_save_filter_set_reports_a_refusal_as_data_and_saves_nothing(
    call, transport, status, code, message, sentence
):
    via = saving("/user/saved-filter-sets", status, refusal(status, code, message))

    result = await call("save_filter_set", SET_ARGUMENTS, via=via)

    assert not result.is_error
    assert text_of(result) == sentence
    assert result.structured_content["saved"] is False
    assert result.structured_content["limits"] == [sentence]


async def test_an_ambiguous_player_asks_which_one_and_saves_nothing(call, transport):
    via = saving("/user/saved-filter-sets", 201, saved_set())

    result = await call("save_filter_set", {"name": "Who", "player": "Jalen"}, via=via)

    assert "needs_choice" in result.structured_content
    assert creates(via, "/api/user/saved-filter-sets") == []


async def test_a_name_the_backend_only_matched_closely_is_saved_as_typed_and_says_so(call, transport):
    via = saving("/user/saved-filter-sets", 201, saved_set("Typo"))

    result = await call("save_filter_set", {"name": "Typo", "player": "Cade Cunninham"}, via=via)

    assert not result.is_error
    # The backend resolved the typed name for the read, and resolves it the same way when it is replayed.
    assert creates(via, "/api/user/saved-filter-sets") == [
        {"name": "Typo", "query_string": "player_name=Cade+Cunninham"}
    ]
    assert text_of(result).splitlines()[2:] == [
        "Limit: CourtAI matched this name itself; these logs may be for the closest catalog name. "
        '"Cade Cunninham" is not a name in the CourtAI player list.',
        "Limit: A Saved Filter Set holds filters only: not the charted market, a line, a line date or a Slate "
        "date. Open the link in the Log Workspace; there is no link for one set.",
        "Did you mean: Cade Cunningham?",
    ]
    assert result.structured_content["suggestions"] == ["Cade Cunningham"]


async def test_a_player_missing_from_the_current_player_list_still_saves(call, transport):
    # /players lists only the current season's Diet players; the backend still resolves the name.
    only_duren = lambda request: httpx.Response(200, json=["Jalen Duren"])  # noqa: E731
    via = FixtureTransport({"/players": only_duren, "/user/saved-filter-sets": saved_response()})

    read = await call("query_game_logs", {"player": "Cade Cunningham", "season": "2025-26"}, via=via)
    result = await call(
        "save_filter_set", {"name": "Old", "player": "Cade Cunningham", "season": "2025-26"}, via=via
    )

    assert len(read.structured_content["games"]) == 11
    assert not result.is_error
    assert result.structured_content["saved"] is True
    assert creates(via, "/api/user/saved-filter-sets") == [
        {"name": "Old", "query_string": "player_name=Cade+Cunningham&season_filter=2025-26"}
    ]


async def test_a_valid_player_with_no_games_that_season_saves_what_the_read_answers(call, transport):
    # The backend answers a valid player with no games with a null player_id and no rows.
    empty = {**load("game-logs-cade-cunningham.json"), "player_id": None, "game_logs": [], "averages": []}
    via = FixtureTransport(
        {
            "/games/game_logs": lambda request: httpx.Response(200, json=empty),
            "/user/saved-filter-sets": saved_response(),
        }
    )
    arguments = {"player": "Cade Cunningham", "season": "2024-25"}

    read = await call("query_game_logs", arguments, via=via)
    result = await call("save_filter_set", {"name": "Rookie year", **arguments}, via=via)

    assert "No games match." in text_of(read)
    assert result.structured_content["saved"] is True
    assert creates(via, "/api/user/saved-filter-sets") == [
        {"name": "Rookie year", "query_string": "player_name=Cade+Cunningham&season_filter=2024-25"}
    ]


async def test_a_close_teammate_name_carries_the_reads_disclosure_and_suggestion(call, transport):
    arguments = {"player": "Cade Cunningham", "with": ["Jalen Durn"], "without": ["Lonzo Bal"]}
    via = saving("/user/saved-filter-sets", 201, saved_set("Close"))

    read = await call("query_game_logs", arguments)
    result = await call("save_filter_set", {"name": "Close", **arguments}, via=via)

    read_lines = {line for line in text_of(read).splitlines() if line.startswith("Teammate filter")}
    saved_lines = [line for line in text_of(result).splitlines() if line.startswith("Teammate filter")]
    assert len(saved_lines) == 2 and set(saved_lines) == read_lines
    assert saved_lines[0] == (
        'Teammate filter: with the closest match to "Jalen Durn". CourtAI matched this name itself; these logs '
        'may be for the closest catalog name, not necessarily "Jalen Durn"; do not present it as that player. '
        "Close names in the CourtAI player list: Jalen Duren, Jaylen Brown, Jalen Brunson."
    )
    assert 'with the closest match to "Jalen Durn"; without the closest match' in text_of(result)
    assert result.structured_content["teammates"][0]["suggestions"] == [
        "Jalen Duren",
        "Jaylen Brown",
        "Jalen Brunson",
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_ranges_across_the_3pm_and_fg3m_spellings_are_one_stat_and_intersect(call, transport):
    stats = [{"stat": "3PM", "min": 2}, {"stat": "FG3M", "max": 5}]
    via = saving("/user/saved-filter-sets", 201, saved_set("Threes"))

    result = await call(
        "save_filter_set", {"name": "Threes", "player": "Cade Cunningham", "stats": stats}, via=via
    )

    assert creates(via, "/api/user/saved-filter-sets") == [
        {"name": "Threes", "query_string": "player_name=Cade+Cunningham&self_filters%5BFG3M%5D=2%2C5"}
    ]
    assert "3PM 2 to 5 (inclusive)" in text_of(result)


async def test_repeated_ranges_on_one_stat_are_saved_as_their_intersection(call, transport):
    stats = [{"stat": "PTS", "min": 20}, {"stat": "PTS", "max": 35}, {"stat": "3PM", "min": 2}]
    arguments = {"name": "Mid scorer", "player": "Cade Cunningham", "stats": stats}
    via = saving("/user/saved-filter-sets", 201, saved_set("Mid scorer"))

    result = await call("save_filter_set", arguments, via=via)
    read = FixtureTransport()
    await call("query_game_logs", {"player": "Cade Cunningham", "stats": stats}, via=read)

    assert creates(via, "/api/user/saved-filter-sets") == [
        {
            "name": "Mid scorer",
            "query_string": "player_name=Cade+Cunningham"
            "&self_filters%5BFG3M%5D=2%2C999&self_filters%5BPTS%5D=20%2C35",
        }
    ]
    assert "PTS 20 to 35 (inclusive); 3PM 2 or more" in text_of(result)
    # The read sends both PTS ranges, which the backend applies together: the same 20 to 35.
    assert sorted(v for k, v in read.game_log_params()[0] if k == "self_filters[PTS]") == ["0,35", "20,999"]


async def test_ranges_on_one_stat_that_cannot_overlap_are_not_saved(call, transport):
    stats = [{"stat": "PTS", "min": 30}, {"stat": "PTS", "max": 20}]
    via = saving("/user/saved-filter-sets", 201, saved_set())

    result = await call(
        "save_filter_set", {"name": "None", "player": "Cade Cunningham", "stats": stats}, via=via
    )

    assert (
        text_of(result)
        == "No game can satisfy PTS 30 or more and PTS 20 or fewer together, so nothing was saved."
    )
    assert via.requests == []


async def test_the_saves_state_in_text_every_value_they_return(call, transport):
    target = await call("save_target", TARGET_ARGUMENTS, via=saving("/user/targets", 201, SAVED_TARGET))
    filter_set = await call(
        "save_filter_set", SET_ARGUMENTS, via=saving("/user/saved-filter-sets", 201, saved_set())
    )
    typo = await call(
        "save_filter_set",
        {"name": "Typo", "player": "Cade Cunninham"},
        via=saving("/user/saved-filter-sets", 201, saved_set("Typo")),
    )
    refused = await call(
        "save_target",
        {"opponent": "OKC", "qualifiers": [CORNER_3]},
        via=saving(
            "/user/targets",
            409,
            refusal(409, "operation_conflict", "An account may hold at most 50 targets."),
        ),
    )

    for result in (target, filter_set, typo, refused):
        assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_call_log_records_the_note_length_never_the_note(call, transport, capsys):
    await call("save_target", TARGET_ARGUMENTS, via=saving("/user/targets", 201, SAVED_TARGET))

    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(logged) == 1
    assert logged[0]["tool"] == "save_target"
    assert logged[0]["arguments"]["note_chars"] == 17
    assert "note" not in logged[0]["arguments"]
    assert "Watch the corner" not in json.dumps(logged[0])


async def test_an_empty_or_overlong_name_is_refused_before_any_request(call, transport):
    for name in ("", "x" * 101):
        result = await call("save_filter_set", {"name": name, "player": "Cade Cunningham"})
        assert result.is_error
    assert transport.requests == []


def test_the_query_string_is_written_in_the_web_apps_order_and_encoding():
    shuffled = [
        ("self_filters[PTS]", "20,60"),
        ("rank_filter[]", "1,8"),
        ("teams_against[]", "OPP_REB"),
        ("players_off[]", "B"),
        ("players_on[]", "A~b*c'(d)!"),
        ("game_filter", "10"),
        ("date_to", "2026-03-31"),
        ("date_filter", "2026-01-01"),
        ("season_filter", "2025-26"),
        ("line_date", "2026-04-10"),
        ("player_name", "Nikola Jokić"),
    ]

    # `line_date` is not in the web app's vocabulary, so it is dropped; `~` is %7E and `*` stays.
    assert canonical_query_string(shuffled) == (
        "player_name=Nikola+Joki%C4%87&season_filter=2025-26&date_filter=2026-01-01&date_to=2026-03-31"
        "&game_filter=10&players_on%5B%5D=A%7Eb*c%27%28d%29%21&players_off%5B%5D=B"
        "&teams_against%5B%5D=OPP_REB&rank_filter%5B%5D=1%2C8&self_filters%5BPTS%5D=20%2C60"
    )


# --- Position and season-average Qualifiers (crf04/statsplus#351) -----------------------------------

POSITION = {"base": "position", "groups": ["Big", "Wing"]}
AVERAGE = {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": 0.3}


async def test_save_target_posts_a_position_and_an_average_qualifier_and_reads_the_saved_target_back(
    call, transport
):
    saved = {
        "success": True,
        "target": {
            **SAVED_TARGET["target"],
            "title": "Wing/Big · 3PA avg ≥ 0.3 vs OKC",
            "note": None,
            "conditions": {"from": None, "to": None, "player_minutes": None},
            "stat_preferences": None,
            "qualifiers": [POSITION, AVERAGE],
        },
    }
    via = saving("/user/targets", 201, saved)

    result = await call("save_target", {"opponent": "Thunder", "qualifiers": [POSITION, AVERAGE]}, via=via)

    assert not result.is_error
    assert creates(via, "/api/user/targets") == [{"opponent": "OKC", "qualifiers": [POSITION, AVERAGE]}]
    assert text_of(result).splitlines() == [
        "Saved the Target 'Wing/Big · 3PA avg ≥ 0.3 vs OKC' (opponent OKC; Qualifiers: Position Wing/Big; "
        "Season average 3PA ≥ 0.3; Conditions: none).",
        "Open it in the web app: https://courtai.app/targets/41",
    ]
    assert result.structured_content["target"]["qualifiers"] == [
        {"base": "Position", "slice": "Position", "rule": "Wing/Big"},
        {"base": "Season average", "slice": "3PA", "rule": "≥ 0.3"},
    ]
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_save_target_refuses_two_position_qualifiers_before_any_request(call, transport):
    qualifiers = [POSITION, {"base": "position", "groups": ["Guard"]}]

    result = await call("save_target", {"opponent": "OKC", "qualifiers": qualifiers})

    assert result.is_error
    assert text_of(result) == "A Target holds at most one Position Qualifier; name every group in it."
    assert transport.requests == []


@pytest.mark.parametrize(
    "qualifier",
    [
        {"base": "position", "groups": []},
        {"base": "position", "groups": ["Forward"]},
        {"base": "season_average", "stat": "3PA", "comparator": "at_or_above", "threshold": -1},
        {"base": "season_average", "stat": "Misc", "comparator": "at_or_above", "threshold": 1},
    ],
)
async def test_save_target_refuses_a_bad_new_qualifier_by_schema_and_saves_nothing(
    call, transport, qualifier
):
    result = await call("save_target", {"opponent": "OKC", "qualifiers": [qualifier]})

    assert result.is_error
    assert transport.requests == []


async def test_save_target_says_a_duplicate_position_target_was_not_saved(call, transport):
    message = "A target for that opponent already has those qualifiers."
    via = saving("/user/targets", 409, refusal(409, "operation_conflict", message))

    result = await call("save_target", {"opponent": "OKC", "qualifiers": [POSITION]}, via=via)

    assert (
        text_of(result) == "You already have a Target for OKC with these Qualifiers; nothing new was saved."
    )
    assert result.structured_content["saved"] is False


@pytest.mark.parametrize("threshold", [0, 0.004])
async def test_save_target_posts_a_zero_or_small_average_threshold_and_shows_it_as_typed(
    call, transport, threshold
):
    average = {**AVERAGE, "threshold": threshold}
    saved = {"success": True, "target": {**SAVED_TARGET["target"], "qualifiers": [average], "note": None}}
    saved["target"]["conditions"] = {"from": None, "to": None, "player_minutes": None}
    saved["target"]["stat_preferences"] = None
    via = saving("/user/targets", 201, saved)

    result = await call("save_target", {"opponent": "OKC", "qualifiers": [average]}, via=via)

    assert not result.is_error
    assert creates(via, "/api/user/targets") == [{"opponent": "OKC", "qualifiers": [average]}]
    assert f"Season average 3PA ≥ {threshold}; Conditions: none)." in text_of(result)


async def test_save_target_refuses_a_null_average_threshold_at_the_threshold_and_sends_nothing(
    call, transport
):
    average = {**AVERAGE, "threshold": None}

    result = await call("save_target", {"opponent": "OKC", "qualifiers": [average]})

    assert result.is_error
    assert "qualifiers.0.season_average.threshold" in text_of(result)
    assert transport.requests == []
