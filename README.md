# statsplus-mcp

A Python MCP server that answers StatsPlus questions in Claude from your own
StatsPlus account. It covers a Slate, a player's Matchup, his game logs against
defenses like that one, and your Targets. It reads the StatsPlus backend `/api`
and returns short, relabelled results, and it never computes statistics of its own.

Contract: crf04/statsplus#91 (tool shapes from crf04/statsplus#80, as revised
there). This release is the local, owner-only stdio server (crf04/statsplus-mcp#1).
Cards, remote sign-in and operations come later.

## Tools

Every tool takes an optional Slate `date` (`YYYY-MM-DD`, US Eastern) and defaults
to today.

| Tool | Answers |
| --- | --- |
| `get_slate(date?)` | The Slate's games and its top Season Matchup Score components. Each Base is ranked on its own, and thin components are excluded and counted. |
| `get_matchup(game, date?, player?)` | For a player: the Season score for each market, the component for each Base, and the 1-2 driving Bases with the game-log filter to use (exact or nearest, or the exact `sheet:` row when enabled). Without a player: each team's top scores and the opponent's softest and toughest slices. |
| `query_game_logs(player, vs?, last_n?, season?, date?, market?)` | His game logs, optionally against opponents in a rank range on each filter (`{filter, ranks}` or, when enabled, `{row, ranks}`). Includes the backend's filtered and season averages, with games oldest first. |
| `get_targets(date?)` | Your Targets resolved against the Slate, and the players who fit them. |

Resource `statsplus://vocabulary` holds the glossary, the rank scale, the
Base -> filter table and the shot-zone fallbacks.

Every rank runs **1-30, where 1 = allows the most** of the metric. A nearest
filter ranks a different metric than the Matchup row it came from, so the tools
say so whenever one is used.
Scores are labelled on the value, for example `+9% vs league (favourable)`.
No tool answers picks or probabilities.

## Local setup

Requires Python 3.11 or later.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
./scripts/check.sh           # ruff check, ruff format --check, pytest
```

### Environment

| Variable | Required | Meaning |
| --- | --- | --- |
| `STATSPLUS_API_BASE_URL` | Yes | The StatsPlus backend, for example `https://<backend-host>`. `/api` is appended when it is missing. |
| `STATSPLUS_FIREBASE_API_KEY` | Yes | The StatsPlus Firebase web API key (the web app's public `apiKey`). |
| `STATSPLUS_FIREBASE_REFRESH_TOKEN` | Yes | Your own Firebase refresh token. The server exchanges it at `securetoken.googleapis.com` for an ID token, caches that for about 55 minutes, and sends it as `Authorization: Bearer`. Treat it like a password. |
| `STATSPLUS_GAME_LOGS_DATE_TO` | No | Set to `1` once crf04/statsplus-backend#307 is deployed. `query_game_logs` then sends `date_to` = the day before the Slate date, so the game being asked about is never in its own evidence. While it is off, the result says "no cutoff" and lists the gap under `limits`. |
| `STATSPLUS_SHEET_FILTERS` | No | Set to `1` once crf04/statsplus-backend#308 is deployed. Matchup and Slate drivers then carry their exact Defense Sheet row reference (`sheet:<base>:<row key>`), and `query_game_logs` accepts it as `vs: [{row, ranks}]`, ranking on exactly the Matchup's metric. While it is off (the default), drivers name a readable filter marked `exact` or `nearest filter`, with the reason when it ranks a different metric. |
| `STATSPLUS_LIMIT_PER_MINUTE` | No | Default `20`. The per-uid (Firebase uid remote, `owner` stdio) tool-call cap per rolling minute. A capped call returns `limit_reached` as data, not a transport error. In-process only: correct for a single Railway replica. |
| `STATSPLUS_LIMIT_PER_DAY` | No | Default `300`. The per-uid daily tool-call cap, independent of the per-minute one. |
| `STATSPLUS_CACHE_TODAY_TTL_SECONDS` | No | Default `60`. How long a `get_slate`/`get_matchup` result for today's Slate date stays in the shared cache. A past Slate date is cached indefinitely, since it never changes; `get_targets` and `query_game_logs` are per-user and are never put in this cache. |

The server starts and lists its tools without these variables. A tool call then
reports which variable is missing.

### Operations (crf04/statsplus-mcp#4)

Per-uid limits, a shared response cache and structured logs guard the backend
against fan-out (`get_slate` fetches one Matchup per game) and multiple viewers.
All of it is in-process state, correct for one Railway replica:

- **Limits.** A per-minute and a daily tool-call cap, keyed by the caller (Firebase
  uid remotely, `owner` on stdio). A capped call returns `{"limit_reached": {...}}`
  as ordinary tool-result data, with text Claude can relay; it is never a transport
  error. `STATSPLUS_LIMIT_PER_MINUTE`/`STATSPLUS_LIMIT_PER_DAY` default to `20`/`300`
  pending the demo rehearsal's measured call counts (crf04/statsplus#90/#91).
- **Cache.** Trimmed `get_slate` and `get_matchup` results are shared across every
  viewer, keyed by date (and game, and player). A past Slate date is held
  indefinitely; today's date ("today" in US Eastern, the Slate date convention) is
  held for `STATSPLUS_CACHE_TODAY_TTL_SECONDS` (default 60s). `get_targets` and
  `query_game_logs` are per-user and are never cached.
- **Logs.** One JSON line per tool call to stdout, with a hashed (never raw) uid,
  the tool and its arguments, latency, backend calls made, response size, whether
  the cache was hit, and the outcome (`ok`, `error` or `limit`). No third party, no
  durable storage.

### Claude Desktop

**Quit Claude Desktop completely before you edit its config.** Desktop rewrites
`claude_desktop_config.json` when it quits, so any edit made while it runs is
lost (crf04/statsplus#79). On macOS, use Claude -> Quit (Cmd+Q), not just closing
the window. On Windows, quit it from the system tray.

The config file is at:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Add the server under `mcpServers`, using absolute paths:

```json
{
  "mcpServers": {
    "statsplus": {
      "command": "/ABS/PATH/statsplus-mcp/.venv/bin/statsplus-mcp",
      "env": {
        "STATSPLUS_API_BASE_URL": "https://<backend-host>",
        "STATSPLUS_FIREBASE_API_KEY": "<firebase-web-api-key>",
        "STATSPLUS_FIREBASE_REFRESH_TOKEN": "<your-refresh-token>",
        "STATSPLUS_GAME_LOGS_DATE_TO": "0",
        "STATSPLUS_SHEET_FILTERS": "0"
      }
    }
  }
}
```

Reopen Desktop and check that the four StatsPlus tools appear in the tools menu.
Then try:

1. "What's on the April 10 slate?"
2. "How's Cade Cunningham's matchup against Charlotte?"
3. "Show his game logs against defenses like that."
4. "Do any of my Targets hit that night?"

## Known gaps

The backend reports no game count for season averages and no per-game opponent
rank, and game-log rows have no win/loss column. It matches a misspelt player name
to the closest name without saying whom it picked, so game logs for a name that is
not exactly in the StatsPlus player list are shown as the closest match, with
suggestions. The tools say so rather than fill them in. See [AGENTS.md](AGENTS.md#known-gaps).

## Development

See [AGENTS.md](AGENTS.md) for the layout, the rules every change keeps and the
change loop. Tests run offline against fixtures that are built from the backend
documentation ([tests/fixtures/README.md](tests/fixtures/README.md)).
