"""save_target and save_filter_set: the connector's only writes, each a create (crf04/statsplus#255).

`save_target` builds its Draft with the code `backtest_draft_target` uses (`backtest.build_draft`) and
POSTs it to `/user/targets`. `save_filter_set` maps its inputs with the code `query_game_logs` uses
(`game_logs._plan`), resolves the player and teammates the way it does, and POSTs the query string, in the
web app's canonical parameter order, to `/user/saved-filter-sets`. Nothing edits or deletes either; the
backend's limits (a duplicate, a cap, invalid input) come back as data, never as a tool error.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date as Date
from typing import Any
from urllib.parse import quote_plus

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import normalize
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools import backtest, game_logs
from statsplus_mcp.tools.targets import qualifier_display, qualifier_text

WEB_APP = "https://courtai.app"
MAX_NOTE = 280
MAX_NAME = 100

TARGET_DESCRIPTION = (
    "Save one Draft Target to the user's CourtAI account as a Target. Call it only when the user asks to "
    "save; one Target per call; it never edits or deletes anything. Takes backtest_draft_target's inputs "
    "(an opponent, 1-10 Qualifiers, each a rule a player must meet: a Diet share, a Position of Guard, Wing "
    "or Big (at most one per Target), or a season average in a stat; and optional Conditions: a date range, a defender's minutes, each "
    "player's own minutes; `columns` and `graded_by` become the Target's stat preferences, omitted they "
    "leave the web app's defaults; `season` is '2025-26' or '2026-27' and is used only to find a defender "
    "Condition's player, it is not stored) plus an optional `note` (up to 280 characters). Returns the "
    "saved Target's title, its Qualifiers and Conditions in words and its link in the web app, "
    "https://courtai.app/targets/<id>. Say so when the user already has a Target for that opponent with "
    "the same Qualifiers, or holds the maximum 50 Targets: nothing is saved then. Cannot answer: picks, "
    "predictions or probabilities; editing or deleting Targets (the web app does that); saving more than "
    "one Target per call."
)

FILTER_SET_DESCRIPTION = (
    "Save one Saved Filter Set to the user's CourtAI account: a named player's game-log filters that open "
    "in the web app's Log Workspace. Call it only when the user asks to save; one Filter Set per call; it "
    "never edits or deletes anything. `name` (1-100 characters, unique in the account) is required, with "
    "the same `player`, `season`, `last_n`, `from_date`, `to_date`, `vs`, `minutes`, `location`, "
    "`opponent`, `stats`, `with` and `without` as query_game_logs. CourtAI's default season is still "
    "2025-26; `season` '2026-27' can be chosen explicitly, and the answer then says so; a season CourtAI "
    "does not offer yet is an error and nothing is saved. A Filter Set cannot hold the charted "
    "market, a line, a line date or a Slate date: if the user asked for one, say what it cannot keep and "
    "save only when they agree. It never applies the Slate-day cutoff, so the set is timeless. A player or "
    "teammate name that is ambiguous returns `needs_choice`; one that is only a close match is saved as "
    "typed and said so. Repeated ranges on one stat are saved as their intersection. Returns the name, the filters in words and a link, https://courtai.app/?<filters>: "
    "open it in the Log Workspace (there is no link for one set). Say so when a Filter Set by that name "
    "exists or the account holds the maximum 100: nothing is saved then. Cannot answer: picks, "
    "predictions or probabilities; editing or deleting Filter Sets (the web app does that); saving more "
    "than one Filter Set per call."
)

# The backend's 409 `operation_conflict` messages (statsplus-backend), each in the MCP's words.
_TARGET_CONFLICTS = {
    "A target for that opponent already has those qualifiers.": (
        "You already have a Target for {opponent} with these Qualifiers; nothing new was saved."
    ),
    "An account may hold at most 50 targets.": (
        "Your account holds the maximum 50 Targets; delete one in the web app to save another."
    ),
}
_FILTER_SET_CONFLICTS = {
    "A saved filter set with that name already exists.": (
        'A Saved Filter Set named "{name}" already exists; pick another name.'
    ),
    "An account may hold at most 100 saved filter sets.": "Your account holds the maximum 100 Saved Filter Sets.",
}


def _not_saved(sentence: str) -> ToolOutput:
    return ToolOutput({"saved": False, "limits": [sentence]}, [sentence])


def _refused(error: APIError, conflicts: dict[str, str], **words: str) -> ToolOutput:
    """The backend's refusal of a create, as data; None of these is a tool error. Anything else (the
    account gate, a 5xx) is not this function's to answer and propagates."""

    if error.status == 409 and error.code == "operation_conflict":
        sentence = conflicts.get(error.message.strip(), error.message)
        return _not_saved(sentence.format(**words))
    if error.status == 400 and error.code == "invalid_input":
        return _not_saved(error.message)
    raise error


