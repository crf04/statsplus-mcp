# statsplus-mcp

A Python MCP server that answers CourtAI questions in Claude or ChatGPT from
your own CourtAI account. It covers a Slate, a player's Matchup, his game logs
against defenses like that one, rotations and minutes, the injury report and its Injury Scenarios,
on/off splits, past seasons' stats, every posted line in a market across a Slate (or every market in one game), every team's defense ranks in one Defense Sheet Base, and your Targets. It reads the CourtAI backend `/api`
and returns short, relabelled results, and it never computes statistics of its own. It can also
save a Target or a Saved Filter Set when you ask (`save_target`, `save_filter_set`), and publish an
assistant's finished report as a public page with CourtAI's cards (`publish_report`); it never edits or
deletes anything in your account.

Contract: crf04/statsplus#91 (tool shapes from crf04/statsplus#80, as revised
there). It runs two ways: the local, owner-only stdio server (crf04/statsplus-mcp#1),
and a remote Streamable HTTP server with Google sign-in through Firebase
(crf04/statsplus-mcp#3), so any viewer can add the connector in Claude or
ChatGPT and get answers from their own CourtAI account. Slate, Matchup, Game-log, injury report,
on/off, one-game rotation, Targets and Backtest answers render as cards (crf04/statsplus-mcp#2), and per-uid limits, a shared cache and
structured call logs (crf04/statsplus-mcp#4) apply on both surfaces.

## Use it

Add CourtAI to Claude or ChatGPT with the connector URL
`https://mcp.courtai.app/mcp` and sign in with Google.
The [Connect page](https://www.courtai.app/connect) has the setup steps for
each client and example questions to ask. The rest of this README is for
developers.

## Tools

Every tool except `backtest_draft_target`, `get_on_off`, `get_season_stats`, `get_defense_ranks`, `save_target`, `save_filter_set` and `publish_report` takes an optional Slate `date`
(`YYYY-MM-DD`, US Eastern) and defaults to today, except that `get_slate` and `get_matchup` with a `game` follow the next
game day when today has no games (the last one if none is scheduled) and say so, and `get_matchup` with
`opponent` and neither `game` nor `date` answers an Unscheduled Matchup, which
needs no Slate. A Backtest, on/off splits and defense ranks cover a season, so none takes a `date`. Every `market` and stat-column input (`get_matchup`, `get_slate`, `get_board`, `query_game_logs` and its `stats`, `backtest_draft_target` and `save_target`'s `columns`, `graded_by` and season-average `stat`, `save_filter_set`'s `stats`) takes both spellings of the three-point stats, `3PM` or `FG3M` and `FG3A` or `3PA` (`/36` too where a column has one), and the answer keeps each tool's own spelling (crf04/statsplus#498). `get_slate` and `get_matchup` take an optional `season` (`2025-26` or `2026-27`; crf04/statsplus#330): chosen, it is sent on every Slate, Matchup and Unscheduled Matchup request, the answer and card say it was chosen and name each input that still trails on another season with its games per team, and a season CourtAI cannot serve is refused in words, never answered from another season. Omitted, they read CourtAI's default season as the web app's Matchups pages do (crf04/statsplus#348): the newest season `GET /games/seasons` offers not after the date's season, named on every request only when it is not the Published Season, and then said to be CourtAI's default; `query_game_logs` and `save_filter_set`'s player lookup do the same up to today's season, as the Log Workspace does. A failed `/games/seasons` read, or only the Published Season offered, sends every request as before. `get_targets` (its fits and Backtests) and `backtest_draft_target` do the same up to the date's season, as the Targets page and Target Lab do (crf04/statsplus#446); a default the backend refuses (`season_unavailable`, `season_after_game`) is read again with no season named, and the answer says so. An Unscheduled Matchup stays on the Published Season. `get_rotation` takes one only with `game`, to name the Slate the game is on (a player's or team's rotation covers recent games, no date).

| Tool | Answers |
| --- | --- |
| `get_slate(date?, market?, season?)` | The Slate's games, its top 10 players by one market's Season Matchup Score (`market`, the `get_matchup` vocabulary, points (PTS) when omitted; the Blend, or the one component of a single-Base market such as TOV, STL, BLK or STKS; favourable only) and its bottom 10 (unfavourable only, least favourable first); a thin score is excluded and counted, and a score of exactly 0 is in neither list. Each listed player appears once, with his season scoring (PTS only) and, for each Base the market has a component in (for PTS: Shot types, Shot zones and Play types), the component score, every slice of his Diet (largest share first) with the opponent's rank and % vs league for that slice (Traditional has no Diet: its one row), and the Base's driver for `query_game_logs` (crf04/statsplus#412). Each market is one call; the calls share each game's `/games/matchup` read through the shared cache. Without a `date` it sends `fallback=next_game_day` (crf04/statsplus#242): when today has no games the answer is the next game day's Slate (the last one if none is scheduled) and says so, naming the date; an explicit `date` is sent alone. |
| `get_matchup(game?, date?, player?, opponent?, team?, market?, season?, all_players?, all_players_diets?)` | For a player (with `market`, only that market's block; his minutes and Diet stay, and without a `player` `market` only narrows the `all_players` grid): the Season score for each market (a defensive market from a backend before crf04/statsplus#407 has no Blend, so it shows its Traditional component; FGM, FG2M, FTA and FTM are scored once the backend scores them), the component for each Base, and the 1-2 driving Bases with the game-log filter to use (exact or nearest, or the exact `sheet:` row when enabled; a Rebound types driver is always the nearest `Traditional: Rebounds allowed` filter). A TOV, FTA or FTM Play types component (crf04/statsplus#416) is weighted by his own turnovers or trips by play type, a split the backend does not send, so it names no driver row and says why (`no_driver`); those markets' drivers come from Traditional, named only when it pulls the score's way. His Diet slices still list the opponent's `<PlayType>:TOV` and `<PlayType>:FTT` rows (turnovers forced, FT trips allowed per 48; FTM reads trips) with the same caveat (`weighting`), and those rows chain by `row`, or without row filters to the nearest `Traditional: Turnovers forced` or `Traditional: Free throw attempts allowed`. It also carries his minutes in his last 10 games (oldest first, with their average), his whole Diet in each Base once (largest share first, with the league-average share and the backend's usage SD, his share against the league's distribution of shares) and, per market, the opponent's rank and % vs league in every slice of that Diet (`diet`, `markets[].bases`). For a scheduled game it also states the official NBA injury report (crf04/statsplus#219): a listed player's status and reason (`player.injury`), a player listed Out and so absent from the Matchup (`player_out`), and each team's listed players in the game view (`teams[].injuries`, labelled pregame for a past game); nothing is emitted when the report is unavailable. Its card is a court sheet: market tiles switch the market, a half court shows Shot zones (or Assist locations mapped onto the same regions) tinted by what the opponent allows and labelled with his share and the opponent's rank, the other Bases are butterfly rows, and Traditional is a rank-pill row. Without a player: each team's top scores, the opponent's softest and toughest slices, and each defense's full Defense Sheet (crf04/statsplus#462): every slice of every Base, grouped by Base, most allowed first, each read by its points row with its metric, rank, % vs league and game-log filter. With `all_players=true` (crf04/statsplus#471; ignored with a `player`) it adds every listed player's Season score in every market the payload scores, combos included, grouped by team in payload order (`all_players`): each cell with its label, its low-confidence flag (listed and flagged, while the headline top scores still exclude them), whether Last 15 agrees (its score only when it disagrees) and `no score` for a scored market with none, each player's injury status, and each team's players listed Out with no row; `market` narrows it to one market. The players are added whole while the measured answer (text, structured data and provenance block) fits under the result cap; each one past it is named (`all_players.left_out`), keeping as many players whole as leave room to name every one left out; only when even that does not fit are the names past the room counted per team (`all_players.left_out_unnamed`). The calls to read them are named, and no player is ever cut. A past game's grid marks no injury status and points to the pregame report listed per team. The Unscheduled team Matchup takes it too. With `all_players_diets=true` (crf04/statsplus#475) and no `player`, it returns a Diet view instead of the team view, for finding which players lean on a defense's softest and toughest slices in one call: every listed player on both teams (only the subject team for an Unscheduled team Matchup), grouped by team in payload order (`teams[].players`; a current game lists its Player Pool, the players with a posted line, so a rotation player with no posted line is not listed, and the answer says so (`player_pool`); a past game lists its game-log participants), each with his last-10 minutes average (`minutes_last_10`), his injury status, and his Diet in every Base the payload sends (Rebound types when sent), each slice keyed by its label with his share and the league-average share as whole percents and `vs_league` (`above`, `below` or `equal`) from the unrounded values, so a 12% share against a 12% league share still says which side it is on; a slice with no league share says so and has no `vs_league`, a zero share is kept, every Base the backend flags thin carries `thin`, and a player with no Diet reads "Diet: none reported". Each team's injury report and its players listed Out with no row are listed as in the grid, and no player is filtered. It has no scores, softest or toughest slices or Defense Sheet: join it with the team view's. The answer is complete or an error: one measured over the grid's budget returns an error and no player. With `player`, `all_players` or `market` it is refused before any backend read. For a scheduled game both views also state each team's stored context before it (`game_context`, crf04/statsplus#466), away team first, right after the heading: pace and offensive, defensive and net rating for Season and Last 10 with each window's games and games with possessions, the last 5 results with score and margin, and the days of rest since the previous game and whether it is a back-to-back; the backend's values as sent, none computed. A game whose context is not stored says so (`game_context: []`), and a backend before #466 adds nothing. With `opponent` and no `game` or `date`, a `player` or a `team` gets an Unscheduled Matchup (crf04/statsplus#95): the same reading against that opponent's latest Defense Sheet with no scheduled game, stating its as-of date and that injuries, lines, participants and head-to-head rows do not apply. For a player it also lists, per market shown, every provider's posted line with its Over and Under price (`lines`, `line_prices`; a provider with no per-pick price, such as PrizePicks, shows its line and says so; Dabble's even line is the backend's -122) and every sportsbook's line and prices with the best Over and best Under marked and the books' `as_of` (`book_lines`), as `posted_lines` (crf04/statsplus#265); a Historical or Unscheduled Matchup says it has no posted lines; on a scheduled game a scored market with no provider or sportsbook line in CourtAI's data says CourtAI has no line for it (CourtAI does not carry every book), marked `markets[].no_line` and "no line" on its card tile (crf04/statsplus#457); and a backend that sends none of the three fields adds nothing. Prices are American odds quoted as posted with their provider or book, never as a probability, value or edge. |
| `query_game_logs(player, vs?, last_n?, season?, date?, market?, minutes?, location?, opponent?, with?, without?, stats?, from_date?, to_date?, line?, line_date?)` | His game logs, optionally against opponents in a rank range on each filter (`{filter, ranks}` or, when enabled, `{row, ranks}`), and narrowed by `minutes` (`[low, high]`, whole minutes 0-48, inclusive), `location` (`home`/`away`), `opponent` (one NBA tricode) and teammates: `with` keeps games where every named teammate appeared in the game for his team, `without` drops games where any did (game-level appearance, not on-court lineups; crf04/statsplus#113). Teammate names are checked against the player list like his own: one that is not exactly a listed name is shown as the closest match, and an unknown teammate returns `teammate_not_found` with suggestions, never `player_not_found`. `stats` keeps games where his own stat line is in each inclusive range (`{stat, min?, max?}`, sent as `self_filters[STAT]`; a missing end is sent as 0 or 999, as the web app does; `3PM` means FG3M; FG_PCT, REB_CONV_PCT and AST_CONV_PCT are 0-1; REB_CHANCES and POTENTIAL_AST are NBA.com player-tracking stats, null meaning not tracked yet, never 0 and failing any range), and `from_date`/`to_date` keep games in an inclusive date range; with a Slate `date` the earlier of `to_date` and the day-before cutoff is sent (crf04/statsplus#119). The answer states every filter it applied; the season average ignores every filter except the end date, which stops it too. Includes the backend's filtered and season averages, with games oldest first, and the games over the chart line: `line` when given (a number from 0 to 1000; a game exactly on it is not over), counted against every game (except that a game with a null REB_CHANCES or POTENTIAL_AST is not tracked yet and is left out of the count when that is the charted `market`). `market` may be REB_CHANCES or POTENTIAL_AST (crf04/statsplus#349); with market REB or AST each game and both averages blocks also carry that stat's chances and conversion (`REB_CHANCES`, `REB_CONV_PCT`; `POTENTIAL_AST`, `AST_CONV_PCT`), passed through from the backend (conversion is a ratio of sums in the averages); with a makes market each game and both averages blocks also carry its attempts (`FG3A` with 3PM, `FGA` with FGM, `FTA` with FTM, `FG2A` with FG2M; crf04/statsplus#498). With none, the line day's line for the charted stat comes next (`posted_line` on the backend body, crf04/statsplus#238; today's, or the `line_date` day's; with neither `line_date` nor `date` and no game of his today, his next game's within 7 days, crf04/statsplus#244, labelled with that day; PrizePicks first, a past game's stored closing line when its pool is gone): every game is counted over that one line (`line.source` `posted_line`, with `line.label`, `provider`, `game_date`, `matchup`) and no closing ticks are drawn; a null or absent `posted_line`, or none for that stat, falls through. After that, a points game whose backend row carries a stored sportsbook closing line (`closing_line`, 2025-26, DraftKings first; crf04/statsplus#216) is counted against its own line and every other game against his season average rounded to 1 decimal like the web app; the books and how many games had a real line are stated (`line.closing_games`, `line.books`, `line.season_average_games`, and each game's `closing_line`). The line and its source are named beside the hit rate. With a posted line it also lists, for that line's game (its teams and date), every provider's line with its Over and Under price and every sportsbook's line and prices with the best Over and best Under marked and the books' `as_of` (`line.prices`, from `posted_line.provider_lines`, `line_prices` and `book_lines`; crf04/statsplus#265), quoted as posted in American odds; a backend that sends none says so in the same sentence as the line. Every answer ends with `url`, the Log Workspace link `https://courtai.app/?<filters>` carrying the same filters (with a Slate `date`, its cutoff as `date_to`), the charted stat as `line_type` (PTS omitted, `3PM` as `FG3M`) and a named `line`; `url_limits` names what it cannot carry: a stat the web app cannot chart (REB_CHANCES, POTENTIAL_AST: no `line_type` or `line`), a line outside the web app's format, or a line day. |
| `get_targets(date?)` | Your Targets resolved against the Slate, and the players who fit them, with each Target's Conditions and stat preferences in words (crf04/statsplus#119). A defender Condition is named from the opponent's roster (`/teams/<tricode>/season-minutes`), or shown as unnamed with a limit; the player-minutes Condition is stated as narrowing Backtests only. The fits and each Target's Backtest read CourtAI's default season (2026-27 once it is offered; crf04/statsplus#446), named in the answer; each Target carries its Backtest (crf04/statsplus#154), read once through `GET /user/targets/backtests` and then `GET /user/targets/<id>/backtest` for each `uncached` Target, at most four at a time; a failed Backtest says so for that Target only. Every stat-preference column is summarised with the web app's figures (mean and relative difference from each player's own season average, /36 and % columns weighted by minutes and attempts, hit rate = player-games above it). Its card (T2) is one row per Target that opens to the web app's record. |
| `get_season_stats(player, season)` | A player's regular-season totals and per-game averages for a past season (crf04/statsplus#277, `GET /players/season_stats`; 2023-24 and 2024-25, stored apart from game logs, so retired players are included). The name resolves against that season's rows (`needs_choice` when ambiguous, `Name (TEAM)` picks between namesakes; a name in no row comes back with close names), and the answer leads with per-game PTS, REB, AST, STL, BLK, TOV, MIN and 3PM, then FG, 3P and FT percentages, games played with wins and losses, and the team, then the season's totals (the backend's own figures; the tool shows no player id). Rows are NBA.com's, so a traded player has one combined row whose team is the last one NBA lists: every answer says so. A season the backend has not loaded (`404 season_not_loaded`) is stated with the loaded seasons and a pointer to `query_game_logs` for the current season. A season's rows are held per process for an hour, so one fetch serves every player asked about it, and a held season still has the caller's account confirmed. Text-only, no card. |
| `get_injuries(date?, team?)` | The official NBA injury report as the backend stored it (crf04/statsplus#220): each listed player's team, status, reason, the report's own time, when it was last retrieved, whether it is stale, and his regular-season minutes per game with the games and season they cover (crf04/statsplus#230; the published season's once he has 5 games in it, else the season before, else none: both are limits). A backend that ships crf04/statsplus#488 sends the report date's season and the season before for every player, and a line reads this season's minutes and games, then last season's, or the one it has, labelled with its season; the opening names the default season (`minutes_season`, beside the unchanged `minutes_published_season`), or says no season's minutes are available when it is null. Entries run by team, then this season's minutes, then last season's, high to low, none last. Its card shows each team's summed Out, Doubtful and Questionable minutes (this season's, else last season's) as one bar on a shared scale, with the players as chips carrying both figures. An empty day and an unavailable report are returned as limits, never as "no one is hurt". Omit `date` for today (US Eastern). |
| `get_board(date?, market?, game?, team?, sources?, only?, cursor?)` | Every posted line for one market across a Slate (crf04/statsplus#373, `GET /games/board`), in one call. Without `market`, an index: the day's games, each market with posted lines, its player count and the sources posting it. With `market`, one markdown table per game (`## AWAY @ HOME (tip ET)`), a row per player (Out and other injury statuses labelled) and a column per source posting that market, providers first in `line_prices.provider_entries`' order, then sportsbooks, so a market no book posts has no book column. A cell reads `line over/under` in American odds as posted; `—` is no line or no price on that side, and a provider with no per-pick price (PrizePicks) shows its line alone. `≠` before a name means its sources post different lines; `only='disagreements'` keeps just those players. `game` (a label such as 'GSW @ LAL', resolved against the board's games), `team` (tricode or name) and `sources` (display names or keys) are sent to the backend. Each source's status (`fresh`, `stale-served`, `missing`) and age in minutes is stated once, and the as-of footer names stale and missing sources. Rows run in the contract's order (crf04/statsplus#374): games by tip, then label; players by team, then name, then player id. A sportsbook-quoted player the athlete catalog cannot name is never a row; the backend's count of them (`omitted.book_only_unnamed`, per market `book_only_unnamed` in the index) is stated in the closing line, or on the market's index line, when it is not zero. A player outside the Player Pool with a sportsbook line is a row with only book cells (`—` in every provider column), and `≠` compares the lines of whichever sources post. Pages hold 60 players across games; the closing line gives players shown and omitted (those before this page, and those on later pages with their games named), the `≠` count and the opaque `cursor` for the next page (date, market, filters, the slate's game order as page 1 read it, by game id, and the key of the last row shown: its game's place in that order, team, name and player id; no id is ever in the text). The next page reads the board as it is then and starts after that key in the recorded game order, so neither a refresh nor a tip-time correction between pages skips or repeats a player present on both reads; a player newly added before the key is not shown on later pages. A recorded game that has gone is skipped; a game new since page 1 follows every recorded game, in the contract's order as of the page that first reads it, and keeps that place on later pages. A cursor states its `only`; passing a different one, `only='all'` included, is refused. With `only='disagreements'` and no player whose sources differ, the answer says so with the count left out and still closes with its counts. `structuredContent` carries only the date, market, sources, counts and cursor: the rows are text only. The `/games/board` payload is shared through the cache, so a scan's pages read it once. With `game` and no `market` (crf04/statsplus#465), one game's every market in one call, for a one-game deep dive: the game's index (`game=<id>`) names the markets posted in it, each market's board for that game is read side by side (6 at a time, through the cache), and each renders as its own `## MARKET: N players, ≠ on K.` table with the market mode's columns and cells; `team`, `sources` and `only` apply to every market. A market the filters leave empty is named on its own line with its catalog-unnamed count (`markets_without_rows`), a market whose read fails is named as unavailable (an account refusal fails the call), and each source's status and age is the least fresh read of it. No cursor: a realistic game is about 37,000 characters; markets past a budget of 130,000 characters are named, to read with `market` and `game`. `structuredContent` carries the date, game, sources and each shown market with its player count. No implied probability, edge, consensus line or median. Text-only, no card. |
| `get_defense_ranks(base, metric?, season?)` | Every team's rank, value and % vs league in each row of one Defense Sheet Base (crf04/statsplus#473, `GET /teams/defense-ranks`), in one call: Shot types, Shot zones, Play types, Assist locations, Traditional or Rebound types. Rows keep the Base's order, each with its league average, its unit and its `query_game_logs` filter as `get_matchup` words and chains the same row (every Sheet row is per 48, worded by `row_metric`; a Rebound types row chains to Rebounds allowed, never its own `sheet:rebound_types:` row); teams run in the backend's rank order, most allowed first. `metric` (a stat key such as `FGM`, or a row reference) and `season` are sent to the backend, which ranks; with no `season`, CourtAI's default season, as `get_matchup` reads it. An unpublished or partial league is stated with the backend's reason and ranks no team. Whole rows render up to a budget of 130,000 characters; any later row is named by its reference, to read with `metric`. Text-only, no card. |
| `get_injury_scenarios(date?, game?, player?, teammate?)` | Injury Scenarios (crf04/statsplus#220): for each player the stored report lists as Questionable, Doubtful or Out, each rotation teammate's full-game split in games he missed and per-36 split with him off the floor, against the baseline with him, for PTS, REB, AST, PRA and 3PM. Questionable and Doubtful players get a `plays` and a `sits` branch, Out players only `sits`. The answer leads with the spots the backend flags (both shifts at least 10% the same way), grouped by game, each with its samples, season spans and `beat X of N` against today's line; unflagged and insufficient rows are counts. Every other scored row gets a compact line with its figures and limits. Limits (stale report, no line, insufficient sample, stale or missing on/off split) are stated beside their numbers. Output is bounded: whole games in order, flagged games first, and games that would pass the size budget are named as left out (call again with `game` or `player`). Where the backend has stored rotations (crf04/statsplus#239), each flagged spot also gives the teammate's starts and minutes per game in the games the injured player missed vs played, each beside its games, with the seasons spanned, an insufficient sample (under 3 games without him) and the without games that have no stored rotation; a scenario for a regular starter (more than half of his games played) lists the teammates who started more often without him, and lists teammates outside the 15-minute set whose minutes jump when he sits (never flagged). Rotation figures are context and never change a flag. When the backend's `pair_window` says some of the teammate's games for the team fell outside the window because the two were not teammates then (crf04/statsplus#467), the row states, in the same sentence as its samples, the date the samples start and how many of his games for that team were left out, and its structured figures carry `pair_window: {from, team, excluded_games}`; a row without `pair_window`, or with `excluded_games` 0, reads as before. Filter by `game` ('DET @ CHA') or `player` (a name or part of one, resolved against the report; `needs_choice` for namesakes), and by `teammate` (a full name: only his rows, in the scenarios of his team; a name on no listed player's team is said, not an error). A backend that reports each season (crf04/statsplus#485, its `injured` carries `seasons`) gets the per-season answer: each scenario opens with the injured player's missed and played games per season (and says so when he has missed none this season); each flagged market leads with its `flag_season` sample and lists the other season's after it as context, so no figure spans two seasons; a teammate's rotation (starts, games played beside team games, minutes per game played, per season), context and pair window are stated once for all his markets; the structured data names each flagged teammate's markets and flag seasons, and the samples are in the text only, so a game like OKC @ POR on 2026-11-10 (11 players, 106 flagged spots) fits. The backend's `g_league_skipped` (G League or two-way assignments that open no scenario) is stated when above 0. |
| `get_on_off(team, on?, off?, season?)` | A team's on/off-floor splits (crf04/statsplus#220) from StatsPlus play-by-play, or from PBPStats for a season not served from it, each answer naming its source and any game left out (crf04/statsplus#410), while every `on` player (at most 5) was on the floor and every `off` player (at most 15) was off it: each teammate's minutes, possessions, usage and per-36 rates, with no sample threshold applied, beside his minutes, usage and per-36 rates over his full season with the team, whatever the lineup and the asked minutes included (crf04/statsplus#229, crf04/statsplus#460: a second `/on_off` read with no players). Raw totals are not passed on. Names resolve against the team's season roster (`needs_choice` when ambiguous); a stale (cached) or unavailable split, or comparison, is stated as such and never fails the call. Its card is a sortable heat table: each cell is the asked rate over its change against his full season (display arithmetic in the card), headers sort by change or by rate, and rows under 150 minutes fold away. |
| `backtest_draft_target(opponent, qualifiers, defender?, from_date?, to_date?, player_minutes?, columns?, graded_by?, season?)` | The Backtest of one unsaved Draft Target (crf04/statsplus#103), saving nothing (`save_target` keeps a Draft, only when you ask): the season and why it was read (`season` is `2025-26` or `2026-27`, the only seasons available; omitted, CourtAI's default season, the newest it offers, as the web app's Target Lab reads it, crf04/statsplus#446; a season before the default is the past season), the players who faced the opponent and fit every Qualifier, each one's games and minutes (total, a game, and his own season minutes a game; unreported when a game has no box line) and mean difference from his own season average per stat column, the summary, the opponent's games kept by the Conditions, and today's fit count. The summary and each player's figure are the web app's (crf04/statsplus#154: /36 and % columns weighted, hit rate = games above his own average), and each column names its change and baseline (crf04/statsplus#464: raw = per game vs his season per-game average, per-36 = per 36 minutes vs his season per-36 rate weighted by minutes, % columns in percentage points weighted by attempts, PTS/FGA per shot weighted by FGA), and each Qualifier carries the league average share of its slice. On a 2026-27 Backtest a player whose 2026-27 Diet is thin for a Qualifier's Base fits on his 2025-26 shares; the backend's `diet_season` marks each such share, which reads "(2025-26 Diet)", and the limit line says so (crf04/statsplus#417). A Qualifier is a rule a player must meet, told apart by `base`: a Diet share (a per-Base slice enum), a Position (`{"base":"position","groups":[...]}`, a non-empty subset of Guard/Wing/Big, at most one per Target, crf04/statsplus#351) or a season average (`{"base":"season_average","stat","comparator","threshold"}`, threshold 0 or more); each player shows his Position, and `players_without_position` is stated beside the fit count. Diet slices are a per-Base enum; a defender is named and resolved on the opponent's roster for the Backtest's season, which the Backtest then reads, and an ambiguous name returns `needs_choice`. An empty Backtest, or a thin 2026-27 (pointing to the 2025-26 Backtest by name; nothing earlier is ever suggested), is stated as a limit, and a season whose data is unavailable is an error, never an empty Backtest. Its card (B1) is the web app's Lab: Qualifier rails, the summary strip, the waffle and the Games list. Per-game rows go only to the card (`_meta["courtai/record"]`); the text points to `query_game_logs` for them. |
| `save_target(opponent, qualifiers, defender?, from_date?, to_date?, player_minutes?, columns?, graded_by?, season?, note?)` | Saves one Draft Target as a Target in your account (crf04/statsplus#255), only when you ask: `POST /user/targets` with the Draft `backtest_draft_target` builds (the same code), plus an optional `note` (up to 280 characters). `columns` and `graded_by` become the Target's stat preferences and are omitted when not given, so the web app's default columns apply; `season` is sent so a defender Condition is checked in that season and is not stored. Returns the saved Target's title, its Qualifiers and Conditions in words and `https://courtai.app/targets/<id>`. A Target for that opponent with the same Qualifiers, and the 50-Target cap, come back as data, as does a 400 `invalid_input` (the backend's message), and nothing is saved. Text-only, no card; the one create, never an edit or a delete. |
| `save_filter_set(name, player, season?, last_n?, from_date?, to_date?, vs?, minutes?, location?, opponent?, stats?, with?, without?)` | Saves one Saved Filter Set in your account (crf04/statsplus#255), only when you ask: `POST /user/saved-filter-sets` with `name` (1-100 characters) and the query string of the `query_game_logs` filters it holds, mapped by the same code and written in the web app's canonical parameter order and encoding (`filterUtils.js`). It has no `market`, `line`, `line_date` or `date` and never applies the Slate-day cutoff, so the set is timeless; the player is resolved as `query_game_logs` does (`needs_choice` when ambiguous) and saved under the name typed, which the backend resolves the same way each time; a name that is not exactly in `/players` is saved with that disclosed and suggestions in the text, and `/players` never gates a save. Repeated ranges on one stat are saved as their intersection (none overlapping: nothing is saved). Returns the name, the filters in words and `https://courtai.app/?<query_string>` to open in the Log Workspace (there is no link for one set). A name that already exists, the 100-set cap and a 400 `invalid_input` come back as data and nothing is saved. Text-only, no card; the one create, never an edit or a delete. |
| `publish_report(report, calls, show_author?, listed?, notes?)` | Publishes one CourtAI report, a public page at `https://courtai.app/reports/<id>` (crf04/statsplus#342), when the assistant has finished a report the user wants as a page or a skill says to publish. `report` is the writing, plain text checked against the contract's limits before anything runs: `title` (120), `date?` (YYYY-MM-DD), `opening` (up to 3 of 600), `skill?` (`name` 60, `url?` on `https://courtai.app/`), `footnote?` (300) and exactly one of 1-5 `tabs` (a slate of graded spots: `title` 30, `layout` `tiles`/`rows`/`list`, up to 60 `items`: `title` 120, `tag?` strong/lean/thin/pass/tipped, `subtitle?` and `key?` 240, `body` up to 6 of 1500, `bullets` up to 10 `[label 80, text 300]`, `watch?` 500, `cards` up to 8 call ids, `sources` up to 12 `[fact 200, http(s) URL 500]`) or 1-120 `blocks` (crf04/statsplus#380: a single prop, an argument with cards inline, or prose; each `{id, type, ...}` with an id unique across the document, of type `heading`, `paragraph`, `list`, `callout`, `card`, `cards` (a row of 2-3), `spot`, `table` (each row one cell per column), `items`, `sources`, or `tabs` (2-5 tabs of 1-60 blocks, top level only); the 120 counts blocks inside tabs; limits per the contract). `calls` (at most 48, ids unique, each `{id: a-z0-9- up to 40, tool, args}`, every card id naming one) are rerun server-side as the caller, through the same argument validation and code as the tool itself (`query_game_logs`, `get_on_off`, `get_matchup`, `get_rotation`, `get_injuries`; `get_injury_scenarios` draws no card, so it is not one); the publish counts once against the per-minute limit and each rerun once against the daily limit only, all charged before any runs (a day too short for every call refuses with nothing run). A call whose args the tool refuses, or whose rerun errors, returns `needs_choice`, draws no card (`get_matchup` without a player, `get_rotation` without `game`) or shows data a backend outage kept out (a `get_injuries` report the provider did not answer, a `get_on_off` split or its comparison) refuses the publish, naming the call id, and nothing is posted. Otherwise `POST /user/reports` carries `{report, calls: [{id, tool, args, structured, meta?, card}], cards: {<card>: <html>}, show_author, listed, notes?}`: each call's `structuredContent` and card `_meta`, and the HTML `ui://statsplus/<card>.html` serves for each distinct card, so a report keeps rendering after a card changes. `listed` (default false, set only when the user asks to share the report publicly) puts it in the public Research feed at `https://courtai.app/research` (crf04/statsplus#372) and always sends `show_author: true`. `notes` (crf04/statsplus#377) is the user's own words, sent exactly as given and left out of the body when absent; the description has the assistant confirm the card list and ask for notes before publishing, and never draft, rewrite or summarise them. Returns `{published: true, id, url, listed}`; the backend's 400 `invalid_input`, 409 account cap, 413 size cap, 429 rate limit and 403 waitlist, and for a listed report 409 `handle_required` (no public handle yet: the user chooses one with the List toggle on a report page at courtai.app) and 429 `listed_limit` (5 listed in 24 hours), and 400 `notes_links` (notes with a link) and `notes_too_long` (over 2,000 characters), and the publish itself over the caller's per-minute or daily limit, come back as `{published: false, limits}`. The call log keeps counts only (`notes_chars` for the notes), never the report's text. Text-only, no card; a create, never an edit or a delete. |
| `get_rotation(player?, team?, last_n?, season?, game?, date?, without?, game_logs?)` | Who starts, how many minutes a player plays and when (crf04/statsplus#223, `GET /games/rotation`). For a `player` (`Name (TEAM)` picks between namesakes; an ambiguous name returns `needs_choice`): his games, games played, starts, closing games (on court at the end of the fourth quarter), minutes and stints per game and minutes by period (Q1-Q4, OT), recent vs the whole season side by side, then each recent game, newest first, as starter or bench with its minutes and every stint (`Q1 12:00 to Q1 2:36`); recent is up to his current team's last `last_n` games that list him on the box score (games before a trade do not count; a listed game he missed counts as a game at 0.0 minutes, so recent can hold fewer than `last_n` games). For a `team`: each of the team's recent games with its starters, then the players (on its box score in at least one of those games) whose minutes changed most, each over his own windows: recent = up to his last `last_n` games for this team that list him, DNPs and inactives as 0 minutes; season = all his games, every team included; between recent and season in the backend's order (largest change first, at most 10; `change` is the backend's rounded figure). A response marked `team_games_counted` (crf04/statsplus-backend#767) instead counts his team's games inside his time with each team, reads a game with no box-score line for him as missed, averages over games played (`N team games, played M`), and a team lists the 10 largest changes and then every player who played none of the recent games, saying how many players it leaves out. `last_n` (default 5, 1-20) counts games; `season` is `YYYY-YY` and defaults to CourtAI's default season, the one `query_game_logs` reads. Regular season only; a 404 with `details.reason` `no_rotation_data` is stated as no rotation data for that season, any other 404 as an unknown player or team. Every average, count and change is the backend's; the tool computes none and shows no game or player id. The player and team views are text-only: no card. With `without` (one name or a list, with `player` or `team`; crf04/statsplus#239, crf04/statsplus-mcp#102) the whole `season` is split into games every named player missed (0 minutes on the team's box score) and games every one played (a mixed game, or one with no box-score line for the team, is left out; each name is sent as a repeated `without` with any `(TEAM)` suffix split off, `last_n` is not sent, and `without` with `game` is refused): a player's games, played, starts, minutes per game (DNPs as 0) and closing games without vs with, the backend's minutes change, then the games without; a team's starters in the games without (starts without vs with) and its largest minute changes without vs with (at most 10, or, when the backend sends stats, every teammate who played a game without, crf04/statsplus#252, each with every box-score average the backend sends (PTS, REB, AST, 3PM, PRA, FGA and the rest of the game log's counting stats, in its order; a null one is left out) per game played without vs with and the games behind each side, stating non-zero `missing_logs`; a player's view states his own stats beside his split; an older backend without `stats` gives the text above unchanged). A split from fewer than 3 games without is stated as insufficient in the same sentence as its numbers. `game_logs=true` (with `without`, for a script or card; crf04/statsplus#295) also asks the backend for each side's games (date, started, minutes, box score, newest first) and sends them as the result's `_meta["courtai/game_logs"]`: the player's `without`/`with` lists, or every teammate's keyed by name under `players`; the text and structured content are unchanged. An unknown or ambiguous `without` name comes back in words or as `needs_choice`. Text-only, no card. With `game` (`'DET @ CHA'`, `'Pistons at Hornets'`) and `date` (required with it; `game` cannot be combined with `player` or `team`, and `last_n` and `season` are ignored with it) it answers one game's rotation (crf04/statsplus#233, `GET /games/rotation?game_id=`; the game is found on that date's Slate as `get_matchup` does, and a game that is not there returns the day's games): one block per team, away first, headed `N played, M DNP`, each player who played on one line with starter or bench, minutes, closed, minutes by period and every stint (`in Q1 12:00 → out Q1 2:36`), in CourtAI's order (starters, then minutes), and the players who did not play on one `DNP:` line; a game with no stored rotation (not played yet, in progress, or its feed rejected) says so. It renders the rotation card (`ui://statsplus/rotation.html`): wider than 520 px the two teams side by side in dense rows, at 520 px or narrower stacked with players under 10 minutes folded into an expandable `+ N more · X min` line; bars sit on a whole-game timeline (Q1-Q4 720 s, each OT 300 s). |

**Seasons that differ (crf04/statsplus#304).** After a Season Cutover, a Matchup input whose family has not met its Readiness Rule is served from the previous season, and the backend lists it in `trailing`. While anything trails, `get_matchup` adds a limit naming each trailing family, its season and the rule it waits on ("Scores use 2025-26 Diets and team defense until every team has played 10 games; every other input is 2026-27", the last clause only when the Matchup names its Published Season), labels each Base whose Diet or opponent rows trail (text and card), and an Unscheduled Matchup's heading dates and seasons each input. `get_slate` states one such sentence (`season_note`), from the Slate's own `trailing` (crf04/statsplus-backend#552) or, from an older backend, its Matchups' lists merged. With nothing trailing, answers are unchanged.

Resource `statsplus://vocabulary` holds the glossary (including the as-of line
and what "stale" means), the rank scale, the Base -> filter table, the
shot-zone fallbacks and every Qualifier slice key with its label.

Every answer ends with an as-of footer (crf04/statsplus#107), rendered from the
`provenance` block the backend returns: one line naming the data's cutoff dates
(US Eastern) by user-facing name ("Data as of the 2026-09-23 game logs and
Diets."), plus the schedule, player pool and injuries with their own retrieval
age when the answer used them (a source read at a known time but given no
status, such as a player pool one of whose providers did not answer, is stated
with its age and "freshness not reported"). A `Stale:` line names each group the backend's
own freshness rule calls stale, with its age; an `Unavailable:` line names
missing data. A past season is named. The MCP never computes freshness itself,
and a backend that sends no block gets no footer. For MCP Apps clients,
`structuredContent` carries that block exactly as received (`provenance`, the
Matchup's older stream-keyed entries included) and the footer lines
(`data_as_of`), with `data_age: {as_of, state}` (crf04/statsplus#155): the oldest Publication date the
footer names (the oldest source retrieval when it names none) and `stale` when it has a `Stale:` or
`Unavailable:` line, else `fresh`. Each card ends with one line built from `data_age` ("Data as of Sep 9 ·
stale"), which opens to the footer lines less the sentence addressed to Claude; the cards draw no other
definitions or limits, which stay in the text. `get_slate`
carries the Slate's own block unchanged at the top level. Its games' Matchup
blocks are the one deliberate exception to carrying blocks unchanged: each is
about 22,000 characters on a full Slate, and fifteen of them made the QA
backend's 15-game Slate a 346,000-character result, over the 150,000-character
result cap, so an Apps client got an error with no footer at all. They are
compacted instead: `matchup_generation` lists every distinct Publication read
behind them once, and each game's `matchup_provenance` holds its Matchup's
`sources` as received and, under `generation`, the positions of its own reads
in `matchup_generation`; the Matchup's older stream-keyed entries are not
carried. Two reads are one Publication read when they differ only in
`age_seconds` and `freshness` (Matchups fetched a second apart report different
ages for the same Publication), and an unavailable read is never merged with an
available one. The entry listed is the least fresh of those reads (stale over
fresh, then the oldest), otherwise exactly as received, so the answer never
claims fresher data than any game used. The same 15-game Slate is about 46,000
characters of structured content, whether its Matchups were read in one second
or fifteen. Its footer covers all of them, the same way: every Publication at its
least fresh read, every source taking its least fresh read. A `get_matchup` answer read from the Slate alone (no such game, or an
empty Slate) carries the Slate's block.

`get_slate`, `get_matchup` (with a player), `query_game_logs`, `get_targets`, `backtest_draft_target`,
`get_injuries` (`injuries.html`) and `get_on_off` (`on-off.html`) each render an
[MCP Apps](https://modelcontextprotocol.io/specification/draft/extensions/apps)
card in a client that supports it (Claude Desktop); `get_matchup` without a player, `get_rotation` for a player or a team, `get_injury_scenarios`, `get_season_stats`, `get_board` and `get_defense_ranks` stay text-only; `get_rotation` with a `game` renders the rotation card. Every
fact a card shows is also stated in the tool's text, so a non-Apps client reads the same answer. The one
exception is the Targets and Backtest cards' per-game record (each player-game's value and margin), which
travels only in the result's `_meta["courtai/record"]` to an MCP Apps client: the text states every summary
figure and points to `query_game_logs` for game rows. Those two cards load Barlow Condensed from Google
Fonts for their tricodes, and the Game-log card loads Barlow and Barlow Condensed for its text
(crf04/statsplus#384); each declares the origins in the resource's `_meta.ui.csp.resourceDomains`, and a
host that refuses them falls back to a system face. See
[AGENTS.md#cards](AGENTS.md#cards) for how the cards are built and verified.

The server instructions say how to shape an answer (crf04/statsplus#143), and `get_slate`, `get_matchup` and
`query_game_logs` open their text with a `Reading:` line saying the same for that result. A client that
negotiated MCP Apps also gets a second line saying the user sees the card, added on each call (never cached);
a text-only client never does.

Every rank runs **1-30, where 30 = allows the most** of the metric (1 = allows the fewest; crf04/statsplus#121). A nearest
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
| `STATSPLUS_GAME_LOGS_DATE_TO` | No | Backend support has shipped (crf04/statsplus-backend#307) and production sets `1`; the code default is off. At `1`, `query_game_logs` sends `date_to` = the day before the Slate date, so the game being asked about is never in its own evidence. While it is off, the result says "no cutoff" and lists the gap under `limits`. |
| `STATSPLUS_SHEET_FILTERS` | No | Backend support has shipped (crf04/statsplus-backend#308) and production sets `1`; the code default is off. At `1`, Matchup and Slate drivers carry their exact Defense Sheet row reference (`sheet:<base>:<row key>`), and `query_game_logs` accepts it as `vs: [{row, ranks}]`, ranking on exactly the Matchup's metric (except Rebound types rows, which have no game-log equivalent: they are never `row`s on a driver, and a `sheet:rebound_types:*` row passed in ranks the nearest metric, `OPP_REB`, and says so). At `1`, `query_game_logs` also takes the web app's 15 Defense Sheet Team Filters by readable label (crf04/statsplus#311: `Shot zone: Restricted Area Makes`/`Attempts` and the other four zones, and five `Shot type:` rows such as `Shot type: Pull-Up 3PA`), each sent as its exact `sheet:` token with no `row` needed, and a driver on one of those rows carries that label as `filter` beside its `row`. Whatever the setting, the `Play type:` labels send their points row `sheet:play_types:<Key>:PTS` (points allowed per 48 from that play type, crf04/statsplus#318), never the per-possession bare token, so a play-type driver chains `exact`. While it is off, drivers name a readable filter marked `exact` or `nearest filter`, with the reason when it ranks a different metric, and those 15 labels are refused like a `row` (their tokens need the same backend support). |
| `STATSPLUS_HIDE_DATA_AGE` | No | Set to `1` to hide data age, e.g. while filming a demo (crf04/statsplus#143). Tool text and cards then carry no `Data as of` / `Stale:` / `Unavailable:` footer, and the server instructions drop the staleness rule. `Limit:` lines are unchanged. Off by default. |
| `STATSPLUS_LIMIT_PER_MINUTE` | No | Default `20`. The per-uid (Firebase uid remote, `owner` stdio) tool-call cap per rolling minute. A capped call returns `limit_reached` as data, not a transport error. In-process only: correct for a single Railway replica. |
| `STATSPLUS_LIMIT_PER_DAY` | No | Default `300`. The per-uid daily tool-call cap, independent of the per-minute one. |
| `STATSPLUS_CACHE_TODAY_TTL_SECONDS` | No | Default `60`. How long a `get_slate`/`get_matchup` result for today's Slate date stays in the shared cache. A past Slate date is cached for one hour, so a new Publication or correction reaches it within the hour; `get_targets` and `query_game_logs` are per-user and are never put in this cache. |
| `STATSPLUS_CACHE_MAX_ENTRIES` | No | Default `500`. Caps the shared cache's entry count; over the cap, the least recently used entry is evicted first. |
| `STATSPLUS_ACCESS_TTL_SECONDS` | No | Default `300`. How long, per process, the server remembers that a caller's account passed the backend's gates (signed in, not waitlisted) before it serves that caller a shared-cache hit again. A caller whose memo has lapsed costs one `GET /user/profile` with their own token; a waitlisted account never gets a hit. Account standing changes reach the cache within this time. |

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
  viewer, keyed by date and season (and game, and player, and `get_slate`'s market; `date=None` resolves to the current
  US Eastern date before it becomes a key, and a `get_matchup` game/player key
  folds case and whitespace only). A past Slate date is held for one hour, so a new
  Generation reaches it within the hour (crf04/statsplus#107); today's
  date ("today" in US Eastern, the Slate date convention) is held for
  `STATSPLUS_CACHE_TODAY_TTL_SECONDS` (default 60s). The cache is capped at
  `STATSPLUS_CACHE_MAX_ENTRIES` (default 500), evicting the least recently used
  entry first. `get_targets` and `query_game_logs` are per-user and are never
  cached; a result degraded by a transient backend problem (e.g. one game's
  Matchup failing on a `get_slate` call) is never cached either. Each entry keeps
  the provenance it was built from, so a cache hit's as-of footer never claims
  fresher data than the entry used.
- **Logs.** One JSON line per tool call to stdout, with a hashed (never raw) uid,
  the tool and its arguments, latency, backend calls made, response size, whether
  the cache was hit, and the outcome (`ok`, `error` or `limit`). No third party, no
  durable storage.
- **Usage events.** Each tool call also posts one usage event (tool, outcome, latency) to the
  backend's `/usage/mcp-tool-calls` with the header `X-CourtAI-Client: mcp` (crf04/statsplus#261). The
  post is best-effort (3 s bound, never retried, failures swallowed) and the backend stores it.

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
        "STATSPLUS_GAME_LOGS_DATE_TO": "1",
        "STATSPLUS_SHEET_FILTERS": "1"
      }
    }
  }
}
```

Reopen Desktop and check that every tool in the [Tools](#tools) table appears in the tools menu.
Then try:

1. "What's on the April 10 slate?"
2. "How's Cade Cunningham's matchup against Charlotte?"
3. "Show his game logs against defenses like that."
4. "Do any of my Targets hit that night?"

## Remote server (crf04/statsplus-mcp#3)

`statsplus-mcp-remote` runs the Streamable HTTP server: it is its own OAuth 2.1
authorization server (built on the MCP Python SDK's
`OAuthAuthorizationServerProvider`), with a Google sign-in page it serves itself
at `/login` (Firebase `signInWithRedirect(GoogleAuthProvider)`, no popup, from a button click; the server proxies `/__/auth/*` to `<project>.firebaseapp.com` and sets the page's `authDomain` to its own host, crf04/statsplus#237). A viewer adds the
connector's public URL (`https://<host>/mcp`) in Claude (web, Desktop or
mobile), ChatGPT (Developer mode) or Grok Bot (custom connector), signs in with Google, and every tool call
after that runs against their own StatsPlus account, never the owner's.
Registration accepts exactly three HTTPS redirect URIs, Claude's
`https://claude.ai/api/mcp/auth_callback`, ChatGPT's
`https://chatgpt.com/connector_platform_oauth_redirect` and Grok Bot's
`https://www.cursor.com/agents/mcp/oauth/callback`, plus HTTP loopback on
any port. Discovery advertises RFC 9207 issuer identification and every
authorization response carries `iss`, which ChatGPT requires before it uses that
stable callback.

Discovery, PKCE and the token endpoint are the SDK's; this server supplies the
Firebase bridge, the grant store (one row per signed-in viewer,
`migrations/0001_grants.sql`, holding their Firebase uid, their **encrypted**
Firebase refresh token, and a **hashed**, rotating MCP refresh token) and the
Dynamic Client Registration store (one row per registered client,
`migrations/0002_clients.sql`, so a deploy or restart does not forget a
`client_id` and break every viewer's next refresh), and the access tokens and
authorization codes it has issued (`migrations/0003_issued_tokens.sql`,
**hashed**, deleted with their grant, so a deploy or restart does not sign a
connected client out; crf04/statsplus#272). See
[AGENTS.md](AGENTS.md#layout) and `src/statsplus_mcp/remote/` for the design
and crf04/statsplus-mcp#3 for the contract.

### Remote environment

Every variable in the [Environment](#environment) table above applies to the remote server too,
except `STATSPLUS_FIREBASE_REFRESH_TOKEN` (each viewer's token is stored in their grant instead).
Beyond those:

| Variable | Required | Meaning |
| --- | --- | --- |
| `STATSPLUS_FIREBASE_API_KEY` | Yes | The StatsPlus Firebase web API key (public; same as the web app's). |
| `STATSPLUS_FIREBASE_PROJECT_ID` | Yes | The Firebase project id, e.g. `statsplus-xxxxx`. Used to verify ID tokens (`aud`/`iss`) and to build the login page's `authDomain` (`<project-id>.firebaseapp.com`). |
| `STATSPLUS_GRANT_ENCRYPTION_KEY` | Yes | A Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) that encrypts every stored Firebase refresh token. Rotating it signs everyone out (existing grants can no longer be decrypted); treat it like a password. |
| `DATABASE_URL` | Yes | The MCP's **own** Postgres (`migrations/*.sql`: grants, DCR clients, and issued access tokens and codes), not the backend's database. A standard `postgresql://` DSN. |
| `STATSPLUS_ISSUER_URL` | Yes | This server's own public HTTPS URL, e.g. `https://mcp.courtai.app` (no path). The connector URL viewers add is `<this>/mcp`; the login page is `<this>/login`. |
| `STATSPLUS_LEGACY_ISSUER_URLS` | No | Comma-separated earlier public URLs of this server (no path), e.g. `https://statsplus-mcp-production.up.railway.app`. Connectors added from one keep working: sign-ins and grants for `<that>/mcp` are treated as `<STATSPLUS_ISSUER_URL>/mcp`. |
| `STATSPLUS_WEB_ORIGINS` | No | Comma-separated web app origins the Report Builder routes admit over CORS, e.g. `http://localhost:3000` for a local frontend. Default: `https://courtai.app,https://www.courtai.app,https://staging.courtai.app`. Setting it replaces the default. |

### Report Builder routes

The web app's Report Builder (crf04/statsplus#382) previews and publishes Cards through two routes,
`POST /web/cards/preview` and `POST /web/reports`, specified in crf04/statsplus
`docs/contracts/report-builder-cards.md`. Each takes the browser's Firebase ID token as
`Authorization: Bearer`, verified the same way as the login page's, and calls the backend with it. A
preview counts one call against the user's per-minute and daily limits; a publish charges each card's rerun
to the daily limit, as `publish_report` does, and posts with `origin: builder`. A preview body over 32 KiB
or a publish body over 2 MiB (the backend's own report cap) gets `413 payload_too_large` before sign-in is
checked. A preview of a Card part of whose data an outage kept out still draws it, with `publishable: false`
and the refusal a publish would meet as `unpublishable`. The backend's waitlist, met anywhere in a request,
ends that user's cached admission, as it does for an MCP call. Each request writes one call-log line, as
`web_preview` or `web_publish`, with `cache_hit` true when a payload the shared cache held answered it. CORS
admits only `STATSPLUS_WEB_ORIGINS`. Each backend read in these routes has 45 s, against an assistant
tool call's 20 s, so an on/off Card's backend read (PBPStats for a season not served from StatsPlus play-by-play) finishes inside the web app's 60 s preview timeout; an
assistant call that joins one of these shared reads still gives up after its own 20 s.

No Firebase Admin service account is used or needed: ID tokens are verified
against Google's public certs (JWKS), and ID tokens are minted from the stored
refresh token at `securetoken.googleapis.com`, exactly as the local server does
for the owner (`auth_local.py`), just once per grant instead of once per process.

### Deploying (Railway)

`railway.json` and `runtime.txt` (matching the backend's own layout) describe
the always-on service: `railway.json`'s `preDeployCommand` runs
`scripts/migrate.py` (applies `migrations/*.sql`, idempotently) before every
GitHub-sourced deploy, and its `startCommand` runs `statsplus-mcp-remote`, which
reads `PORT` from the environment. Railpack starts it from the `Procfile` and
installs only from `uv.lock`.

Two services run in the backend's Railway project, both connected to GitHub:

- Staging, `mcp-staging` (`https://mcp-staging.courtai.app/mcp`), deploys `main` on every merge.
- Production (connector URL `https://mcp.courtai.app/mcp`) deploys from the `production` branch (since
  2026-10-19). Only the crf04/statsplus Nightly Release workflow fast-forwards `production`, to a commit
  staging has run; never push it or redeploy in Railway by hand.

After a deploy, confirm the Railway deployment for that commit succeeded. A `railway up` upload ignores `railway.json`'s deploy block, so it skips
the migration and start command unless they are also set on the service instance.
`railway logs`, with or without a deployment id, has failed to find those upload
deployments; read their logs through Railway's GraphQL API (`buildLogs`,
`deploymentLogs`).

## Known gaps

Game-log opponent ranks are whole-season as of today, never a past date's, and game-log rows have no win/loss column. It matches a misspelt player name
to the closest name without saying whom it picked, so game logs for a name that is
not exactly in the StatsPlus player list are shown as the closest match, with
suggestions. The tools say so rather than fill them in. See [AGENTS.md](AGENTS.md#known-gaps).

## Development

See [AGENTS.md](AGENTS.md) for the layout, the rules every change keeps and the
change loop. Tests run offline against fixtures that are built from the backend
documentation ([tests/fixtures/README.md](tests/fixtures/README.md)).
