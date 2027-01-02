# StatsPlus MCP agent guide

This repository is the StatsPlus MCP server. It answers Claude's questions about
CourtAI data by reading the StatsPlus backend `/api` and turning those payloads
into short, relabelled tool results; [README.md](README.md#tools) lists the
tools. The server trims, sorts and relabels; it never computes a statistic. Its
only writes are the three creates (`save_target`, `save_filter_set`,
`publish_report`), the edit and delete of one saved Target (`update_target`,
`delete_target`, crf04/statsplus#600), one item per call and only when the user
asks, and the caller's own watchlist (`watch_players`, `unwatch_players`, and
`get_changes` recording the last check). Nothing edits or deletes a Saved Filter
Set or a report.

## Start here

Run `./scripts/check.sh` as the completion gate for every change. Read
[README.md](README.md) for local setup and Claude Desktop configuration, and
[tests/fixtures/README.md](tests/fixtures/README.md) before you add or change an
`/api` fixture. Each module's docstring describes what it owns; read it before
changing the module.

## Cross-repository coordination

Observable product outcomes and specs live in the `crf04/statsplus` coordination
repository. This server's contract is crf04/statsplus#91, including its
comments, which revise the tool shapes from crf04/statsplus#80. The card design is
crf04/statsplus#83. Before you change a tool shape, a rank or score convention, or
the endpoints this server calls, read the parent issue and the coordination
repository's agent guide and architecture map. Agree on the change there first.

The backend owns the `/api` contract (its API documentation, docs/API_DOCUMENTATION.md in statsplus-backend).
This server consumes it unchanged. Ask for a backend change only when a number
would otherwise be wrong, never to make a tool simpler.

## Layout

| Path | Role |
| --- | --- |
| `src/statsplus_mcp/server.py` | Builds the `MCPServer`: tool registration, annotations, the vocabulary resource; `call()` owns limits -> cache -> run -> log for every tool call |
| `src/statsplus_mcp/descriptions.py` | The server instructions and every tool's description |
| `src/statsplus_mcp/api.py` | The `/api` client, `ALLOWED_ENDPOINTS`, the backend error shape |
| `src/statsplus_mcp/tools/` | One module per tool, plus shared readers (`matchup_reading`, `line_prices`, `backtest_record`, `save`) |
| `src/statsplus_mcp/vocabulary.py` | Filter labels, Bases, the 1-30 rank scale, score labels, the resource text |
| `src/statsplus_mcp/resolve.py` | Game and player names mapped to backend identities, or `needs_choice` |
| `src/statsplus_mcp/results.py` | The `CallToolResult` wrapper: text, `structuredContent`, card-only `_meta` |
| `src/statsplus_mcp/provenance.py` | The backend `provenance` block, the as-of footer, the cards' `data_age` |
| `src/statsplus_mcp/season_choice.py` | The Selected Season and CourtAI's default season, and their wording |
| `src/statsplus_mcp/web_app.py`, `filter_set.py` | The web app's URL vocabulary and Filter Set translation |
| `src/statsplus_mcp/web_cards.py` | The Report Builder's preview and publish routes on the remote server |
| `src/statsplus_mcp/fan_out.py` | Side-by-side requests where the first failure cancels the rest |
| `src/statsplus_mcp/skills.py`, `skills/` | The Skills extension and the served skills (`courtai-injury-brief/` is that skill's only copy) |
| `src/statsplus_mcp/cards/` | The `ui://` cards, with `shared.css`/`bridge.js` (and `record.*`) inlined at serve time |
| `src/statsplus_mcp/ops/` | Per-uid limits, the shared Slate/Matchup cache, the account-gate memo, the tool-call log |
| `src/statsplus_mcp/remote/` | The Streamable HTTP server and its OAuth authorization server and Postgres stores |
| `src/statsplus_mcp/auth_local.py`, `firebase_tokens.py`, `envutil.py` | stdio auth, the Firebase token exchange, env-var parsers |
| `migrations/`, `scripts/migrate.py` | Idempotent SQL, applied before every GitHub-sourced deploy (`railway.json`); a `railway up` upload skips it |
| `tests/fixtures/`, `tests/fixture_api.py` | `/api` responses from the backend docs, and the transport that serves them |
| `tests/remote/` | Remote-server tests; the Postgres store tests run a throwaway local cluster |
| `harness/` | Renders the served cards through the official MCP Apps host bridge; see [harness/README.md](harness/README.md) |

## Rules every change keeps

- **Allowlist.** `StatsPlusAPI` calls only `api.ALLOWED_ENDPOINTS`, each as its own
  method and path, and refuses anything else before sending; tests pin the set.
  Writes go only through the creates, the caller's own watchlist and the one
  saved-Target `PATCH` and `DELETE /user/targets/<id>`, all in `GATED_ENDPOINTS`,
  plus the ungated usage event. The `<id>` template matches a positive integer
  only, and `tests/test_api.py` pins that no other user route takes PATCH or
  DELETE. Never add PUT, or another PATCH or DELETE. Every request carries
  `X-CourtAI-Client: mcp`.
- **One rank direction.** Ranks run 1-30, where 30 = allows the most (1 = allows
  the fewest), as the backend and web app use (crf04/statsplus#121). Matchup
  ranks pass through unchanged. A game-log range `[low, high]` is sent as the
  backend's highest-value-first positions, `rank_filter[]=31-high,31-low`
  (`[23,30]` -> `1,8`). Never send `-N`: it selects different teams when a filter
  ranks fewer than 30 teams. Words describe amounts, never quality.
- **Exact or nearest filter.** A Matchup or Slate driver chains into
  `query_game_logs` with its exact Defense Sheet row (`sheet:<base>:<row key>`,
  behind `STATSPLUS_SHEET_FILTERS=1`; play-type labels always send
  `sheet:play_types:<Key>:PTS`). Otherwise it carries the readable-label filter,
  marked `exact` only when that filter ranks the row's own Season per-48 metric,
  and `nearest` with the reason in words (`vocabulary.filter_for_row`). Never call
  a nearest filter the same scale as the Matchup rank.
- **Cutoff.** A Slate date `D` sends `date_to = D - 1` (behind
  `STATSPLUS_GAME_LOGS_DATE_TO`), so a game is never inside its own evidence.
- **Players in game logs.** Names go straight to `/games/game_logs`, which
  resolves them; `/players` lists only current-season players with play-type
  Diet facts, so it is never a gate. The backend silently fuzzy-matches, so a
  name not exactly (case- and accent-insensitively) in `/players` is presented as
  "the closest match to" it with up to 3 suggestions, never as the player the
  logs belong to.
- **No computed statistics.** The only exceptions are display arithmetic the web
  app also does in the browser (per 36, games over a line, the Backtest margins
  ported in `tools/backtest_record.py`), a Matchup driver's contribution
  (`matchup_reading.drivers_for`), and `get_board`'s no-vig percent from one
  cell's own two prices. CourtAI never says to bet. Whenever the structured data
  carries a value, the text states it too.
- **Line priority (crf04/statsplus#180).** A game-log answer leads with a line: a
  line the user names; else the line day's posted line (`line.source` =
  `posted_line`); else each game's closing line for the charted stat
  (`closing_lines[market]`, or for PTS `closing_line` on a row without that key)
  where usable and the season average rounded to 1 decimal for the rest
  (`line.source` = `closing`, `line.value` null); else the season average.
  `closing: true` (crf04/statsplus#429) counts only each game's own close, over
  any posted line, and leaves the rest out (`line.uncounted_games`).
  `tests/test_game_log_closing_lines.py` and `test_game_log_closing_markets.py`
  pin the fields.
- **Text parity.** A tool's text states every value in its structured data;
  Claude reasons from the text, and `tests/parity.py` enforces this. The
  exemptions are listed there (`provenance`, `matchup_generation`, `data_age`,
  `get_board`'s `no_vig` and `moves`). Never repeat a full Matchup block per
  Slate game: fifteen overflow the result cap. Key `matchup_generation` on
  `provenance.read_identity`, never on the whole entry (fifteen reads a second
  apart list every Publication fifteen times) or on `stream_key` alone (a
  correction between two games ties the second to the first's Publication).
- **Ids stay server-side.** Game ids and canonical player ids never appear in a
  result, except the player id a `needs_choice` gives to tell apart two namesakes
  on one team (`resolve.namesake_choice`).
- **Card-only `_meta`.** The Targets and Backtest cards' per-game record goes only
  in `_meta["courtai/record"]`, the Targets card's Targets in full in
  `_meta["courtai/targets"]` (crf04/statsplus#621), and the `get_spot` card's data, game rows
  included, only in `_meta["courtai/spot"]`, the `get_minutes` card's lineups in
  `_meta["courtai/minutes"]`, the `get_board` hit rates card's rows in `_meta["courtai/board"]`, and the
  position card's every stat in `_meta["courtai/positions"]` (crf04/statsplus#668: the text states the asked or
  main stats and names the rest; the too-thin mark is the web app's, on the card only)
  (`ToolOutput.meta`), sent to MCP
  Apps clients only, never in `structuredContent`; the text states every summary
  figure.
- **SDK traps (crf04/statsplus#79).** Register every card tool with
  `apps.tool(resource_uri=...)` before `MCPServer(extensions=[apps])` is built; a
  UI tool registered afterwards is silently dropped. Every tool returns a
  `CallToolResult` built by `results.to_result`; a tool annotated `-> dict`
  silently gets no `structuredContent`.

## Cards

Cards render `structuredContent` (the Targets and Backtest cards also
`_meta["courtai/record"]`, the Targets card its rows from `_meta["courtai/targets"]`, the `get_spot` card `_meta["courtai/spot"]`, the `get_minutes` card
`_meta["courtai/minutes"]`, the `get_board` hit rates card `_meta["courtai/board"]`, drawn only for `record`, the position card `_meta["courtai/positions"]`, drawn only
for a position Base); the tool text states every fact a card shows, so a
non-Apps client reads the same answer.

- A result with no view draws nothing at zero height, never a "No … data."
  line: an Apps host mounts the card for every call (crf04/statsplus#550). Only
  answers that set `ToolOutput.card` carry the card line.
- Cards are self-contained: no CDN and no dependency beyond the inlined shared
  files. The one network read is the Google Fonts stylesheet declared in
  `server.FONT_CSP`; without it they fall back to a system face.
- `results.CARD_LINE` tells the assistant to answer at once. A tool whose answer
  may need further calls first sets `ToolOutput.card_line` instead (`get_spot`, `get_minutes`).
- Render defensively: a field the tool documents as nullable can be null.
- Show the tool's precomputed `display` block rather than recomputing in JS, so
  card and text match exactly. The one exception is the posted-line source
  picker (crf04/statsplus#274, #384), which recounts games over the chosen line
  with the server's rule (strictly greater, a missing stat counts as 0); the
  `get_spot` card's posted lines do the same. The `get_board` hit rates card
  sorts and colours rows by each window's share over (crf04/statsplus#656), but
  shows only the text's own counts.
- When a card changes, run the [harness](harness/README.md) alongside the gate;
  `./scripts/check.sh` does not run it.

## Known gaps

These are backend facts, not MCP choices. Never fill them with invented values;
the text and `limits` state them.

- `games[].opp_rank` is the opponent's whole-season rank as of today in the
  charted stat only, never a past date's or a `vs` filter's rank, and null for a
  combo. A `vs` filter's rank is `games[].vs_ranks`, absent when the backend
  does not send it. The Slate and Matchup Defense Sheet ranks cover only that
  Slate's teams at that date's snapshot, so they are not copied into game logs.
- `applied.teams_matched` lists only the matched opponents he faced.
- `/games/game_logs` does not echo whom it resolved `player_name` to.
- Game-log rows have no win/loss or score column, so games show no result.

## Change loop

1. Reproduce the behavior at the narrowest seam: a `tools/*.run` call, or an
   in-process `Client` over `FixtureTransport`.
2. Add or update a test that fails for the behavior you are changing. If you
   change a tool shape, keep the parity test passing.
3. Make the smallest coherent change.
4. Update [README.md](README.md) when configuration or the tool surface changes.
5. Run `./scripts/check.sh`. The change is complete only when the whole command
   passes.

### Adding a tool

A new tool lands in every one of these places. `tests/test_tool_docs.py` fails
when a registered tool is missing from the README table or the server
instructions; the rest are checked only by review.

- Registration in `src/statsplus_mcp/server.py`: through `apps.tool(...)`
  before `MCPServer(...)` when it has a card, otherwise added to the built
  server (see the module docstring's SDK traps).
- Its description and its line in the instructions' "Which tool" list, both in
  `src/statsplus_mcp/descriptions.py`: when to use it, what to use instead, and
  its rules. What the answer holds is the answer's to say, and what an argument
  takes is its `Field`'s. Add its question to `harness/routing/questions.py`, and
  run that eval for any change to a description or the instructions.
- Its row in the README [Tools](README.md#tools) table, and its place in the
  README's list of tools that render a card and tools that stay text-only.
  Name it in the README's `date` exceptions when it takes no Slate `date`.
- Each backend route it reads in `ALLOWED_ENDPOINTS` in
  `src/statsplus_mcp/api.py`.
- A fixture from a real backend response, served by `tests/fixture_api.py` and
  indexed in [tests/fixtures/README.md](tests/fixtures/README.md).
- Its call in `CALLS` in `tests/test_tools.py`, so the parity and size tests
  cover it.
- The tool set and count in `tests/test_smoke_stdio.py`.
- The web app's Connect page, `src/connect/capabilityData.js` in
  crf04/statsplus-frontend, in a pull request of its own there.

## Gate and run

- Gate: `./scripts/check.sh` runs `ruff check`, `ruff format --check` and `pytest`
  from the repository root, using `.venv/bin/python` when it exists.
- Setup: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"` (Python 3.11
  or later).
- Run on stdio: `.venv/bin/statsplus-mcp`. Run remote:
  `.venv/bin/statsplus-mcp-remote`, after `.venv/bin/python scripts/migrate.py`
  against `DATABASE_URL`. [README.md](README.md) lists the environment variables.
- Tests never touch the network: `/api` comes from fixtures and Google's token
  endpoint is mocked. The exception is the `tests/remote/test_postgres_*.py`
  suites, which start a throwaway local Postgres (`initdb`/`pg_ctl` on `PATH`) and
  skip themselves when it is missing; the in-memory store tests then cover
  those stores alone for that run.
