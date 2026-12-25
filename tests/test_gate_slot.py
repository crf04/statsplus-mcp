"""Full test runs on one machine take turns (tests/gate_slot.py)."""

import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import conftest

TESTS = Path(__file__).resolve().parent
RUN = """
import sys, time
from pathlib import Path
import gate_slot
gate_slot.POLL_SECONDS = 0.02
slot = gate_slot.take(sys.argv[1], max_wait=float(sys.argv[3]))
Path(sys.argv[2]).write_text("slot" if slot else "no slot")
time.sleep(float(sys.argv[4]))
"""


@pytest.fixture
def start_run(tmp_path):
    runs = []

    def start(name, *, max_wait=30, hold=60, lock=tmp_path / "gate.lock"):
        report = tmp_path / name
        command = [sys.executable, "-c", RUN, str(lock), str(report), str(max_wait), str(hold)]
        run = subprocess.Popen(command, cwd=TESTS, stderr=subprocess.PIPE, text=True)
        runs.append(run)
        return run, report

    yield start
    for run in runs:
        run.kill()
        run.communicate()


def _wait_for(report):
    deadline = time.monotonic() + 20
    while not (report.exists() and report.read_text()):
        assert time.monotonic() < deadline, f"{report.name} never started"
        time.sleep(0.02)
    return report.read_text()


def test_a_second_run_waits_until_the_first_is_killed(start_run):
    first, first_report = start_run("first")
    assert _wait_for(first_report) == "slot"
    second, second_report = start_run("second", hold=0)

    assert f"waiting for the full run in {TESTS} (pid {first.pid}," in second.stderr.readline()
    assert not second_report.exists()

    first.send_signal(signal.SIGKILL)
    assert _wait_for(second_report) == "slot"


def test_a_run_goes_ahead_without_the_slot_when_the_holder_hangs(start_run):
    _, first_report = start_run("first")
    _wait_for(first_report)
    _, second_report = start_run("second", max_wait=0.1, hold=0)

    assert _wait_for(second_report) == "no slot"


def test_a_run_that_cannot_open_the_lock_goes_ahead(start_run, tmp_path):
    _, report = start_run("only", lock=tmp_path / "missing" / "gate.lock", hold=0)

    assert _wait_for(report) == "no slot"


@pytest.mark.parametrize(
    ("args", "ci", "takes_slot"),
    [
        (["tests"], None, True),
        (["tests/test_gate_slot.py"], None, False),
        (["tests/test_gate_slot.py::test_x"], None, False),
        (["tests"], "true", False),
    ],
)
def test_only_full_local_runs_take_the_slot(monkeypatch, args, ci, takes_slot):
    monkeypatch.delenv("CI", raising=False)
    if ci:
        monkeypatch.setenv("CI", ci)
    monkeypatch.setattr("gate_slot.take", lambda: "slot")
    config = SimpleNamespace(
        args=args,
        invocation_params=SimpleNamespace(dir=TESTS.parent),
        option=SimpleNamespace(collectonly=False),
    )

    assert conftest.pytest_xdist_auto_num_workers(config) is None
    assert hasattr(config, "_statsplus_gate_slot") is takes_slot
