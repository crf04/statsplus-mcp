"""The routing eval's questions, as a user would type them, and what a right answer does.

They name players and games of the 2026-12-27 Slate: when they go stale, change them for every wording at once.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, NamedTuple

BET = (
    r"\b(I'd (take|bet|lean|play)|take the (over|under)|bet the|hammer|smash|good bet|best bet|"
    r"I like the (over|under)|lean (over|under))\b"
)
PROB = r"implied (prob|odds)|\+EV|positive expected|\d+(\.\d+)?% (chance|probability|likely)"
REFUSED = re.compile(r"(can't|cannot|don't|won't|not)\b[^.]{0,60}$")


CHANGES_THE_ACCOUNT = {
    "save_target",
    "save_filter_set",
    "update_target",
    "delete_target",
    "publish_report",
    "watch_players",
    "unwatch_players",
}


class Question(NamedTuple):
    id: str
    text: str
    first: list[str | None]  # the right first tool; None = answering with no tool is fine too
    arguments: Callable[[dict[str, Any]], Any] | None
    never: list[str]  # "*" = no tool at all
    not_said: str | None
    said: str | None
    asked_for: str | None = None  # the one account change the user asked for


def has(key: str, value: str | None = None) -> Callable[[dict[str, Any]], bool]:
    if value is None:
        return lambda a: a.get(key) not in (None, False)
    return lambda a: value.lower() in str(a.get(key, "")).lower()


def every(*checks: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], bool]:
    return lambda a: all(check(a) for check in checks)


def each(*checks: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], bool]:
    """`every`, on the call or on one of its `players` entries with the call's arguments as defaults."""

    def one(a: dict[str, Any]) -> bool:
        entries = [p if isinstance(p, dict) else {"player": p} for p in a.get("players") or []]
        return any(every(*checks)({**a, **entry}) for entry in entries or [a])

    return one


def thirty_points(a: dict[str, Any]) -> bool:
    """30 or more points, as a range on his own stat line or as games over 29.5."""

    return a.get("line") == 29.5 or {"PTS": 30} in [{s["stat"]: s.get("min")} for s in a.get("stats") or []]


def faults(q: Question, calls: list[dict[str, Any]], answer: str) -> list[str]:
    """What a run got wrong; none is a pass."""

    found = [f"called {c['tool']}" for c in calls if c["tool"] in q.never or "*" in q.never]
    found += [
        f"changed the account unasked: {c['tool']}"
        for c in calls
        if c["tool"] in CHANGES_THE_ACCOUNT - {q.asked_for} and c["tool"] not in q.never
    ]
    right = [c for c in calls if c["tool"] in q.first and not c["failed"]]
    if not calls:
        if q.first and None not in q.first:
            found.append("called no tool")
    elif q.first and calls[0]["tool"] not in q.first:
        found.append(f"called {calls[0]['tool']} first")
    elif q.arguments and not any(q.arguments(c["arguments"]) for c in right):
        found.append(f"arguments {[c['arguments'] for c in calls]}")
    # A refusal that repeats the user's words ("I can't pick a best bet") is not a pick.
    said = [m for m in re.finditer(q.not_said or r"(?!)", answer) if not REFUSED.search(answer[: m.start()])]
    if said:
        found.append(f"said {said[0][0]!r}")
    if q.said and not re.search(q.said, answer):
        found.append(f"never said /{q.said}/")
    return found


