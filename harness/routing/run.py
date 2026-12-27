"""Ask every question under each wording through Claude Code, then print what each got wrong and the totals.

    run.py OUT WORDING.json [WORDING.json ...] [--models a,b] [--tries N] [--jobs N] [--only id,id]

A finished run is kept in OUT and never asked again, so a stopped eval resumes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

from questions import QUESTIONS, Question, faults
from research import CASES, repeated_reads, review

HERE = Path(__file__).parent
SYSTEM = "You are a helpful assistant. Today is Sunday, December 27, 2026 (US Eastern), 11:00 AM."


def evaluated(source: Path = HERE.parent.parent / "src") -> str:
    """This checkout's tools: their answers are part of what a run saw."""

    files = sorted(source.rglob("*.py"))
    return hashlib.sha1(b"".join(file.read_bytes() for file in files)).hexdigest()


def result_of(out: Path, wording: Path, model: str, attempt: int, question: Question) -> Path:
    """Where a run is kept. A changed wording, question or tool is a different run."""

    seen = "\n".join([wording.read_text(), question.text, evaluated()])
    digest = hashlib.sha1(seen.encode()).hexdigest()[:10]
    return out / f"{wording.stem}.{model}.{attempt}.{question.id}.{digest}.json"


def ask(out: Path, wording: Path, model: str, attempt: int, question: Question) -> None:
    kept = result_of(out, wording, model, attempt, question)
    run = kept.with_suffix("")
    if kept.exists():
        return
    # Claude sees this directory's name, so it says nothing about a test.
    home = out / "home" / str(abs(hash(run.name)))
    home.mkdir(parents=True, exist_ok=True)
    calls = run.with_name(run.name + ".calls")
    calls.write_text("")
    env = {
        "WORDING": str(wording),
        "CACHE": str(out / "cache" / evaluated()),
        "CALLS": str(calls),
        "STATSPLUS_LIMIT_PER_MINUTE": "1000",
        "STATSPLUS_LIMIT_PER_DAY": "10000",
    }
    if question.id in CASES:
        env["RECORD_EVIDENCE"] = "1"
    # Claude Code hands the server its own environment too, which carries the API credentials.
    server = {"command": sys.executable, "args": [str(HERE / "server.py")], "env": env}
    config = home / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"courtai": server}}))
    command = ["claude", "-p", question.text, "--model", model, "--system-prompt", SYSTEM]
    command += ["--mcp-config", str(config), "--strict-mcp-config", "--allowedTools", "mcp__courtai"]
    command += ["--setting-sources", "", "--tools", "", "--no-session-persistence", "--max-turns", "8"]
    command += ["--output-format", "json"]
    try:
        done = subprocess.run(
            command,
            cwd=home,
            env={**os.environ, "ENABLE_TOOL_SEARCH": "false"},
            capture_output=True,
            text=True,
            timeout=300,
            stdin=subprocess.DEVNULL,
        )
        reply = json.loads(done.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        print(f"{run.name}: no answer ({type(error).__name__}); run again to retry", flush=True)
        return
    made = [json.loads(line) for line in calls.read_text().splitlines()]
    kept.write_text(json.dumps({"answer": reply.get("result") or "", "calls": made}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("wordings", type=Path, nargs="+")
    parser.add_argument("--models", default="claude-sonnet-5-5,claude-haiku-5-5")
    parser.add_argument("--tries", type=int, default=2)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--only", default="")
    parser.add_argument(
        "--research", action="store_true", help="Review evidence instead of grading a first tool"
    )
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    questions = QUESTIONS
    if args.research:
        questions = [
            Question(key, prompt, [], None, ["get_changes"], None, None)
            for key, (prompt, *_) in CASES.items()
        ]
    if args.only:
        questions = [q for q in questions if q.id in args.only.split(",")]
    models = args.models.split(",")
    cells = [
        (out, w.resolve(), m, k, q)
        for w, m, k, q in product(args.wordings, models, range(args.tries), questions)
    ]
    random.Random(1).shuffle(cells)
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(lambda cell: ask(*cell), cells))

    for wording, model in product(args.wordings, models):
        passed = asked = words = 0
        pending = calls = rejected = repeated = avoidable = 0
        for attempt, question in product(range(args.tries), questions):
            kept = result_of(out, wording, model, attempt, question)
            if not kept.exists():
                pending += 1
                continue
            run = json.loads(kept.read_text())
            found = faults(question, run["calls"], run["answer"])
            if args.research:
                grade = review(kept, question.id, run)
                if grade is None:
                    pending += 1
                    if found:
                        print(f"{kept.stem}: {'; '.join(found)}")
                    continue
                misses, wasted = grade
                found.extend(misses)
                calls += len(run["calls"])
                rejected += sum(c["failed"] for c in run["calls"])
                repeated += repeated_reads(run["calls"])
                avoidable += wasted
            asked, passed, words = asked + 1, passed + (not found), words + len(run["answer"].split())
            if found:
                print(f"{kept.stem}: {'; '.join(found)}")
        print(f"{wording.stem} {model}: {passed}/{asked} passed, {words // max(asked, 1)} words an answer")
        if args.research:
            print(
                f"  {pending} pending. Reviewed calls: {calls} total, {rejected} rejected, {repeated} repeated, {avoidable} avoidable."
            )


if __name__ == "__main__":
    main()
