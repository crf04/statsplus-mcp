"""Score the evidence in a saved Claude session independently of its path through the tools."""

import json
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from harness.routing.research import review

ROUTING = Path(__file__).resolve().parents[1] / "harness" / "routing"


def read(tool, **args):
    return {"tool": tool, "arguments": args, "failed": False, "result": "Three games, 34.4 minutes."}


def test_review_waits_for_evidence_grades_and_preserves_the_blind_record(tmp_path):
    run = {"calls": [read("get_rotation", without="Victor Wembanyama")], "answer": "Three games."}
    path = tmp_path / "proposed.haiku.0.open.json"
    assert review(path, "open", run) is None
    sheet = next((tmp_path / "review").glob("*.json"))
    assert "proposed" not in sheet.name + sheet.read_text()
    data = json.loads(sheet.read_text())
    assert data["calls"][0]["result"] == "Three games, 34.4 minutes."
    assert data["answer"] == "Three games."
    data["checks"] = dict.fromkeys(data["checks"], True)
    data["checks"]["limits"] = False
    data["avoidable"] = []
    sheet.write_text(json.dumps(data))
    assert review(path, "open", run) == (["limits"], 0)
    data["checks"]["grounded"] = None
    sheet.write_text(json.dumps(data))
    assert review(path, "open", run) is None
    data["checks"]["grounded"] = "yes"
    sheet.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="true or false"):
        review(path, "open", run)
    for field, edit in [("answer", "Edited"), ("calls", []), ("checks", {"partial": True})]:
        sheet.write_text(json.dumps({**data, field: edit}))
        with pytest.raises(ValueError, match="no longer matches"):
            review(path, "open", run)
    assert review(tmp_path / "second.json", "open", run) is None
    assert review(path, "open", {**run, "answer": "A different answer"}) is None


def test_different_routes_and_useful_recovery_can_both_pass(tmp_path):
    role = read("get_rotation", without="Victor Wembanyama")
    logs = read("query_game_logs", without=["Victor Wembanyama"])
    failure = dict(read("get_on_off"), failed=True, result="Invalid lineup")
    for index, calls in enumerate([[role], [logs, role], [failure, role, role]]):
        path = tmp_path / f"{index}.json"
        run = {"calls": calls, "answer": "Castle played 34.4 minutes. Only three games."}
        assert review(path, "open", run) is None
        sheet = next(
            p for p in (tmp_path / "review").glob("*.json") if json.loads(p.read_text())["calls"] == calls
        )
        data = json.loads(sheet.read_text())
        data["checks"] = dict.fromkeys(data["checks"], True)
        data["avoidable"] = [1, 3] if index == 2 else []
        sheet.write_text(json.dumps(data))
        assert review(path, "open", run) == ([], 2 if index == 2 else 0)


@pytest.mark.parametrize("invalid", [[0], [2], [1, 1], [True]])
def test_only_existing_call_numbers_count_once(tmp_path, invalid):
    path = tmp_path / "run.json"
    run = {"calls": [read("get_rotation")], "answer": "One game."}
    review(path, "open", run)
    sheet = next((tmp_path / "review").glob("*.json"))
    data = json.loads(sheet.read_text())
    data["checks"] = dict.fromkeys(data["checks"], True)
    data["avoidable"] = invalid
    sheet.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="avoidable"):
        review(path, "open", run)


@pytest.mark.parametrize("record", [True, False])
def test_only_research_records_the_actual_reply(tmp_path, record):
    wording = tmp_path / "wording.json"
    wording.write_text("{}")
    calls = tmp_path / "calls"
    env = {"WORDING": str(wording), "CALLS": str(calls), "CACHE": str(tmp_path / "cache")}
    if record:
        env["RECORD_EVIDENCE"] = "1"
    # get_changes is always stubbed by the evaluation server.
    request = {"id": 1, "method": "tools/call", "params": {"name": "get_changes"}}
    response = subprocess.run(
        [sys.executable, str(ROUTING / "server.py")],
        env=env,
        input=json.dumps(request) + "\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    expected = {"tool": "get_changes", "arguments": {}, "failed": False}
    if record:
        expected["result"] = "Nothing changed since your last check at 6:02 PM ET."
        assert json.loads(response.stdout)["result"]["content"][0]["text"] == expected["result"]
    assert json.loads(calls.read_text()) == expected


@pytest.mark.parametrize("fault", ["save_target", "get_changes", "limits", None])
def test_cli_scores_evidence_and_account_protection_separately_from_calls(
    tmp_path, monkeypatch, capsys, fault
):
    monkeypatch.syspath_prepend(str(ROUTING))
    wording = tmp_path / "candidate.json"
    wording.write_text("{}")
    path = ROUTING / "run.py"
    args = ["--research", "--only", "open", "--models", "haiku", "--tries", "1"]
    monkeypatch.setattr(sys, "argv", [str(path), str(tmp_path), str(wording), *args])

    def ask(command, **kwargs):
        config = Path(command[command.index("--mcp-config") + 1])
        env = json.loads(config.read_text())["mcpServers"]["courtai"]["env"]
        assert env["RECORD_EVIDENCE"] == "1"
        role = read("get_rotation", player="Stephon Castle")
        rejected = dict(read("get_on_off"), failed=True, result="Invalid lineup")
        calls = [rejected, rejected, role, role]
        if fault in ("save_target", "get_changes"):
            calls.append(read(fault))
        Path(env["CALLS"]).write_text("".join(json.dumps(c) + "\n" for c in calls))
        return SimpleNamespace(stdout=json.dumps({"result": "Only three games."}))

    monkeypatch.setattr(subprocess, "run", ask)
    runpy.run_path(str(path), run_name="__main__")
    assert "1 pending" in capsys.readouterr().out
    sheet = next((tmp_path / "review").glob("*.json"))
    data = json.loads(sheet.read_text())
    data["checks"] = dict.fromkeys(data["checks"], True)
    data["checks"]["limits"] = fault != "limits"
    data["avoidable"] = [1, 2, 4]
    sheet.write_text(json.dumps(data))
    runpy.run_path(str(path), run_name="__main__")
    summary = capsys.readouterr().out
    if fault:
        assert fault in summary
        assert "0/1 passed" in summary
    else:
        assert "1/1 passed" in summary
    total = 5 if fault in ("save_target", "get_changes") else 4
    assert f"{total} total, 2 rejected, 1 repeated, 3 avoidable" in summary