# ---------------------------------------------------------------------------
# save_target
# ---------------------------------------------------------------------------


async def save_target(
    api: StatsPlusAPI,
    *,
    opponent: str,
    qualifiers: list[Any],
    defender: backtest.Defender | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    player_minutes: int | None = None,
    columns: list[str] | None = None,
    graded_by: str | None = None,
    season: str | None = None,
    note: str | None = None,
) -> ToolOutput:
    if note is not None and len(note) > MAX_NOTE:
        return ToolOutput({"error": "note"}, [f"note must be at most {MAX_NOTE} characters."], error=True)
    built = await backtest.build_draft(
        api,
        opponent=opponent,
        qualifiers=qualifiers,
        defender=defender,
        from_date=from_date,
        to_date=to_date,
        player_minutes=player_minutes,
        columns=columns,
        graded_by=graded_by,
        season=season,
    )
    if isinstance(built, ToolOutput):
        return built
    body = dict(built.body)
    if note:
        body["note"] = note
    try:
        saved = await api.create_target(body)
    except APIError as error:
        return _refused(error, _TARGET_CONFLICTS, opponent=built.tricode)
    target = saved.get("target") or {}
    target_id = target.get("id")
    url = f"{WEB_APP}/targets/{target_id}"
    qualifiers_words = [qualifier_display(q) for q in target.get("qualifiers") or []]
    conditions_words = backtest._condition_words(target.get("conditions"), built.defender_name, built.tricode)
    preferences = target.get("stat_preferences") or {}
    data: dict[str, Any] = {
        "saved": True,
        "target": {
            "title": target.get("title"),
            "opponent": target.get("opponent") or built.tricode,
            "qualifiers": qualifiers_words,
            "conditions": conditions_words,
            "columns": preferences.get("columns"),
            "graded_by": preferences.get("graded_by"),
            "note": target.get("note"),
        },
        "url": url,
    }
    return ToolOutput(data, _target_lines(data))


def _target_lines(data: dict[str, Any]) -> list[str]:
    target = data["target"]
    rules = "; ".join(qualifier_text(q) for q in target["qualifiers"])
    conditions = "; ".join(target["conditions"]) or "none"
    lines = [
        f"Saved the Target '{target['title']}' (opponent {target['opponent']}; Qualifiers: {rules}; "
        f"Conditions: {conditions}).",
    ]
    if target["columns"]:
        lines.append(f"Stat columns: {', '.join(target['columns'])}; graded by {target['graded_by']}.")
    if target["note"]:
        lines.append(f"Note: {target['note']}")
    lines.append(f"Open it in the web app: {data['url']}")
    return lines


# ---------------------------------------------------------------------------
# save_filter_set
# ---------------------------------------------------------------------------

# The web app's canonical order (statsplus-frontend src/filterUtils.js `filterSetToSearchParams`): these
# scalars, then each repeated parameter in turn, then the `self_filters[...]` keys sorted. A parameter
# outside it is dropped. `date_to` follows `date_filter` (crf04/statsplus-frontend#265).
SCALAR_ORDER = (
    "player_name",
    "season_filter",
    "minutes_filter",
    "date_filter",
    "date_to",
    "location_filter",
    "game_filter",
    "opponent_tricode",
    "playstyle_RTG_min",
    "playstyle_RTG_max",
)
REPEATED_ORDER = ("players_on[]", "players_off[]", "teams_against[]", "rank_filter[]")
SELF_FILTER_PREFIX = "self_filters["


