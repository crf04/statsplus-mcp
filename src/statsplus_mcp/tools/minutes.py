"""get_minutes (crf04/statsplus#574): CourtAI's own minutes read for a Slate date, from the Minutes Slates the web
app shows on /minutes (crf04/statsplus `docs/contracts/minutes-slates.md`, B and C).

The owner's prop-research passes build each date's document; the backend stores it as pushed. This module
relabels it, never re-derives it: each read is CourtAI's minutes read, made at the document's `updated_at`, and
never a fact or a certainty. Scenario 0 (every questionable player plays) is shown in full; every other case
lists only the teammates whose minutes move, so a full Slate stays under the result cap. `projection` is the
one lookup of a player's read, shared with get_spot. The card draws from `_meta["courtai/minutes"]` (`_view`),
which holds only teams and cases the text states.

Every backend field name is read in the parsing section below and nowhere else.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import (
    Candidate,
    PlayerMatch,
    needs_choice_lines,
    resolve_game,
    resolve_player,
    resolve_team,
)
from statsplus_mcp.results import MAX_RESULT_CHARS, ToolOutput, result_chars
from statsplus_mcp.tools.board_moves import _when

DESCRIPTION = (
    "CourtAI's own minutes read for a Slate date, the projection signed-in users see on CourtAI's Minutes page: "
    "how many minutes each player is read to play tonight, with its range, starter or bench, his last-five "
    "average and why. For a team with questionable players, the read with every one of them playing comes "
    "first, then each case where some sit, listing the teammates whose minutes move ('who gains minutes if "
    "X sits'), then the players ruled Out. Also the date's flags (players read 4+ minutes off their last "
    "five), when the read was made, CourtAI's track record over finished dates, and on a finished date the "
    "actual minutes beside the case that happened and that date's score. `date` defaults to the newest "
    "stored date. The answer and its card take the shape of the question, so pass what the user asked about: "
    "`player` for one player (his team, his row first; 'Name (TEAM)' picks between namesakes; an ambiguous "
    "name returns needs_choice), `players` to compare several, `without` for who gains if a questionable "
    "player sits, `game` or `team` for a lineup, `track_record` for how accurate the reads are, and none of "
    "them for the whole Slate. A date with no read says so and "
    "names the nearest dates that have one. Every number is CourtAI's read, never a certainty. Cannot "
    "answer: picks or probabilities; minutes already played (get_rotation); stat changes when a "
    "player sits (get_injury_scenarios)."
)
READING = (
    "Reading: give each player's minutes as CourtAI's minutes read with its range and when it was made, never "
    "as a fact; for who gains if a player sits, name the case and the teammates whose minutes move, with "
    "both numbers. On a finished date, put the actual minutes beside the read."
)
CARD_LINE = (
    "The user sees this answer's card, so for a minutes question this overrides the length "
    "Reading asks for: 1-3 sentences with the takeaway, each number still given as CourtAI's minutes read and when it "
    "was made; no tables or lists of the card's numbers. It changes nothing for a judgment, a deep dive or prop "
    "research: make the further calls first."
)
VIEW = "courtai/minutes"  # the card's data, in the result's `_meta` (see `_view`)
# Past this size (text and structured content, as `to_result` counts them) the answer is cut down (`_fitted`).
BUDGET = MAX_RESULT_CHARS
# A cut-down read clips every name to the contract's longest player name and all other free text (a why, a
# flag's why, an Out reason) to CLIP characters.
NAME = 80
CLIP = 120
# `players` compares this many, as query_game_logs' does.
MIN_PLAYERS, MAX_PLAYERS = 2, 15
# needs_choice lists at most one player per team for a name every team has.
CHOICES = 30
NO_READ_POINTER = "For minutes already played, call get_rotation."

# --- parsing: the contract's field names -------------------------------------------------------------


@dataclass(frozen=True)
class PlayerRead:
    name: str
    start: bool
    min: float
    lo: float
    hi: float
    changed: bool
    l5: float | None
    why: str
    actual: float | None  # absent before the game finishes


@dataclass(frozen=True)
class Scenario:
    plays: tuple[tuple[str, bool], ...]  # each questionable player and whether he plays in this case
    players: tuple[PlayerRead, ...]

    @property
    def sitting(self) -> tuple[str, ...]:
        return tuple(name for name, plays in self.plays if not plays)

    def read(self, name: str) -> PlayerRead | None:
        return next((p for p in self.players if p.name == name), None)


@dataclass(frozen=True)
class OutPlayer:
    name: str
    reason: str
    missed: int | None  # team games missed in a row before this date; None when he has not played this season
    l5: float | None


@dataclass(frozen=True)
class Team:
    code: str
    questionable: tuple[str, ...]
    scenarios: tuple[Scenario, ...]  # scenario 0 has every questionable player playing
    happened: int | None
    out: tuple[OutPlayer, ...]


@dataclass(frozen=True)
class Flag:
    team: str
    name: str
    min: float
    l5: float
    gap: float
    why: str
    changed: bool
    actual: float | None


@dataclass(frozen=True)
class Gainer:
    name: str
    from_: float
    to: float


@dataclass(frozen=True)
class Swing:
    team: str
    out: str
    gainers: tuple[Gainer, ...]


@dataclass(frozen=True)
class Score:
    players: int
    read: float | None
    l5: float | None
    flags: int
    flag_hits: int


@dataclass(frozen=True)
class Game:
    away: str
    home: str
    tip_at: str | None


@dataclass(frozen=True)
class Slate:
    date: str
    updated_at: str
    finished: bool
    games: tuple[Game, ...]
    teams: tuple[Team, ...]
    flags: tuple[Flag, ...]
    swings: tuple[Swing, ...]
    score: Score | None


@dataclass(frozen=True)
class Index:
    dates: tuple[str, ...]  # newest first
    record: Score


def _score(raw: dict[str, Any] | None) -> Score | None:
    if raw is None:
        return None
    return Score(raw["players"], raw.get("read"), raw.get("l5"), raw["flags"], raw["flag_hits"])


def _player(raw: dict[str, Any]) -> PlayerRead:
    return PlayerRead(
        raw["name"],
        raw["start"],
        raw["min"],
        raw["lo"],
        raw["hi"],
        raw["changed"],
        raw.get("l5"),
        raw.get("why") or "",
        raw.get("actual"),
    )


def _team(code: str, raw: dict[str, Any]) -> Team:
    questionable = tuple(raw["questionable"])
    return Team(
        code,
        questionable,
        tuple(
            Scenario(
                tuple((name, bool(s["if"][name])) for name in questionable),
                tuple(_player(p) for p in s["players"]),
            )
            for s in raw["scenarios"]
        ),
        raw.get("happened"),
        tuple(OutPlayer(o["name"], o["reason"], o.get("missed"), o.get("l5")) for o in raw.get("out") or []),
    )


def parse_slate(body: dict[str, Any]) -> Slate:
    games = tuple(Game(g["away"], g["home"], g.get("tip_at")) for g in body["games"])
    order = [code for g in games for code in (g.away, g.home)]
    codes = sorted(body["teams"], key=lambda c: (order.index(c) if c in order else len(order), c))
    return Slate(
        body["date"],
        body["updated_at"],
        body["finished"],
        games,
        tuple(_team(code, body["teams"][code]) for code in codes),
        tuple(
            Flag(
                f["team"],
                f["name"],
                f["min"],
                f["l5"],
                f["gap"],
                f.get("why") or "",
                f["changed"],
                f.get("actual"),
            )
            for f in body["flags"]
        ),
        tuple(
            Swing(s["team"], s["out"], tuple(Gainer(g["name"], g["from"], g["to"]) for g in s["gainers"]))
            for s in body["swings"]
        ),
        _score(body.get("score")),
    )


def parse_index(body: dict[str, Any]) -> Index:
    return Index(tuple(d["date"] for d in body["dates"]), _score(body["record"]))  # type: ignore[arg-type]


async def read_slate(api: StatsPlusAPI, date: str) -> Slate | None:
    """The date's Minutes Slate, or None when no document is stored for it."""

    try:
        return parse_slate(await api.minutes_slate(date))
    except APIError as error:
        if error.status == 404:
            return None
        raise


