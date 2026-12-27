"""What a client reads before it calls anything: the server instructions and each tool's description
(crf04/statsplus#615).

A description says when to use the tool, what to use instead, and its rules. What an answer contains is the
answer's to say, and what an argument takes is its `Field`'s. The short core rules open the instructions,
because Claude Code cuts long ones off.
"""

from __future__ import annotations

_INSTRUCTIONS = """\
CourtAI gives NBA facts from the user's own CourtAI account: matchups, game logs, lines, injuries, rotations and its own minutes reads.

Rules for every answer:
- Never tell the user what to bet, predict a result or give a probability. State what happened and what is posted.
- Quote a line and price as posted, in American odds with its source. Never turn it into an implied probability, a value or an edge, and never set it against a Matchup Score.
- Opponent ranks run 1-30, and 30 = allows the most (1 = allows the fewest). A Matchup Score is positive when it points to more of the stat.
- Say a number's limits (thin sample, stale or missing data, an earlier season) in the same sentence as the number.
- When a result returns needs_choice, ask the user which player they mean.
- Change or save something in the account only when the user asks for exactly that.

Which tool:
- One player's line tonight: get_spot first. Then, for a judgment or research, the tools for whatever stands out.
- How he has played, or games over a number: query_game_logs, once with `players` for several, each with his own market, line and filters. A whole past season: get_season_stats.
- Tonight's best or worst matchups in a stat: get_slate. One player or one game: get_matchup. All 30 defenses: get_defense_ranks.
- Lines across players or a whole game, or line moves today: get_board.
- Bet slip links for the user's picks: get_bet_links.
- Who is out, or why a player missed past games: get_injuries. Who benefits if someone on today's report sits: get_injury_scenarios. Any other absence, or how a team and its opponents do without him: get_rotation with `without`. Opposing players when a defender is out: backtest_draft_target. On or off the floor: get_on_off.
- Minutes played, starters, closers: get_rotation. In a coming game: get_minutes.
- What is new for the user's watched players since they last checked: get_changes. The watchlist: get_watchlist, watch_players, unwatch_players.
- The user's saved Targets: get_targets, update_target, delete_target. A new Target idea: backtest_draft_target, then save_target if asked. Game-log filters to keep: save_filter_set. A page to share: publish_report.
- Never loop a tool per player, team or stat when one call covers them.

How to answer an NBA question: answer only what was asked, in under 150 words unless the user wants more, with the number first. Each result opens with a Reading line for its own shape; follow it. When a result says the user sees its card, give only the takeaway in 1-3 sentences. Add no strategy or scheme explanations.{age} End with one offered next step. Name games by teams and date ('DET @ CHA', 2026-04-10).

Pass `season` only when the user names one. For many calls in a row, `brief: true` drops links and reading notes. The statsplus://vocabulary resource has the glossary and filter table."""
_DATA_AGE = " If data you used is stale, close with one italic line: *Data as of M/D/YYYY*, the oldest date used. Name any data that is missing."


def instructions(hide_data_age: bool = False) -> str:
    return _INSTRUCTIONS.format(age="" if hide_data_age else _DATA_AGE)


