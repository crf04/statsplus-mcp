"""Entry point for the stdio smoke test: the real server, with /api served from tests/fixtures.

Run as a subprocess by test_smoke_stdio.py. It never touches the network.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from fixture_api import TODAY, FixtureTransport, make_api
from statsplus_mcp.server import build_server

if __name__ == "__main__":
    transport = FixtureTransport()
    build_server(lambda: make_api(transport), today=lambda: TODAY, sheet_filters=False).run()
