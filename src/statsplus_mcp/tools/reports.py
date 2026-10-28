"""publish_report: an assistant's finished report published as a public CourtAI page (crf04/statsplus#342).

The report's writing (`Report`) and the calls behind its cards (`Call`) are checked against the
contract's limits by the models below, before anything runs. Then every call is rerun server-side as the
caller, with the caller's own API and each rerun metered by the caller's limiter, so no card can be
invented: a call that errors, asks for a choice or draws no card refuses the publish, naming the call,
and nothing is posted. Otherwise the report, each call's `structuredContent` and card `_meta`, and the
HTML of each distinct card (as `ui://statsplus/<card>.html` serves it) are POSTed to `/user/reports`,
and the link comes back. The backend's refusals (invalid input, the account cap, the size cap, its rate
limit, the waitlist, and for a listed report a missing public handle or the listing cap) come back as data,
never as a tool error.

A report is unlisted unless `listed` asks for the public Research feed (crf04/statsplus#372); a listed
report always shows its author, so `show_author` is sent as true whatever was asked.

`notes` are the user's own words (crf04/statsplus#377), posted exactly as given and left out of the body
when there are none. The backend owns their rules (plain text, at most 2,000 characters, no links); its
`notes_links` and `notes_too_long` refusals come back as data.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from statsplus_mcp.api import APIError, StatsPlusAPI
from statsplus_mcp.ops.limits import LimitDecision, limit_reached_output
from statsplus_mcp.results import ToolOutput, to_result

MAX_CALLS = 48
# The tools a card call may name: each draws a card (get_injury_scenarios has none, so it is not one).
TOOLS = ("query_game_logs", "get_on_off", "get_matchup", "get_rotation", "get_injuries")
RERUN_CONCURRENCY = 6

DESCRIPTION = (
    "Publish a finished report as a public CourtAI page, https://courtai.app/reports/<id>, that shows "
    "CourtAI's own cards. Call it once, after you finish a report or brief the user wants as a page or a "
    "link to share, or when a skill says to publish. `report` is the writing, as plain text (links only "
    "as sources): a title, an optional date, up to 3 opening paragraphs, an optional skill and footnote, "
    "and 1-5 tabs (layout 'tiles', 'rows' or 'list'), each with up to 60 items (a title, an optional "
    "grade tag strong, lean, thin, pass or tipped, a subtitle, a key line, body paragraphs, [label, text] "
    "bullets, a watch line, up to 8 card ids and up to 12 [fact, http(s) URL] sources). Every card must "
    "be a call listed in `calls` (at most 48) as {id, tool, args}: the tool you called "
    "(query_game_logs, get_on_off, get_matchup, get_rotation with `game` and `date`, get_injuries) and "
    "the arguments you called it with. The server reruns every call as the user, and each rerun counts "
    "against the user's daily tool-call limit; a call that errors, needs a choice or draws no card "
    "(get_matchup without a player and get_rotation without `game` draw none) "
    "refuses the whole publish, naming the call id. `show_author` shows the user's public handle; off by "
    "default, the page says 'Built by a CourtAI user'. Anyone with the link can view the report. A report "
    "stays unlisted unless the user asks to share it publicly: only then set `listed` to put it in "
    "CourtAI's public Research feed (https://courtai.app/research) under the user's public handle, which "
    "a listed report always shows. Before you publish, confirm the list of cards with the user and ask "
    "whether they want to add notes. `notes` is the user's own words, passed exactly as they wrote them: "
    "never draft, rewrite or summarise notes, and leave `notes` out when the user gives none. The page "
    "shows them as 'Notes from' the author: plain text, at most 2,000 characters, no links. Returns "
    "the report's link: give it to the user. When it is refused, nothing is published and the reasons "
    "come back as limits. Cannot answer: picks, predictions or probabilities; editing a published "
    "report (its author does that on the report page); deleting one (the web app does that)."
)


def _iso_date(value: str | None) -> str | None:
    if value is not None:
        Date.fromisoformat(value)  # a calendar date, not only its shape
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


CallId = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")]
SourceUrl = Annotated[str, Field(max_length=500, pattern=r"^https?://\S+$")]


class Call(_Strict):
    """One card call: the tool and the arguments the assistant called it with."""

    id: Annotated[CallId, Field(description="The call's id, up to 40 of a-z, 0-9 and '-'; unique.")]
    tool: Annotated[Literal[TOOLS], Field(description="The tool that was called.")]  # type: ignore[valid-type]
    args: Annotated[dict[str, Any], Field(description="The arguments it was called with, as sent.")]


class Skill(_Strict):
    name: Annotated[str, Field(max_length=60)]
    url: Annotated[str | None, Field(pattern=r"^https://courtai\.app/\S*$")] = None


class Item(_Strict):
    title: Annotated[str, Field(max_length=120)]
    tag: Literal["strong", "lean", "thin", "pass", "tipped"] | None = None
    subtitle: Annotated[str | None, Field(max_length=240)] = None
    key: Annotated[str | None, Field(max_length=240)] = None
    body: Annotated[list[Annotated[str, Field(max_length=1500)]], Field(max_length=6)] = []
    bullets: Annotated[
        list[tuple[Annotated[str, Field(max_length=80)], Annotated[str, Field(max_length=300)]]],
        Field(max_length=10, description="[label, text] pairs."),
    ] = []
    watch: Annotated[str | None, Field(max_length=500)] = None
    cards: Annotated[list[CallId], Field(max_length=8, description="Ids of calls in `calls`.")] = []
    sources: Annotated[
        list[tuple[Annotated[str, Field(max_length=200)], SourceUrl]],
        Field(max_length=12, description="[fact, http(s) URL] pairs."),
    ] = []


class Tab(_Strict):
    title: Annotated[str, Field(max_length=30)]
    layout: Literal["tiles", "rows", "list"]
    items: Annotated[list[Item], Field(max_length=60)] = []


class Report(_Strict):
    title: Annotated[str, Field(max_length=120)]
    date: Annotated[
        str | None,
        Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD."),
        AfterValidator(_iso_date),
    ] = None
    opening: Annotated[list[Annotated[str, Field(max_length=600)]], Field(max_length=3)] = []
    skill: Skill | None = None
    footnote: Annotated[str | None, Field(max_length=300)] = None
    tabs: Annotated[list[Tab], Field(min_length=1, max_length=5)]


Calls = Annotated[
    list[Call],
    Field(
        max_length=MAX_CALLS,
        description=f"The calls behind the report's cards, at most {MAX_CALLS}, ids unique.",
    ),
]


class InvalidArguments(ValueError):
    """A call's `args` that its tool would refuse before running."""


