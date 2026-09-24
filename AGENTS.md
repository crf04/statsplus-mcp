# StatsPlus MCP agent guide

This repository is the StatsPlus MCP server. It answers Claude's questions about a
Slate, a player's Matchup, his game logs and the user's Targets. It reads only the
StatsPlus backend `/api` and turns those payloads into short, relabelled tool
results. The server trims, sorts and relabels; it never computes a statistic.

## Start here

Run `./scripts/check.sh` as the completion gate for every change. Read
[README.md](README.md) for local setup and Claude Desktop configuration, and
[tests/fixtures/README.md](tests/fixtures/README.md) before you add or change an
`/api` fixture.

## Cross-repository coordination

Observable product outcomes and specs live in the `crf04/statsplus` coordination
repository. This server's contract is crf04/statsplus#91, including its
comments, which revise the tool shapes from crf04/statsplus#80. The card design is
crf04/statsplus#83. Before you change a tool shape, a rank or score convention, or
the endpoints this server calls, read the parent issue and the coordination
repository's agent guide and architecture map. Agree on the change there first.

The backend owns the `/api` contract (its API documentation, docs/API_DOCUMENTATION.md in statsplus-backend).
This server consumes it unchanged. Never ask for a backend change to make a tool
simpler; ask for one only when a number would otherwise be wrong.

## Layout

| Path | Role |
| --- | --- |
| `src/statsplus_mcp/server.py` | Builds the `MCPServer`: the four tools and the `statsplus://vocabulary` resource |
| `src/statsplus_mcp/api.py` | The `/api` client, the endpoint allowlist and the backend error shape |
| `src/statsplus_mcp/auth_local.py` | The owner's Firebase refresh token exchanged for a cached ID token (stdio) |
| `src/statsplus_mcp/vocabulary.py` | Filter labels, Bases, the 1-30 rank scale, rank encoding, score labels, the resource text |
| `src/statsplus_mcp/resolve.py` | Game names and player names mapped to backend identities, or `needs_choice` |
| `src/statsplus_mcp/results.py` | The `CallToolResult` wrapper: text always, `structuredContent` only for MCP Apps clients |
| `src/statsplus_mcp/tools/` | One module per tool, plus `matchup_reading.py`, shared by Slate and Matchup |
| `tests/fixtures/` | `/api` responses built from the backend documentation |
| `tests/fixture_api.py` | An httpx transport that serves those fixtures and records every request |
| `tests/smoke_server.py` | The real server on stdio over the fixture transport, for the smoke test |

## Rules every change keeps

- **Allowlist.** Only `/games/slate`, `/games/matchup`, `/games/game_logs`,
  `/players` and `/user/targets/resolve` may be called. `StatsPlusAPI.get`
  refuses anything else before it sends a request.
- **One rank scale.** Ranks run 1-30, where 1 = allows the most. The backend's
  Matchup ranks (1 = allows the fewest) are flipped to `31 - rank`. Game-log ranges
  are encoded as the frontend encodes them: `[1,N]` -> `N`, `[31-N,30]` -> `-N`,
  and anything else -> `low,high`. Words describe amounts, never quality.
- **No computed statistics.** The only exception is display arithmetic that the
  web app also does in the browser (per 36, games over a line). Whenever the
  structured data carries it, the text must state it too.
- **Text parity.** A tool's text states every value in its structured data. Claude
  reasons from the text, and `tests/parity.py` enforces this.
- **Ids stay server-side.** Game ids and canonical player ids never appear in a
  result.
- **SDK traps (crf04/statsplus#79).** When the cards arrive (crf04/statsplus-mcp#2),
  register the `Apps` UI tools first and build `MCPServer(extensions=[apps])` last.
  Never annotate a tool as returning a bare `dict`.

## Change loop

1. Reproduce the behavior at the narrowest seam: a `tools/*.run` call, or an
   in-process `Client` over `FixtureTransport`.
2. Add or update a test that fails for the behavior you are changing. If you
   change a tool shape, keep the parity test passing.
3. Make the smallest coherent change.
4. Update [README.md](README.md) when configuration or the tool surface changes.
5. Run `./scripts/check.sh`. The change is complete only when the whole command
   passes.

## Gate and run

- Gate: `./scripts/check.sh` runs `ruff check`, `ruff format --check` and `pytest`
  from the repository root. It uses `.venv/bin/python` when that exists.
- Setup: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"` (Python 3.11
  or later).
- Run on stdio: `.venv/bin/statsplus-mcp`, or `.venv/bin/python -m statsplus_mcp`.
  The environment variables are listed in [README.md](README.md).
- Tests never touch the network. The `/api` is served from fixtures, Google's
  token endpoint is mocked, and the stdio smoke test starts `tests/smoke_server.py`.
