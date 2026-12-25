"""update_target and delete_target: edit or delete one saved Target (crf04/statsplus#600).

Both read the caller's Targets first (`GET /user/targets`) and act only when the stored Target with that
id has the title the call names, ignoring case and extra spaces; otherwise nothing is sent and the answer
says what that id is. `PATCH /user/targets/<id>` replaces each key it carries whole, so `conditions` and
`stat_preferences` are rebuilt from the stored value with only the named part changed, and a stored
defender, held as a player id, goes back unchanged. A call that changes nothing sends no write. A delete
answers with the full definition and note, in save_target's arguments, because there is no undo; a Target
whose defender cannot be named is not deleted, since those arguments could not carry him. A write whose
answer is lost (a timeout, a 5xx) is never sent again: the Targets are read once more, and the answer says
what is known and still gives the old values.

Another session's edit between the read and the write is not detected, because the backend takes no
revision: the write still lands, and after a delete that newer version is lost for good, since the answer
holds the one read first.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.resolve import valid_date
from statsplus_mcp.results import ToolOutput, limit_lines
from statsplus_mcp.tools import backtest
from statsplus_mcp.tools.save import MAX_NOTE, TARGET_CONFLICTS
from statsplus_mcp.tools.targets import (
    DEFENDER_UNNAMED,
    _defender_rosters,
    qualifier_display,
    qualifier_text,
    target_url,
)

ClearField = Literal["note", "defender", "from_date", "to_date", "player_minutes", "columns"]
# Each Condition argument and its key in the stored `conditions`.
_CONDITION_KEYS = {
    "defender": "defender",
    "from_date": "from",
    "to_date": "to",
    "player_minutes": "player_minutes",
}

UPDATE_DESCRIPTION = (
    "Edit one of the user's saved Targets: its note, stat columns, Qualifiers or Conditions. Call it only "
    "when the user asks to change a Target; one Target per call. Name it by `target_id`, the number at the "
    "end of its get_targets link (https://courtai.app/targets/<id>), and its `title` as get_targets gives "
    "it: when the title does not match the stored Target, nothing changes and the answer says what that id "
    "is. Pass only what the user asked to change; everything else stays as stored. `qualifiers` replaces "
    "the whole list (backtest_draft_target's Qualifiers, 1-10). Each Condition (`defender` by name, "
    "`from_date`, `to_date`, `player_minutes`) replaces only itself, and the others stay. `columns` is the "
    "full new list of stat columns: to add one, pass the current columns plus it; a new column comes with its "
    "raw or /36 twin, and the current ones stay as they are. `graded_by` must be one of the columns. "
    "`season` ('2025-26' or '2026-27') is used only to find a new defender's player, and is not stored. "
    "To clear the note, a Condition or the stat columns (back to the web app's defaults), name it in "
    "`clear`, and only when the user asks to clear it. The opponent cannot change: that is a new Target "
    "(save_target). Returns each changed field before and after, and the link; when the Qualifiers or "
    "Conditions change, say that earlier Backtest results, and any numbers in the note, describe the old "
    "rule. A missing Target, a rule the user already has for that opponent and invalid input come back as "
    "a sentence, and nothing changes. Cannot answer: picks, predictions or probabilities; editing Saved "
    "Filter Sets; editing more than one Target per call."
)

DELETE_DESCRIPTION = (
    "Delete one of the user's saved Targets. Call it only when the user asks to delete a Target; one Target "
    "per call, named by `target_id`, the number at the end of its get_targets link "
    "(https://courtai.app/targets/<id>), and its `title` as get_targets gives it: when the title does not "
    "match the stored Target, nothing is deleted and the answer says what that id is. There is no bulk "
    'delete and no delete by name or filter. When the request could mean more than one Target ("delete my '
    'MIL Targets", "the old ones"), call get_targets, list the Targets it could mean with their links, and '
    "ask the user which to delete before calling this, once per Target. There is no undo: the answer gives "
    "the deleted Target's full definition and note, as save_target's arguments, so it can be saved again "
    "(with a new ID and a new saved date). Cannot answer: picks, predictions or probabilities; deleting Saved "
    "Filter Sets or reports; deleting more than one Target per call."
)

NOTHING_CHANGED = "nothing was changed"
BACKTEST_CHANGED = (
    "The Qualifiers or Conditions changed, so earlier Backtest results, and any numbers in the note, "
    "describe the old rule; get_targets gives the new Backtest."
)

DELETE_UNKNOWN = (
    "CourtAI did not confirm the delete, so it is not known whether the Target was deleted. "
    "Check get_targets before trying again."
)
DELETE_STILL_THERE = (
    "CourtAI did not confirm the delete, and the Target was still there when checked just after. "
    "Check get_targets before trying again."
)


def same_title(given: str, stored: str | None) -> bool:
    """A title as the user or Claude typed it against the stored one: case and extra spaces ignored."""

    return " ".join(given.split()).casefold() == " ".join((stored or "").split()).casefold()


def _unchanged(sentence: str, **data: Any) -> ToolOutput:
    return ToolOutput({"changed": False, **data, "limits": [sentence]}, [sentence])


def _missing(target_id: int) -> ToolOutput:
    return _unchanged(
        f"You have no Target with ID {target_id}; {NOTHING_CHANGED}. get_targets lists your Targets."
    )


def _invalid(sentence: str) -> ToolOutput:
    return ToolOutput({"error": "input", "limits": [sentence]}, [sentence], error=True)


async def _read(api: StatsPlusAPI) -> list[dict[str, Any]]:
    """The caller's stored Targets. A reply without a list of Targets is an error, never "no Targets"."""

    body = await api.targets()
    targets = body.get("targets") if isinstance(body, dict) else None
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise APIError(200, "invalid_response", "CourtAI returned a Target list that could not be read.")
    return targets