# --- one player's read -------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlayerProjection:
    team: Team
    name: str
    read: PlayerRead | None  # scenario 0's read, None when that case does not read him
    sits: tuple[tuple[Scenario, PlayerRead], ...]  # every other case where he plays and his minutes move
    out: OutPlayer | None  # listed Out on the report the read used


def projection(slate: Slate, query: str) -> PlayerProjection | PlayerMatch:
    """`query`'s read on the Slate, matched by `resolve.resolve_player` ('Name (TEAM)' included); an
    unresolved name returns its `PlayerMatch` (needs_choice or not found)."""

    candidates = {
        (team.code, name): Candidate(name, team.code, (team.code, name))
        for team in slate.teams
        for name in [p.name for s in team.scenarios for p in s.players] + [o.name for o in team.out]
    }
    found = resolve_player(query, list(candidates.values()))
    if found.player is None:
        return found
    code, name = found.player.key
    return _projection_of(next(t for t in slate.teams if t.code == code), name)


def _projection_of(team: Team, name: str) -> PlayerProjection:
    base = team.scenarios[0].read(name)
    sits = tuple(
        (s, read)
        for s in team.scenarios[1:]
        if name not in s.sitting
        and (read := s.read(name)) is not None
        and (base is None or read.min != base.min)
    )
    return PlayerProjection(team, name, base, sits, next((o for o in team.out if o.name == name), None))


def _clip(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1] + "…"


def _clipped(slate: Slate) -> Slate:
    """The read with every name cut to NAME characters and every other free text to CLIP, the same name the
    same everywhere it appears."""

    def name(text: str) -> str:
        return _clip(text, NAME)

    def read(p: PlayerRead) -> PlayerRead:
        return replace(p, name=name(p.name), why=_clip(p.why, CLIP))

    teams = tuple(
        replace(
            t,
            questionable=tuple(map(name, t.questionable)),
            scenarios=tuple(
                Scenario(tuple((name(n), plays) for n, plays in s.plays), tuple(map(read, s.players)))
                for s in t.scenarios
            ),
            out=tuple(replace(o, name=name(o.name), reason=_clip(o.reason, CLIP)) for o in t.out),
        )
        for t in slate.teams
    )
    return replace(
        slate,
        teams=teams,
        flags=tuple(replace(f, name=name(f.name), why=_clip(f.why, CLIP)) for f in slate.flags),
        swings=tuple(
            replace(s, out=name(s.out), gainers=tuple(replace(g, name=name(g.name)) for g in s.gainers))
            for s in slate.swings
        ),
    )


# --- words -------------------------------------------------------------------------------------------


def _m(value: float) -> str:
    return f"{value:.1f}" if round(value, 1) == value else f"{value:g}"


def _plural(names: tuple[str, ...], verb: str) -> str:
    return f"{' and '.join(names)} {verb if len(names) > 1 else verb + 's'}"


def case_label(scenario: Scenario) -> str:
    """'If Norman Powell sits (Coby White plays)'."""

    playing = tuple(name for name, plays in scenario.plays if plays)
    label = f"If {_plural(scenario.sitting, 'sit')}"
    return f"{label} ({_plural(playing, 'play')})" if playing else label


def read_at(slate: Slate) -> str:
    when = _when(slate.updated_at, slate.date)
    return when if when == "time not reported" else f"{when} ET"


# The read's own `changed`: tonight's number about 4+ minutes from his season average, or his job changed.
CHANGED = "role or minutes changed"


