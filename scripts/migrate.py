#!/usr/bin/env python3
"""Applies migrations/*.sql, in filename order, to DATABASE_URL. Run before deploy
(Railway's `preDeployCommand`, see railway.json); every migration here is
idempotent (`CREATE TABLE IF NOT EXISTS`), so running it more than once is safe.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import asyncpg

MIGRATIONS_DIR = Path(__file__).parent.parent / "migrations"


async def main() -> None:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        print("Set DATABASE_URL to the MCP's own Postgres.", file=sys.stderr)
        raise SystemExit(1)

    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not files:
        print(f"No migrations found in {MIGRATIONS_DIR}", file=sys.stderr)
        raise SystemExit(1)

    conn = await asyncpg.connect(database_url)
    try:
        for path in files:
            print(f"Applying {path.name}...")
            await conn.execute(path.read_text())
    finally:
        await conn.close()
    print("Migrations applied.")


if __name__ == "__main__":
    asyncio.run(main())
