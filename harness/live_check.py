"""Live check of the tools against production: asks each question in a fresh headless `claude -p` session
wired only to this checkout's server, and asserts which tool was called with which arguments and what the
answer says (crf04/statsplus-mcp#8).

Credentials come from STATSPLUS_API_BASE_URL, STATSPLUS_FIREBASE_API_KEY and
STATSPLUS_FIREBASE_REFRESH_TOKEN, or else from the `statsplus` entry in
Claude Desktop's config. They are never printed; the temporary MCP config
holding them is 0600 and deleted on exit. Transcripts go to harness/out/live/.

Run: `.venv/bin/python harness/live_check.py [--model sonnet]`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out" / "live"
SERVER = ROOT / ".venv" / "bin" / "statsplus-mcp"
DESKTOP = Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
KEYS = ("STATSPLUS_API_BASE_URL", "STATSPLUS_FIREBASE_API_KEY", "STATSPLUS_FIREBASE_REFRESH_TOKEN")
HEAD = "Unscheduled Matchup (no scheduled game), data as of"


def server_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in KEYS if os.environ.get(k)}
    if len(env) < len(KEYS) and DESKTOP.exists():
        desktop = json.loads(DESKTOP.read_text()).get("mcpServers", {}).get("statsplus", {})
        env = {**{k: v for k, v in (desktop.get("env") or {}).items() if k in KEYS}, **env}
    missing = [k for k in KEYS if not env.get(k)]
    if missing:
        sys.exit(f"missing credentials: {', '.join(missing)} (set them or configure Claude Desktop)")
    return env


def tool_calls(events: list[dict]) -> list[tuple[str, dict]]:
    return [
        (block["name"].removeprefix("mcp__statsplus__"), block.get("input") or {})
        for e in events
        if e.get("type") == "assistant"
        for block in e["message"].get("content", [])
        if block.get("type") == "tool_use"
    ]


def tool_texts(events: list[dict]) -> list[str]:
    texts = []
    for e in events:
        if e.get("type") != "user":
            continue
        for block in e["message"].get("content", []):
            if isinstance(block, dict) and block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    texts += [c.get("text", "") for c in content if isinstance(c, dict)]
                elif isinstance(content, str):
                    texts.append(content)
    return texts


def unscheduled_call(args: dict) -> bool:
    return bool(args.get("opponent")) and not args.get("date") and not args.get("game")


def check_cade(calls, texts, answer):
    matchups = [a for n, a in calls if n == "get_matchup"]
    problems = []
    if not any(unscheduled_call(a) for a in matchups):
        problems.append(f"no Unscheduled get_matchup call (calls: {calls})")
    if any(a.get("date") for a in matchups):
        problems.append("a date was guessed")
    if not any(HEAD in t for t in texts):
        problems.append("tool result lacks the Unscheduled heading")
    if "unscheduled" not in answer.lower():
        problems.append("answer does not say it is an Unscheduled Matchup")
    if "hindsight" in answer.lower():
        problems.append("answer calls it hindsight")
    if any("completed" in t for t in texts) and "completed" not in answer.lower():
        problems.append("warn: answer does not say the data is the completed season")
    if re.search(r"(?<!not a )(?<!not )(?<!or )\b(projection|prediction)", answer.lower()):
        problems.append("warn: answer calls it a projection")
    return problems


def check_team(calls, texts, answer):
    ok = any(n == "get_matchup" and unscheduled_call(a) and not a.get("player") for n, a in calls)
    return [] if ok else [f"no team-mode Unscheduled call (calls: {calls})"]


def check_typo(calls, texts, answer):
    players = [a.get("player") for n, a in calls if n == "get_matchup"]
    if not players:
        return ["get_matchup not called"]
    if "Cade Cuningham" not in players:
        return ["warn: Claude corrected the typo itself; disclosure is covered by tests/test_tools.py"]
    disclosed = any("is not a name in the CourtAI player list" in t for t in texts)
    return [] if disclosed else ["tool did not disclose the closest match"]


def check_chain(calls, texts, answer):
    names = [n for n, _ in calls]
    if "get_matchup" not in names or "query_game_logs" not in names:
        return [f"expected get_matchup then query_game_logs (calls: {names})"]
    if names.index("query_game_logs") < names.index("get_matchup"):
        return ["query_game_logs ran before get_matchup"]
    vs = next(a for n, a in calls if n == "query_game_logs").get("vs")
    return [] if vs else ["query_game_logs sent no driver filter (`vs`)"]


def check_empty_slate(calls, texts, answer):
    names = [n for n, _ in calls]
    if "get_slate" not in names:
        return [f"get_slate not called (calls: {names})"]
    empty = any("no games" in t.lower() or "empty" in t.lower() for t in texts)
    if empty and "unscheduled" not in answer.lower() and "match" not in answer.lower():
        return ["warn: empty Slate answer does not relay the Unscheduled Matchup offer"]
    return []


def after_spot(calls):
    names = [n for n, _ in calls if n.startswith("get_") or n == "query_game_logs"]
    return names[names.index("get_spot") + 1 :] if "get_spot" in names else None


def check_spot_quick(calls, texts, answer):
    more = after_spot(calls)
    if more is None:
        return [f"get_spot not called (calls: {calls})"]
    return [f"warn: a quick look went past the preview ({more})"] if more else []


def check_spot_judgment(calls, texts, answer):
    more = after_spot(calls)
    if more is None:
        return [f"get_spot not called (calls: {calls})"]
    return (
        [] if len(set(more) - {"get_spot"}) else ["a judgment was answered from the get_spot preview alone"]
    )


# Each question runs in its own fresh session. Follow-ups continue that session.
SCENARIOS = [
    ("cade", ["How's Cade Cunningham's matchup against Charlotte?"], check_cade),
    ("team", ["How do the Pistons match up against the Hornets?"], check_team),
    ("typo", ["How's Cade Cuningham's matchup against Charlotte?"], check_typo),
    (
        "chain",
        [
            "How's Cade Cunningham's matchup against Charlotte?",
            "Show his game logs against defenses like that.",
        ],
        check_chain,
    ),
    (
        "spot_quick",
        ["How does Jayson Tatum look against his points line on 2026-12-25?"],
        check_spot_quick,
    ),
    (
        "spot_judgment",
        ["Should I take Rudy Gobert's rebounds over on 2026-12-25?"],
        check_spot_judgment,
    ),
    ("empty_slate", ["Who's playing tonight in the NBA?"], check_empty_slate),
]


def ask(prompts: list[str], mcp_config: Path, model: str) -> list[dict]:
    events: list[dict] = []
    session = None
    for prompt in prompts:
        cmd = [
            "claude", "-p", prompt,
            "--mcp-config", str(mcp_config), "--strict-mcp-config",
            "--allowedTools", "mcp__statsplus",
            "--output-format", "stream-json", "--verbose",
            "--model", model,
        ]  # fmt: skip
        if session:
            cmd += ["--resume", session]
        run = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=600,
            stdin=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),
        )
        turn = [json.loads(line) for line in run.stdout.splitlines() if line.startswith("{")]
        if run.returncode or not turn:
            raise RuntimeError(f"claude -p failed ({run.returncode}): {run.stderr[-400:]}")
        session = next((e.get("session_id") for e in turn if e.get("session_id")), session)
        events += turn
    return events


def claude(env: dict[str, str], model: str) -> list[str]:
    failures = []
    OUT.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".json", prefix="statsplus-mcp-")
    config = Path(path)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"mcpServers": {"statsplus": {"command": str(SERVER), "env": env}}}, f)
        for name, prompts, check in SCENARIOS:
            events = ask(prompts, config, model)
            calls, texts = tool_calls(events), tool_texts(events)
            answer = next((e.get("result", "") for e in reversed(events) if e.get("type") == "result"), "")
            (OUT / f"{name}.json").write_text(
                json.dumps(
                    {"prompts": prompts, "calls": calls, "tool_texts": texts, "answer": answer}, indent=1
                )
            )
            problems = check(calls, texts, answer)
            hard = [p for p in problems if not p.startswith("warn: ")]
            status = "FAIL" if hard else "warn" if problems else "ok"
            print(f"claude/{name}: {status} calls={[(n, a) for n, a in calls if n != 'ToolSearch']}")
            for p in problems:
                print(f"  {p}")
            failures += [f"{name}: {p}" for p in hard]
    finally:
        config.unlink(missing_ok=True)
    return failures


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="sonnet")
    opts = parser.parse_args()
    env = server_env()
    failures = claude(env, opts.model)
    print(f"transcripts: {OUT}")
    if failures:
        print("FAILED:\n  " + "\n  ".join(failures))
        sys.exit(1)
    print("live_check: ok")


if __name__ == "__main__":
    main()