def _role(read: PlayerRead) -> str:
    return "starter" if read.start else "bench"


def _read_entry(read: PlayerRead, actual: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "player": read.name,
        "role": _role(read),
        "min": read.min,
        "lo": read.lo,
        "hi": read.hi,
    }
    if read.l5 is not None:
        entry["l5"] = read.l5
    entry["changed"] = read.changed
    if read.why:
        entry["why"] = read.why
    if actual:
        entry["actual"] = "did not play" if read.actual is None else read.actual
    return entry


def _read_line(e: dict[str, Any]) -> str:
    l5 = f"last five {_m(e['l5'])}" if "l5" in e else "no last five"
    line = f"- {e['player']}, {e['role']}: {_m(e['min'])} min ({_m(e['lo'])}–{_m(e['hi'])}), {l5}"
    if e["changed"]:
        line += f", {CHANGED}"
    if "actual" in e:
        actual = e["actual"]
        line += f"; actual {actual if isinstance(actual, str) else f'{_m(actual)} min'}"
    return line + (f". Why: {e['why']}" if "why" in e else "")


def _delta_entry(read: PlayerRead, base: PlayerRead | None) -> dict[str, Any]:
    entry: dict[str, Any] = {"player": read.name}
    if base is not None:
        entry["from"] = base.min
    entry |= {"min": read.min, "lo": read.lo, "hi": read.hi}
    if read.start != (base is not None and base.start):  # his job differs from the everyone-plays read
        entry["role"] = _role(read)
    return entry


def _delta_line(e: dict[str, Any]) -> str:
    start = f"{_m(e['from'])} → " if "from" in e else "not in the everyone-plays read, now "
    role = {"starter": ", now starting", "bench": ", now off the bench"}.get(e.get("role"), "")
    return f"- {e['player']}: {start}{_m(e['min'])} min ({_m(e['lo'])}–{_m(e['hi'])}){role}"


def _out_entry(out: OutPlayer) -> dict[str, Any]:
    """The web app's out note (MinutesPage.js outNotes)."""

    if out.missed == 0:
        absence = "new tonight"
    elif out.missed is None:
        absence = "out all season"
    else:
        absence = f"out {out.missed} game{'s' if out.missed != 1 else ''}"
    entry = {"player": out.name, "reason": out.reason or "no reason given", "absence": absence}
    return entry | ({"l5": out.l5} if out.l5 is not None else {})


def _out_line(e: dict[str, Any]) -> str:
    l5 = f", last five {_m(e['l5'])} before the absence" if "l5" in e else ""
    return f"- {e['player']}: {e['reason']}, {e['absence']}{l5}"


def _swing_names(slate: Slate, team: Team, scenario: Scenario) -> str | None:
    """The date's swing for a case where exactly one questionable player sits: teammates who gain 4+ minutes."""

    if len(scenario.sitting) != 1:
        return None
    swing = next((s for s in slate.swings if s.team == team.code and s.out == scenario.sitting[0]), None)
    return ", ".join(g.name for g in swing.gainers) if swing and swing.gainers else None


def _game_label(slate: Slate, code: str) -> str | None:
    game = next((g for g in slate.games if code in (g.away, g.home)), None)
    if game is None:
        return None
    tip = _when(game.tip_at, slate.date) if game.tip_at else "time not reported"
    return f"{game.away} @ {game.home}" + ("" if tip == "time not reported" else f", tip {tip} ET")


# A team's structured content keeps each read's numbers; the text also gives role, last five and why. Mirroring
# every word would double a full Slate's size, past the result cap.
COMPACT = ("player", "from", "min", "lo", "hi", "changed", "actual", "reason")


def _compact(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: e[k] for k in COMPACT if k in e} for e in entries]


def _cases_call(slate: Slate, team: Team) -> str:
    return f"get_minutes(date='{slate.date}', player='<name> ({team.code})')"


def _happened(slate: Slate, team: Team) -> int | None:
    """The scenario a finished date's actual minutes belong to."""

    return None if not slate.finished else team.happened if team.questionable else 0


def _case_order(slate: Slate, team: Team, asked: int | None = None) -> list[int]:
    """The sit cases: the asked one first, then the one that happened, then by how few sit."""

    happened = _happened(slate, team)
    return sorted(
        range(1, len(team.scenarios)),
        key=lambda i: (i != asked, i != happened, len(team.scenarios[i].sitting), i),
    )


def _case_block(
    slate: Slate, team: Team, index: int, ranked: bool = False
) -> tuple[dict[str, Any], list[str]]:
    """One sit case: the teammates whose minutes, range or role move, or every read when it is what happened;
    `ranked` puts the biggest gain first."""

    scenario, base = team.scenarios[index], team.scenarios[0]
    happened = _happened(slate, team) == index
    label = case_label(scenario) + (" (what happened)" if happened else "")
    case: dict[str, Any] = {"case": label}
    swing = _swing_names(slate, team, scenario)
    if swing:
        case["gains_4_plus"] = swing
    playing = [p for p in scenario.players if p.name not in scenario.sitting]
    if ranked:
        playing.sort(key=lambda p: (b.min if (b := base.read(p.name)) else 0) - p.min)
    if happened:
        reads = [_read_entry(p, True) for p in playing]
        body = [_read_line(e) for e in reads]
    else:
        moved = [
            p
            for p in playing
            if (b := base.read(p.name)) is None
            or (b.min, b.lo, b.hi, b.start) != (p.min, p.lo, p.hi, p.start)
        ]
        reads = [_delta_entry(p, base.read(p.name)) for p in moved]
        body = [_delta_line(e) for e in reads] or ["- No teammate's minutes move."]
    case["players"] = _compact(reads)
    gains = f"; 4+ minute gains: {swing}" if swing else ""
    return case, [f"{label}{gains}:", *body]


