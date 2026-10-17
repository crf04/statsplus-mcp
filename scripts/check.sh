#!/usr/bin/env bash
# Completion gate: lint, format check and the offline test suite.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -x .venv/bin/python ]]; then
    PYTHON_BIN=".venv/bin/python"
else
    PYTHON_BIN="${PYTHON:-python3}"
fi

"$PYTHON_BIN" -m ruff check src tests harness scripts
"$PYTHON_BIN" -m ruff format --check src tests harness scripts
"$PYTHON_BIN" -m pytest -n auto