async def _stored(api: StatsPlusAPI, target_id: int, title: str) -> dict[str, Any] | ToolOutput:
    """The caller's stored Target with this id, when its title is the one named; else what to say."""

    target = next((t for t in await _read(api) if t.get("id") == target_id), None)
    if target is None:
        return _missing(target_id)
    if not same_title(title, target.get("title")):
        url = target_url(target_id)
        return _unchanged(
            f"Target {target_id} is '{target.get('title')}' ({url}), not '{title}'; {NOTHING_CHANGED}. "
            "Check which Target the user means.",
            stored_title=target.get("title"),
            url=url,
        )
    return target


def _unconfirmed(error: APIError) -> bool:
    """Whether the backend may have made the write although its answer was lost or unreadable."""

    return error.status < 400 or error.status >= 500


async def _read_again(api: StatsPlusAPI, target_id: int) -> tuple[bool, dict[str, Any] | None]:
    """After an unconfirmed write: whether the Targets could be read, and this one when it is there."""

    try:
        targets = await _read(api)
    except APIError:
        return False, None
    return True, next((t for t in targets if t.get("id") == target_id), None)


def _refused(error: APIError, target_id: int, opponent: str) -> ToolOutput:
    """The backend's refusal of an edit or delete, as data; anything else propagates."""

    if error.status == 404 and error.code == "resource_not_found":
        return _missing(target_id)
    if error.status == 409 and error.code == "operation_conflict":
        sentence = TARGET_CONFLICTS.get(error.message.strip(), error.message).format(opponent=opponent)
        sentence = sentence.replace("nothing new was saved", NOTHING_CHANGED)
    elif error.status == 400 and error.code == "invalid_input":
        sentence = f"{error.message.rstrip('.')}. Nothing was changed."
    else:
        raise error
    return ToolOutput({"updated": False, "limits": [sentence]}, [sentence])


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------


def _qualifier_words(qualifiers: list[dict[str, Any]] | None) -> str:
    return "; ".join(qualifier_text(qualifier_display(q)) for q in qualifiers or [])


def _condition_list(conditions: dict[str, Any] | None, names: dict[int, str], opponent: str) -> list[str]:
    defender = (conditions or {}).get("defender") or {}
    name = names.get(defender.get("player_id"), DEFENDER_UNNAMED)
    return backtest._condition_words(conditions, name, opponent)


def _column_words(preferences: dict[str, Any] | None) -> str:
    if not preferences:
        return "the web app's defaults"
    return f"{', '.join(preferences['columns'])}; graded by {preferences['graded_by']}"


# ---------------------------------------------------------------------------
# update_target
# ---------------------------------------------------------------------------


def _conditions_of(conditions: dict[str, Any] | None) -> dict[str, Any] | None:
    """Stored Conditions with every key, or None when they hold none."""

    full = {key: (conditions or {}).get(key) for key in _CONDITION_KEYS.values()}
    return full if any(value is not None for value in full.values()) else None


