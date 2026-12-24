# StatsPlus MCP agent guide

This repository is the StatsPlus MCP server. It answers Claude's questions about a
Slate, a player's Matchup, his game logs, his past seasons' stats, rotations and minutes, CourtAI's own minutes read for a Slate date, the injury report and its Injury
Scenarios, on/off splits, every posted line for one market across a Slate or every market in one game, every
team's defense ranks in one Defense Sheet Base, one player's spot against his line, several players' game logs
at once, what changed for the user's watched players, the user's Targets and their Backtests, and Draft Target Backtests. It reads the
StatsPlus backend `/api` and turns those payloads into short, relabelled tool
results. The server trims, sorts and relabels; it never computes a statistic. Its
only writes are three creates, `save_target` and `save_filter_set`, each one item
and only when the user asks (crf04/statsplus#255), and `publish_report`, one public
CourtAI report whose card calls it reruns as the caller first (crf04/statsplus#342),
plus the caller's own watchlist: `watch_players` and `unwatch_players` add and remove
players, and `get_changes` records the caller's last check (crf04/statsplus#558).
Nothing else edits or deletes.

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
| `src/statsplus_mcp/server.py` | Builds the `MCPServer`: the sixteen read tools (eight with a `ui://` card; `get_injury_scenarios`, `get_season_stats`, `get_board`, `get_defense_ranks`, `get_spot`, `get_minutes`, `get_watchlist` and `get_changes` have none; `get_changes` is annotated `CHECK`, a write that is neither destructive nor idempotent, since each call records the caller's last check, and `get_rotation`'s card shows one game or a team's split) the three create-only tools `save_target`, `save_filter_set` and `publish_report` (annotated `SAVE`, no card) and the watchlist edits `watch_players` and `unwatch_players` (`WATCH` and `UNWATCH`: idempotent writes, the removal destructive; every other tool is `READ_ONLY`; `publish_report` reruns each report card call through the same `*_output` function and argument model as the tool it names, and takes each card's name and HTML from the card registration table) and the `statsplus://vocabulary` resource. Its `call()` dispatch owns limits -> cache -> run -> log for every tool call, and takes the remote server's OAuth kwargs: `auth_server_provider` and `auth` pass through to `MCPServer`, while `auth_errors` and `auth_error_text` are used in `call()` to turn the remote's own auth exception into the call's error text |
| `src/statsplus_mcp/api.py` | The `/api` client, the endpoint allowlist and the backend error shape |
| `src/statsplus_mcp/envutil.py` | The env-var parsers (`flag`, `required`, `env_int`, `env_float`) shared by `api.Settings`, `remote.settings.RemoteSettings` and `ops`' settings |
| `src/statsplus_mcp/auth_local.py` | The owner's Firebase refresh token exchanged for a cached ID token (stdio) |
| `src/statsplus_mcp/firebase_tokens.py` | The Firebase Secure Token refresh-exchange and its ~55-minute ID-token cache, shared by `auth_local.py` and `remote/token_provider.py` |
| `src/statsplus_mcp/__main__.py` | `python -m statsplus_mcp` entry point; calls `server.main` |
| `src/statsplus_mcp/vocabulary.py` | Filter labels, Bases, the 1-30 rank scale, rank encoding, score labels, the resource text |
| `src/statsplus_mcp/resolve.py` | Game names and player names mapped to backend identities, or `needs_choice` |
| `src/statsplus_mcp/results.py` | The `CallToolResult` wrapper: text always (with the as-of footer), `structuredContent` and card-only `_meta` (`ToolOutput.meta`) only for MCP Apps clients |
| `src/statsplus_mcp/provenance.py` | The backend `provenance` block read from an `/api` body, the as-of footer rendered from it (crf04/statsplus#107), and the cards' one-line `data_age` (crf04/statsplus#155); freshness labels are the backend's, never computed here |
| `src/statsplus_mcp/season_choice.py` | A Selected Season (crf04/statsplus#330) and CourtAI's default season (crf04/statsplus#348): `page_default`, the web app's `pageDefaultSeason` over `/games/seasons` (the newest offered season not after a ceiling, when newer than the Published Season; `server.py` reads it per call, behind each tool's own input checks, for `get_slate`, `get_matchup`, the game-log tools, `get_targets` and `backtest_draft_target`, and a failed read names no season); the backend's `season_context` with that default, and every answer's `season_choice`, stated in its own text so it survives a hidden footer (chosen in place of the default, or the default while it is not the Published Season, each trailing input's season and `team_games` or "sample not reported", never a cutoff; game logs add his sample) and the words for a selected season's `503 season_unavailable` and for `400 season_after_game` (later evidence for an earlier game), `refuses_default` and `fallback_words`, the Targets tools' read again with no season named when the backend refuses their default (crf04/statsplus#446), and for an Unscheduled Matchup whose backend still refuses `season` as `400 invalid_input` (never retried without it); `get_matchup` and `get_slate` send `season` on every Slate, Matchup and Unscheduled Matchup request they make and key the shared cache on it; the footer labels streams against the selected season (`provenance.footer_lines`) |
| `src/statsplus_mcp/web_app.py` | The web app's URL vocabulary (statsplus-frontend `src/filterUtils.js`): the Filter Set's canonical parameter order and encoding, the Log Workspace's `line_type` codes and `line` format, and `log_workspace_url`, the link `query_game_logs` and `save_filter_set` return (crf04/statsplus#285: the charted stat and a named line ride the link; a stat the web app cannot chart carries neither) |
| `src/statsplus_mcp/web_cards.py` | The Report Builder's routes (crf04/statsplus#382, contract in [crf04/statsplus report-builder-cards.md](https://github.com/crf04/statsplus/blob/main/docs/contracts/report-builder-cards.md)): `POST /web/cards/preview` and `POST /web/reports` on the remote server, CORS for the web origins only. Each verifies the browser's Firebase ID token, passes the backend's account gate, and runs the card tools as that user through `publish_report`'s own rerun code (`reports.prepare_calls`/`run_calls`, `ops/caller.py` makes the server's `api()` and `caller_uid()` that user's); a publish posts `publish_report`'s body with `origin: builder` |
| `src/statsplus_mcp/filter_set.py` | A Log Workspace Filter Set in the web app's parameter names (statsplus-frontend `buildParams`) as `query_game_logs` args: a table from each web parameter to its argument, ranks mirrored from positions onto the 1-30 scale, `sheet:` tokens (play types included) as `row`, `FG3M`/`USG_PCT` as `3PM`/`USG%`; a filter a Card cannot draw (the playtype rating) is refused naming its field |
| `src/statsplus_mcp/tools/` | One module per tool (`rotation.py` is `get_rotation`, crf04/statsplus#223, with its one-game view, crf04/statsplus#233; `season_stats.py` is `get_season_stats`, crf04/statsplus#277: a past season's totals and per-game averages, the season's rows held in a per-process `SeasonRowsCache`; `defense_ranks.py` is `get_defense_ranks`, crf04/statsplus#473: every team's rank, value and % vs league in each row of one Defense Sheet Base, worded and chained by `row_metric`/`chain_filter` as `get_matchup` words the same row, whole rows up to a budget and the rest named; `board.py` is `get_board`, crf04/statsplus#373: one market's posted lines pivoted into a table per game, paged by a stateless cursor, or one game's every market in one call, crf04/statsplus#465, with each two-sided cell's no-vig percent, crf04/statsplus#490); `board_moves.py` is its sportsbook line history behind `moves: true`, crf04/statsplus#491: each changed book cell's opening and previous values, each book's pulled lines, times in US Eastern; `spot.py` is `get_spot`, crf04/statsplus#557: one player and market on a Slate date in four sections, composed in-process from the `*_output` functions behind get_board, get_rotation, get_injuries, get_matchup and query_game_logs (`server.py` passes them as `spot.Reads`), each read started as soon as what it needs has answered (the board and Matchup on the team from whichever of his logs and rotation names it first), each section naming its drill-in calls and a failed read said to be unavailable while the others answer, and his read from the date's Minutes Slate in the minutes section when one is stored (`minutes.projection`, the section unchanged when none is); `minutes.py` is `get_minutes`, crf04/statsplus#574 (contract in [crf04/statsplus minutes-slates.md](https://github.com/crf04/statsplus/blob/main/docs/contracts/minutes-slates.md), B and C): every document field read in its one parsing section into frozen dataclasses, `projection` the one lookup of a player's read (case 0 and each case that moves him, names matched by `resolve.resolve_player`) that get_spot shares, scenario 0 in full and every other case as the teammates whose minutes move, each number worded as CourtAI's minutes read, and an answer past the result cap cut down until it fits (later teams named with the call that reads each, then fewer sit cases, then clipped text, then numbers-only structured content; a broad name lists 30 players); `game_logs_players.py` is `query_game_logs` with `players`, crf04/statsplus#557: each player read as his own call reads him, at most four at a time, one summary row each (`summary`, which `get_spot` shares) and his game rows trimmed evenly under the result cap; `watchlist.py` is `get_watchlist`, `watch_players`, `unwatch_players` and `get_changes`, crf04/statsplus#558 (contract in [crf04/statsplus watchlist-changes.md](https://github.com/crf04/statsplus/blob/main/docs/contracts/watchlist-changes.md)): every backend field read in its one parsing section, each change relabelled with its drill-in call (`get_injury_scenarios` for the team's game, `get_spot` and `get_board` for a line), 'Name (TEAM)' resolved first through the read-only `GET /injuries?player=` lookup (the contract's resolver) and sent as the id of the one player on TEAM, or never sent, and `get_changes`' whole result (text and structured content) kept under the result cap, the rest named with the `from_check` and `players` call that re-reads that exact answer and records nothing, plus `reports.py` (`publish_report`, crf04/statsplus#342: the `Report` and `Call` models with the contract's limits, and the rerun-then-`POST /user/reports` flow), `save.py` (the two create-only tools: `save_target` shares `backtest.build_draft` with `backtest_draft_target`, and `save_filter_set` shares `game_logs._plan`, `_fetch` and `filter_set_params` with `query_game_logs` and writes the query string with `web_app.canonical_query_string`), `matchup_reading.py`, shared by Slate and Matchup, `line_prices.py`, the provider and sportsbook lines with their American-odds prices shared by Matchup and game logs (crf04/statsplus#265: quoted as posted, never a probability, value or edge) and the provider and book display names, and `backtest_record.py`, the web app's Backtest arithmetic (statsplus-frontend `statValues.js`/`TargetRecord.js`) and card record shared by `get_targets` and `backtest_draft_target` |
| `src/statsplus_mcp/cards/` | The Slate, Matchup and Game-log `ui://` cards (crf04/statsplus-mcp#2), the injury report card (`injuries.html`, crf04/statsplus#230), the on/off heat-table card (`on-off.html`, crf04/statsplus#229), the one-game rotation card (`rotation.html`, crf04/statsplus#233: wider than 520 px the two teams side by side, at 520 px or narrower stacked with players under 10 minutes folded; a team's `without`/`with` split, crf04/statsplus#550, draws each player's minutes in the other and the asked games by minute change) and the Targets (`targets.html`, T2) and Backtest (`backtest.html`, B1) cards (crf04/statsplus#154): `shared.css` and `bridge.js` are inlined into each card at serve time, and `record.css`/`record.js` (the web app's Target record) into the Targets and Backtest cards |
| `src/statsplus_mcp/skills.py` | The Skills extension (`io.modelcontextprotocol/skills`, crf04/statsplus#523), passed to `MCPServer(extensions=...)` beside `apps`: one registry built at construction from the folders under `src/statsplus_mcp/skills/` (each skill's SKILL.md frontmatter and every file's URI, `sha256:` digest and size, SKILL.md first) that `skills/list` and `skills/get` read, and each file as a `text/markdown` resource at `skill://<name>/<path>`; it refuses to build when a SKILL.md has no frontmatter or names another folder |
| `src/statsplus_mcp/skills/` | The served skills, one folder each; `courtai-injury-brief/` is that skill's only copy (moved from crf04/statsplus `share/`). `scripts/package-skill.py` packs it into the zip the web app's download page serves |
| `src/statsplus_mcp/ops/` | Per-uid limits (`limits.py`; its `InFlight` lets one caller's Draft Backtests reach the backend at most four at a time, and a backend `429 rate_limited` is logged and posted as `limit`), the shared Slate/Matchup cache, which also holds get_matchup's Slate, each game's `/games/matchup` payload and the `/players` list for every player and caller, get_board's `/games/board` payloads (keyed on the whole query) and the `/games/seasons` list, one read per payload at a time, served to a caller who did not read it only as the backend would serve them, with no answer held past the first payload it was built from (`cache.py`, crf04/statsplus-mcp#168), the per-uid access memo that gates every cache hit on the backend's account gate (`access.py`; a waitlisted caller is never served another caller's warmed result) and the structured tool-call log (`call_log.py`), wired into `server.py`'s dispatch (crf04/statsplus-mcp#4). The same dispatch exit also posts the call's usage event in the background (`api.post_usage_event`: tool, outcome with `ok` refined to `needs_choice` when the result carries a `needs_choice` list, latency; 3 s bound, never retried, every failure swallowed; crf04/statsplus#261) |
| `src/statsplus_mcp/remote/` | The remote (Streamable HTTP) server (crf04/statsplus-mcp#3): `app.py` builds it over `server.build_server`; `provider.py` is the OAuth authorization server (DCR, `/authorize` -> `/login`, the token endpoint); `request_limits.py` is the per-IP token-bucket limiter and body-size cap on `/register`, `/authorize`, `/login/callback` and `/token` (client IP = the right-most `X-Forwarded-For` entry, the one Railway's proxy appends); `issuer_identification.py` adds RFC 9207 issuer identification (the discovery flag and `iss` on `/authorize` redirects) to the SDK's own routes; `legacy_hosts.py` makes discovery on an earlier URL (`STATSPLUS_LEGACY_ISSUER_URLS`) name that URL's resource; `login.py` serves the Firebase sign-in page; `firebase.py` verifies ID tokens against Google's JWKS; `grants.py`/`postgres_grants.py`, `clients.py`/`postgres_clients.py` and `issued_tokens.py`/`postgres_issued_tokens.py` are the grant, DCR-client and issued access-token/authorization-code stores (`GrantStore`/`ClientStore`/`IssuedTokenStore`, each with an in-memory test impl and the Postgres one Railway runs, sharing one pool; issued tokens are keyed by hash and go with their grant, so a deploy signs nobody out, crf04/statsplus#272); `token_provider.py` is the per-grant `TokenProvider` for `/api`; `crypto.py` encrypts/hashes what those stores hold at rest; `oauth_models.py`/`tokens.py`/`settings.py` are the SDK model subclasses, random-token generation and env-var configuration |
| `migrations/` | `*.sql`, applied in filename order by `scripts/migrate.py`; each is idempotent (`CREATE TABLE IF NOT EXISTS`) |
| `scripts/migrate.py` | Applies `migrations/*.sql` to `DATABASE_URL`; runs before every GitHub-sourced deploy (`railway.json`'s `preDeployCommand`); a `railway up` upload skips it, see [Deploying](README.md#deploying-railway) |
| `railway.json`, `runtime.txt` | Railway's deploy config for `statsplus-mcp-remote` (build, pre-deploy migration, start command, restart policy) and its Python version |
| `tests/fixtures/` | `/api` responses built from the backend documentation |
| `tests/fixture_api.py` | An httpx transport that serves those fixtures and records every request, and `full_slate`, the 15-game Slate, and `selection_api`, the Slate and Matchups with 2026-27 chosen, that the tests and `harness/build_fixtures.py` share |
| `tests/smoke_server.py` | The real server on stdio over the fixture transport, for the smoke test |
| `tests/remote/` | Tests for `src/statsplus_mcp/remote/`: `conftest.py`'s `postgres_dsn` fixture is a throwaway local Postgres cluster for `test_postgres_grants.py`/`test_postgres_clients.py`/`test_postgres_issued_tokens.py`/`test_postgres_provider.py`; `*_store_behavior.py` are the behavior suites both the in-memory and Postgres store run; `test_app_http.py`/`test_app_tool_calls.py` exercise the built app end to end over an in-process ASGI transport |
| `harness/` | Renders the served cards through the official MCP Apps host bridge; see [Cards](#cards) |
| `harness/host.js` | `window.mountCard`: builds the real `AppBridge` host side (theme/size CSS variables, message log) around an iframe, bundled by esbuild into `host.bundle.js` |
| `tests/card_js.py` | Runs a served card's scripts under Node with a stubbed browser, for the card tests (`test_card_format.py`, `test_card_as_of.py`) |
| `harness/render.mjs` | Drives `host.bundle.js` in headless Chromium for each card x variant, asserts no console errors/horizontal overflow/DOM regressions, and writes `screenshots/*.png` |

## Rules every change keeps

- **Allowlist.** Only `api.ALLOWED_ENDPOINTS` may be called, each as its own
  method and path: GET `/games/slate`, `/games/matchup`, `/games/game_logs`,
  `/games/rotation` (crf04/statsplus#223), `/games/seasons` (the seasons CourtAI offers, crf04/statsplus#348), `/games/board` (`get_board`, crf04/statsplus#373; every posted line for one market across a Slate, or for one game in every market), `/players/season_stats` (crf04/statsplus#277), `/teams/defense-ranks` (`get_defense_ranks`, crf04/statsplus#473; every team's rank in each row of one Defense Sheet Base; auth optional, so not gated), `/user/profile` (the access probe, `api.ACCESS_PROBE`, behind `ops/access.py`), `/matchups/unscheduled`, `/players`, `/user/targets/resolve`,
  `/user/targets/backtests` and `/user/targets/<id>/backtest` (an integer id; the saved-Target Backtests,
  crf04/statsplus#154), `/teams/<tricode>/season-minutes` (the defender roster, and the name-to-id table `get_on_off` resolves players against), `/minutes/slates` and `/minutes/slates/<date>` (a `YYYY-MM-DD` date; `get_minutes` and get_spot's projected minutes, crf04/statsplus#574, both gated), `/injuries` (the stored official injury report), `/injury_scenarios` (the Injury Scenarios built from it; the server relabels and counts, and never computes a shift or a flag) and `/on_off` (on/off splits from StatsPlus play-by-play, or PBPStats for a season not served from it, crf04/statsplus#410; ids are NBA person ids that never reach a result) and four POSTs: `/user/targets/preview`, which backtests a Draft Target and writes nothing
  (crf04/statsplus#103), and the three creates `/user/targets` (`save_target`), `/user/saved-filter-sets`
  (`save_filter_set`) and `/user/reports` (`publish_report`, crf04/statsplus#342), the only creates
  (crf04/statsplus#255): one item per call, only when the user asks, never
  an edit or a delete, and all in `GATED_ENDPOINTS`. The watchlist (crf04/statsplus#558) adds GET and POST
  `/user/watchlist`, POST `/user/watchlist/remove` and POST `/user/changes`, all gated, which write only the
  caller's own watchlist and last check. One more POST, `/usage/mcp-tool-calls`, reports one usage event per tool
  call (`{tool, outcome, latency_ms}`, crf04/statsplus#261); it writes nothing the user sees and is not gated. Every
  request carries `X-CourtAI-Client: mcp`. `StatsPlusAPI` refuses any other method or path before
  it sends a request; a test pins the POST set and refuses PUT, PATCH and DELETE on each create route.
- **One rank direction.** Ranks run 1-30, where 30 = allows the most (1 = allows the
  fewest), the backend's Matchup and Targets scale and the web app's (crf04/statsplus#121,
  which reversed #91's 1 = allows the most). Matchup ranks pass through unchanged. A
  game-log range `[low, high]` is sent as the backend's highest-value-first positions,
  `rank_filter[]=31-high,31-low` (`[23,30]` -> `1,8`), so rank 30 is always the team that
  allows the most. Never send `-N`: it selects different teams when a filter ranks fewer
  than 30 teams (crf04/statsplus#91 amendment of 2026-09-24).
  Words describe amounts, never quality.
- **Exact or nearest filter.** A Matchup or Slate driver chains into
  `query_game_logs`. With `STATSPLUS_SHEET_FILTERS=1` it carries its exact Defense
  Sheet row reference `sheet:<base>:<row key>` (crf04/statsplus-backend#308), plus
  its readable `filter` when the row is one of the web app's 15 Defense Sheet Team
  Filters (`vocabulary.SHEET_LABEL_FILTERS`, crf04/statsplus#311), which
  `query_game_logs` sends as that exact token. Those labels need the setting too,
  except play-type labels, which always send their points row
  `sheet:play_types:<Key>:PTS` (crf04/statsplus#318). While
  that setting is off, it carries the readable-label filter, marked `exact` only
  when that filter ranks the row's own Season per-48 metric, and otherwise
  `nearest` with the reason in words (`vocabulary.filter_for_row`). Never call a
  nearest filter the same scale as the Matchup rank.
- **Cutoff.** A Slate date `D` sends `date_to = D - 1` (behind
  `STATSPLUS_GAME_LOGS_DATE_TO`), so a game is never inside its own evidence.
- **Players in game logs.** Names go straight to `/games/game_logs`, which
  resolves them itself. `/players` lists only current-season players with
  play-type Diet facts, so it is never a gate. After the backend reports a player
  not found, it offers `needs_choice`, a single-match retry, or suggestions (never
  the name asked for; a listed player without logs is said to have none that
  season). After logs come back, it only checks the name: the backend silently
  fuzzy-matches (difflib, cutoff 0.8), so a name that is not exactly (case- and
  accent-insensitively) in `/players`, or that cannot be checked, is presented as
  "the closest match to" it, with the disclosure limit and up to 3 suggestions,
  and never as the player the logs belong to (crf04/statsplus#91, 2026-09-24).
- **No computed statistics.** The only exception is display arithmetic that the
  web app also does in the browser (per 36, games over a line, and a Backtest's
  game-vs-own-season-average margins and their summary for every stat-preference
  column, following statsplus-frontend `src/targets/statValues.js` and
  `TargetRecord.js`, ported in `tools/backtest_record.py`), a Matchup
  driver's contribution, his Diet share times the opponent's % vs league on the
  slice's row, the term the backend sums into the component, which picks the
  driving slices (`matchup_reading.drivers_for`, crf04/statsplus#497), and `get_board`'s no-vig percent
  from one cell's own two prices (crf04/statsplus#490, owner decision 2026-11-10: CourtAI never
  says to bet; showing a probability is allowed). Whenever the
  structured data carries it, the text must state it too.
- **Line priority (crf04/statsplus#180, decided 2026-10-16).** The line is the standard a game-log answer leads with. A line the user names counts every game.
  With none named, the line day's line (backend `posted_line.lines[<market>]`, crf04/statsplus#238; the line day is today or the
  `line_date` the caller names) counts every game: `line.source` is `posted_line`, `line.value`/`display.line` is that value, `line.label`,
  `provider`, `game_date` and `matchup` name it, and no closing ticks are drawn; null, absent or no line for the stat falls through.
  Otherwise a PTS game whose `/games/game_logs` row carries a usable `closing_line` (crf04/statsplus#216)
  is counted against it and every other game against the season average rounded to 1 decimal. Then
  `line.source` is `closing`, `line.value` and `display.line` are null (no single line), `line.closing_games`,
  `line.books` (display names, most games first), `line.season_average_games` and `line.season_average_value`
  say how many games had a real line, and each game carries its `closing_line`. A closing line is a points
  line, so another market never uses one, and a returned game set with none (null, absent or malformed) gives
  exactly the season-average answer.
- **Text parity.** A tool's text states every value in its structured data. Claude
  reasons from the text, and `tests/parity.py` enforces this. Its one exemption is
  the backend's `provenance` block, carried exactly as received as reproduction metadata
  (top level), and `get_slate`'s compacted Matchup reads (`matchup_generation`, each entry
  as received, and each game's `matchup_provenance`); the as-of footer states them in the
  text, and the footer's `data_as_of` lines are checked. `data_age`, the cards' one-line summary
  of that footer (crf04/statsplus#155), is exempt too, and so is `get_board`'s `no_vig` (crf04/statsplus#490), which the text
  states only when the caller passes `no_vig`; `tests/test_board.py` pins that text. So is `get_board`'s `moves`
  (crf04/statsplus#491): positional cells, each beside its row's cell in the text, which `tests/test_board_moves.py`
  pins. Never repeat a full Matchup block
  per Slate game: fifteen of them overflow the result cap. `matchup_generation` lists each
  Publication read once (`provenance.read_identity`: everything but the read-time
  `age_seconds` and `freshness`, available and unavailable kept apart), as its least fresh
  read (`provenance.least_fresh`), the rule the footer's merge uses too. Never key it on
  the whole entry (fifteen Matchups read a second apart list every Publication fifteen
  times) or on `stream_key` alone (a correction between two games would tie the second
  game to the first game's Publication).
- **Ids stay server-side.** Game ids and canonical player ids never appear in a
  result.
- **Card-only `_meta`.** The Targets and Backtest cards' per-game record goes only in the
  result's `_meta["courtai/record"]` (`ToolOutput.meta`), sent to an MCP Apps client only.
  It is exempt from text parity and never in `structuredContent`; the text states every
  summary figure and points to `query_game_logs` for game rows (crf04/statsplus#154).
- **SDK traps (crf04/statsplus#79).** Every tool is registered on the `Apps` extension with
  `apps.tool(resource_uri=...)` before `MCPServer(extensions=[apps])` is built;
  a UI tool registered afterwards would be silently dropped.
  Never annotate a tool as returning a bare `dict`.

## Cards

Slate, Matchup and Game-log cards (crf04/statsplus-mcp#2, design in
crf04/statsplus#83) render `structuredContent` only; the tool text states every
fact a card shows, so a non-Apps client reads the same answer. The Targets (T2)
and Backtest (B1) cards (crf04/statsplus#154, prototype on branch
`prototype/targets-card`) also read the per-game record from the result's
`_meta["courtai/record"]` (`renderCard(structuredContent, meta)`); their summary
figures come from `structuredContent`, never recomputed in JS. Each card
picks its view from what the structured data carries (`VIEWS` in its `renderCard`), and a result with no view
draws nothing at zero height, never a "No … data." line, because an Apps host mounts the card for every call
(crf04/statsplus#550). `get_matchup` without a player draws the game-wide view (each offense against the other
team's Defense Sheet, slices at ±8% or more until `Every slice`), and `get_rotation` a team's `without`/`with`
split; its `all_players`/`all_players_diets` answers and `get_rotation`'s player and team-recent views draw
nothing. Of these two tools' views, only `get_matchup` with a player and `get_rotation`'s `game` + `date` answer
set `ToolOutput.card`, so only they carry the card line.

- The cards are self-contained: no CDN and no dependency beyond
  `cards/shared.css` and `cards/bridge.js` (and `record.css`/`record.js` for
  the Targets and Backtest cards), all inlined at serve time
  (`server.build_card`). The one network read is a Google Fonts stylesheet: Barlow
  Condensed for the Targets and Backtest cards' tricodes, Barlow and Barlow
  Condensed for the Game-log card (crf04/statsplus#384), declared in each
  resource's `_meta.ui.csp.resourceDomains` (`server.FONT_CSP`,
  `server.FONT_CARDS`); without it they fall back to a system face.
- A card renders defensively: a Matchup driver's `vs_league` or `diet_share`
  can be null, a Slate entry's `driver` can be null, and a game-log's
  `averages` / `season_averages` / `display` can be null (no games matched).
  Never assume a field the tool documents as nullable is present.
- The game-log card shows the tool's own precomputed `display` block (per 36,
  games over the line) rather than recomputing that arithmetic in JS: the
  values must match the tool text exactly (crf04/statsplus#91's "no computed
  statistics" amendment), and a second computation path could drift from it.
  The one exception is the posted line's source picker (crf04/statsplus#274):
  when `line.source` is `posted_line`, the providers and books in
  `line.prices` are grouped into one chip per line value showing the group's
  best (highest) Over and Under price as posted (crf04/statsplus#384); a chip
  opens its sources, the card starts on the source the server names, and
  choosing another recounts games over its line in the card with the server's
  rule (strictly greater, a missing stat counts as 0), as the web app does in
  the browser.
  The text and structured data stay on the default line and state how many
  sources post it (`line.posted_by` of `line.source_count`).
- `harness/` renders the served cards through the official host-side
  `AppBridge` (`@modelcontextprotocol/ext-apps`), which schema-checks every
  message:
  1. `.venv/bin/python harness/build_fixtures.py` — builds real, tool-shaped
     `structuredContent` fixtures for the empty and thin (<5 games) game-log
     states, which the fixture `/api` cannot produce on its own, and for the
     Unscheduled Matchup variant of the Matchup card, and the Targets and Backtest
     cards' edge states (an unavailable Backtest, 15 games, empty, `needs_choice`).
  2. `.venv/bin/python harness/smoke_stdio.py` — drives the real server over
     real stdio and saves each served card (`harness/out/`, gitignored).
  3. `cd harness && npm install && npm run render` — renders every card at
     640px and 340px, light and dark, through the real `AppBridge`; fails on
     any console error or horizontal overflow. For the Targets and Backtest cards it
     also opens a row, hovers the waffle, regrades it from a tile, checks the tiles
     wrap two per row at phone width and expands the Games list (`*-open.png`,
     `*-all.png`). Needs Node and a Chromium/Chrome
     binary; set `CHROMIUM_PATH` if `playwright-core` cannot find one.
     Screenshots land in `harness/screenshots/` (gitignored).

The harness is not part of `./scripts/check.sh` (it needs Node and a browser
binary neither the Python venv nor CI necessarily has); run it alongside the
gate when a card changes.

## Known gaps

These are backend facts, not MCP choices. Never fill them with invented values;
the text and `limits` state them (card work in crf04/statsplus-mcp#2 must too).

- `games[].opp_rank` is the opponent's whole-season rank as of today in the
  charted stat only (`opponent_ranks`, crf04/statsplus-mcp#226), never a past
  date's or a `vs` filter's rank, and null for a combo or a backend without
  `opponent_ranks`. A `vs` filter's rank is `games[].vs_ranks`, passed through
  from the row's `teams_against_ranks` (crf04/statsplus#498), and absent when
  the backend does not send it. The Slate and Matchup Defense Sheet ranks are Season ranks
  for only the teams on that Slate, taken at that date's snapshot, so they are
  not the game-log ranking and are not copied in.
- `applied.teams_matched` lists only the matched opponents he faced; the backend
  does not return the matched teams he did not face.
- `/games/game_logs` does not echo whom it resolved `player_name` to, so the MCP
  can only disclose a name that is not exactly a `/players` name, not name the
  player the backend picked.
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
- One routing sentence in the server instructions (`_INSTRUCTIONS` in
  `server.py`) saying which questions call it, worded from its description.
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
  from the repository root. It uses `.venv/bin/python` when that exists.
- Setup: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"` (Python 3.11
  or later).
- Run on stdio: `.venv/bin/statsplus-mcp`, or `.venv/bin/python -m statsplus_mcp`.
  Run remote: `.venv/bin/statsplus-mcp-remote` (crf04/statsplus-mcp#3), after
  `.venv/bin/python scripts/migrate.py` against `DATABASE_URL`. The environment
  variables for both are listed in [README.md](README.md).
- Tests never touch the network. The `/api` is served from fixtures, Google's
  token endpoint is mocked, and the stdio smoke test starts `tests/smoke_server.py`.
  The exceptions are `tests/remote/test_postgres_grants.py`,
  `test_postgres_clients.py`, `test_postgres_issued_tokens.py` and
  `test_postgres_provider.py`: they start a throwaway local Postgres cluster
  (`tests/remote/conftest.py`'s `postgres_dsn` fixture, via `initdb`/`pg_ctl` on
  `PATH`) and run the same behavior suite as the in-memory store against it, or,
  in `test_postgres_provider.py`, check that tokens, codes and revocations
  survive a restart and cross processes.
  Without `initdb`/`pg_ctl`/`psql` on `PATH`, those tests skip themselves
  rather than fail; the Postgres-backed stores are then exercised only by their
  in-memory counterpart's tests for that run.