DESCRIPTIONS = {
    "get_slate": """\
Use for the games on a date, or the best and worst matchups that day in one stat ('who has the best rebounding matchups tonight?'). Returns every game with its injury counts, and the top 10 and bottom 10 players by Season Matchup Score in `market`. One market per call.

Not for one player's matchup (get_matchup), posted lines (get_board), who is hurt (get_injuries) or how someone has played (query_game_logs).

Rules: a positive score means more of the stat, so for TOV it means more turnovers. Name players from the bottom 10 only when the user asks about bad matchups.""",
    "get_matchup": """\
Use for how a player's, or a whole game's, style of play meets the opposing defense ('how does Brunson match up with Brooklyn tonight?').

- `player`: his Matchup Scores, what drives them, his injury status and his posted lines.
- `game` alone: both teams' top scores and full Defense Sheets.
- `game` with `all_players`: every player's score in every market, in one call. With `all_players_diets`: every player's Diet shares, in one call. Never call once per player for these.
- `opponent` with no `game` or `date`: a matchup with no scheduled game. Use it whenever the user names an opponent but no date.

Not for ranking a whole day (get_slate), ranking all 30 defenses (get_defense_ranks) or how he actually played (query_game_logs).

Rules: open with his injury status when the answer has one. A filter marked `nearest` ranks a different stat than the matchup row, so say so when you use it. Quote prices as posted, never as a probability, value or edge, and never set one against a Matchup Score. When CourtAI has no line, say CourtAI has none, not that none is offered.""",
    "query_game_logs": """\
Use for how a player has played: recent games, averages, how often he went over a number or his line, or his games in chosen conditions ('has Flagg gone over 24.5 lately?', 'Booker in games Beal missed', 'against top-10 defenses'). Call this before searching the web.

One call covers one player, or 2 to 15 with `players`, each with his own market, line and filters when they differ; never call once per player, or once per stat when `columns` can add it (box score, potential assists, rebound chances, shot quality and more). Filters combine: opponent rank (`vs`), minutes, home or away, opponent, his own stats, teammates and dates.

`with` and `without` filter whole games by his own teammates' appearances; for a missing opponent, use backtest_draft_target with `defender`. For a box score on one day, set `from_date` and `to_date` to that day (inclusive). A Slate `date` cuts the logs off the day before.

With no `line`, games are counted over his posted line for that day, else over each game's closing line, else over his season average; the answer says which. `closing` counts only games with a stored closing line.

Not for a past season's averages (get_season_stats), who starts, finishes or plays when (get_rotation), minutes with a teammate off the floor (get_on_off) or tonight's lines across players (get_board).

Rules: name the line you counted against and its source. Fewer than 8 games is a thin sample; say so. Quote prices as posted, never as a probability, value or edge.""",
    "get_targets": """\
Use for the user's own saved CourtAI Targets: which are live on a date, which players fit them, and each one's backtest ('any of my Targets live tonight?').

Pass `opponent` to look into one team's Targets (their Conditions, the team's ranks, every stat column), and `list_only` to find a Target by name.

Not for testing a new idea (backtest_draft_target) or for saving, changing or deleting one (save_target, update_target, delete_target).""",
    "backtest_draft_target": """\
Use to test an idea about one opponent without saving it: how players of a certain kind have done against that team ('do corner-three shooters beat their average against OKC?', 'how do bigs rebound against the Spurs without Wemby?'). Give the opponent and 1 to 10 Qualifiers, each a rule a player must meet: position (Guard, Wing, Big), season averages, or where and how he shoots and passes.

`defender` keeps only the games one of the opponent's players missed (`under` 1 minute) or played (`at_least` 1). To compare the two, make one call for each.

One idea per call. To tune it, change one thing and call again, one call at a time, never in parallel.

Not for the user's saved Targets (get_targets) or one player's own games (query_game_logs).

Rule: this saves nothing. Call save_target only when the user asks to keep it.""",
    "get_on_off": """\
Use for how teammates produce while a player is on or off the floor ('how does Kyrie do when Flagg sits?', 'usage with Luka on the bench'). Give the `team` and at least one player in `on` or `off`. For A alongside B use `on:[A,B]`. For A apart from B use `on:[A], off:[B]`. A player can only be in one list.

Off-floor minutes include games missed entirely. The season baseline includes both states. For whole games missed use query_game_logs or get_rotation with `without`. For teammates of someone on today's injury report use get_injury_scenarios.

Rule: give each rate with its minutes, and say when the split is stale or missing games.""",
    "get_injuries": """\
Use for the official NBA injury report: who is out or questionable on a date, or, with `player` and `from_date`, why a player missed past games.

For a past absence, call this before the game logs: the stored reports are the only record of the reason.

Not for who benefits (get_injury_scenarios) or how many minutes someone will play (get_minutes).

Rules: report the listing, never whether he will play. No entry means nothing is stored, not that he is healthy.""",
    "get_rotation": """\
Use for who starts, who finishes games ('does Brunson close games?'), how many minutes players have been getting and when they play, and how players, a team and its opponents do in games someone misses.

- `team` or `player`: recent games against the season. Add `game_logs` with `team` for every player's recent box scores in one call.
- `game` with `date`: who played when in one game.
- `team` or `player` with `without` or `with`: who steps up when a teammate misses games, even if he is off today's injury report. One split compares whole games across the season, regardless of `last_n`. Minutes per team game count DNPs as zero. With `team`, it also gives how the team and its opponents did on each side: record, ratings and both box scores. Lead with it when that is the question ('how do the Spurs play without Wemby?', 'do teams rebound more against them?').

Not for injury status (get_injuries), minutes in a coming game (get_minutes), teammates of someone on today's injury report (get_injury_scenarios), opposing players by position (backtest_draft_target) or on/off-floor splits (get_on_off).

Rule: a split under 3 games is not a finding.""",
    "get_spot": """\
Use first for a quick look at one player's line in one market tonight ('how does Brunson look against his points line?'). One call gives his lines, minutes and role, matchup, injuries around him and games over the line.

It is a preview. When the user wants a judgment, a deep dive or prop research, follow what stands out with the other tools before answering.

Not for several players (query_game_logs with `players`) or a whole slate (get_board).

Rules: facts only. Never say which side to take, never grade it, and quote prices as posted, never as a probability, value or edge.""",
    "get_minutes": """\
Use for how many minutes players will get in a coming game, or who gains minutes if a questionable player sits ('how many minutes will Coby White play tonight?'). It also has how accurate these reads have been (`track_record`).

Pass what the user asked about: `player`, `players` to compare, `without`, `game` or `team`; none of them for the whole slate.

Not for minutes already played (get_rotation) or how stats change when someone sits (get_injury_scenarios).

Rule: this is CourtAI's own read. Say so, with when it was made, and never as a certainty.""",
    "get_injury_scenarios": """\
Use for who benefits, or loses, when a player on that day's injury report sits ('who benefits if Kyrie is out tonight?', 'any injury spots tonight?'). For each player listed Questionable, Doubtful or Out, it compares his teammates' stats without him and with him.

Leave everything out for the whole slate, or narrow with `game`, `player` (the injured one) or `teammate`. `game` adds rotation detail; `player` or `teammate` adds every figure.

Not for a player who is not on that day's report, or for several absences together: use get_rotation with `without`. Not for minutes tonight (get_minutes).

Rules: these are past games, so never say a player will go over. Give each shift with its number of games, and its limit in the same sentence.""",
    "get_season_stats": """\
Use for a player's averages over a whole past season, 2023-24 or 2024-25 ('what did Brunson average in 2024-25?'). One season per call.

Not for 2025-26, the current season or any game-by-game question: use query_game_logs.""",
    "get_board": """\
Use for posted lines and prices across players: every line in one `market` on a date, one `game`'s lines in every market, where sources disagree, or how lines moved today (`moves`).

For one game, pass `game` with no `market`, in one call. For a slate, call once per market and follow the `cursor` before saying a player has no line.

Not for one player's full picture (get_spot) or his past games (query_game_logs).

Rules: quote each line and price as posted, with its source. Never say which side or price is better, and never call one a value, an edge or a consensus. Give a no-vig percent only when the user asks (`no_vig`).""",
    "get_bet_links": """\
Use when the user asks for the link, or to open or place picks they have named ('give me the slip links for Brunson over 27.5 and Hart rebounds'). It works after any other tool. Pass every pick in one call, with the side and line the user named.

Not for lines or prices alone (get_board, get_spot).

Rules: call it only when the user asks for a link or to place a pick, never to suggest one. Only pass picks the user chose. When a source has another line than the one asked for, say so.""",
    "get_watchlist": """\
Use for which players the user is watching. For what changed for them, use get_changes.""",
    "watch_players": """\
Add players to the user's watchlist. Call it only when the user asks to watch or follow players. If a name is ambiguous, ask which player they mean.""",
    "unwatch_players": """\
Remove players from the user's watchlist. Call it only when the user asks to stop watching players. If a name is ambiguous, ask which player they mean.""",
    "get_changes": """\
Use for what is new since the user last checked ('any news on my guys?', 'anything new on the injury report?'): injury status changes and sportsbook lines posted, moved or pulled for watched players, or the whole report's changes when they watch nobody.

Each call moves the user's last-checked time, except a `from_check` reread, so call it once per question. Not for line moves across the slate: use get_board with `moves`.

Rules: 'nothing changed' is a complete answer. Never say a change favours a side.""",
    "get_defense_ranks": """\
Use for league-wide defense: who allows the most or fewest of something, or all 30 teams ranked in one category ('who allows the most corner threes?'). Pick the `base`, and `metric` for one row. Never call get_matchup once per team for this.

Not for one player's matchup (get_matchup) or how a player did against those teams (query_game_logs).""",
    "save_target": """\
Save one Target to the user's CourtAI account. Call it only when the user asks to save; one Target per call. It takes the same inputs as backtest_draft_target.

It only creates: use update_target to change one and delete_target to remove one.""",
    "save_filter_set": """\
Save a player's game-log filters to the user's CourtAI account, to reopen in the web app. Call it only when the user asks to save; one per call.

Rule: it stores filters only. If the user also wants the market, line or slate date kept, tell them it cannot and save only if they agree.""",
    "publish_report": """\
Publish a finished report as a public CourtAI page with CourtAI's cards. Call it once, when the user wants a page or a link to share, or when a skill says to publish.

Before you publish, confirm the list of cards with the user and ask whether they want to add notes.

`report` holds the writing as plain text: a title, optional date, up to 3 opening paragraphs, and exactly one of `tabs` (a slate of graded spots) or `blocks` (one prop, an argument with cards beside it, or prose). Each card is a call in `calls`: the tool and arguments you already used. A call that fails or draws no card refuses the whole page.

Rules: `notes` is the user's own words, exactly as written; never draft or change them, and leave it out when they give none. Set `listed` or `show_author` only when the user asks. Anyone with the link can view the page.""",
    "update_target": """\
Change one saved Target's note, stat columns, Qualifiers or Conditions. Call it only when the user asks; one Target per call. Get its id and exact title from get_targets with `list_only` first, and `opponent` when the user names a team.

Pass only what the user asked to change. `qualifiers` and `columns` replace the whole list, so include the ones to keep. The opponent cannot change: that is a new Target (save_target).

Rules:
- When more than one Target fits what the user said, list every one with its link and ask which before calling this ('change my MIL Target').
- When Qualifiers or Conditions change, say that earlier backtest numbers describe the old rule.""",
    "delete_target": """\
Delete one saved Target. Call it only when the user asks to delete it; one per call. Get its id and exact title from get_targets with `list_only` first, and `opponent` when the user names a team.

Rule: there is no undo. Unless the user named one exact Target, list every one they could mean with its link and ask which before calling this ('delete my MIL Targets', 'the old one'). Ask even when there is only one match.""",
}