def _columns(given: list[str], stored: list[str]) -> list[str]:
    """The new stat columns: a column already stored stays as it is, a new one comes with its twin."""

    columns: list[str] = []
    for column in given:
        added = [column] if column in stored else backtest.with_per_36([column])
        columns += [c for c in added if c not in columns]
    return columns


def _preferences(
    stored: dict[str, Any] | None, columns: list[str] | None, graded_by: str | None, clear: set[str]
) -> dict[str, Any] | str | None:
    """The new stat preferences, or a sentence saying why they cannot be."""

    if "columns" in clear:
        return None
    old_columns = list((stored or {}).get("columns") or [])
    new_columns = _columns(columns, old_columns) if columns else old_columns
    if not new_columns:
        return "This Target has no stat columns of its own; give `columns` with `graded_by`"
    graded = graded_by or (stored or {}).get("graded_by")
    if graded_by is None and graded not in new_columns:
        graded = new_columns[0]
    if graded not in new_columns:
        return f"graded_by must be one of the Target's stat columns ({', '.join(new_columns)})"
    return {"columns": new_columns, "graded_by": graded}


async def update_target(
    api: StatsPlusAPI,
    *,
    target_id: int,
    title: str,
    note: str | None = None,
    qualifiers: list[backtest.AnyQualifier] | None = None,
    defender: backtest.Defender | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    player_minutes: int | None = None,
    columns: list[str] | None = None,
    graded_by: str | None = None,
    season: str | None = None,
    clear: list[ClearField] | None = None,
) -> ToolOutput:
    cleared = set(clear or [])
    given = {
        "note": note,
        "defender": defender,
        "from_date": from_date,
        "to_date": to_date,
        "player_minutes": player_minutes,
        "columns": columns,
    }
    for name in sorted(cleared):
        if given[name] is not None:
            return _invalid(f"Give a new {name.replace('_', ' ')} or clear it, not both; {NOTHING_CHANGED}.")
    if "columns" in cleared and graded_by is not None:
        return _invalid(f"Give graded_by or clear the columns, not both; {NOTHING_CHANGED}.")
    for name, value in (("from_date", from_date), ("to_date", to_date)):
        if not valid_date(value):
            return _invalid(f"{name} must be YYYY-MM-DD, got {value!r}; {NOTHING_CHANGED}.")
    if note is not None and len(note) > MAX_NOTE:
        return _invalid(f"note must be at most {MAX_NOTE} characters; {NOTHING_CHANGED}.")
    if note is not None and not note.strip():
        return _invalid(f"The new note is blank; {NOTHING_CHANGED}. To remove the note, name it in clear.")
    if qualifiers and sum(isinstance(q, backtest.PositionQualifier) for q in qualifiers) > 1:
        return _invalid(
            "A Target holds at most one Position Qualifier; name every group in it. Nothing was changed."
        )

    stored = await _stored(api, target_id, title)
    if isinstance(stored, ToolOutput):
        return stored
    opponent = stored.get("opponent") or ""
    changes: dict[str, Any] = {}

    if note is not None or "note" in cleared:
        new_note = None if note is None else note.strip()
        if new_note != stored.get("note"):
            changes["note"] = new_note

    if qualifiers is not None:
        new_qualifiers = [q.model_dump() for q in qualifiers]
        if new_qualifiers != stored.get("qualifiers"):
            changes["qualifiers"] = new_qualifiers

    names: dict[int, str] = {}
    old_conditions = _conditions_of(stored.get("conditions"))
    conditions = dict(old_conditions or dict.fromkeys(_CONDITION_KEYS.values()))
    for name in cleared & _CONDITION_KEYS.keys():
        conditions[_CONDITION_KEYS[name]] = None
    for name, value in (("from", from_date), ("to", to_date), ("player_minutes", player_minutes)):
        if value is not None:
            conditions[name] = value
    if defender is not None:
        found = await backtest._defender(api, opponent, defender.name, season)
        if isinstance(found, ToolOutput):
            return _defender_not_found(found)
        player_id, names[player_id], roster = found
        names = {p["player_id"]: p["name"] for p in roster.get("players") or []} | names
        conditions["defender"] = {
            "player_id": player_id,
            "comparator": defender.comparator,
            "minutes": defender.minutes,
        }
    if _conditions_of(conditions) != old_conditions:
        changes["conditions"] = _conditions_of(conditions)

    if columns is not None or graded_by is not None or "columns" in cleared:
        preferences = _preferences(stored.get("stat_preferences"), columns, graded_by, cleared)
        if isinstance(preferences, str):
            return _invalid(f"{preferences}; {NOTHING_CHANGED}.")
        if preferences != (stored.get("stat_preferences") or None):
            changes["stat_preferences"] = preferences

    if not changes:
        sentence = f"Nothing to change: Target {target_id} already reads that way; nothing was sent."
        return ToolOutput({"updated": False, "limits": [sentence]}, [sentence])

    old_defender = (old_conditions or {}).get("defender") or {}
    if "conditions" in changes and old_defender and old_defender.get("player_id") not in names:
        names = (await _defender_rosters(api, [{"target": stored}])).get(opponent, {}) | names
    try:
        reply = await api.update_target(target_id, changes)
        updated = reply.get("target") if isinstance(reply, dict) else None
        if not isinstance(updated, dict) or updated.get("id") != target_id:
            raise APIError(200, "invalid_response", "CourtAI's answer did not hold the edited Target.")
    except APIError as error:
        if not _unconfirmed(error):
            return _refused(error, target_id, opponent)
        _, now = await _read_again(api, target_id)
        if now is None or any(now.get(key) != value for key, value in changes.items()):
            return _edit_unconfirmed(stored, changes, names)
        updated = now
    return _updated(stored, updated, changes, names)