# A call's tool and arguments -> the rerun to await (validated as the tool validates its own arguments),
# or InvalidArguments.
Prepare = Callable[[str, dict[str, Any]], Callable[[], Awaitable[ToolOutput]]]


def request_problems(report: Report, calls: list[Call]) -> list[str]:
    """What the models cannot check alone: unique call ids, and every card naming a listed call."""

    problems = [
        f"call id {i!r} is used more than once" for i, n in Counter(c.id for c in calls).items() if n > 1
    ]
    listed = {c.id for c in calls}
    for t, tab in enumerate(report.tabs):
        for i, item in enumerate(tab.items):
            problems += [
                f"tabs[{t}].items[{i}] card {card!r} names no call in `calls`"
                for card in item.cards
                if card not in listed
            ]
    return problems


def log_arguments(
    report: Report, calls: list[Call], show_author: bool, listed: bool, notes: str | None = None
) -> dict[str, Any]:
    """The call log's view: counts only, never the report's free text or a call's arguments."""

    return {
        "title_chars": len(report.title),
        "tabs": len(report.tabs),
        "items": sum(len(tab.items) for tab in report.tabs),
        "calls": len(calls),
        "tools": dict(sorted(Counter(c.tool for c in calls).items())),
        "show_author": show_author,
        "listed": listed,
        "notes_chars": len(notes or ""),
    }


@dataclass
class _Rerun:
    output: ToolOutput | None = None
    failure: str | None = None


def _not_published(limits: list[str]) -> ToolOutput:
    return ToolOutput(
        {"published": False, "limits": limits},
        ["The report was not published; nothing was stored.", *limits],
    )


def limit_refusal(decision: LimitDecision) -> ToolOutput:
    """The publish call itself over the caller's limit (the dispatch's check), in this tool's shape."""

    return _not_published([limit_reached_output(decision).text])


def _call_failure(call: Call, output: ToolOutput, card_of: Mapping[str, str]) -> str | None:
    if output.error:
        return f"Call {call.id} ({call.tool}) failed when rerun: {output.text}"
    if "needs_choice" in output.data:
        names = ", ".join(
            f"{c.get('name')}" + (f" ({c['team']})" if c.get("team") else "")
            if isinstance(c, dict)
            else str(c)
            for c in output.data["needs_choice"]
        )
        return f"Call {call.id} ({call.tool}) needs a choice when rerun ({names}); name one in its args."
    if not output.card or call.tool not in card_of:
        return f"Call {call.id} ({call.tool}) draws no card with these args, so it cannot be a report card."
    if output.data.get("status") == "unavailable":
        # A report keeps its cards forever; one frozen in an outage would say "unavailable" for good.
        return f"Call {call.id} ({call.tool}) is unavailable right now, so its card would show no data; try again later or drop it."
    return None


