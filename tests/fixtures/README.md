# /api fixtures

These fixtures are **derived from the backend documentation, not recorded**. The
production `/api` needs a signed-in user, so none of these files came from a real
response.

Each file follows the response shape documented in `statsplus-backend`
`docs/API_DOCUMENTATION.md` at `c57c4fa`. Field names and nesting were also checked
against the route and service code at the same revision
(`app/routes/game_routes.py`, `app/services/matchup.py`,
`app/services/game_service.py` and `app/domain/team_matchup_taxonomy.py`).

The injury and on/off fixtures follow the unmerged backend PRs' `docs/API_DOCUMENTATION.md` (crf04/statsplus-backend#426 and #427), not a recorded response; the injury scenarios fixture follows #429's.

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
| `slate-2026-04-10.json` | `GET /api/games/slate?date=2026-04-10` (DET @ CHA carries `injury_counts`; BOS @ WAS has `null`, no stored report; backend PR crf04/statsplus-backend#426) |
| `matchup-0022501151.json` | `GET /api/games/matchup?game_id=0022501151` (DET @ CHA, historical mode) |
| `matchup-0022501152.json` | `GET /api/games/matchup?game_id=0022501152` (BOS @ WAS, historical mode) |
| `matchup-rebound-types-0022501151.json` | `GET /api/games/matchup?game_id=0022501151` with the `rebound_types` base (crf04/statsplus-backend#446, shipped in PR 449) in `assist_locations`' shape: six CHA and DET Defense Sheet rows summing to each team's traditional `OPP_REB`, Cade Cunningham's rebound diet, and no `rebound_types` REB score component (the fixture predates crf04/statsplus-backend#463, which blends Rebound types into the REB Matchup Score; its REB `components` carry only `traditional`; tests derive the switched and no-diet states; not served by default: tests set `FixtureTransport.matchups`) |
| `matchup-0022501151-origin-main-bb56ecc.json` | Not an `/api` response: the `get_matchup` text and structured output (player and team views) that origin/main at bb56ecc produced for `matchup-0022501151.json`, frozen so a base-less response is checked against the legacy wording |
| `matchup-injuries-0022501151.json` | `GET /api/games/matchup?game_id=0022501151` as a scheduled `current`-mode game with an `injuries` block (not served by default: tests set `FixtureTransport.matchups`, see below) Cade Cunningham also carries the documented `lines`, `line_prices` and `book_lines` (crf04/statsplus#265; backend `docs/API_DOCUMENTATION.md`): PrizePicks PTS, REB, PRA, 3PM and FGA (FGA is not scored) with no per-pick price, Underdog PTS at -118/-104 and PRA at -125/null, Novig REB at +105/-135, Dabble's even PTS at -122/-122, and books: DraftKings and FanDuel PTS at 27.5 with `best_under`/`best_over`, BetMGM alone at 28.5, REB books with flags, and a one-sided FanDuel 3PM; the other players carry `{}` for each |
| `seasons.json` | `GET /api/games/seasons` before 2026-27 is offered: 2025-26 published, 2024-25 retained (served by default, so every unseasoned call names no season) |
| `seasons-next-offered.json` | `GET /api/games/seasons` once 2026-27 is offered as the documented example: 2026-27 `unpublished` beside 2025-26 and 2024-25 (crf04/statsplus#348; not served by default) |
| `game-logs-cade-cunningham.json` | `GET /api/games/game_logs` (the same body for any player the transport resolves, as the backend does: an exact case-insensitive `players.json` name, else the closest at difflib cutoff 0.8) |
| `game-logs-pbp.json` | `GET /api/games/game_logs` with the play-by-play metrics (crf04/statsplus#562), the Cade Cunningham body plus every `PBP_*` key on each row and summary and each summary's `PBP_COVERAGE`, as statsplus-backend `docs/API_DOCUMENTATION.md` and `app/services/game_service.py` at origin/master 2026-12-18 shape them: counts as floats, ratios unrounded on rows; the oldest game (2025-11-21) has no play-by-play, 2026-03-27 only lacks `PBP_AND_ONE_PCT`. Not served by default |
| `matchup-unscheduled-cade-cunningham-cha.json` | `GET /api/matchups/unscheduled?player_name=Cade Cunningham&opponent=CHA` (players carry `lines`, `line_prices` and `book_lines` as `{}`, as the route documents) |
| `matchup-unscheduled-det-cha.json` | `GET /api/matchups/unscheduled?team=DET&opponent=CHA` |
| `rotation-player-ausar-thompson.json` | `GET /api/games/rotation?player_name=Ausar Thompson` (five recent games, one in overtime) |
| `rotation-player-ron-holland-ii.json` | `GET /api/games/rotation?player_name=Ron Holland II` (his newest game is a DNP: `minutes: 0.0`, `stints: []`, `started: false`) |
| `slate-2026-03-30.json` | `GET /api/games/slate?date=2026-03-30` (one game, DET @ OKC, which went to overtime) |
| `rotation-game-0022501151.json` | `GET /api/games/rotation?game_id=0022501151` (DET @ CHA, 2026-04-10: 14 DET and 13 CHA players played, the rest DNPs; built from the card prototype's stints on crf04/statsplus `evidence/rotation-card-prototype`, in the contract of crf04/statsplus#233, not recorded; the route shipped in backend PR 448, crf04/statsplus-backend#445) |
| `rotation-game-0022501097.json` | `GET /api/games/rotation?game_id=0022501097` (DET @ OKC, 2026-03-30, `periods: 5`: one overtime; same provenance) |
| `rotation-team-det.json` | `GET /api/games/rotation?team=DET` (`players` sorted by `abs(minutes_change)` descending, then name) |
| `rotation-without-player-ausar-thompson.json` | `GET /api/games/rotation?player_name=Ausar Thompson&without=Cade Cunningham` (crf04/statsplus#239, backend#460, shipped in PR 461; built from the issue's Backend section, not recorded: six without games, `minutes_by_period` and `stints` present though the MCP drops them) |
| `rotation-without-team-det.json` | `GET /api/games/rotation?team=DET&without=Cade Cunningham` (same provenance; each `players` entry also carries `insufficient`, backend aa2f21ec+; 11 `players`, one more than the MCP lists, sorted by `abs(minutes_change)` then name; `starters` by `starts_without` descending then name) |
| `injury-scenarios-rotation-2026-04-10.json` | `GET /api/injury_scenarios?date=2026-04-10` with the #239 rotation fields: teammate rows carry `rotation` (`without`/`with` splits, `minutes_change`, `insufficient`, `seasons`, `missing_games`; a guess that every row of a teammate carries it), scenarios `rotation_starts`, `replacement_starters` and `minutes_jumps` (same provenance) |
| `season-stats-2023-24.json` | `GET /api/players/season_stats?season=2023-24` (crf04/statsplus#277, backend crf04/statsplus-backend#509; built from the parent's contract, not recorded; the transport serves it for 2023-24 and 2024-25 and answers `404 {"error": "season_not_loaded", "loaded_seasons": [...]}` for any other season. Six players: Jokic (the contract's totals: GP 79, PTS 2085, DEN), Jalen Brunson, the namesakes Jalen Williams (OKC) and Grant Williams (CHA), Joe Ingles (not in `players.json`), and Mitchell Robinson (no three-point attempts, so `pct.fg3` is `null`). Each row carries `advanced` (the full object of the contract, fractions as 0-1) except Joe Ingles's, which is `null`. Made-up numbers, except Jokic's, whose `advanced` is NBA's; per-game values are totals / GP and percentages are fractions, both rounded half up as the backend does) |
| `defense-ranks-shot-zones.json` | `GET /api/teams/defense-ranks?base=shot_zones` (crf04/statsplus#473), in the shape of the backend route (crf04/statsplus-backend#750 at dba18df4): 10 per-48 rows (FGM and FGA per zone; FG% is not a Sheet row), CHA's and DET's cells copied from `matchup-0022501151.json`'s Season rows (rank, value, `percent_vs_league_average` / 100), the other teams invented. The transport narrows every Base's fixture by `metric`, refuses a metric that is no Sheet row (FG_PCT) with the backend's 400, and answers Shot types `unavailable` |
| `defense-ranks-play-types.json`, `defense-ranks-traditional.json`, `defense-ranks-assist-locations.json`, `defense-ranks-rebound-types.json` | The backend route's own responses for those Bases, generated from its test fixtures (crf04/statsplus-backend#750 at dba18df4): every row per 48, `slice` null outside Play types, all 30 teams per row. Play types (44 rows) is over one answer's budget |
| `position-defense-group.json`, `position-defense-depth.json` | Recorded anonymous production responses of `GET /api/teams/position-defense?split=group` and `?split=depth` (crf04/statsplus#638, backend `289215bedb`, 2026-12-28): 2025-26, 84 rows (Guard, Wing, Big, All x 21 stats), each row trimmed to its first two teams, WAS and its last team, and `players` to two entries; `depth` is the 2025-26 `labels_not_collected` answer. The transport narrows by `stat` and refuses an unknown stat with the backend's 400 |
| (built by `fixture_api.after_cutover`) | Any stored Matchup moved past an opening-week Season Cutover to 2026-27 (crf04/statsplus#304): top-level `trailing` for the named families, each defense section's and `league.surface_availability` Base window's `season` and `window_games` (statsplus-backend `docs/API_DOCUMENTATION.md` at 622a98b, Trailing inputs), and the game Matchup's `as_of.season` (crf04/statsplus-backend#552; `as_of=False` leaves it out, as a backend before #552). `published="2025-26"` with no family is the same backend before any cutover. `fixture_api.trailing` builds a `/api/games/slate` `trailing` list (#552) |
| (built by `fixture_api.with_shot_type_points`) | `GET /api/games/matchup?game_id=0022501151` as a backend that ships crf04/statsplus#315 sends it: every team's and the league's `defense_sheet.shot_types` gain a `<slice>:PTS` row (`markets` PTS, PA, PR, PRA; allowed per 48 = 2·FG2M + 3·FG3M; the cells are literals in `SHOT_TYPE_POINTS_CELLS`, ranks 1 = allows the fewest, passed through), and CHA's Catch and Shoot FG2M/FG3M rows read +15% (rank 25) and -0.1% (rank 15) so the Points row (+0.6%, rank 16) is the only way to read the slice as points. Built from the issue's contract, not recorded; the default fixture stays without the rows (a backend before #315) |
| (built by `fixture_api.with_game_context`) | `GET /api/games/matchup?game_id=0022501151` as a backend that ships crf04/statsplus#466 sends it: top-level `game_context` (`fixture_api.GAME_CONTEXT`): DET on a back-to-back with 5 results, CHA with one Season game lacking possessions (77 of 78) and 1 result. Built from the issue's contract, not recorded; the default fixture stays without it (a backend before #466); tests add `game_context.game_line` (`fixture_api.GAME_LINE`, crf04/statsplus#493: DET -6.5, total 224.5, DraftKings, read 17:00 ET) as crf04/statsplus-backend#784 sends it |
| (built by `fixture_api.with_shot_type_mix`) | `GET /api/games/matchup?game_id=0022501151` as a backend that ships crf04/statsplus#332 sends it: Cade Cunningham's PTS Season `components.shot_types` cell gains `slices` (`SHOT_TYPE_MIX_SLICES`: Catch and Shoot +0.07, Pullups +20.84, Less Than 10 ft +2.62, % vs league for his own mix of 2s and 3s, no rank), and he gains a PA market (a copy of his PRA window, whose cells carry no `slices`) and an FGA market whose cell carries its own two `slices`. Built from the issue's contract, not recorded; the default fixture stays without `slices` |
| (built by `fixture_api.with_two_season_minutes`) | `GET /api/injuries?date=2026-10-22` as a backend that ships crf04/statsplus#488 sends it (crf04/statsplus-backend#765's `docs/API_DOCUMENTATION.md`): top-level `minutes_season` 2026-27, each row's `prior_average_minutes`, `prior_games_played` and `prior_minutes_season`; Tatum and Edey have 2025-26 minutes only, Irving none, and Brandon Miller and Kon Knueppel tie on 32.8 this season with 28.9 and 35.0 the season before. Built from the contract, not recorded |
| `watchlist.json`, `watchlist-add.json`, `watchlist-remove.json` | `GET /api/user/watchlist`, `POST /api/user/watchlist` and `POST /api/user/watchlist/remove` (crf04/statsplus#558), built from crf04/statsplus `docs/contracts/watchlist-changes.md` A and B, not recorded: the add answers `added`, `already_watched`, `ambiguous` (two Jalen Williams, OKC and PHX) and `not_found`; the remove `removed`, `not_watched`, `ambiguous` and `not_found`. Served for any body; tests override a route for `limit_reached` and the `Name (TEAM)` retry by id |
| `changes-2026-12-17.json` | `POST /api/user/changes` (same contract, C): two watched players; Jayson Tatum Questionable -> Out with teammate Jaylen Brown newly Questionable, his DraftKings PTS line moved 27.5 -> 26.5 and his FanDuel REB line pulled; Jalen Brunson's BetMGM 3PM line posted. Served for any body |
| `changes-empty-watchlist.json` | `POST /api/user/changes` with an empty watchlist: every status change on the day's report, one of them a printed name the catalog does not match (`player_id: null`) dropped from the report (not served by default) |
| `minutes-slates.json`, `minutes-slate-2026-12-14.json`, `minutes-slate-2026-12-13.json` | `GET /api/minutes/slates` and `GET /api/minutes/slates/<date>` (crf04/statsplus#574), built from crf04/statsplus `docs/contracts/minutes-slates.md` B and C, not recorded: the index lists 2026-12-14, 2026-12-13 and 2026-12-10 with the record over the two scored dates. 2026-12-14 is unfinished, CHI @ TOR: CHI has two questionable players (Norman Powell, Coby White), so four scenarios, two Out players and two swings; TOR has none. 2026-12-13 is finished, NYK @ CHA: OG Anunoby sat (`happened: 1`), with `actual` minutes and the date's `score`. Any other date, 2026-12-10 included, answers `404 not_found` |
| `board-2026-10-29.json` | `GET /api/games/board?date=2026-10-29` (crf04/statsplus#373, the index: games, `sources` with PrizePicks `stale-served` and Kalshi `missing`, and `markets` PTS and FG3A; built from the contract the lead pinned for #373 and crf04/statsplus-backend#639, not recorded) |
| `board-2026-10-29-pts.json` | `GET /api/games/board?date=2026-10-29&market=PTS` (same provenance: BKN @ BOS live with closing book quotes, GSW @ LAL scheduled; Robert Williams III Out with book lines only, Jayson Tatum Questionable with no book lines, a FanDuel quote with no Under price, PrizePicks lines with no `line_prices`, and three players whose sources post different lines) |
| `board-2026-10-29-fg3a.json` | `GET /api/games/board?date=2026-10-29&market=FG3A` (same provenance: PrizePicks and Underdog only, `book_lines` null) |
| `board-2026-10-29-gsw-lal.json` | `GET /api/games/board?date=2026-10-29&game=0022600123` (crf04/statsplus#465, one game's index: `board-2026-10-29.json` cut to GSW @ LAL, with that game's PTS and FG3A counts; built from the contract, not recorded). `tests/test_board.py` serves the market bodies for this game by cutting `board-2026-10-29-pts.json` and `-fg3a.json` to it, as the backend's `game` filter does |
| `board-2026-01-15-pts.json` | `GET /api/games/board?date=2026-01-15&market=PTS` recorded from crf04/statsplus-backend#641 (head 5706b5b2): GSW @ LAL live with a closing DraftKings quote, BOS @ NYK scheduled, PrizePicks stale-served. One edit: Jordan Walsh, a player outside the Player Pool with DraftKings and FanDuel lines only (`lines` and `line_prices` empty), added as the 2026-10-28 contract change describes; `tests/test_board.py` also marks every game started and the providers `closing` |
| `board-2026-12-27-pts-links.json` | `GET /api/games/board?date=2026-12-27&market=PTS&links=true` recorded from production on 2026-12-27 (crf04/statsplus#626), cut to two players of OKC @ HOU, with their FanDuel, Kalshi and Novig links |
| (built by `tests/test_board_moves.py`'s `with_moves`) | `GET /api/games/board?date=2026-01-15&market=PTS&moves=true` as crf04/statsplus-backend#788 documents it (crf04/statsplus#491, sportsbooks only): `board-2026-01-15-pts.json` with each row's `moves` by book (Tatum's DraftKings moved, his FanDuel moved and back, Walsh's FanDuel moved only its Over price), `moves_sources` the six books, and `pulled` a DraftKings and a FanDuel line (one stored the evening before). Built from the contract, not recorded |
| `players.json` | `GET /api/players` |
| `targets-resolve-2026-04-10.json` | `GET /api/user/targets/resolve?date=2026-04-10` (the CHA Target carries Conditions and stat preferences; the MIA Target has neither) |
| `targets-list.json` | `GET /api/user/targets`: the resolve fixture's two Targets (7, CHA, and 8, MIA) in the shape `Target.to_dict` returns, newest first; built from that fixture, not recorded. `fixture_api._edit_target` answers `PATCH` (each key replaces its stored value) and `DELETE` `/api/user/targets/<id>` over it, and the backend's 404 for any other id |
| `targets-preview-okc.json` | `POST /api/user/targets/preview` (any body: a Corner 3 ≥ 40% Draft against OKC with a Chet Holmgren `under 20` defender Condition) |
| `targets-backtest-7.json` | `GET /api/user/targets/7/backtest` (the CHA Target: 10 players, 15 player-games) |
| `targets-backtest-8.json` | `GET /api/user/targets/8/backtest` (the MIA Target: 5 players, 12 player-games) |
| (built by `fixture_api.target_backtests`) | `GET /api/user/targets/backtests`: Target 7 `ok` (its single-route body minus `success`), Target 8 `uncached` |
| `teams-season-minutes-okc.json` | `GET /api/teams/OKC/season-minutes` |
| `teams-season-minutes-cha.json` | `GET /api/teams/CHA/season-minutes` (names the CHA Target's defender Condition) |
| `injuries-2026-10-22.json` | `GET /api/injuries?date=2026-10-22[&team=ABBR]`: a four-game slate's report with the minutes fields (crf04/statsplus-backend#441): 21 players, Tatum and Edey on 2025-26 minutes, Kyrie Irving with none (`null` / `0` / `null`). Made-up numbers |
| `injuries-player-isaiah-jackson.json` | `GET /api/injuries?player=Isaiah Jackson&from_date=2026-11-01&to_date=2026-11-09` (crf04/statsplus-backend#781, crf04/statsplus#494): one player's stored statuses, oldest first, and `report_coverage`. The 2026-11-08 row is the backend documentation's example; the 2026-11-06 row and the coverage counts are made up |
| `injuries-2026-04-10.json` | `GET /api/injuries?date=2026-04-10[&team=ABBR]` (backend PR crf04/statsplus-backend#426; the transport filters by `team` and answers `injuries: []` for any other date) |
| `injury-scenarios-2026-04-10.json` | `GET /api/injury_scenarios?date=2026-04-10[&game_id=][&player=]` (backend PR crf04/statsplus-backend#429, merged a2153a68; built from its `docs/API_DOCUMENTATION.md` and `app/services/injury_scenarios.py`, not recorded. Three scenarios on DET @ CHA: Brandon Miller Out with `player_unresolved` and no branches; Jalen Duren Out, `sits` only, one flagged REB spot; Cade Cunningham Questionable, `plays` and `sits`, with flagged PTS, PRA and a negative REB (stale on/off), plus `insufficient`, `no_line`, `on_off_not_warmed` rows. The transport filters by `game_id` and an exact case-insensitive `player` and answers `scenarios: []` for any other date) |
| `teams-season-minutes-den.json` | `GET /api/teams/DEN/season-minutes` (the roster `get_on_off` resolves names against; Jamal Murray and Jamal Cain make "Jamal" ambiguous) |
| `on-off-den-jokic-off.json` | `GET /api/on_off?team=DEN&season=2025-26&off[]=203999` (backend PR crf04/statsplus-backend#427; any other lineup has no player with minutes) |
| `on-off-den-jokic-on.json` | `GET /api/on_off?team=DEN&season=2025-26&on[]=203999` (Jokić, Murray and Gordon with minutes; built from the same documented shape, not recorded) |
| `on-off-den-season.json` | `GET /api/on_off?team=DEN&season=2025-26` with no players: Denver's full season, the comparison `get_on_off` reads for every lineup (crf04/statsplus#460; each player's minutes, possessions and totals are the Jokić-on and Jokić-off fixtures' summed, and his usage and per-36 rates their minute-weighted mean; built from #460's contract, not recorded) |
| `provenance-<scenario>.json` | The `provenance` block each route returns in one scenario (below) |

Where the documentation left a shape open, the fixtures make these assumptions:

- Game-log rows carry exactly the columns `GameService.get_filtered_logs` returns
  at `ca77661`: `app/services/game_log_frame.py` `GAME_LOG_FRAME_COLUMNS` plus
  `DERIVED_GAME_LOG_COLUMNS`, minus the ids and the columns the service drops
  (`PLAYER_*`, `GAME_ID`, `TEAM_*`, `NBA_FANTASY_PTS`, `FT_PCT`), plus
  `PLAYTYPE_RTG`. There is no `WL`, score or plus/minus column. `MATCHUP` reads
  `"DET @ CHA"` or `"DET vs. CHA"`. The rows are sent newest first, and the MCP
  re-sorts them oldest first.
- Every game-log row carries `closing_line: null`, as the backend always sends it (crf04/statsplus#216):
  `{value, book}` for a 2025-26 points line it stored, `book` an Odds API key. Tests set it per game with
  `fixture_api.game_logs_with_closing`; none of the fixture's own rows has one.
- The test transport serves the game-log body only for a `player_name` that is a
  full name in `players.json` (case-insensitive), and otherwise answers
  `404 resource_not_found`, as the backend does for an unknown player.
- The same transport resolves each `players_on[]`/`players_off[]` teammate name against `players.json` the
  same way, and answers `404 resource_not_found` (the unknown-player response) when any of them is unknown,
  as `GameService.get_player_id` does for a teammate name (crf04/statsplus#113). Like
  `get_common_games`, it stops resolving `players_on[]` names once the intersection is empty:
  a name after Jayson Tatum (`NEVER_TEAMMATES`, who shares no game with Cade) is never resolved, and the
  answer is a successful empty one.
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

The provenance fixtures (crf04/statsplus#107) follow the additive contract pinned
for that issue: each route's top-level `provenance` holds `generation` (one
`PublicationRead.to_dict()` per stream the read used, sorted by `stream_key`,
with `freshness` one of `fresh`, `stale` or `unavailable`) and `sources` (the
non-Publication dependencies, `{status, retrieved_at}`). The field list was
checked against `PublicationRead.to_dict()` in crf04/statsplus-backend
`app/services/database_first_activation.py` at `c1f40b54`. The Matchup route keeps
its older stream-keyed entries in the same object, so the `matchup` block carries
one (`player_per36`) that the MCP must ignore.

Each `provenance-<scenario>.json` maps a route (`slate`, `matchup`, `unscheduled`,
`game_logs`, `targets`) to its block. `FixtureTransport(provenance="<scenario>")`
adds that block to every 200 response from that route (the Draft Target preview,
`POST /api/user/targets/preview`, takes the `targets` block: the backend composes
its `today` Matchups the way Resolve does), merged into any
`provenance` object the base fixture already carries; the default (no scenario)
serves the base fixtures with no block, as an older backend did. The values are
invented, relative to the tests' "now", 2026-09-24 12:00 US Eastern
(`fixture_api.NOW`):

- Ledger streams (game logs, per-36, Diets, team and assist-location defense) cut
  off at 2026-09-23 09:00 UTC; the NBA opponent streams at 2026-09-23 03:30 UTC,
  which is 2026-09-22 in US Eastern. Synergy opponent Last 15 is omitted, as the
  backend omits a permanently unsupported provider window.
- `fresh`: every stream and source fresh. Sources (Slate, Matchup, Targets):
  schedule retrieved 4 hours before now, player pool 2 hours, injuries 1 hour.
  Unscheduled Matchups and game logs have no sources; the Slate reads no
  Publication (`generation: []`). The Targets sources are the composed
  Matchups' own reads, as the backend reports them (crf04/statsplus#107 round 1).
- `stale`: the four Diet streams stale, cut off 2026-09-15 (9 days); in game
  logs, only the game-log stream is stale, cut off 2026-09-09 (15 days).
- `unavailable`: both team-defense windows unavailable and Matchup (and so
  Targets) injuries `unavailable`, while the Slate's own injury read is fresh;
  in game logs, the game-log stream is unavailable.
- `stale-source` (Slate and Matchup only): the Slate's player pool is stale,
  retrieved 3 days before now.
- `window` (Matchup only): the `fresh` Matchup block with its Last 15 team
  defense stale, cut off 2026-09-20 (4 days), and its Season window fresh.
- `past-season` (game logs only): every stream from the 2024-25 season, cut off
  2025-04-14 and stale.
- `mixed-pool` (Slate, Matchup and Targets): the `fresh` blocks, except that the
  Matchup and Targets player pool has `status: null` with a `retrieved_at` 2 hours
  before now, the shape the backend sends when one pool provider answered and
  another did not (its aggregate freshness has no status); the Slate's own pool
  read is stale, retrieved 3 days before now.

- `qa-full-slate` (Slate and Matchup): real blocks the QA backend returned for
  the 2026-04-10 Slate (crf04/statsplus#107 round 2): the Slate's own block, and
  one game's full Matchup block (about 22,000 characters, with the stream-keyed
  entries), served for each game of a 15-game Slate to check the result cap.
  Its ages are the backend's `age_seconds` as sent; its retrieval times predate
  the tests' "now". `fixture_api.full_slate` builds that Slate for the tests and
  the card harness alike; its `matchup_blocks` give each game its own Matchup
  block, as when the Matchups were read seconds apart (one more second of
  `age_seconds` per game), a Publication crossed its freshness rule between two
  games, or a correction gave a later game new Publication ids.

When a real response turns up, replace the fixture, update this README, and keep
the tests green.

The two saved-Target Backtest fixtures (crf04/statsplus#154) are the exception to "not recorded": they
are trimmed from real preview bodies the production backend served for the owner's Targets on the
2026-04-10 Slate (`prototype/targets-card/mock/raw-2026-04-10.json` on branch `prototype/targets-card`,
not committed). A preview body has the saved-Target route's shape ("Backtest one Target over the season
to date" and "Backtest every Target" in `docs/API_DOCUMENTATION.md`).

- `targets-backtest-7.json` keeps ten real players' real box lines, `season_totals`, `season_averages`
  and `stats` from the IND PnR ball handler preview, with games on or after 2026-01-01; each player's
  real PnR ball handler share is his only share. `matchup` strings name CHA instead of IND, and `target`
  echoes the resolve fixture's CHA Target. `games_considered` (82 played, 29 kept) is invented.
- `targets-backtest-8.json` keeps five real players' lines and averages from the DET Spot up preview;
  `matchup` names MIA, and the Transition shares (and their 16.3% league average) are invented.
- In both, `summary` is recomputed from the kept games by the documented rule (mean of `stats` minus
  `season_averages`; share of games at or above), and the provenance block is dropped. The MCP no longer
  reads `summary.columns`: its figures are the web app's, from the lines and season totals.
- Ids (`canonical_id`, `team_id`, `game_id`) are the real ones; the tests check none reaches a result.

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

The game-log `posted_line` additions (crf04/statsplus#265) are built in `fixture_api.POSTED_LINE_PRICED` from that issue's boundary contract, not from a response (backend#493 was being built in parallel): `provider_lines`, `line_prices` and `book_lines` beside the unchanged `lines`. `POSTED_LINE` is the same body from a backend before them, so both shapes stay covered. The plain historical `matchup-0022501151.json` carries none of the three fields on purpose: the frozen origin/main text above is checked against it.

The injuries Matchup fixture (crf04/statsplus#219) is `matchup-0022501151.json` in `current` mode (player pool
source, `experience.sections.injuries` available with `context: current`) plus the `injuries` block from
statsplus-backend `docs/API_DOCUMENTATION.md` at `94334c49` (the `nba_official` example). DET: Cade Cunningham
is Questionable and badged (`injury_badge_ref`), Jalen Duren is Out and matched, so he has no `players` row,
and Ron Holland II is printed `Available` (`canonical_status: null`, no badge). CHA: Brandon Miller is Out
with `canonical_player_id: null`. The entry ids and PDF URL are shaped like the documentation's; the
tests check none reaches a result.

The three rotation fixtures (crf04/statsplus#223) are built from that issue's boundary contract, not from a
response: the backend route (crf04/statsplus-backend#432) was being built in parallel. Their numbers are
invented and not consistent with each other, and the contract is the only source for the shapes. The test
transport (`fixture_api._rotation`) serves them for `player_name` Ausar Thompson or Ron Holland II (DET) and
for `team=DET`. It answers the other documented outcomes:

- `Jalen Williams` without `player_team` is the namesake `400 invalid_input` with
  `details.candidates` (DEN and OKC), the shape `/matchups/unscheduled` uses, copied from the backend's
  "Get Unscheduled Matchup" section. The contract names the code `validation_error`; the tool keys on the
  candidates, not the code, and the tests send both.
- Any other player, team or season is `404 resource_not_found` with `/games/game_logs`'s player-not-found
  message ("The requested player was not found."), for the season having no rotation rows.
- A missing or doubled selector, `player_team` without `player_name`, or a `last_n` outside 1-82 is
  `400 invalid_input`.

Amended against the backend's real responses (crf04/statsplus#223 comments, 2026-10-16): the shapes, key sets and
types of the three invented fixtures above match a local dry-run of the route, and these four files are those
real responses, unedited (HOU, Jeff Green and Khris Middleton are real 2025-26 names and numbers):

| File | Response |
| --- | --- |
| `rotation-real-player-dnps.json` | `GET /api/games/rotation?player_name=Jeff Green`: four DNPs and one bench game |
| `rotation-real-player-traded.json` | `GET /api/games/rotation?player_name=Khris Middleton`: a traded player; `recent.games` is 4 of `last_n` 5, because only his current team's games that list him count |
| `rotation-real-team-hou.json` | `GET /api/games/rotation?team=HOU`: 17 players; each player's `recent` covers his own last games for the team, so `recent.games` can be below `last_n` |
| `rotation-real-404-season.json` | the `404 resource_not_found` with `details.reason: "no_rotation_data"` for a season without rotation rows; an unknown player is the same code with no `details`. The test transport serves the first for any `season` other than 2025-26 |

Home games read `DET vs. CHA`, there is no `provenance` block, and the namesake and `last_n` 400s are
`invalid_input` (the real `last_n` 400 carries `details.parameters: ["last_n"]`, no candidates).