def _defender_not_found(found: ToolOutput) -> ToolOutput:
    """backtest._defender's answer for a name it could not find, worded for an edit."""

    if "needs_choice" in found.data:
        return found
    sentence = found.data["limits"][0].replace("nothing was backtested", NOTHING_CHANGED)
    lines = [sentence, *found.lines[1:]]
    return ToolOutput({**found.data, "limits": [sentence]}, lines)


def _rows(
    stored: dict[str, Any], updated: dict[str, Any], changes: dict[str, Any], names: dict[int, str]
) -> list[tuple[str, str, str]]:
    """Each changed field in words: its name, the stored value and the new one."""

    opponent = stored.get("opponent") or ""
    rows: list[tuple[str, str, str]] = []
    if updated.get("title") != stored.get("title"):
        rows.append(("Title", stored.get("title") or "", updated.get("title") or ""))
    if "note" in changes:
        rows.append(("Note", stored.get("note") or "none", updated.get("note") or "none"))
    if "qualifiers" in changes:
        rows.append(
            (
                "Qualifiers",
                _qualifier_words(stored.get("qualifiers")),
                _qualifier_words(updated.get("qualifiers")),
            )
        )
    if "conditions" in changes:
        before = _condition_list(stored.get("conditions"), names, opponent)
        after = _condition_list(updated.get("conditions"), names, opponent)
        rows.append(("Conditions", "; ".join(before) or "none", "; ".join(after) or "none"))
    if "stat_preferences" in changes:
        rows.append(
            (
                "Stat columns",
                _column_words(stored.get("stat_preferences")),
                _column_words(updated.get("stat_preferences")),
            )
        )
    return rows


def _edit_unconfirmed(stored: dict[str, Any], changes: dict[str, Any], names: dict[int, str]) -> ToolOutput:
    sentence = (
        "CourtAI did not confirm the edit, so it is not known whether the Target changed. "
        "Check get_targets before trying again."
    )
    rows = _rows(stored, {**stored, **changes}, changes, names)
    data = {
        "updated": None,
        "changes": [{"field": field, "stored": old, "asked_for": new} for field, old, new in rows],
        "limits": [sentence],
    }
    return ToolOutput(data, [sentence, *(f"{f}: stored {old}; asked for {new}." for f, old, new in rows)])


def _updated(
    stored: dict[str, Any], updated: dict[str, Any], changes: dict[str, Any], names: dict[int, str]
) -> ToolOutput:
    rows = _rows(stored, updated, changes, names)
    limits = [BACKTEST_CHANGED] if {"qualifiers", "conditions"} & changes.keys() else []
    title = updated.get("title") or stored.get("title")
    url = target_url(stored["id"])
    data = {
        "updated": True,
        "title": title,
        "url": url,
        "changes": [{"field": field, "before": before, "after": after} for field, before, after in rows],
        "limits": limits,
    }
    lines = [f"Updated the Target '{title}': {url}"]
    lines += [f"{field}: before {before}; after {after}." for field, before, after in rows]
    return ToolOutput(data, lines + limit_lines(limits))


