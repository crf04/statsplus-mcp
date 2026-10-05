# /api fixtures

These fixtures are **derived from the backend documentation, not recorded**. The
production `/api` needs a signed-in user, so none of these files came from a real
response.

Each file follows the response shape documented in `statsplus-backend`
`docs/API_DOCUMENTATION.md` at `c57c4fa`. Field names and nesting were also checked
against the route and service code at the same revision
(`app/routes/game_routes.py`, `app/services/matchup.py`,
`app/services/game_service.py` and `app/domain/team_matchup_taxonomy.py`).

The players, games and numbers are invented, and the numbers are not
mathematically consistent with each other. **Never quote them.** A few values are
set on purpose so that tests can pin behavior:

- Charlotte ranks 26th (1 = allows the fewest) on PnR ball handler points. The
  #79 probe reported that rank, and it flips to 5 on the tools' scale. Cade
  Cunningham's 37% PnR ball handler Diet share also comes from that probe.
- Ron Holland II's score cells are all `thin`. He exercises the Slate's thin
  exclusion.
- The Cade Cunningham game logs include a game on 2026-04-12, after the
  2026-04-10 Slate. They show what "no cutoff" means while `date_to` is off.
- `players.json` holds LaMelo Ball and Lonzo Ball, so a search for "Ball" is
  ambiguous.

| File | Endpoint |
| --- | --- |
| `slate-2026-04-10.json` | `GET /api/games/slate?date=2026-04-10` |
| `matchup-0022501151.json` | `GET /api/games/matchup?game_id=0022501151` (DET @ CHA, historical mode) |
| `matchup-0022501152.json` | `GET /api/games/matchup?game_id=0022501152` (BOS @ WAS, historical mode) |
| `game-logs-cade-cunningham.json` | `GET /api/games/game_logs` (the same body for any player the transport resolves, as the backend does: an exact case-insensitive `players.json` name, else the closest at difflib cutoff 0.8) |
| `matchup-unscheduled-cade-cunningham-cha.json` | `GET /api/matchups/unscheduled?player_name=Cade Cunningham&opponent=CHA` |
| `matchup-unscheduled-det-cha.json` | `GET /api/matchups/unscheduled?team=DET&opponent=CHA` |
| `players.json` | `GET /api/players` |
| `targets-resolve-2026-04-10.json` | `GET /api/user/targets/resolve?date=2026-04-10` |
| `targets-preview-okc.json` | `POST /api/user/targets/preview` (any body: a Corner 3 ≥ 40% Draft against OKC with a Chet Holmgren `under 20` defender Condition) |
| `teams-season-minutes-okc.json` | `GET /api/teams/OKC/season-minutes` |

Where the documentation left a shape open, the fixtures make these assumptions:

- Game-log rows carry exactly the columns `GameService.get_filtered_logs` returns
  at `ca77661`: `app/services/game_log_frame.py` `GAME_LOG_FRAME_COLUMNS` plus
  `DERIVED_GAME_LOG_COLUMNS`, minus the ids and the columns the service drops
  (`PLAYER_*`, `GAME_ID`, `TEAM_*`, `NBA_FANTASY_PTS`, `FT_PCT`), plus
  `PLAYTYPE_RTG`. There is no `WL`, score or plus/minus column. `MATCHUP` reads
  `"DET @ CHA"` or `"DET vs. CHA"`. The rows are sent newest first, and the MCP
  re-sorts them oldest first.
- The test transport serves the game-log body only for a `player_name` that is a
  full name in `players.json` (case-insensitive), and otherwise answers
  `404 resource_not_found`, as the backend does for an unknown player.
- `averages` and `season_averages` carry the `GameService` `average_columns`, and
  neither includes a game count. The game-log body's `season_game_count` (64 here)
  is the number of games `season_averages` covers.
- Defense Sheet row keys are `slice:stat` (for example `PRBallHandler:PTS`), or the
  bare slice when the slice and the stat match (for example `OPP_REB` and
  `AtRimAssists`). This follows `MatchupService._metric_key`.
- Assist-location Diet keys are the backend's slice keys (`AtRimAssists` and so
  on), as in the Targets `slice_key` table.

The two Unscheduled Matchup fixtures (crf04/statsplus-mcp#8) follow the backend's
"Get Unscheduled Matchup" section of `docs/API_DOCUMENTATION.md` at
crf04/statsplus-backend `f7d66e42` (crf04/statsplus-backend#315). Their envelope
(`experience`, `as_of`, `freshness`, `provenance`, `coverage`, the player keys, and
`not_stored` Last 15 reasons) was also checked against a response the route served
from its own route-test database (`tests/routes/test_unscheduled_matchup.py`) at
`1e09a8b`. The teams, players, Defense Sheets and the six markets the game fixture
carries come from the DET @ CHA game fixture; the other nine scoreable markets
(`BLK`, `FG2A`, `FG3A`, `FGA`, `PA`, `PR`, `RA`, `STKS`, `STL`) are invented and all
score below the pinned top scores. Player mode carries only the opponent's team;
team mode carries `[DET, CHA]`, the Pistons' players and `participants_basis`.

- `as_of` dates are all `YYYY-MM-DD` or null.
- An available section's `context` is `latest`; the offseason test changes it to
  `completed_season`, as the route sends when the season is over.
- The test transport answers `404 resource_not_found` with `details.reason`
  (`team_not_found`, `player_not_found`, `no_player_diet`) as documented; the
  namesake `400 invalid_input` with `details.candidates` is built in the tests.

When a real response turns up, replace the fixture, update this README, and keep
the tests green.

The two Draft Target fixtures (crf04/statsplus-mcp#10) follow the backend's
"Preview a Draft Target", "Target Conditions and Opponent Roster Minutes" and
"Target Stat Preferences and Complete Box Lines" sections of
`docs/API_DOCUMENTATION.md` at crf04/statsplus-backend `c1f40b54`.

- The preview body is the documented example widened to two players, with each
  game's `line`, each player's `season_totals` and `season_games`, the echoed
  `conditions` and `stat_preferences`, and `games_considered`. Its `summary` is
  computed from its own `stats` and `season_averages` by the documented rule, so
  the per-player rows agree with it; the other numbers are still invented.
- The roster holds Jalen Williams and Jaylin Williams, so a defender named
  "Williams" is ambiguous. Chet Holmgren's `player_id` (1631096) is the one the
  preview body's defender carries.
- `season_reason` and the `season` request field follow the same sections at
  crf04/statsplus-backend `47aabed8` (crf04/statsplus-backend#332). Both bodies
  carry `default`, the omitted-season reason of the fixed 2025-26/2026-27 pair
  (crf04/statsplus#104 comment 5986481340); `games_considered.played` (12) is at
  least the thin-season cut-off of 10. A `requested` body, the legacy
  `published` and `fallback_no_games` reasons, a past-season `today: null`, a
  thin 2026-27 and `503 season_unavailable` are built in the tests.
- The roster's `season_reason` and `published_season`, the roster's optional
  `season` query, and the Backtest body's `published_season` follow the additive
  contract on crf04/statsplus#104 (comment 5976509673), checked against
  crf04/statsplus-backend `d27715f6` (`app/routes/team_routes.py`,
  `app/services/target_season_minutes.py`, `target_backtest.py`,
  `target_preview.py`, `app/errors.py`). `503 season_unavailable` carries
  `details: {season, published_season, stream}`, built in the tests.
- The test transport answers the preview only for `POST`, and any other team's
  roster with `404 resource_not_found`.