def _backend_refusal(error: APIError) -> str:
    """The backend's refusal of the create, in words; anything else propagates."""

    if error.status == 409 and error.code == "handle_required":
        return (
            "The report was not listed because the user's CourtAI account has no public handle yet. "
            "The user sets one on courtai.app: open any of their report pages and use its List toggle, "
            "which asks for a handle the first time. Or publish it unlisted (listed false) now and "
            "list it from its report page later."
        )
    if error.status == 429 and error.code == "listed_limit":
        return (
            "The report was not listed because the user has reached CourtAI's listing limit, 5 reports "
            "listed in any 24 hours. Publish it unlisted (listed false) now, and list it later with the List "
            "toggle on its report page at courtai.app."
        )
    if error.status == 400 and error.code == "notes_links":
        return (
            "CourtAI refused the report's notes because they contain a link (http://, https:// or www.); "
            "notes are plain text with no links. Ask the user to take the link out of their notes, or "
            "publish without notes."
        )
    if error.status == 400 and error.code == "notes_too_long":
        return (
            "CourtAI refused the report's notes because they are over 2,000 characters. Ask the user to "
            "shorten their notes (never shorten them yourself), or publish without notes."
        )
    if error.status == 400 and error.code == "invalid_input":
        details = f" ({json.dumps(error.details, sort_keys=True)})" if error.details else ""
        return f"CourtAI refused the report as invalid input: {error.message}{details}"
    if error.status == 409:
        return f"Your account holds the maximum number of stored reports: {error.message}"
    if error.status == 413:
        return f"The report is over CourtAI's 2 MB size limit: {error.message}"
    if error.status == 429:
        wait = f" Retry in {error.retry_after} seconds." if error.retry_after is not None else ""
        return f"Report publishing is rate limited (10 an hour, 30 a day): {error.message}{wait}"
    if error.status == 403:
        if error.code == "waitlisted":
            return f"Your CourtAI account is on the beta waitlist, so it cannot publish: {error.message}"
        return f"CourtAI refused to publish the report ({error.code}): {error.message}"
    raise error


async def run(
    api: StatsPlusAPI,
    *,
    report: Report,
    calls: list[Call],
    show_author: bool,
    listed: bool = False,
    notes: str | None = None,
    prepare: Prepare,
    charge_day: Callable[[int], LimitDecision],
    card_of: Mapping[str, str],
    card_html: Mapping[str, str],
    now: datetime,
    data_age: bool = True,
) -> ToolOutput:
    if problems := request_problems(report, calls):
        return ToolOutput(
            {"error": "report"}, ["publish_report refused: " + "; ".join(problems) + "."], error=True
        )

    # Every call's arguments are checked before any is metered or run.
    works: list[Callable[[], Awaitable[ToolOutput]]] = []
    invalid: list[str] = []
    for call in calls:
        try:
            works.append(prepare(call.tool, call.args))
        except InvalidArguments as error:
            invalid.append(f"Call {call.id} ({call.tool}) has invalid args: {error}")
    if invalid:
        return _not_published(invalid)

    # Each rerun counts against the caller's daily limit (the publish itself took one per-minute call), all
    # or none: when the day's remainder cannot cover every call, none runs.
    if calls and not (decision := charge_day(len(calls))).allowed:
        return _not_published(
            [
                f"Its {len(calls)} card calls would pass your daily limit of {decision.limit} CourtAI calls; "
                f"try again in {decision.retry_after_seconds}s, or publish fewer cards."
            ]
        )

    gate = asyncio.Semaphore(RERUN_CONCURRENCY)

    async def rerun(work: Callable[[], Awaitable[ToolOutput]]) -> _Rerun:
        async with gate:
            try:
                return _Rerun(output=await work())
            except APIError as error:
                return _Rerun(
                    failure=f"CourtAI returned an error ({error.status} {error.code}): {error.message}"
                )

    reruns = await asyncio.gather(*(rerun(w) for w in works))
    failures: list[str] = []
    posted: list[dict[str, Any]] = []
    for call, done in zip(calls, reruns, strict=True):
        if done.output is None:
            failures.append(f"Call {call.id} ({call.tool}) failed when rerun: {done.failure}")
            continue
        if (failure := _call_failure(call, done.output, card_of)) is not None:
            failures.append(failure)
            continue
        result = to_result(done.output, structured=True, now=now, data_age=data_age)
        entry: dict[str, Any] = {
            "id": call.id,
            "tool": call.tool,
            "args": call.args,
            "structured": result.structured_content,
            "card": card_of[call.tool],
        }
        if result.meta:
            entry["meta"] = result.meta
        posted.append(entry)
    if failures:
        return _not_published(failures)

    body = {
        "report": report.model_dump(mode="json", exclude_none=True),
        "calls": posted,
        "cards": {card: card_html[card] for card in dict.fromkeys(e["card"] for e in posted)},
        "show_author": show_author or listed,  # a listed report always shows its author
        "listed": listed,
    }
    if notes is not None:
        body["notes"] = notes  # the user's words, unchanged
    try:
        created = await api.create_report(body)
    except APIError as error:
        return _not_published([_backend_refusal(error)])
    stored = created.get("report") or {}
    data = {"published": True, "id": stored.get("id"), "url": stored.get("url"), "listed": listed}
    lines = [
        f"Published the CourtAI report {data['id']}: {data['url']}",
        "Give the user this link. It is listed in CourtAI's public Research feed, "
        "https://courtai.app/research, under the user's public handle; anyone can view it, signed in or "
        "not, and its author can unlist it with the List toggle on the report page or delete it."
        if listed
        else "Give the user this link. Anyone with it can view the report, signed in or not; it is not "
        "listed anywhere, and only its author can delete it.",
    ]
    return ToolOutput(data, lines)
