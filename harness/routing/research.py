"""Blind evidence review for questions that admit several useful tool sequences."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

# The prompt goes to Claude. Only the reviewer sees the required evidence.
CASES = {
    "lineup": (
        "Compare Jayson Tatum's usage sharing the floor with Derrick White to his usage with White off the floor this season. Include the minutes for each.",
        "Shared usage and minutes",
        "Apart usage and minutes, distinct from the full season",
    ),
    "role": (
        "When Derrick White is out, what changes for Payton Pritchard? I care about both his role in missed games and how often he shoots sharing the floor with White versus playing apart.",
        "Role in games missed versus played, counting team games and appearances correctly",
        "Shot rates and minutes for both floor states",
    ),
    "bench": (
        "Only count minutes Brunson was resting in games he actually played. What was Towns' usage?",
        "Exclude whole games missed or explain why the exact population cannot be isolated",
    ),
    "mixed": (
        "Compare Anunoby's usage alongside Brunson and apart this season, plus his rebounds in every game Brunson missed Dec 17–25, 2026.",
        "Both lineup usage rates and minute counts",
        "All matching dates and rebounds in the requested window",
    ),
    "open": (
        "I'm trying to understand what changes for Stephon Castle without Wembanyama. What stands out?",
        "Relevant change with a comparison and sample size, using any supported approach",
    ),
    "box": (
        "How many assists did Jamal Murray have on Dec 25, 2026? Just that stat.",
        "Assists in the game on the requested date",
    ),
    "starts": (
        "How many of Boston's last five team games did Paul George start? Just the count.",
        "Starts in the last five team games, including games he sat out",
        "Only the requested count",
    ),
}


def repeated_reads(calls: list[dict]) -> int:
    """Count exact successful repeats. The reviewer decides whether a check was useful."""
    reads = [(c["tool"], json.dumps(c["arguments"], sort_keys=True)) for c in calls if not c["failed"]]
    return len(reads) - len(set(reads))


def review(path: Path, case: str, run: dict) -> tuple[list[str], int] | None:
    """First pass writes an anonymous worksheet. Only a fully reviewed run has a score."""
    prompt, *requirements = CASES[case]
    checks = dict.fromkeys([*requirements, "grounded", "limits"])
    sheet = {"prompt": prompt, **run, "checks": checks, "avoidable": None, "notes": ""}
    key = hashlib.sha256((path.name + json.dumps(sheet, sort_keys=True)).encode()).hexdigest()[:16]
    folder = path.parent / "review"
    folder.mkdir(exist_ok=True)
    file = folder / f"{key}.json"
    if not file.exists():
        file.write_text(json.dumps(sheet, indent=2, ensure_ascii=False) + "\n")
        return None

    saved = json.loads(file.read_text())
    grades, avoidable = saved["checks"], saved["avoidable"]
    if any(saved[k] != sheet[k] for k in ("prompt", "answer", "calls")) or grades.keys() != checks.keys():
        raise ValueError(f"{file}: review no longer matches the trial")
    if avoidable is None or None in grades.values():
        return None
    if not all(isinstance(v, bool) for v in grades.values()):
        raise ValueError(f"{file}: checks must be true or false")
    if (
        not isinstance(avoidable, list)
        or any(type(i) is not int or not 1 <= i <= len(run["calls"]) for i in avoidable)
        or len(set(avoidable)) != len(avoidable)
    ):
        raise ValueError(f"{file}: use unique, one-based call numbers for avoidable")
    return [name for name, passed in grades.items() if not passed], len(avoidable)