# ---------------------------------------------------------------------------
# delete_target
# ---------------------------------------------------------------------------


async def delete_target(api: StatsPlusAPI, *, target_id: int, title: str) -> ToolOutput:
    stored = await _stored(api, target_id, title)
    if isinstance(stored, ToolOutput):
        return stored
    opponent = stored.get("opponent") or ""
    names: dict[int, str] = {}
    if (defender := (stored.get("conditions") or {}).get("defender")) is not None:
        names = (await _defender_rosters(api, [{"target": stored}])).get(opponent, {})
        if defender.get("player_id") not in names:
            return _unchanged(
                "The Target's defender Condition names a player CourtAI could not name just now, so a "
                f"deleted copy could not be saved again as it was; {NOTHING_CHANGED}. Try again later, or "
                f"delete it in the web app: {target_url(target_id)}"
            )
    try:
        await api.delete_target(target_id)
    except APIError as error:
        if not _unconfirmed(error):
            return _refused(error, target_id, opponent)
        read, now = await _read_again(api, target_id)
        if not read:
            return _deleted(stored, names, DELETE_UNKNOWN)
        if now is not None:
            return _deleted(stored, names, DELETE_STILL_THERE)
    return _deleted(stored, names)


def _save_arguments(stored: dict[str, Any], names: dict[int, str]) -> tuple[dict[str, Any], list[str]]:
    """save_target's arguments that save this Target again, and what saving it again would change."""

    arguments: dict[str, Any] = {
        "opponent": stored.get("opponent"),
        "qualifiers": stored.get("qualifiers") or [],
    }
    limits = []
    conditions = stored.get("conditions") or {}
    if defender := conditions.get("defender"):
        arguments["defender"] = {
            "name": names[defender["player_id"]],
            "comparator": defender["comparator"],
            "minutes": defender["minutes"],
        }
    for name, key in (("from_date", "from"), ("to_date", "to"), ("player_minutes", "player_minutes")):
        if conditions.get(key) is not None:
            arguments[name] = conditions[key]
    if preferences := stored.get("stat_preferences"):
        arguments["columns"] = preferences["columns"]
        arguments["graded_by"] = preferences["graded_by"]
        if (saved := backtest.with_per_36(preferences["columns"])) != preferences["columns"]:
            limits.append(
                f"Saving it again gives the stat columns {', '.join(saved)}, because save_target adds each "
                "column's raw or /36 twin."
            )
    if stored.get("note"):
        arguments["note"] = stored["note"]
    return arguments, limits


def _deleted(stored: dict[str, Any], names: dict[int, str], unconfirmed: str | None = None) -> ToolOutput:
    """The deleted Target's definition; `unconfirmed` says what is not known when the answer was lost."""

    opponent = stored.get("opponent") or ""
    url = target_url(stored["id"])
    saved = (stored.get("created_at") or "")[:10]
    qualifiers = [qualifier_display(q) for q in stored.get("qualifiers") or []]
    conditions = _condition_list(stored.get("conditions"), names, opponent)
    preferences = stored.get("stat_preferences")
    arguments, limits = _save_arguments(stored, names)
    data = {
        "deleted": None if unconfirmed else True,
        "target": {
            "title": stored.get("title"),
            "opponent": opponent,
            "qualifiers": qualifiers,
            "conditions": conditions,
            "columns": (preferences or {}).get("columns"),
            "graded_by": (preferences or {}).get("graded_by"),
            "note": stored.get("note"),
            "saved": saved,
        },
        "url": url,
        "save_target_arguments": arguments,
        "limits": limits if unconfirmed is None else [unconfirmed, *limits],
    }
    named = f"'{stored.get('title')}' (saved {saved})"
    lines = (
        [f"Deleted the Target {named}; {url} no longer opens."]
        if unconfirmed is None
        else [unconfirmed, f"The Target {named}: {url}"]
    )
    lines += [
        f"Opponent {opponent}; Qualifiers: {'; '.join(qualifier_text(q) for q in qualifiers)}; "
        f"Conditions: {'; '.join(conditions) or 'none'}.",
        f"Stat columns: {_column_words(preferences)}.",
        f"Note: {stored.get('note') or 'none'}",
        f"There is no undo. {'To save it again' if unconfirmed is None else 'If it is gone'}, call save_target with {json.dumps(arguments, ensure_ascii=False)}; "
        "it then gets a new ID and a new saved date.",
    ]
    return ToolOutput(data, lines + limit_lines(limits))
