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


# --- backend-call counter -----------------------------------------------------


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
