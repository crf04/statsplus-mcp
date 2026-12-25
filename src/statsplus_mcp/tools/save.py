"""save_target and save_filter_set: the connector's only writes, each a create (crf04/statsplus#255).

`save_target` builds its Draft with the code `backtest_draft_target` uses (`backtest.build_draft`) and
POSTs it to `/user/targets`. `save_filter_set` maps its inputs with the code `query_game_logs` uses
(`game_logs._plan`), resolves the player and teammates the way it does, and POSTs the query string, in the
web app's canonical parameter order, to `/user/saved-filter-sets`. Neither edits or deletes
(`tools/target_edit.py` edits and deletes a saved Target; nothing edits a Saved Filter Set); the
backend's limits (a duplicate, a cap, invalid input) come back as data, never as a tool error.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from datetime import date as Date
from typing import Any

from statsplus_mcp import season_choice
from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import normalize
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools import backtest, game_logs
from statsplus_mcp.tools.targets import qualifier_display, qualifier_text
from statsplus_mcp.web_app import WEB_APP, canonical_query_string, log_workspace_url

MAX_NOTE = 280
MAX_NAME = 100

TARGET_DESCRIPTION = (
    "Save one Draft Target to the user's CourtAI account as a Target. Call it only when the user asks to "
    "save; one Target per call; it only creates (update_target and delete_target edit and delete one). Takes backtest_draft_target's inputs "
    "(an opponent, 1-10 Qualifiers, each a rule a player must meet: a Diet share, a Position of Guard, Wing "
    "or Big (at most one per Target), or a season average in a stat; and optional Conditions: a date range, a defender's minutes, each "
    "player's own minutes; `columns` and `graded_by` become the Target's stat preferences, omitted they "
    "leave the web app's defaults; `season` is '2025-26' or '2026-27' and is used only to find a defender "
    "Condition's player, it is not stored) plus an optional `note` (up to 280 characters). Returns the "
    "saved Target's title, its Qualifiers and Conditions in words and its link in the web app, "
    "https://courtai.app/targets/<id>. Say so when the user already has a Target for that opponent with "
    "the same Qualifiers, or holds the maximum 50 Targets: nothing is saved then. Cannot answer: picks, "
    "predictions or probabilities; editing or deleting Targets (update_target, delete_target); saving more than "
    "one Target per call."
)

FILTER_SET_DESCRIPTION = (
    "Save one Saved Filter Set to the user's CourtAI account: a named player's game-log filters that open "
    "in the web app's Log Workspace. Call it only when the user asks to save; one Filter Set per call; it "
    "never edits or deletes anything. `name` (1-100 characters, unique in the account) is required, with "
    "the same `player`, `season`, `last_n`, `from_date`, `to_date`, `vs`, `minutes`, `location`, "
    "`opponent`, `stats`, `with` and `without` as query_game_logs. With no `season` the player is found in "
    "CourtAI's default season, as query_game_logs reads it, and the set names no season, so the web app opens "
    "it on its own default; a named `season` is saved and the answer says so; a season CourtAI does not offer "
    "yet is an error and nothing is saved. A Filter Set stores filters only, never the "
    "charted market, a line, a line date or a Slate date: if the user asked to keep one, say the set cannot "
    "and save only when they agree (query_game_logs' link opens logs on a market and line). It never "
    "applies the Slate-day cutoff, so the set is timeless. A player or "
    "teammate name that is ambiguous returns `needs_choice`; one that is only a close match is saved as "
    "typed and said so. Repeated ranges on one stat are saved as their intersection. Returns the name, the filters in words and a link, https://courtai.app/?<filters>: "
    "open it in the Log Workspace (there is no link for one set). Say so when a Filter Set by that name "
    "exists or the account holds the maximum 100: nothing is saved then. Cannot answer: picks, "
    "predictions or probabilities; editing or deleting Filter Sets (the web app does that); saving more "
    "than one Filter Set per call."
)

# The backend's 409 `operation_conflict` messages (statsplus-backend), each in the MCP's words.
TARGET_CONFLICTS = {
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
        return _refused(error, TARGET_CONFLICTS, opponent=built.tricode)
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
    defaults: season_choice.DefaultSeasons = season_choice.PUBLISHED,
    players: Callable[[], Awaitable[list[str]]],
) -> ToolOutput:
    """`defaults` reads CourtAI's default season when it is not the Published Season
    (crf04/statsplus#348), which finds the player when no `season` is named; the set does not store it,
    as the web app saves none for its default."""

    name = name.strip()
    if not 1 <= len(name) <= MAX_NAME:
        return ToolOutput(
            {"error": "name"}, [f"name must be 1 to {MAX_NAME} characters, got {len(name)}."], error=True
        )
    # No `date`, `line_date` or market: the Slate-day cutoff and a line day never reach a saved set.
    plan_with = functools.partial(
        game_logs._plan,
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
    plan = plan_with(default_season=None)
    if isinstance(plan, ToolOutput):
        return plan
    merged = game_logs.merge_stat_ranges(stats)
    if isinstance(merged, str):
        return _not_saved(merged)
    if (default_season := await defaults.for_date(None)) is not None and plan.season_value is None:
        plan = plan_with(default_season=default_season)
        assert not isinstance(plan, ToolOutput)
    stat_params, stat_filters = merged
    params = game_logs.one_range_per_stat(plan.params, stat_params)
    teammates = [*plan.with_names, *plan.without_names]
    found = await game_logs._fetch(api, player, params, plan.season_value, teammates, players)
    if isinstance(found, ToolOutput):
        return found
    # The backend can answer an unknown teammate inside a successful empty answer (see query_game_logs).
    listed = {normalize(n) for n in found.players or []}
    unlisted = [n for n in teammates if normalize(n) not in listed]
    if missing := await game_logs._missing_teammates(api, unlisted, plan.season_value):
        return game_logs._teammate_not_found(missing, found.players or [])
    # A name the backend could not resolve never gets here (`_fetch` answered it), so /players never gates
    # a save, and a valid player with no games that season is a valid, empty Filter Set.
    stored_params = params if season else [p for p in params if p[0] != "season_filter"]
    filter_set = game_logs.filter_set_params(found, stored_params)
    query_string = canonical_query_string(filter_set)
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
        found.name or found.query, plan, season, stat_filters, teammate_filters, minutes, location, last_n
    )
    url = log_workspace_url(filter_set)
    choice = season_choice.for_selection(found.body, default_season)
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
    season: str | None,
    stat_filters: list[dict[str, Any]],
    teammates: list[dict[str, Any]],
    minutes: list[int] | None,
    location: str | None,
    last_n: int | None,
) -> list[str]:
    """The saved filters in the words `query_game_logs` states them in."""

    words = [f"{player}'s game logs"]
    if season:
        words.append(f"season {season}")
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