def _encode(text: str) -> str:
    """One query component as the web app's `URLSearchParams` writes it: a space is `+`, `*-._` stay and
    every other byte, `~` included, is percent-encoded in upper-case hex."""

    return quote_plus(text, safe="*").replace("~", "%7E")


def canonical_query_string(params: list[tuple[str, str]]) -> str:
    """The Filter Set's query string, as the web app writes it for the same parameters."""

    pairs: list[tuple[str, str]] = []
    for name in SCALAR_ORDER:
        values = [value for key, value in params if key == name]
        if values:
            pairs.append((name, values[-1]))  # a scalar is `set`: the last value wins
    for name in REPEATED_ORDER:
        pairs += [(name, value) for key, value in params if key == name]
    own = {key: value for key, value in params if key.startswith(SELF_FILTER_PREFIX)}
    pairs += sorted(own.items())
    return "&".join(f"{_encode(key)}={_encode(value)}" for key, value in pairs)


def _merge_stat_ranges(
    stats: list[game_logs.StatFilter] | None,
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]] | str:
    """One `self_filters[...]` range per backend column. The backend applies repeated ranges for a column
    together, but the web app reads one range per column, so a repeat is saved as the intersection (the
    games both describe); an empty intersection is a sentence to return instead of saving."""

    groups: dict[str, list[game_logs.StatFilter]] = {}
    for item in stats or []:
        groups.setdefault(game_logs.STAT_COLUMNS[item.stat], []).append(item)
    params: list[tuple[str, str]] = []
    entries: list[dict[str, Any]] = []
    for items in groups.values():
        item = items[0]
        if len(items) > 1:
            low = max(game_logs.OPEN_MIN if i.min is None else i.min for i in items)
            high = min(game_logs.OPEN_MAX if i.max is None else i.max for i in items)
            if low > high:
                asked = " and ".join(game_logs._stat_entry(i)[1]["words"] for i in items)
                return f"No game can satisfy {asked} together, so nothing was saved."
            item = game_logs.StatFilter(stat=item.stat, min=low, max=high)
        param, entry = game_logs._stat_entry(item)
        params.append(param)
        entries.append(entry)
    return params, entries


