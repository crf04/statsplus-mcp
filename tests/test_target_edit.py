"""update_target and delete_target: edit or delete one saved Target, read first and matched by title
(crf04/statsplus#600, crf04/statsplus-mcp#346); and each Target's link in get_targets."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load
from parity import missing_from_text

pytestmark = pytest.mark.anyio

CHA = "CHA vs P&R ball handler ≥ 30%"
MIA = "MIA vs Transition ≥ 20%"
CHA_DEFENDER = {"player_id": 1628970, "comparator": "at_least", "minutes": 25}
CHA_CONDITIONS = {"defender": CHA_DEFENDER, "from": "2026-01-01", "to": None, "player_minutes": 10}
CHA_CONDITION_WORDS = (
    "CHA games from 2026-01-01; CHA games where Miles Bridges played at least 25 minutes; "
    "only appearances of more than 10 minutes"
)
TRANSITION_25 = {
    "base": "play_types",
    "slice_key": "Transition",
    "comparator": "at_or_above",
    "threshold": 0.25,
}
BACKTEST_LINE = (
    "The Qualifiers or Conditions changed, so earlier Backtest results, and any numbers in the note, "
    "describe the old rule; get_targets gives the new Backtest."
)


def text_of(result) -> str:
    return result.content[0].text


def sent(transport: FixtureTransport) -> list[tuple[str, str]]:
    return [(r.method, r.url.path) for r in transport.requests]


def patches(transport: FixtureTransport) -> list[dict]:
    return [json.loads(r.content) for r in transport.requests if r.method == "PATCH"]


def writes(transport: FixtureTransport) -> list[tuple[str, str]]:
    return [(r.method, r.url.path) for r in transport.requests if r.method in ("PATCH", "DELETE", "POST")]


def refusing(status: int, code: str, message: str) -> FixtureTransport:
    """The backend refusing every PATCH with its documented error shape."""

    def respond(request: httpx.Request) -> httpx.Response | None:
        if request.method != "PATCH":
            return None
        return httpx.Response(status, json={"error": {"code": code, "message": message}})

    return FixtureTransport({"/user/targets/7": respond, "/user/targets/8": respond})


# --- AC1: get_targets gives each Target's link -------------------------------------------


async def test_get_targets_gives_each_targets_link_in_text_and_structured_data(call):
    result = await call("get_targets", {"date": "2026-04-10"})

    targets = result.structured_content["targets"]
    assert [(t["title"], t["url"]) for t in targets] == [
        (CHA, "https://courtai.app/targets/7"),
        (MIA, "https://courtai.app/targets/8"),
    ]
    lines = text_of(result).splitlines()
    assert [line.split(":")[0] for line in lines if line.startswith("Target '")] == [
        f"Target '{CHA}' (https",
        f"Target '{MIA}' (https",
    ]
    assert any(
        line.startswith(f"Target '{CHA}' (https://courtai.app/targets/7; opponent CHA;") for line in lines
    )
    assert any(
        line.startswith(f"Target '{MIA}' (https://courtai.app/targets/8; opponent MIA;") for line in lines
    )


# --- AC2, AC3: update_target changes only what was named -----------------------------------


async def test_update_note_sends_only_the_note_and_shows_before_and_after(call, transport):
    result = await call("update_target", {"target_id": 7, "title": CHA, "note": "Rim, not threes"})

    assert not result.is_error
    assert sent(transport) == [("GET", "/api/user/targets"), ("PATCH", "/api/user/targets/7")]
    assert patches(transport) == [{"note": "Rim, not threes"}]
    assert text_of(result).splitlines() == [
        f"Updated the Target '{CHA}': https://courtai.app/targets/7",
        "Note: before Leaks PnR; after Rim, not threes.",
    ]
    assert result.structured_content == {
        "updated": True,
        "title": CHA,
        "url": "https://courtai.app/targets/7",
        "changes": [{"field": "Note", "before": "Leaks PnR", "after": "Rim, not threes"}],
        "limits": [],
    }


async def test_changing_one_condition_keeps_the_others_and_the_stored_defender(call, transport):
    result = await call("update_target", {"target_id": 7, "title": CHA, "from_date": "2026-02-01"})

    assert not result.is_error
    assert patches(transport) == [
        {"conditions": {"defender": CHA_DEFENDER, "from": "2026-02-01", "to": None, "player_minutes": 10}}
    ]
    assert text_of(result).splitlines() == [
        f"Updated the Target '{CHA}': https://courtai.app/targets/7",
        f"Conditions: before {CHA_CONDITION_WORDS}; after "
        "CHA games from 2026-02-01; CHA games where Miles Bridges played at least 25 minutes; "
        "only appearances of more than 10 minutes.",
        f"Limit: {BACKTEST_LINE}",
    ]


async def test_a_new_defender_is_found_by_name_and_the_other_conditions_stay(call, transport):
    result = await call(
        "update_target",
        {
            "target_id": 7,
            "title": CHA,
            "defender": {"name": "LaMelo Ball", "comparator": "under", "minutes": 30},
        },
    )

    assert not result.is_error
    roster = load("teams-season-minutes-cha.json")["players"]
    lamelo = next(p["player_id"] for p in roster if p["name"] == "LaMelo Ball")
    assert patches(transport) == [
        {
            "conditions": {
                "defender": {"player_id": lamelo, "comparator": "under", "minutes": 30},
                "from": "2026-01-01",
                "to": None,
                "player_minutes": 10,
            }
        }
    ]
    assert text_of(result).splitlines()[1] == (
        f"Conditions: before {CHA_CONDITION_WORDS}; after CHA games from 2026-01-01; "
        "CHA games where LaMelo Ball played under 30 minutes; only appearances of more than 10 minutes."
    )


async def test_a_condition_on_a_target_without_conditions_starts_from_none(call, transport):
    result = await call("update_target", {"target_id": 8, "title": MIA, "player_minutes": 15})

    assert patches(transport) == [
        {"conditions": {"defender": None, "from": None, "to": None, "player_minutes": 15}}
    ]
    assert text_of(result).splitlines()[1] == (
        "Conditions: before none; after only appearances of more than 15 minutes."
    )


async def test_qualifiers_replace_the_list_and_the_title_change_is_shown(call):
    via = FixtureTransport(
        {
            "/user/targets/8": lambda request: (
                httpx.Response(
                    200,
                    json={
                        "success": True,
                        "target": {
                            **load("targets-list.json")["targets"][1],
                            "title": "MIA vs Transition ≥ 25%",
                            "qualifiers": [TRANSITION_25],
                        },
                    },
                )
                if request.method == "PATCH"
                else None
            )
        }
    )

    result = await call(
        "update_target", {"target_id": 8, "title": MIA, "qualifiers": [TRANSITION_25]}, via=via
    )

    assert patches(via) == [{"qualifiers": [TRANSITION_25]}]
    assert text_of(result).splitlines() == [
        "Updated the Target 'MIA vs Transition ≥ 25%': https://courtai.app/targets/8",
        "Title: before MIA vs Transition ≥ 20%; after MIA vs Transition ≥ 25%.",
        "Qualifiers: before Play types Transition ≥ 20%; after Play types Transition ≥ 25%.",
        f"Limit: {BACKTEST_LINE}",
    ]
    assert result.structured_content["limits"] == [BACKTEST_LINE]


async def test_adding_a_column_keeps_the_stored_columns_as_they_are(call, transport):
    result = await call("update_target", {"target_id": 7, "title": CHA, "columns": ["PTS/36", "TS%", "REB"]})

    assert patches(transport) == [
        {"stat_preferences": {"columns": ["PTS/36", "TS%", "REB", "REB/36"], "graded_by": "PTS/36"}}
    ]
    assert text_of(result).splitlines() == [
        f"Updated the Target '{CHA}': https://courtai.app/targets/7",
        "Stat columns: before PTS/36, TS%; graded by PTS/36; after PTS/36, TS%, REB, REB/36; graded by PTS/36.",
    ]


async def test_graded_by_alone_keeps_the_stored_columns(call, transport):
    await call("update_target", {"target_id": 7, "title": CHA, "graded_by": "TS%"})

    assert patches(transport) == [{"stat_preferences": {"columns": ["PTS/36", "TS%"], "graded_by": "TS%"}}]


async def test_columns_on_a_target_with_defaults_grade_by_the_first(call, transport):
    await call("update_target", {"target_id": 8, "title": MIA, "columns": ["PTS"]})

    assert patches(transport) == [{"stat_preferences": {"columns": ["PTS", "PTS/36"], "graded_by": "PTS"}}]


@pytest.mark.parametrize(
    ("target_id", "title", "clear", "body", "line"),
    [
        (7, CHA, ["note"], {"note": None}, "Note: before Leaks PnR; after none."),
        (
            7,
            CHA,
            ["defender", "from_date"],
            {"conditions": {"defender": None, "from": None, "to": None, "player_minutes": 10}},
            f"Conditions: before {CHA_CONDITION_WORDS}; after only appearances of more than 10 minutes.",
        ),
        (
            7,
            CHA,
            ["defender", "from_date", "player_minutes"],
            {"conditions": None},
            f"Conditions: before {CHA_CONDITION_WORDS}; after none.",
        ),
        (
            7,
            CHA,
            ["columns"],
            {"stat_preferences": None},
            "Stat columns: before PTS/36, TS%; graded by PTS/36; after the web app's defaults.",
        ),
    ],
)
async def test_clearing_needs_an_explicit_request_and_sends_null(
    call, transport, target_id, title, clear, body, line
):
    result = await call("update_target", {"target_id": target_id, "title": title, "clear": clear})

    assert not result.is_error
    assert patches(transport) == [body]
    assert text_of(result).splitlines()[1] == line


@pytest.mark.parametrize(
    "arguments",
    [
        {"target_id": 7, "title": CHA},
        {"target_id": 7, "title": CHA, "note": "Leaks PnR"},
        {"target_id": 7, "title": CHA, "from_date": "2026-01-01"},
        {"target_id": 7, "title": CHA, "columns": ["PTS/36", "TS%"]},
        {"target_id": 8, "title": MIA, "clear": ["note", "defender", "columns"]},
        {"target_id": 8, "title": MIA, "qualifiers": [{**TRANSITION_25, "threshold": 0.2}]},
    ],
)
async def test_a_call_with_nothing_to_change_sends_no_write(call, transport, arguments):
    result = await call("update_target", arguments)

    assert not result.is_error
    assert writes(transport) == []
    assert result.structured_content["updated"] is False
    assert text_of(result) == (
        f"Nothing to change: Target {arguments['target_id']} already reads that way; nothing was sent."
    )


# --- the title guard, for both tools ----------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("update_target", {"target_id": 7, "title": MIA, "note": "Rim, not threes"}),
        ("delete_target", {"target_id": 7, "title": MIA}),
    ],
)
async def test_a_mismatched_title_sends_no_patch_or_delete_and_says_what_the_id_is(
    call, transport, tool, arguments
):
    result = await call(tool, arguments)

    assert not result.is_error
    assert sent(transport) == [("GET", "/api/user/targets")]
    assert text_of(result) == (
        f"Target 7 is '{CHA}' (https://courtai.app/targets/7), not '{MIA}'; nothing was changed. "
        "Check which Target the user means."
    )
    assert result.structured_content == {
        "changed": False,
        "stored_title": CHA,
        "url": "https://courtai.app/targets/7",
        "limits": [text_of(result)],
    }


@pytest.mark.parametrize("tool", ["update_target", "delete_target"])
async def test_the_title_match_ignores_case_and_extra_spaces(call, transport, tool):
    arguments = {"target_id": 7, "title": "  cha VS p&r ball   handler ≥ 30% "}
    if tool == "update_target":
        arguments["note"] = "Rim"

    result = await call(tool, arguments)

    assert not result.is_error
    assert writes(transport) == [("PATCH" if tool == "update_target" else "DELETE", "/api/user/targets/7")]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("update_target", {"target_id": 99, "title": CHA, "note": "Rim"}),
        ("delete_target", {"target_id": 99, "title": CHA}),
    ],
)
async def test_a_missing_target_is_a_plain_sentence_and_nothing_changes(call, transport, tool, arguments):
    result = await call(tool, arguments)

    assert not result.is_error
    assert sent(transport) == [("GET", "/api/user/targets")]
    assert (
        text_of(result)
        == "You have no Target with ID 99; nothing was changed. get_targets lists your Targets."
    )


async def test_a_target_deleted_between_the_read_and_the_write_is_missing(call):
    gone = FixtureTransport(
        {
            "/user/targets/7": lambda request: httpx.Response(
                404,
                json={
                    "error": {"code": "resource_not_found", "message": "The requested target was not found."}
                },
            )
        }
    )

    result = await call("delete_target", {"target_id": 7, "title": CHA}, via=gone)

    assert not result.is_error
    assert (
        text_of(result)
        == "You have no Target with ID 7; nothing was changed. get_targets lists your Targets."
    )


# --- AC9: refusals are plain sentences --------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "message", "sentence"),
    [
        (
            409,
            "operation_conflict",
            "A target for that opponent already has those qualifiers.",
            "You already have a Target for CHA with these Qualifiers; nothing was changed.",
        ),
        (
            400,
            "invalid_input",
            "The defender must appear in the opponent's season game logs.",
            "The defender must appear in the opponent's season game logs. Nothing was changed.",
        ),
    ],
)
async def test_a_refused_edit_is_a_plain_sentence(call, status, code, message, sentence):
    via = refusing(status, code, message)

    result = await call(
        "update_target", {"target_id": 7, "title": CHA, "qualifiers": [TRANSITION_25]}, via=via
    )

    assert not result.is_error
    assert text_of(result) == sentence
    assert result.structured_content == {"updated": False, "limits": [sentence]}


@pytest.mark.parametrize(
    ("arguments", "sentence"),
    [
        (
            {"target_id": 7, "title": CHA, "note": "Rim", "clear": ["note"]},
            "Give a new note or clear it, not both; nothing was changed.",
        ),
        (
            {"target_id": 7, "title": CHA, "from_date": "2026/02/01"},
            "from_date must be YYYY-MM-DD, got '2026/02/01'; nothing was changed.",
        ),
        (
            {"target_id": 7, "title": CHA, "graded_by": "REB"},
            "graded_by must be one of the Target's stat columns (PTS/36, TS%); nothing was changed.",
        ),
        (
            {
                "target_id": 7,
                "title": CHA,
                "qualifiers": [
                    {"base": "position", "groups": ["Big"]},
                    {"base": "position", "groups": ["Wing"]},
                ],
            },
            "A Target holds at most one Position Qualifier; name every group in it. Nothing was changed.",
        ),
        (
            {
                "target_id": 7,
                "title": CHA,
                "defender": {"name": "Nobody Atall", "comparator": "under", "minutes": 20},
            },
            "Nobody Atall has no Regular Season game logs for CHA in 2025-26, so a defender Condition on him "
            "cannot be applied; nothing was changed.",
        ),
    ],
)
async def test_invalid_input_is_a_plain_sentence_and_sends_no_write(call, transport, arguments, sentence):
    result = await call("update_target", arguments)

    assert writes(transport) == []
    assert text_of(result) == sentence


# --- AC5, AC6: delete_target -------------------------------------------------------------

CHA_SAVE_ARGUMENTS = {
    "opponent": "CHA",
    "qualifiers": [
        {"base": "play_types", "slice_key": "PRBallHandler", "comparator": "at_or_above", "threshold": 0.3}
    ],
    "defender": {"name": "Miles Bridges", "comparator": "at_least", "minutes": 25},
    "from_date": "2026-01-01",
    "player_minutes": 10,
    "columns": ["PTS/36", "TS%"],
    "graded_by": "PTS/36",
    "note": "Leaks PnR",
}


async def test_delete_sends_one_delete_and_answers_with_the_full_definition_and_note(call, transport):
    result = await call("delete_target", {"target_id": 7, "title": CHA})

    assert not result.is_error
    assert sent(transport) == [
        ("GET", "/api/user/targets"),
        ("GET", "/api/teams/CHA/season-minutes"),
        ("DELETE", "/api/user/targets/7"),
    ]
    assert text_of(result).splitlines() == [
        f"Deleted the Target '{CHA}' (saved 2026-03-01); https://courtai.app/targets/7 no longer opens.",
        f"Opponent CHA; Qualifiers: Play types PnR ball handler ≥ 30%; Conditions: {CHA_CONDITION_WORDS}.",
        "Stat columns: PTS/36, TS%; graded by PTS/36.",
        "Note: Leaks PnR",
        "There is no undo. To save it again, call save_target with "
        + json.dumps(CHA_SAVE_ARGUMENTS, ensure_ascii=False)
        + "; it then gets a new ID and a new saved date.",
        "Limit: Saving it again gives the stat columns PTS, PTS/36, TS%, because save_target adds each column's "
        "raw or /36 twin.",
    ]
    assert result.structured_content["deleted"] is True
    assert result.structured_content["save_target_arguments"] == CHA_SAVE_ARGUMENTS


async def test_a_deleted_target_saves_again_with_the_same_rule_and_note(call):
    deleted = await call("delete_target", {"target_id": 7, "title": CHA})
    again = FixtureTransport(
        {
            "/user/targets": lambda r: (
                httpx.Response(201, json={"success": True, "target": {"id": 51}})
                if r.method == "POST"
                else None
            )
        }
    )

    await call("save_target", deleted.structured_content["save_target_arguments"], via=again)

    stored = load("targets-list.json")["targets"][0]
    [body] = [json.loads(r.content) for r in again.requests if r.method == "POST"]
    assert (body["opponent"], body["qualifiers"], body["conditions"], body["note"]) == (
        stored["opponent"],
        stored["qualifiers"],
        stored["conditions"],
        stored["note"],
    )


async def test_delete_of_a_target_without_conditions_or_columns(call, transport):
    result = await call("delete_target", {"target_id": 8, "title": MIA})

    assert sent(transport) == [("GET", "/api/user/targets"), ("DELETE", "/api/user/targets/8")]
    assert text_of(result).splitlines() == [
        f"Deleted the Target '{MIA}' (saved 2026-02-01); https://courtai.app/targets/8 no longer opens.",
        "Opponent MIA; Qualifiers: Play types Transition ≥ 20%; Conditions: none.",
        "Stat columns: the web app's defaults.",
        "Note: none",
        "There is no undo. To save it again, call save_target with "
        + json.dumps(
            {
                "opponent": "MIA",
                "qualifiers": [
                    {
                        "base": "play_types",
                        "slice_key": "Transition",
                        "comparator": "at_or_above",
                        "threshold": 0.2,
                    }
                ],
            }
        )
        + "; it then gets a new ID and a new saved date.",
    ]


# --- AC7, AC8: one Target per call, destructive -----------------------------------------


async def test_both_tools_take_one_target_by_id_and_title(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}

    delete = tools["delete_target"].input_schema
    assert set(delete["properties"]) == {"target_id", "title"}
    assert set(delete["required"]) == {"target_id", "title"}
    assert delete["properties"]["target_id"]["type"] == "integer"
    update = tools["update_target"].input_schema
    assert set(update["required"]) == {"target_id", "title"}
    assert set(update["properties"]) == {
        "target_id",
        "title",
        "note",
        "qualifiers",
        "defender",
        "from_date",
        "to_date",
        "player_minutes",
        "columns",
        "graded_by",
        "season",
        "clear",
    }
    assert update["properties"]["clear"]["anyOf"][0]["items"]["enum"] == [
        "note",
        "defender",
        "from_date",
        "to_date",
        "player_minutes",
        "columns",
    ]


async def test_delete_description_forbids_bulk_and_says_to_list_and_ask_first(server_for, transport):
    tools = {t.name: t for t in await server_for(transport).list_tools()}
    description = tools["delete_target"].description

    assert "one Target per call" in description
    assert "no bulk delete and no delete by name or filter" in description
    assert (
        'When the request could mean more than one Target ("delete my MIL Targets", "the old ones"), call '
        "get_targets, list the Targets it could mean with their links, and ask the user which to delete "
        "before calling this"
    ) in description


@pytest.mark.parametrize("name", ["update_target", "delete_target"])
async def test_edit_and_delete_are_marked_destructive_and_idempotent(server_for, transport, name):
    tools = {t.name: t for t in await server_for(transport).list_tools()}
    hints = tools[name].annotations

    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False,
        True,
        True,
        True,
    )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("update_target", {"target_id": 7, "title": CHA, "note": "Rim, not threes"}),
        ("update_target", {"target_id": 7, "title": CHA, "from_date": "2026-02-01"}),
        ("delete_target", {"target_id": 7, "title": CHA}),
        ("delete_target", {"target_id": 8, "title": MIA}),
        ("update_target", {"target_id": 7, "title": MIA, "note": "x"}),
    ],
)
async def test_every_structured_value_is_in_the_text(call, tool, arguments):
    result = await call(tool, arguments)

    assert missing_from_text(result.structured_content, text_of(result)) == []


# --- A write whose answer is lost, and a delete that could not be undone (AC6) --------------


def losing(method: str, then: list | None, failure: str = "timeout") -> FixtureTransport:
    """A backend whose answer to `method` is lost; `then` is the Target list it gives afterwards, or None
    when that read is lost too."""

    wrote = False

    def write(request: httpx.Request) -> httpx.Response | None:
        nonlocal wrote
        if request.method != method:
            return None
        wrote = True
        if failure == "timeout":
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(502, text="bad gateway")

    def read(request: httpx.Request) -> httpx.Response | None:
        if not wrote:
            return None
        if then is None:
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json={"success": True, "targets": then})

    return FixtureTransport({"/user/targets/7": write, "/user/targets": read})


@pytest.mark.parametrize("failure", ["timeout", "502"])
async def test_a_delete_whose_answer_is_lost_but_took_effect_gives_the_definition(call, failure):
    transport = losing("DELETE", load("targets-list.json")["targets"][1:], failure)

    result = await call("delete_target", {"target_id": 7, "title": CHA}, via=transport)

    assert not result.is_error
    assert result.structured_content["deleted"] is True
    assert result.structured_content["save_target_arguments"] == CHA_SAVE_ARGUMENTS
    assert [m for m, _ in sent(transport)].count("DELETE") == 1


@pytest.mark.parametrize(
    ("then", "sentence"),
    [
        (
            load("targets-list.json")["targets"],
            "CourtAI did not confirm the delete, and the Target was still there when checked just after. "
            "Check get_targets before trying again.",
        ),
        (
            None,
            "CourtAI did not confirm the delete, so it is not known whether the Target was deleted. "
            "Check get_targets before trying again.",
        ),
    ],
)
async def test_an_unconfirmed_delete_says_so_and_still_gives_the_definition(call, then, sentence):
    result = await call("delete_target", {"target_id": 7, "title": CHA}, via=losing("DELETE", then))

    assert not result.is_error
    assert result.structured_content["deleted"] is None
    assert result.structured_content["save_target_arguments"] == CHA_SAVE_ARGUMENTS
    text = text_of(result)
    assert text.splitlines()[0] == sentence
    assert "Deleted the Target" not in text
    assert "Note: Leaks PnR" in text
    assert not missing_from_text(result.structured_content, text)


async def test_an_edit_whose_answer_is_lost_but_took_effect_shows_before_and_after(call):
    edited = [{**t, "note": "Rim"} if t["id"] == 7 else t for t in load("targets-list.json")["targets"]]

    result = await call(
        "update_target", {"target_id": 7, "title": CHA, "note": "Rim"}, via=losing("PATCH", edited)
    )

    assert result.structured_content["updated"] is True
    assert result.structured_content["changes"] == [{"field": "Note", "before": "Leaks PnR", "after": "Rim"}]


@pytest.mark.parametrize("then", [load("targets-list.json")["targets"], None])
async def test_an_unconfirmed_edit_says_so_and_gives_the_old_and_new_values(call, then):
    result = await call(
        "update_target", {"target_id": 7, "title": CHA, "note": "Rim"}, via=losing("PATCH", then)
    )

    assert not result.is_error
    assert result.structured_content["updated"] is None
    assert text_of(result).splitlines() == [
        "CourtAI did not confirm the edit, so it is not known whether the Target changed. "
        "Check get_targets before trying again.",
        "Note: stored Leaks PnR; asked for Rim.",
    ]


@pytest.mark.parametrize(
    "roster",
    [
        httpx.Response(200, json={"success": True, "season": "2025-26", "players": []}),
        httpx.Response(500, json={"error": {"code": "internal_error", "message": "Down."}}),
    ],
)
async def test_a_target_whose_defender_cannot_be_named_is_not_deleted(call, roster):
    transport = FixtureTransport({"/teams/CHA/season-minutes": lambda r: roster})

    result = await call("delete_target", {"target_id": 7, "title": CHA}, via=transport)

    assert writes(transport) == []
    assert result.structured_content["changed"] is False
    assert text_of(result).splitlines() == [
        "The Target's defender Condition names a player CourtAI could not name just now, so a deleted copy "
        "could not be saved again as it was; nothing was changed. Try again later, or delete it in the web "
        "app: https://courtai.app/targets/7"
    ]


async def test_the_delete_answer_says_when_saving_again_adds_a_stat_column(call):
    result = await call("delete_target", {"target_id": 7, "title": CHA})

    assert result.structured_content["limits"] == [
        "Saving it again gives the stat columns PTS, PTS/36, TS%, because save_target adds each column's raw "
        "or /36 twin."
    ]


async def test_a_blank_note_is_refused_and_does_not_clear_the_note(call, transport):
    result = await call("update_target", {"target_id": 7, "title": CHA, "note": "   "})

    assert result.is_error
    assert writes(transport) == []
    assert "To remove the note, name it in clear" in text_of(result)


@pytest.mark.parametrize("tool", ["update_target", "delete_target"])
async def test_the_start_of_a_title_is_not_the_title(call, transport, tool):
    arguments = {"target_id": 7, "title": "CHA vs P&R ball handler"}

    await call(tool, arguments | ({"note": "Rim"} if tool == "update_target" else {}))

    assert writes(transport) == []


async def test_a_stored_end_date_survives_an_edit_and_a_delete(call):
    stored = load("targets-list.json")["targets"]
    stored[0]["conditions"]["to"] = "2026-03-15"

    def read(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "targets": stored})

    transport = FixtureTransport({"/user/targets": read})
    await call("update_target", {"target_id": 7, "title": CHA, "from_date": "2026-02-01"}, via=transport)
    deleted = await call("delete_target", {"target_id": 7, "title": CHA}, via=transport)

    assert patches(transport)[0]["conditions"]["to"] == "2026-03-15"
    assert deleted.structured_content["save_target_arguments"]["to_date"] == "2026-03-15"


# --- A reply that is JSON but not the documented shape proves nothing ------------------------


@pytest.mark.parametrize("reply", [[], {"success": True}, {"targets": None}, {"targets": ["x"]}])
async def test_an_unreadable_check_after_a_lost_delete_is_unknown_and_keeps_the_definition(call, reply):
    transport = losing("DELETE", [])
    read = transport.overrides["/user/targets"]
    transport.overrides["/user/targets"] = lambda r: (
        None if read(r) is None else httpx.Response(200, json=reply)
    )

    result = await call("delete_target", {"target_id": 7, "title": CHA}, via=transport)

    assert not result.is_error
    assert result.structured_content["deleted"] is None
    assert result.structured_content["save_target_arguments"] == CHA_SAVE_ARGUMENTS
    assert "no longer opens" not in text_of(result)


@pytest.mark.parametrize("reply", [[], {"success": True}, {"target": None}, {"target": {"id": 8}}])
async def test_an_edit_reply_without_the_target_is_settled_by_reading_it(call, reply):
    def respond(request: httpx.Request) -> httpx.Response | None:
        return httpx.Response(200, json=reply) if request.method == "PATCH" else None

    result = await call(
        "update_target",
        {"target_id": 7, "title": CHA, "note": "Rim"},
        via=FixtureTransport({"/user/targets/7": respond}),
    )

    assert result.structured_content["updated"] is None
    assert "Note: stored Leaks PnR; asked for Rim." in text_of(result)


@pytest.mark.parametrize("tool", ["update_target", "delete_target"])
async def test_an_unreadable_target_list_is_an_error_and_sends_no_write(call, tool):
    transport = FixtureTransport({"/user/targets": lambda r: httpx.Response(200, json={"success": True})})
    arguments = {"target_id": 7, "title": CHA}

    result = await call(tool, arguments | ({"note": "Rim"} if tool == "update_target" else {}), via=transport)

    assert result.is_error
    assert "You have no Target" not in text_of(result)
    assert writes(transport) == []
