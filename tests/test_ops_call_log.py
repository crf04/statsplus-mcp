"""ops.call_log: one well-formed JSON line per call, hashed uid (never raw), and the backend-call counter."""

from __future__ import annotations

import json

from statsplus_mcp.ops.call_log import (
    backend_calls,
    hash_uid,
    log_call,
    note_backend_call,
    reset_backend_calls,
)

RAW_UID = "firebase-uid-super-secret-123"


def test_log_call_emits_exactly_one_well_formed_json_line():
    lines: list[str] = []
    log_call(
        tool="get_slate",
        uid=RAW_UID,
        arguments={"date": "2026-04-10"},
        latency_ms=12.3,
        response_size=456,
        cache_hit=False,
        outcome="ok",
        sink=lines.append,
    )
    assert len(lines) == 1
    record = json.loads(lines[0])  # raises if it is not well-formed JSON
    assert record["tool"] == "get_slate"
    assert record["arguments"] == {"date": "2026-04-10"}
    assert record["latency_ms"] == 12.3
    assert record["response_size"] == 456
    assert record["cache_hit"] is False
    assert record["outcome"] == "ok"


def test_the_logged_uid_is_hashed_and_the_raw_uid_never_appears():
    lines: list[str] = []
    log_call(
        tool="get_targets",
        uid=RAW_UID,
        arguments={},
        latency_ms=1.0,
        response_size=10,
        cache_hit=False,
        outcome="ok",
        sink=lines.append,
    )
    record = json.loads(lines[0])
    assert record["uid"] == hash_uid(RAW_UID)
    assert record["uid"] != RAW_UID
    assert RAW_UID not in lines[0]


def test_hash_uid_is_stable_and_never_the_identity_function():
    assert hash_uid(RAW_UID) == hash_uid(RAW_UID)
    assert hash_uid(RAW_UID) != RAW_UID
    assert hash_uid("owner") != hash_uid(RAW_UID)


def test_arguments_containing_a_pydantic_model_still_serialize():
    from pydantic import BaseModel

    class VsFilter(BaseModel):
        filter: str
        ranks: list[int]

    lines: list[str] = []
    log_call(
        tool="query_game_logs",
        uid=RAW_UID,
        arguments={"vs": [VsFilter(filter="Play type: PnR ball handler", ranks=[1, 8])]},
        latency_ms=1.0,
        response_size=10,
        cache_hit=False,
        outcome="ok",
        sink=lines.append,
    )
    record = json.loads(lines[0])
    assert record["arguments"]["vs"] == [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}]


def test_log_call_records_a_players_entry_as_it_was_asked():
    from statsplus_mcp.server import LogEntry

    entry = LogEntry.model_validate({"player": "Cade Cunningham", "market": "AST", "with": ["Jalen Duren"]})
    lines: list[str] = []
    log_call(
        tool="query_game_logs",
        uid=RAW_UID,
        arguments={"players": [entry, "Jalen Duren"]},
        latency_ms=1.0,
        response_size=10,
        cache_hit=False,
        outcome="ok",
        sink=lines.append,
    )
    assert json.loads(lines[0])["arguments"]["players"] == [
        {"player": "Cade Cunningham", "market": "AST", "with": ["Jalen Duren"]},
        "Jalen Duren",
    ]


# --- backend-call counter -----------------------------------------------------


def test_backend_calls_is_zero_before_any_reset():
    reset_backend_calls()
    assert backend_calls() == 0


def test_note_backend_call_increments_the_current_tool_calls_counter():
    reset_backend_calls()
    note_backend_call()
    note_backend_call()
    assert backend_calls() == 2


def test_reset_starts_a_fresh_counter_for_the_next_tool_call():
    reset_backend_calls()
    note_backend_call()
    assert backend_calls() == 1
    reset_backend_calls()
    assert backend_calls() == 0
