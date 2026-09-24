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
  neither includes a game count.
- Defense Sheet row keys are `slice:stat` (for example `PRBallHandler:PTS`), or the
  bare slice when the slice and the stat match (for example `OPP_REB` and
  `AtRimAssists`). This follows `MatchupService._metric_key`.
- Assist-location Diet keys are the backend's slice keys (`AtRimAssists` and so
  on), as in the Targets `slice_key` table.

The two Unscheduled Matchup fixtures (crf04/statsplus-mcp#8) were built before the
backend documented the route (crf04/statsplus-backend#315), from the response contract
in crf04/statsplus#95: the DET @ CHA game Matchup without `game`, `injuries`, the
`schedule`/`participants`/`injuries` experience sections and the player keys
`player_source`, `focal_game_line`, `posted_markets` and `injury_badge_ref`, plus
`experience.mode = "unscheduled"` and an `as_of` block. The player fixture carries
only the opponent's team, the team fixture both teams and the Pistons' players.
These are assumptions to reconcile with the backend's "Unscheduled Matchup" section
once it exists:

- `player_name` (an exact `/players` name) is accepted as well as `player_id`, since
  `/players` returns names only and no allowlisted route maps a name to an id.
- `as_of` holds `season`, `season_defense`, `last_15_defense` and `player_diets`,
  the dates as `YYYY-MM-DD` (null when that window was not used).
- `experience.participants_basis` is the string `current_season_players_with_diets`.

When a real response turns up, replace the fixture, update this README, and keep
the tests green.