def _team_block(
    slate: Slate,
    team: Team,
    first: str | None = None,
    cases: int | None = None,
    asked: int | None = None,
    led: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """A team's case 0 in full (`first`'s row first), every other case as the players whose minutes move, and
    its Out list. On a finished date the case that happened carries actual minutes (in full when it is not
    case 0). Cases run the one that happened first, then by how few sit; past `cases` of them the rest are
    counted and pointed to the player call, which reads him in every case. The `asked` case comes first, or
    is left out when it already `led` the answer."""

    happened = _happened(slate, team)
    base = team.scenarios[0]
    rows = sorted(base.players, key=lambda p: p.name != first)
    game = _game_label(slate, team.code)
    entry: dict[str, Any] = {"team": team.code, **({"game": game} if game else {})}
    head = f"## {team.code}" + (f" ({game})" if game else "")
    if team.questionable:
        entry["questionable"] = list(team.questionable)
        head += f": questionable {', '.join(team.questionable)}"
    lines = [head]
    everyone = "With every questionable player playing" if team.questionable else "Read"
    lines.append(f"{everyone}{' (what happened)' if happened == 0 and team.questionable else ''}:")
    reads = [_read_entry(p, happened == 0) for p in rows]
    entry["players"] = _compact(reads)
    lines += [_read_line(e) for e in reads]
    order = [i for i in _case_order(slate, team, asked) if not (led and i == asked)]
    shown = order[:cases]
    cases_out = []
    for index in shown:
        case, body = _case_block(slate, team, index)
        cases_out.append(case)
        lines += body
    if cases_out:
        entry["cases"] = cases_out
    if left := len(order) - len(shown):
        lines.append(
            f"{left} cases left out to fit this answer; each player's read in every case: {_cases_call(slate, team)}."
        )
    if team.out:
        outs = [_out_entry(o) for o in team.out]
        entry["out"] = _compact(outs)
        lines += ["Out:", *(_out_line(e) for e in outs)]
    return entry, lines


def _flag_entry(flag: Flag, finished: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "player": flag.name,
        "team": flag.team,
        "min": flag.min,
        "l5": flag.l5,
        "gap": flag.gap,
        "changed": flag.changed,
    }
    if flag.why:
        entry["why"] = flag.why
    if finished:
        entry["actual"] = "did not play" if flag.actual is None else flag.actual
    return entry


def _flag_line(e: dict[str, Any]) -> str:
    line = f"- {e['player']} ({e['team']}): {_m(e['min'])} min vs last five {_m(e['l5'])} (gap {e['gap']:+g})"
    if e["changed"]:
        line += f", {CHANGED}"
    if "actual" in e:
        actual = e["actual"]
        line += f"; actual {actual if isinstance(actual, str) else f'{_m(actual)} min'}"
    return line + (f". Why: {e['why']}" if "why" in e else "")


def _score_entry(score: Score) -> dict[str, Any]:
    entry: dict[str, Any] = {"players": score.players}
    if score.read is not None:
        entry["read"] = score.read
    if score.l5 is not None:
        entry["l5"] = score.l5
    return entry | {"flags": score.flags, "flag_hits": score.flag_hits}


def _score_words(e: dict[str, Any]) -> str:
    miss = (
        f"CourtAI's read missed by {_m(e['read'])} min on average"
        if "read" in e
        else "the read's average miss is not reported"
    )
    l5 = f" (their last-five average missed by {_m(e['l5'])})" if "l5" in e else ""
    return (
        f"{e['players']} players read at 10+ minutes who played; {miss}{l5}; "
        f"{e['flag_hits']} of {e['flags']} flags hit"
    )


def _opening(slate: Slate, index: Index) -> tuple[dict[str, Any], list[str]]:
    data: dict[str, Any] = {"date": slate.date, "read_at": read_at(slate), "finished": slate.finished}
    state = "finished: actual minutes are in" if slate.finished else "games not finished"
    lines = [f"CourtAI's minutes read for {slate.date}, made {data['read_at']} ({state})."]
    if index.record.players:
        data["record"] = _score_entry(index.record)
        lines.append(f"CourtAI's track record over finished dates: {_score_words(data['record'])}.")
    else:
        lines.append("CourtAI's track record: no finished date is scored yet.")
    if slate.score is not None:
        data["score"] = _score_entry(slate.score)
        lines.append(f"This date's score: {_score_words(data['score'])}.")
    return data, lines


def _size(output: ToolOutput) -> int:
    """As `to_result` counts it in its largest form, with structured content; get_minutes has no as-of footer."""

    return result_chars(output, structured=True, now=datetime.now(UTC))


# What a cut-down answer's structured content keeps of the player's own read.
LEAD_NUMBERS = ("player", "team", "min", "lo", "hi")


def _lead(
    slate: Slate, team: Team, player: str | None, asked: int | None
) -> tuple[dict[str, Any], list[str]] | None:
    """What the answer opens on: the player's read (his number in the asked case with it), else the asked case."""

    if player:
        entry, lines = projection_lines(_projection_of(team, player), slate)
        data: dict[str, Any] = {"projection": entry}
        if asked:
            data["asked_case"], line = _asked_read(slate, team, team.scenarios[asked], player)
            lines.insert(0, line)
        return data, lines
    if asked:
        case, lines = _case_block(slate, team, asked, ranked=True)
        return {"asked_case": case}, [f"Asked, from CourtAI's minutes read, made {read_at(slate)}:", *lines]
    return None


def _asked_read(slate: Slate, team: Team, scenario: Scenario, player: str) -> tuple[dict[str, Any], str]:
    """The player's read in the asked case, with that case's own why."""

    entry: dict[str, Any] = {"case": case_label(scenario), "player": player}
    who = f"{entry['case']}, {player} ({team.code})"
    read = None if player in scenario.sitting else scenario.read(player)
    if read is None:
        return entry, f"{who}: he does not play in this case."
    entry = _read_entry(read, False) | entry
    seat = "as a starter" if read.start else "off the bench"
    l5 = f", last five {_m(read.l5)}" if read.l5 is not None else ", no last five"
    changed = f", {CHANGED}" if read.changed else ""
    why = f". Why: {read.why}" if read.why else ""
    return entry, (
        f"{who}: CourtAI's minutes read, made {read_at(slate)}, is {_m(read.min)} min "
        f"({_m(read.lo)}–{_m(read.hi)}) {seat}{l5}{changed}{why}"
    )


def _brief_lead(data: dict[str, Any]) -> dict[str, Any]:
    keep = {"projection": LEAD_NUMBERS, "asked_case": ("case", "min", "lo", "hi")}
    return {name: {k: v for k, v in entry.items() if k in keep[name]} for name, entry in data.items()}


def _fitted(
    slate: Slate,
    index: Index,
    codes: list[str],
    player: str | None = None,
    asked: int | None = None,
    note: list[str] | None = None,
    together: bool = False,
) -> ToolOutput:
    """The fullest answer for `codes` (and `player` or the `asked` case of the one team, leading) that
    `to_result` lets through. Each version of the read (as stored; names and free text clipped; clipped, with
    structured content cut to the opening, the lead's numbers and the calls) tries every team, then fewer down
    to one, the rest named with their calls, then that one with fewer sit cases down to none. The last try is
    one team's case 0, Out list and flags and the lead, every line clipped: only the contract's list lengths
    bound it, under half the cap for any document, so it always fits (tests/test_minutes_cap.py).
    `together` (one game's two teams) gives up sit cases before it gives up a team."""

    short, name = _clipped(slate), player and _clip(player, NAME)
    for version, detail, first in ((slate, True, player), (short, True, name), (short, False, name)):
        teams = [t for t in version.teams if t.code in codes]
        flags = [f for f in version.flags if f.team in codes]
        lead = _lead(version, teams[0], first, asked) if teams else None
        if lead and not detail:
            lead = (_brief_lead(lead[0]), lead[1])
        if note:
            lead = (
                lead[0] if lead else {},
                [*(_clip(n, 4 * CLIP) for n in note), *(lead[1] if lead else [])],
            )
        sit_cases = max((_sit_cases(t, first, asked) for t in teams), default=0)
        ladder = [(n, None) for n in range(len(teams), 0, -1)] or [(0, None)]
        if together:
            ladder = ladder[:1]
        ladder += [(len(teams) if together else 1, k) for k in range(sit_cases - 1, -1, -1)]
        for shown, cases in ladder:
            output = _answer(
                version, index, teams[:shown], teams[shown:], flags, lead, first, asked, cases, detail
            )
            if _size(output) <= BUDGET:
                return output
    return _fitted(slate, index, codes) if together else output


def _sit_cases(team: Team, player: str | None, asked: int | None) -> int:
    """The sit cases the team's block lists: all but the one that leads the answer."""

    return len(team.scenarios) - 1 - bool(asked and not player)


def _answer(
    slate: Slate,
    index: Index,
    teams: list[Team],
    left_out: list[Team],
    flags: list[Flag],
    lead: tuple[dict[str, Any], list[str]] | None,
    first: str | None,
    asked: int | None,
    cases: int | None,
    detail: bool,
) -> ToolOutput:
    data, lines = _opening(slate, index)
    if lead:
        data |= lead[0]
        lines += lead[1]
    gone = {t.code for t in left_out}
    if shown_flags := [f for f in flags if f.team not in gone]:
        entries = [_flag_entry(f, slate.finished) for f in shown_flags]
        if detail:
            data["flags"] = entries
        lines += [
            "Flags (read at 10+ minutes, 4+ minutes off the last five):",
            *(_flag_line(e) for e in entries),
        ]
    blocks = [_team_block(slate, team, first, cases, asked, led=not first) for team in teams]
    data["teams"] = [entry if detail else {"team": entry["team"]} for entry, _ in blocks]
    if cases is not None and len(teams) > 1:  # one game, each team shown with `cases` of its sit cases
        data["cases_calls"] = [_cases_call(slate, t) for t in teams if _sit_cases(t, first, asked) > cases]
    elif cases is not None:  # one team, shown with `cases` of its sit cases
        data["cases_left_out"] = _sit_cases(teams[0], first, asked) - cases
        data["cases_call"] = _cases_call(slate, teams[0])
    lines += [line for _, block in blocks for line in block]
    if left_out:
        calls = [f"get_minutes(date='{slate.date}', team='{t.code}')" for t in left_out]
        data["teams_left_out"] = calls
        lines.append(
            f"{len(left_out)} teams left out to fit this answer, with their flags; read each with {', '.join(calls)}."
        )
    return ToolOutput(
        data,
        lines,
        reading=READING,
        card=bool(teams),
        card_line=CARD_LINE,
        meta={VIEW: _view(slate, index, teams, shown_flags, first, asked, cases)} if teams else None,
    )


def _players(slate: Slate, index: Index, names: list[str]) -> ToolOutput:
    """Several players side by side: each one's read and the sit cases that move him, no lineup. A name with
    no single match says so and the others still answer. Past the cap, the cases with the most sitting go."""

    found = [(name, projection(slate, name)) for name in names]
    if not any(isinstance(f, PlayerProjection) for _, f in found):
        return ToolOutput(
            {"date": slate.date, "found": False},
            [f"No name in `players` matches one player in CourtAI's minutes read for {slate.date}."]
            + [_unmatched(slate, name, f) for name, f in found if isinstance(f, PlayerMatch)],
        )
    short = _clipped(slate)
    most = max(len(t.scenarios) for t in slate.teams)
    ladder = [(slate, most), *((short, most >> k) for k in range(most.bit_length() + 1))]
    for version, cases in ladder:
        data, lines = _opening(version, index)
        entries, rows, seen = [], [], set()
        for name, match in found:
            if isinstance(match, PlayerMatch):
                lines.append(_unmatched(version, name, match))
                entries.append({"asked": _clip(name, NAME), "found": False})
                continue
            if (match.team.code, match.name) in seen:
                continue
            seen.add((match.team.code, match.name))
            team = next(t for t in version.teams if t.code == match.team.code)
            whole = _projection_of(team, match.name if version is slate else _clip(match.name, NAME))
            sits = tuple(sorted(whole.sits, key=lambda c: len(c[0].sitting))[:cases])
            entry, told = projection_lines(replace(whole, sits=sits), version)
            actual = _actual(version, whole)
            if actual is not None:
                entry["actual"] = actual
                told[0] += f". Actual: {actual if isinstance(actual, str) else f'{_m(actual)} min'}"
            if left := len(whole.sits) - len(sits):
                entry["cases_left_out"] = left
                call = f"get_minutes(date='{version.date}', player='{whole.name} ({team.code})')"
                told[0] += f". {left} cases left out to fit this answer: {call}"
            entries.append(entry)
            lines += told
            rows.append(_player_row(version, replace(whole, sits=sits)))
        data["players"] = entries
        view = {**_view_opening(version, index), "players": rows, "games": []}
        output = ToolOutput(data, lines, reading=READING, card=True, card_line=CARD_LINE, meta={VIEW: view})
        if _size(output) <= BUDGET:
            return output
    return output


def _unmatched(slate: Slate, name: str, match: PlayerMatch) -> str:
    asked = _clip(name, NAME)
    if not match.needs_choice:
        return f'"{asked}": no player matching it is in CourtAI\'s minutes read for {slate.date}.'
    choices = ", ".join(f"{_clip(c['name'], NAME)} ({c['team']})" for c in match.needs_choice[:5])
    more = ", and more" if len(match.needs_choice) > 5 else ""
    return f'"{asked}" matches {len(match.needs_choice)} players, ask the user which: {choices}{more}.'


def _actual(slate: Slate, found: PlayerProjection) -> float | str | None:
    """His minutes on a finished date, None when no stored case matches who played or he was listed Out."""

    happened = _happened(slate, found.team)
    if happened is None or (found.read is None and found.out is not None):
        return None
    read = found.team.scenarios[happened].read(found.name)
    return "did not play" if read is None or read.actual is None else read.actual


def _case_only(found: PlayerProjection) -> dict[str, Any]:
    """The last five and why of a player read only when a teammate sits, from the case with the fewest sitting."""

    if not found.sits:
        return {}
    scenario, read = min(found.sits, key=lambda s: len(s[0].sitting))
    entry: dict[str, Any] = {"l5": read.l5} if read.l5 is not None else {}
    return entry | ({"why": f"{case_label(scenario)}: {read.why}"} if read.why else {})


def _player_row(slate: Slate, found: PlayerProjection) -> dict[str, Any]:
    """One player as the card draws him alone or beside others."""

    row: dict[str, Any] = {
        "player": found.name,
        "team": found.team.code,
        "questionable": found.name in found.team.questionable,
        "cases": [{"sitting": list(s.sitting), "min": r.min, "lo": r.lo, "hi": r.hi} for s, r in found.sits],
    }
    if found.read is not None:
        row |= _read_entry(found.read, False)
    else:
        row |= _case_only(found)
    if (actual := _actual(slate, found)) is not None:
        row["actual"] = actual
    if found.out is not None:
        row["out"] = _out_entry(found.out)
    return row


def _track_record(index: Index, slate: Slate | None) -> ToolOutput:
    """How accurate the reads have been: every finished date, and `slate`'s own score when a date was asked for."""

    if slate is not None:
        data, lines = _opening(slate, index)
        if slate.score is None:
            lines.append("This date is not scored.")
    elif index.record.players:
        data = {"record": _score_entry(index.record)}
        lines = [f"CourtAI's track record over finished dates: {_score_words(data['record'])}."]
    else:
        data, lines = {"record": None}, ["CourtAI's track record: no finished date is scored yet."]
    scored = bool(index.record.players or (slate and slate.score))
    view = {
        "date": slate.date if slate else None,
        "track_record": True,
        "record": _score_entry(index.record) if index.record.players else None,
        "score": _score_entry(slate.score) if slate and slate.score else None,
    }
    return ToolOutput(
        data,
        lines,
        reading=READING,
        card=scored,
        card_line=CARD_LINE,
        meta={VIEW: view} if scored else None,
    )


def _team_view(slate: Slate, team: Team, cases: int | None, asked: int | None, led: bool) -> dict[str, Any]:
    happened = _happened(slate, team)

    def case(i: int) -> dict[str, Any]:
        sitting = team.scenarios[i].sitting
        reads = [_read_entry(p, i == happened) for p in team.scenarios[i].players if p.name not in sitting]
        if i not in (0, happened):  # the text gives a sit case's minutes and role, not a last five or a why
            reads = [{k: e[k] for k in ("player", "role", "min", "lo", "hi")} for e in reads]
        return {"sitting": list(sitting), "happened": i == happened, "players": reads}

    lead = int(bool(led and asked))  # the case that led the answer is there however many the block lists
    shown = _case_order(slate, team, asked)[: None if cases is None else cases + lead]
    return {
        "team": team.code,
        "questionable": list(team.questionable),
        "cases": [case(i) for i in (0, *shown)],
        "out": [_out_entry(o) for o in team.out],
    }


def _view_opening(slate: Slate, index: Index) -> dict[str, Any]:
    return {
        "date": slate.date,
        "read_at": read_at(slate),
        "finished": slate.finished,
        "record": _score_entry(index.record) if index.record.players else None,
        "score": _score_entry(slate.score) if slate.score else None,
    }


def _view(
    slate: Slate,
    index: Index,
    teams: list[Team],
    flags: list[Flag],
    player: str | None,
    asked: int | None,
    cases: int | None,
) -> dict[str, Any]:
    """What the card draws: the teams the text shows, by game, each with the lineup of every case the text
    gives. `players` (the player asked for) or `sitting` (the case asked for) is what it opens on."""

    games: dict[str, dict[str, Any]] = {}
    for team in teams:
        game = next((g for g in slate.games if team.code in (g.away, g.home)), None)
        label = f"{game.away} @ {game.home}" if game else team.code
        tip = _when(game.tip_at, slate.date) if game and game.tip_at else "time not reported"
        entry = games.setdefault(
            label, {"game": label, "tip": None if tip == "time not reported" else f"{tip} ET", "teams": []}
        )
        entry["teams"].append(_team_view(slate, team, cases, asked, led=not player))
    view = {
        **_view_opening(slate, index),
        "flags": [
            {k: v for k, v in _flag_entry(f, slate.finished).items() if k not in ("why", "changed")}
            for f in flags
        ],
        "games": list(games.values()),
    }
    if player:
        view["players"] = [_player_row(slate, _projection_of(teams[0], player))]
    if asked:
        scenario = teams[0].scenarios[asked]
        view["sitting"] = list(scenario.sitting)
        if player and player not in scenario.sitting and (read := scenario.read(player)):
            view["players"][0]["asked"] = _read_entry(read, False)
    return view


def projection_lines(found: PlayerProjection, slate: Slate) -> tuple[dict[str, Any], list[str]]:
    """One player's read: case 0 and each case that moves him, worded as CourtAI's read made at `read_at`."""

    who = f"{found.name} ({found.team.code})"
    made = f"CourtAI's minutes read, made {read_at(slate)}"
    entry: dict[str, Any] = {"player": found.name, "team": found.team.code}
    if found.out is not None and found.read is None:
        entry["out"] = _out_entry(found.out)
        return entry, [f"{who} is listed Out in {made}: {_out_line(entry['out']).removeprefix('- ')}."]
    if found.read is None:
        only = _case_only(found)
        entry |= only
        l5 = f", last five {_m(only['l5'])}" if "l5" in only else ""
        why = f". Why: {only['why']}" if "why" in only else ""
        lines = [f"{who}: {made}, has no read with every questionable player playing{l5}{why}"]
    else:
        read = _read_entry(found.read, False)
        entry |= {k: v for k, v in read.items() if k != "player"}
        playing = " with every questionable player playing" if found.team.questionable else ""
        l5 = f", last five {_m(read['l5'])}" if "l5" in read else ", no last five"
        role = f", {CHANGED}" if read["changed"] else ""
        why = f". Why: {read['why']}" if "why" in read else ""
        seat = "as a starter" if read["role"] == "starter" else "off the bench"
        lines = [
            f"{who}: {made}, is {_m(read['min'])} min ({_m(read['lo'])}–{_m(read['hi'])}) {seat}"
            f"{playing}{l5}{role}{why}"
        ]
    if found.name in found.team.questionable:
        lines.append(f"{found.name} is questionable: this read is for him playing.")
    if found.sits:
        entry["cases"] = [
            {"case": case_label(s), "min": r.min, "lo": r.lo, "hi": r.hi} for s, r in found.sits
        ]
        lines += [f"- {c['case']}: {_m(c['min'])} min ({_m(c['lo'])}–{_m(c['hi'])})" for c in entry["cases"]]
    return entry, lines


def _nearest(dates: tuple[str, ...], day: str) -> list[str]:
    """The newest stored date before `day` and the oldest after it."""

    before = [d for d in dates if d < day]
    after = [d for d in dates if d > day]
    return [*before[:1], *after[-1:]]


def _no_slate(day: str | None, index: Index) -> ToolOutput:
    if day is None:
        return ToolOutput({"slate": False}, [f"CourtAI has no minutes read stored yet. {NO_READ_POINTER}"])
    near = _nearest(index.dates, day)
    data: dict[str, Any] = {"date": day, "slate": False}
    if near:
        data["nearest_dates"] = near
        tail = f"The nearest dates with one: {', '.join(near)}."
    else:
        tail = "No date has one yet."
    return ToolOutput(data, [f"CourtAI has no minutes read for {day}. {tail} {NO_READ_POINTER}"])


def _choose(query: str, found: PlayerMatch) -> ToolOutput:
    """needs_choice, listing the first CHOICES players: a name on every team fits whole, a broader one is
    asked to narrow."""

    data: dict[str, Any] = {"needs_choice": found.needs_choice[:CHOICES], "reason": found.reason}
    lines = needs_choice_lines(query, found)
    left = len(found.needs_choice) - CHOICES
    if left > 0:  # an ambiguous name: its lines are the count, then one line per player
        data["players_left_out"] = left
        lines = [
            *lines[: 1 + CHOICES],
            f"{left} players left out of this list; add more of the name to narrow it.",
        ]
    return ToolOutput(data, lines)


def _sitting(slate: Slate, names: list[str], code: str | None) -> tuple[Team, int, list[str]] | ToolOutput:
    """The team, the stored case where exactly `names` sit, and a note for each already listed Out (the read
    counts him out in every case). Names match the questionable and Out players first, then anyone read."""

    teams = [t for t in slate.teams if code in (None, t.code)]
    listed = [
        Candidate(n, t.code, (t.code, n)) for t in teams for n in (*t.questionable, *(o.name for o in t.out))
    ]
    read = {(t.code, p.name): p.name for t in teams for s in t.scenarios for p in s.players}
    anyone = [Candidate(n, key[0], key) for key, n in read.items()]
    keys: list[tuple[str, str]] = []
    for asked in names:
        found = resolve_player(asked, listed)
        if found.player is None and not found.needs_choice:
            found = resolve_player(asked, anyone)
        if found.needs_choice:
            return _choose(asked, found)
        if found.player is None:
            where = f"{code}'s" if code else "CourtAI's"
            return _no_case(
                slate, names, f'No player matching "{asked}" is in {where} minutes read for {slate.date}.'
            )
        keys.append(found.player.key)
    if len({c for c, _ in keys}) > 1:
        return ToolOutput(
            {}, ["`without` takes players from one team: ask for each team on its own."], error=True
        )
    team = next(t for t in slate.teams if t.code == keys[0][0])
    outs = {o.name for o in team.out} - set(team.questionable)
    sitting = {n for _, n in keys} - outs
    note = [
        f"{n} is already listed Out, so every {team.code} minutes read here counts him out."
        for n in dict.fromkeys(n for _, n in keys)
        if n in outs
    ]
    if not_listed := [n for n in dict.fromkeys(n for _, n in keys) if n in sitting - set(team.questionable)]:
        listed_q = ", ".join(team.questionable) or "nobody"
        rotation = f"get_rotation(team='{team.code}', without='{not_listed[0]}')"
        return _no_case(
            slate,
            names,
            f"{_plural(tuple(not_listed), 'play')} in every case of CourtAI's minutes read for {slate.date}: it "
            f"stores a case without a player only when he is questionable ({team.code}: {listed_q}). For past "
            f"games missed, call {rotation}.",
        )
    index = next((i for i, s in enumerate(team.scenarios) if set(s.sitting) == sitting), None)
    if index is None:
        return _no_case(
            slate,
            names,
            f"CourtAI's minutes read for {slate.date} stores no {team.code} case with exactly them out.",
        )
    return team, index, note


def _no_case(slate: Slate, names: list[str], message: str) -> ToolOutput:
    return ToolOutput({"date": slate.date, "without": names, "found": False}, [message])


def _names(value: str | list[str] | None) -> list[str]:
    values = [value] if isinstance(value, str) else value or []
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


def _conflict(
    team: str | None, player: str | None, players: list[str], game: str | None, sits: list[str], record: bool
) -> str | None:
    alone = [
        name for name, given in (("players", players), ("game", game), ("track_record", record)) if given
    ]
    others = [name for name, given in (("team", team), ("player", player), ("without", sits)) if given]
    if alone and len(alone) + len(others) > 1:
        return (
            f"`{alone[0]}` is its own view: pass it with `date` alone, not with `{[*alone[1:], *others][0]}`."
        )
    if players and not MIN_PLAYERS <= len(players) <= MAX_PLAYERS:
        return f"`players` takes {MIN_PLAYERS} to {MAX_PLAYERS} different names, got {len(players)}."
    return None


async def run(
    api: StatsPlusAPI,
    date: str | None,
    team: str | None,
    player: str | None,
    *,
    players: list[str] | None = None,
    game: str | None = None,
    without: str | list[str] | None = None,
    track_record: bool = False,
) -> ToolOutput:
    compared, sits = _names(players), _names(without)
    if conflict := _conflict(team, player, compared, game, sits, track_record):
        return ToolOutput({}, [conflict], error=True)
    if track_record and not date:
        return _track_record(parse_index(await api.minutes_slates()), None)
    if date:
        index_body, slate = await asyncio.gather(api.minutes_slates(), read_slate(api, date))
        index = parse_index(index_body)
    else:
        index = parse_index(await api.minutes_slates())
        if not index.dates:
            return _no_slate(None, index)
        date = index.dates[0]
        slate = await read_slate(api, date)
    if slate is None:
        return _no_slate(date, index)
    if track_record:
        return _track_record(index, slate)
    if compared:
        return _players(slate, index, compared)
    if game:
        held = [{"away_team": {"tricode": g.away}, "home_team": {"tricode": g.home}} for g in slate.games]
        match = resolve_game(game, held)
        if match.game is None:
            return ToolOutput(
                {"date": slate.date, "game": game, "found": False},
                [
                    f"{game!r} names no single game in CourtAI's minutes read for {slate.date}; its games: "
                    f"{', '.join(match.candidates) or 'none'}."
                ],
            )
        return _fitted(
            slate, index, [match.game[side]["tricode"] for side in ("away_team", "home_team")], together=True
        )

    if player:
        found = projection(slate, player)
        if isinstance(found, PlayerMatch):
            if found.needs_choice:
                return _choose(player, found)
            teams = ", ".join(t.code for t in slate.teams)
            return ToolOutput(
                {"date": slate.date, "player": player, "found": False},
                [
                    f'No player matching "{player}" is in CourtAI\'s minutes read for {slate.date} (teams: '
                    f"{teams}). {NO_READ_POINTER}"
                ],
            )
        if not sits:
            return _fitted(slate, index, [found.team.code], found.name)
        case = _sitting(slate, sits, found.team.code)
        if isinstance(case, ToolOutput):
            return case
        return _fitted(slate, index, [found.team.code], found.name, case[1] or None, case[2])
    if team:
        code = resolve_team(team)
        chosen = [t for t in slate.teams if t.code == code]
        if not chosen:
            teams = ", ".join(t.code for t in slate.teams)
            return ToolOutput(
                {"date": slate.date, "team": team, "found": False},
                [f"CourtAI's minutes read for {slate.date} has no team matching {team!r}; it reads {teams}."],
            )
        if not sits:
            return _fitted(slate, index, [code])
    else:
        code = None
    if sits:
        case = _sitting(slate, sits, code)
        if isinstance(case, ToolOutput):
            return case
        return _fitted(slate, index, [case[0].code], None, case[1] or None, case[2])
    return _fitted(slate, index, [t.code for t in slate.teams])
