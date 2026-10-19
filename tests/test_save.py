"""save_target and save_filter_set: the connector's only writes (crf04/statsplus-mcp#118, crf04/statsplus#255)."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport
from statsplus_mcp.tools.save import canonical_query_string

pytestmark = pytest.mark.anyio

CORNER_3 = {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
SAVES = {"save_target", "save_filter_set"}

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


def saved_set(name: str = "Cade vs bigs") -> dict:
    return {"success": True, "saved_filter_set": {"id": 9, "name": name, "query_string": SET_QUERY}}


# --- annotations ---------------------------------------------------------------


async def test_only_the_two_saves_can_write_and_neither_edits_or_deletes(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    assert {name for name, t in tools.items() if t.annotations.read_only_hint is False} == SAVES
    for name, tool in tools.items():
        hints = tool.annotations
        if name in SAVES:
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


async def test_a_name_that_is_only_close_to_a_player_is_not_saved(call, transport):
    via = saving("/user/saved-filter-sets", 201, saved_set())

    result = await call("save_filter_set", {"name": "Typo", "player": "Cade Cunninham"}, via=via)

    assert not result.is_error
    assert result.structured_content["saved"] is False
    assert text_of(result) == (
        "A Saved Filter Set needs exact CourtAI names, and these are not names in the CourtAI player list: "
        "'Cade Cunninham'; nothing was saved."
    )
    assert creates(via, "/api/user/saved-filter-sets") == []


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