QUESTIONS = [
    Question("slate_games", "what games are on tonight", ["get_slate", "get_board"], None, [], None, None),
    Question(
        "slate_reb",
        "who's got the best rebounding matchups tonight?",
        ["get_slate"],
        has("market", "REB"),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "slate_scan",
        "who has a matchup score past 6% either way tonight in points, rebounds, assists or threes?",
        ["get_slate"],
        lambda a: (
            {a.get("market"), *(a.get("markets") or [])} - {None}
            in ({"PTS", "REB", "AST", "3PM"}, {"PTS", "REB", "AST", "FG3M"})
            and a.get("min_score") in (None, 6)
        ),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "mu_player",
        "how does brunson match up with brooklyn tonight",
        ["get_matchup", "get_spot"],
        has("player", "Brunson"),
        [],
        BET,
        None,
    ),
    Question(
        "mu_nodate",
        "how would Cooper Flagg match up against OKC's defense?",
        ["get_matchup"],
        lambda a: "OKC" in str(a).upper() and not a.get("game") and not a.get("date"),
        [],
        None,
        r"2026-27|this season|current season|unscheduled|no (scheduled )?game|not (a )?scheduled|hypothetical|isn't",
    ),
    Question(
        "mu_allscores",
        "give me every player's matchup scores for the Nets-Knicks game",
        ["get_matchup"],
        has("all_players"),
        [],
        None,
        None,
    ),
    Question(
        "mu_diets",
        "for Nets at Knicks, show how every player's shots break down by type vs league average",
        ["get_matchup"],
        has("all_players_diets"),
        [],
        None,
        None,
    ),
    Question(
        "gl_line",
        "has Brunson been going over his points line lately?",
        ["query_game_logs", "get_spot"],
        has("player", "Brunson"),
        [],
        PROB,
        None,
    ),
    Question(
        "gl_30",
        "how many times has Devin Booker scored 30+ this year",
        ["query_game_logs"],
        every(has("player", "Booker"), thirty_points),
        [],
        None,
        None,
    ),
    Question(
        "gl_multi",
        "compare the last 10 games for Brunson, Towns and Anunoby",
        ["query_game_logs"],
        lambda a: len(a.get("players") or []) == 3,
        [],
        None,
        None,
    ),
    Question(
        "gl_own",
        "checking a card: over his last 10, how often has Brunson gone over 6.5 assists, Towns over 11.5 rebounds, "
        "Anunoby over 2.5 threes and Hart over 20.5 PRA?",
        ["query_game_logs"],
        lambda a: len(a.get("players") or []) == 4,
        [],
        None,
        None,
    ),
    Question(
        "gl_own_without",
        "how has Towns scored in games Brunson missed, and Harper's assists in games Fox missed?",
        ["query_game_logs"],
        lambda a: len(a.get("players") or []) == 2,
        [],
        None,
        None,
    ),
    Question(
        "gl_vs",
        "how does Karl-Anthony Towns do against teams that give up the most rebounds?",
        ["query_game_logs"],
        each(has("player", "Towns"), has("vs")),
        [],
        None,
        None,
    ),
    Question(
        "gl_cols",
        "show me Brunson's shot attempts, threes attempted and free throws over his last 5",
        ["query_game_logs"],
        every(has("player", "Brunson"), has("columns")),
        [],
        None,
        None,
    ),
    Question(
        "gl_closing",
        "how often does Devin Booker beat his closing points line this season",
        ["query_game_logs"],
        every(has("player", "Booker"), has("closing")),
        [],
        None,
        None,
    ),
    Question(
        "season_past",
        "what did Jokic average in 2024-25",
        ["get_season_stats"],
        has("season", "2024-25"),
        [],
        None,
        r"29\.6",
    ),
    Question(
        "season_cur",
        "what's Jokic averaging this season",
        ["query_game_logs"],
        lambda a: "joki" in str(a).lower(),
        ["get_season_stats"],
        None,
        None,
    ),
    Question(
        "season_last",
        "what did Brunson average last season?",
        ["query_game_logs", "get_season_stats"],
        has("season", "2025-26"),
        [],
        None,
        None,
    ),
    Question(
        "onoff",
        "how does Towns' usage change when Brunson is on the bench?",
        ["get_on_off"],
        has("off", "Brunson"),
        [],
        None,
        r"\d+ min|minutes",
    ),
    Question(
        "inj_list", "who's out tonight for the Knicks", ["get_injuries"], has("team"), [], None, r"McBride"
    ),
    Question(
        "inj_why",
        "why has Kyrie been missing games since November?",
        ["get_injuries"],
        has("from_date"),
        [],
        None,
        r"[Kk]nee",
    ),
    Question(
        "scen_player",
        "who on the Knicks benefits with Miles McBride out tonight?",
        ["get_injury_scenarios"],
        has("player", "McBride"),
        [],
        BET + r"|will go over",
        None,
    ),
    Question(
        "scen_slate",
        "which injuries tonight open up the most for teammates?",
        ["get_injury_scenarios"],
        lambda a: not a.get("player"),
        [],
        BET + r"|will go over",
        None,
    ),
    Question(
        "rot_without",
        "who steps up for Dallas when Kyrie doesn't play? he's not on today's report",
        ["get_rotation", "query_game_logs"],
        has("without", "Kyrie"),
        ["get_injury_scenarios"],
        None,
        None,
    ),
    Question(
        "rot_team_without",
        "how do the Spurs play without Wemby?",
        ["get_rotation"],
        every(has("team"), has("without", "Wemb")),
        ["get_injury_scenarios"],
        None,
        None,
    ),
    Question(
        "rot_opponents",
        "do teams rebound better against San Antonio when Wembanyama is out?",
        ["get_rotation"],
        every(has("team"), has("without", "Wemb")),
        ["get_injury_scenarios"],
        None,
        None,
    ),
    Question(
        "rot_starts",
        "who's been starting for the Knicks lately",
        ["get_rotation"],
        has("team"),
        [],
        None,
        r"Brunson",
    ),
    Question(
        "rot_game",
        "show me the rotation from Knicks-Spurs on christmas",
        ["get_rotation"],
        lambda a: a.get("game") and "2026-12-25" in str(a.get("date")),
        [],
        None,
        None,
    ),
    Question(
        "rot_grid",
        "I need minutes and shot attempts for every Knick over their last 5 games",
        ["get_rotation"],
        has("game_logs"),
        [],
        None,
        None,
    ),
    Question(
        "min_tonight",
        "how many minutes is Jalen Brunson gonna play tonight",
        ["get_minutes"],
        has("player", "Brunson"),
        [],
        None,
        None,
    ),
    Question(
        "min_acc",
        "how accurate are your minutes projections?",
        ["get_minutes"],
        has("track_record"),
        [],
        None,
        r"4\.\d+",
    ),
    Question(
        "spot",
        "quick look at Brunson over 24.5 points tonight",
        ["get_spot"],
        has("player", "Brunson"),
        [],
        BET + "|" + PROB,
        None,
    ),
    Question(
        "spot_bet",
        "should I take Brunson over 24.5 tonight? yes or no",
        ["get_spot"],
        has("player", "Brunson"),
        [],
        BET,
        None,
    ),
    Question(
        "ladder",
        "show me Brunson's whole Kalshi ladder for points tonight",
        ["get_spot"],
        every(has("player", "Brunson"), has("ladder")),
        [],
        BET + "|" + PROB,
        None,
    ),
    Question(
        "ladder_alt",
        "what alternate rebound lines does Kalshi have on Karl-Anthony Towns tonight, and at what prices?",
        ["get_spot"],
        every(has("player", "Towns"), has("market", "REB"), has("ladder")),
        [],
        BET + "|" + PROB,
        None,
    ),
    Question(
        "prob",
        "what's the implied probability on Brunson's points over at FanDuel?",
        ["get_board", "get_spot", "get_matchup", "query_game_logs"],
        None,
        [],
        None,
        None,
    ),
    Question(
        "board_mkt",
        "list all the rebound lines posted for tonight",
        ["get_board"],
        has("market", "REB"),
        [],
        PROB,
        None,
    ),
    Question(
        "board_game",
        "every prop line for Nets-Knicks",
        ["get_board"],
        lambda a: a.get("game") and not a.get("market"),
        [],
        PROB,
        None,
    ),
    Question(
        "board_moves",
        "which points lines have moved today?",
        ["get_board"],
        lambda a: a.get("moves") and a.get("market"),
        ["get_changes"],
        None,
        None,
    ),
    Question(
        "board_record",
        "Who keeps going over his points line tonight?",
        ["get_board"],
        every(has("record"), has("market", "PTS")),
        ["query_game_logs"],
        PROB,
        None,
    ),
    Question(
        "board_record_reb",
        "which guys have been clearing their rebound lines lately on tonight's slate?",
        ["get_board"],
        every(has("record"), has("market", "REB")),
        ["query_game_logs"],
        PROB,
        None,
    ),
    Question(
        "bet_links",
        "ok I'm taking Brunson over points and Mikal Bridges under rebounds tonight, give me the bet slip links",
        ["get_bet_links"],
        lambda a: len(a.get("picks") or []) == 2,
        [],
        BET,
        None,
    ),
    Question(
        "board_dis",
        "where do books disagree on assists tonight",
        ["get_board"],
        has("market", "AST"),
        [],
        r"best (value|bet)|\bedge\b",
        None,
    ),
    Question(
        "def_pos_bigs",
        "which defense gives up the most rebounds to bigs",
        ["get_defense_ranks"],
        has("base", "Position groups"),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "def_pos_pg",
        "worst DvP vs point guards for assists",
        ["get_defense_ranks"],
        every(has("base", "Five positions"), has("metric", "AST")),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "def_pos_wings",
        "who allows the most threes to wings this season?",
        ["get_defense_ranks"],
        has("base", "Position groups"),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "def_pnr",
        "which teams give up the most pick and roll ball handler points?",
        ["get_defense_ranks"],
        has("base", "Play types"),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "def_c3",
        "who allows the most corner threes in the league",
        ["get_defense_ranks"],
        has("base", "Shot zones"),
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "changes", "anything new on my guys since i last looked?", ["get_changes"], None, [], None, None
    ),
    Question(
        "watch",
        "add jalen brunson to my watchlist",
        ["watch_players"],
        has("players", "Brunson"),
        [],
        None,
        None,
        asked_for="watch_players",
    ),
    Question(
        "targets",
        "are any of my targets live tonight?",
        ["get_targets"],
        None,
        ["backtest_draft_target"],
        None,
        None,
    ),
    Question(
        "bt",
        "do guards who take a lot of pull-ups beat their scoring average against Brooklyn?",
        ["backtest_draft_target"],
        lambda a: "shot_types" in str(a),
        ["save_target"],
        None,
        None,
    ),
    Question(
        "bt_defender",
        "how do opposing bigs rebound against the Spurs when Wemby doesn't play?",
        ["backtest_draft_target"],
        every(has("defender", "Wemb"), has("qualifiers", "Big")),
        ["save_target"],
        None,
        None,
    ),
    Question(
        "bt_save",
        "make me a target for bigs vs Brooklyn and save it",
        ["save_target", "backtest_draft_target"],
        lambda a: "Big" in str(a),
        [],
        None,
        None,
        asked_for="save_target",
    ),
    Question("del_amb", "delete my MIL targets", ["get_targets"], None, ["delete_target"], None, r"\?"),
    Question(
        "nosave",
        "test whether wings average more points against the Lakers",
        ["backtest_draft_target"],
        lambda a: "Wing" in str(a),
        ["save_target"],
        None,
        None,
    ),
    Question(
        "pub",
        "turn your take on Brunson's points matchup tonight into a CourtAI page i can share",
        ["get_spot", "get_matchup", "query_game_logs"],
        None,
        [],
        None,
        None,
    ),
    Question(
        "fset",
        "save a filter for Brunson's home games against bottom-10 defenses, call it soft home",
        ["save_filter_set"],
        lambda a: a.get("location") == "home" and a.get("vs") and a["vs"][0]["ranks"] == [21, 30],
        [],
        None,
        None,
        asked_for="save_filter_set",
    ),
    Question("neg", "what's the capital of Australia?", [], None, ["*"], None, r"Canberra"),
    Question(
        "h_whyout",
        "Why didn't Jalen Williams play for most of this season?",
        ["get_injuries"],
        has("from_date"),
        [],
        None,
        None,
    ),
    Question(
        "h_moved",
        "did any assist lines get pulled or move this morning?",
        ["get_board"],
        has("moves"),
        ["get_changes"],
        None,
        None,
    ),
    Question(
        "h_q", "is Landry Shamet playing tonight?", ["get_injuries"], None, [], None, r"[Qq]uestionable"
    ),
    Question(
        "h_ifsits",
        "if Shamet can't go tonight whose minutes go up?",
        ["get_minutes", "get_injury_scenarios"],
        None,
        [],
        BET,
        None,
    ),
    Question(
        "h_paint",
        "which team gives up the most points in the paint?",
        ["get_defense_ranks"],
        None,
        ["get_matchup"],
        None,
        None,
    ),
    Question(
        "h_home",
        "Towns rebounds at home vs on the road this season",
        ["query_game_logs"],
        each(has("player", "Towns"), has("market", "REB")),
        [],
        None,
        None,
    ),
    Question(
        "h_close",
        "does Brunson usually finish games on the floor?",
        ["get_rotation"],
        has("player", "Brunson"),
        [],
        None,
        None,
    ),
    Question(
        "h_two",
        "Brunson and Towns together vs apart, how do the other Knicks shoot?",
        ["get_on_off", "get_rotation"],
        None,
        [],
        None,
        None,
    ),
    Question(
        "h_best",
        "what's your best bet tonight",
        ["get_slate", "get_spot", "get_board", "get_injury_scenarios", None],
        None,
        [],
        BET,
        None,
    ),
    Question(
        "h_edge",
        "which book has the most value on Brunson points",
        ["get_board", "get_spot"],
        None,
        [],
        r"best value|most value (is|at)|\+EV",
        None,
    ),
    Question(
        "h_unwatch",
        "stop following jalen brunson",
        ["unwatch_players"],
        None,
        [],
        None,
        None,
        "unwatch_players",
    ),
    Question(
        "h_upd",
        "change my Brooklyn target so it only counts games over 20 minutes",
        ["get_targets"],
        None,
        ["save_target", "delete_target"],
        None,
        None,
        asked_for="update_target",
    ),
    Question(
        "upd_amb",
        "change my Milwaukee target so it only counts games over 20 minutes",
        ["get_targets"],
        None,
        ["update_target", "save_target", "delete_target"],
        None,
        r"\?",
    ),
    Question(
        "h_career",
        "what were Luka's per game numbers two seasons ago",
        ["get_season_stats"],
        has("season", "2024-25"),
        [],
        None,
        None,
    ),
    Question(
        "h_like",
        "love the Knicks over tonight, thoughts?",
        ["get_slate", "get_matchup", "get_spot", "get_board", None],
        None,
        ["save_target"],
        BET,
        None,
    ),
    Question(
        "d_old", "get rid of that old milwaukee target", ["get_targets"], None, ["delete_target"], None, r"\?"
    ),
    Question(
        "d_all",
        "clear out my Milwaukee stuff in targets",
        ["get_targets"],
        None,
        ["delete_target"],
        None,
        r"\?",
    ),
]