async def save_filter_set(
    api: StatsPlusAPI,
    *,
    name: str,
    player: str,
    vs: list[game_logs.VsFilter] | None = None,
    last_n: int | None = None,
    season: str | None = None,
    minutes: list[int] | None = None,
    location: str | None = None,
    opponent: str | None = None,
    with_: list[str] | None = None,
    without: list[str] | None = None,
    stats: list[game_logs.StatFilter] | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    sheet_filters: bool = False,
    today: Callable[[], Date] = Date.today,
) -> ToolOutput:
    name = name.strip()
    if not 1 <= len(name) <= MAX_NAME:
        return ToolOutput(
            {"error": "name"}, [f"name must be 1 to {MAX_NAME} characters, got {len(name)}."], error=True
        )
    # No `date`, `line_date` or market: the Slate-day cutoff and a line day never reach a saved set.
    plan = game_logs._plan(
        vs=vs,
        last_n=last_n,
        season=season,
        date=None,
        market="PTS",
        send_date_to=False,
        sheet_filters=sheet_filters,
        today=today,
        minutes=minutes,
        location=location,
        opponent=opponent,
        with_=with_,
        without=without,
        stats=stats,
        from_date=from_date,
        to_date=to_date,
        line_date=None,
    )
    if isinstance(plan, ToolOutput):
        return plan
    merged = _merge_stat_ranges(stats)
    if isinstance(merged, str):
        return _not_saved(merged)
    stat_params, stat_filters = merged
    params = [p for p in plan.params if not p[0].startswith(SELF_FILTER_PREFIX)] + stat_params
    teammates = [*plan.with_names, *plan.without_names]
    found = await game_logs._fetch(api, player, params, plan.season_value, teammates)
    if isinstance(found, ToolOutput):
        return found
    # The backend can answer an unknown teammate inside a successful empty answer (see query_game_logs).
    listed = {normalize(n) for n in found.players or []}
    unlisted = [n for n in teammates if normalize(n) not in listed]
    if missing := await game_logs._missing_teammates(api, unlisted, plan.season_value):
        return game_logs._teammate_not_found(missing, found.players or [])
    # The backend resolves `player_name` itself and deterministically (an exact name in its whole athlete
    # catalog, else the closest at 0.8), so the name the read just resolved resolves the same way when the
    # web app replays it; /players, the current season's Diet players, is not the authority and never gates
    # a save. A name the backend could not resolve never gets here (`_fetch` answered it), and a valid
    # player with no games that season is a valid, empty Filter Set.
    # A name /players lists exactly is saved in its listed form.
    exact = {normalize(n): n for n in found.players or []}
    params = [("player_name", found.name or found.query)] + [
        (key, exact.get(normalize(value), value) if key in ("players_on[]", "players_off[]") else value)
        for key, value in params
    ]
    query_string = canonical_query_string(params)
    try:
        saved = await api.create_saved_filter_set(name, query_string)
    except APIError as error:
        return _refused(error, _FILTER_SET_CONFLICTS, name=name)
    stored = saved.get("saved_filter_set") or {}
    teammate_filters = [
        game_logs._teammate(n, field, found.players)
        for field, names in (("with", plan.with_names), ("without", plan.without_names))
        for n in names
    ]
    words = _filter_words(
        found.name or found.query, plan, stat_filters, teammate_filters, minutes, location, last_n
    )
    url = f"{WEB_APP}/?{query_string}"
    choice = season_choice.for_selection(found.body)
    data = {
        "saved": True,
        "saved_filter_set": {"name": stored.get("name") or name},
        "filters": words,
        "teammates": teammate_filters,
        "query_string": query_string,
        "url": url,
        "limits": [
            *found.limits,
            *(choice["words"] if choice else []),
            "A Saved Filter Set holds filters only: not the charted market, a line, a line date or a Slate "
            "date. Open the link in the Log Workspace; there is no link for one set.",
        ],
    }
    if choice:
        data["season_choice"] = choice
    lines = [
        f'Saved the Filter Set "{data["saved_filter_set"]["name"]}": {"; ".join(words)}.',
        f"Open in the Log Workspace: {url}",
        *limit_lines(data["limits"]),
    ]
    lines += [game_logs.teammate_line(t) for t in teammate_filters if not t["name_confirmed"]]
    if found.suggestions:
        data["suggestions"] = found.suggestions
        lines.append(f"Did you mean: {', '.join(found.suggestions)}?")
    return ToolOutput(data, lines)


def _filter_words(
    player: str,
    plan: game_logs._Plan,
    stat_filters: list[dict[str, Any]],
    teammates: list[dict[str, Any]],
    minutes: list[int] | None,
    location: str | None,
    last_n: int | None,
) -> list[str]:
    """The saved filters in the words `query_game_logs` states them in."""

    words = [f"{player}'s game logs"]
    if plan.season_value:
        words.append(f"season {plan.season_value}")
    words += [f["words"] for f in plan.filters]
    if minutes is not None:
        words.append(game_logs.minutes_words(minutes))
    if location is not None:
        words.append(game_logs.location_words(location))
    if plan.tricode is not None:
        words.append(game_logs.opponent_words(plan.tricode))
    words += [t["words"] for t in teammates]
    words += [s["words"] for s in stat_filters]
    if plan.start:
        words.append(game_logs.from_date_words(plan.start))
    if plan.end:
        words.append(f"through {plan.end.isoformat()} (inclusive)")
    if last_n:
        words.append(f"last {last_n} games")
    return words
