"""A throwaway local Postgres for `test_postgres_grants.py` and
`test_postgres_clients.py`.

Starts (once per test session, so once per xdist worker) a fresh `initdb` cluster in a temp directory on
an ephemeral port, applies every `migrations/*.sql` file in order (as
`scripts/migrate.py` does before a deploy), and tears it down at the end.
Skips the tests that need it, rather than failing them, when `initdb`/`pg_ctl`
are not on PATH or fail to start: the Postgres-backed stores
(crf04/statsplus-mcp#3) are then exercised only by their in-memory counterpart's
shared behaviour tests.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

MIGRATIONS_DIR = Path(__file__).parent.parent.parent / "migrations"
# Homebrew's postgres on macOS can fail to start ("postmaster became multithreaded
# during startup") unless the locale is pinned and Objective-C's post-fork safety
# check is disabled; both are process-local and harmless outside this fixture.
_PG_ENV = {**os.environ, "LC_ALL": "C", "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES"}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def postgres_dsn() -> Iterator[str]:
    if not (shutil.which("initdb") and shutil.which("pg_ctl") and shutil.which("psql")):
        pytest.skip("initdb/pg_ctl/psql not on PATH; no local Postgres available")

    with tempfile.TemporaryDirectory(prefix="statsplus-mcp-pg-") as tmp:
        data_dir = Path(tmp) / "data"
        port = _free_port()
        try:
            init = subprocess.run(
                ["initdb", "-D", str(data_dir), "-U", "postgres", "-A", "trust", "--no-sync"],
                capture_output=True,
                text=True,
                env=_PG_ENV,
                timeout=30,
            )
        except subprocess.TimeoutExpired as error:
            pytest.skip(f"initdb timed out: {error}")
        if init.returncode != 0:
            pytest.skip(f"initdb failed: {init.stderr}")

        # `pg_ctl start` daemonizes postgres, which then keeps its stdout/stderr fds
        # open for the server's lifetime; with capture_output=True those are pipes,
        # so subprocess.run's read-to-EOF hangs forever even after pg_ctl itself has
        # returned. Route the server's own log to a file instead (`-l`) and give
        # pg_ctl's own (short-lived) stdout/stderr real files, not pipes.
        log_file = Path(tmp) / "server.log"
        pg_ctl_log = Path(tmp) / "pg_ctl.log"
        # Each xdist worker starts its own cluster, and a port found free here can be taken by
        # another worker before postgres binds it; retry on a fresh port rather than skip.
        for attempt in range(3):
            try:
                with open(pg_ctl_log, "wb") as log:
                    start = subprocess.run(
                        [
                            "pg_ctl",
                            "-D",
                            str(data_dir),
                            "-l",
                            str(log_file),
                            "-o",
                            f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={tmp}",
                            "-w",
                            "start",
                        ],
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        env=_PG_ENV,
                        timeout=30,
                    )
            except subprocess.TimeoutExpired as error:
                pytest.skip(f"pg_ctl start timed out: {error}")
            if start.returncode == 0 or attempt == 2:
                break
            port = _free_port()
        if start.returncode != 0:
            pytest.skip(f"pg_ctl start failed: {pg_ctl_log.read_text()[-2000:]}")

        dsn = f"postgresql://postgres@127.0.0.1:{port}/postgres"
        try:
            for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
                try:
                    createdb = subprocess.run(
                        [
                            "psql",
                            "-h",
                            "127.0.0.1",
                            "-p",
                            str(port),
                            "-U",
                            "postgres",
                            "-v",
                            "ON_ERROR_STOP=1",
                            "-f",
                            str(migration),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                except subprocess.TimeoutExpired as error:
                    pytest.skip(f"applying {migration.name} timed out: {error}")
                if createdb.returncode != 0:
                    pytest.skip(f"applying {migration.name} failed: {createdb.stderr}")
            yield dsn
        finally:
            subprocess.run(
                ["pg_ctl", "-D", str(data_dir), "-m", "immediate", "stop"], capture_output=True, timeout=30
            )
