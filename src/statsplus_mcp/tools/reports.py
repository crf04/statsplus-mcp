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
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool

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
    "and exactly one of `tabs` or `blocks`. Use `tabs` for a slate of graded spots: 1-5 tabs (layout "
    "'tiles', 'rows' or 'list'), each with up to 60 items (a title, an optional grade tag strong, lean, "
    "thin, pass or tipped, a subtitle, a key line, body paragraphs, [label, text] bullets, a watch line, "
    "up to 8 card ids and up to 12 [fact, http(s) URL] sources). Use `blocks` for a single prop, an "
    "argument with each card next to the sentence it supports, or prose: an ordered list of up to 120 "
    "blocks, each {id, type, ...} with an id (a-z, 0-9, '-') unique in the report. Types: heading {text}, "
    "paragraph {text, lede?} (lede marks the opening paragraph), list {items, ordered?}, callout {title?, "
    "text, tone? 'warn' or 'plain'}, card {card: call id}, cards {cards: 2-3 call ids, shown in a row}, "
    "spot {tag?, title, subtitle?, key?, cards?}, table {columns (1-6), rows (1-20, one cell per column)}, "
    "items {layout, items} (a tab's items), sources {sources: [fact, URL] pairs}, and tabs {tabs: 2-5 of "
    "{title, blocks}}, at the top level only, never inside another tabs block. Paragraph and callout text "
    "may use **bold**, *italic* and lines starting '- ' for a bullet list; nothing else is formatted. "
    "Example: {title, blocks: [{id: 'lede', type: 'paragraph', lede: true, text: 'Doncic is out; "
    "**6.5 still sits below his role**.'}, {id: 'spot', type: 'spot', tag: 'lean', title: 'Austin "
    "Reaves o6.5 AST'}, {id: 'split', type: 'card', card: 'lal-off-luka'}, {id: 'risks', type: "
    "'callout', title: 'What loses it', text: '- A blowout costs him minutes.'}]}. Every card must "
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


# C0 controls except tab and newline (carriage return included), DEL and C1: the backend's rule.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _plain(value: str | None) -> str | None:
    """Text the backend stores: not blank, and no control characters but tab and newline."""

    if value is not None:
        if not value.strip():
            raise ValueError("must not be empty")
        if _CONTROL.search(value):
            raise ValueError("must not contain control characters")
    return value


PLAIN = AfterValidator(_plain)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


CallId = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")]
# An http(s) URL with a host, as the backend checks it.
SourceUrl = Annotated[str, PLAIN, Field(max_length=500, pattern=r"^https?://[^\s/?#]+\S*$")]


class Call(_Strict):
    """One card call: the tool and the arguments the assistant called it with."""

    id: Annotated[CallId, Field(description="The call's id, up to 40 of a-z, 0-9 and '-'; unique.")]
    tool: Annotated[Literal[TOOLS], Field(description="The tool that was called.")]  # type: ignore[valid-type]
    args: Annotated[dict[str, Any], Field(description="The arguments it was called with, as sent.")]


class Skill(_Strict):
    name: Annotated[str, PLAIN, Field(max_length=60)]
    url: Annotated[str | None, PLAIN, Field(pattern=r"^https://courtai\.app/\S*$")] = None


class Item(_Strict):
    title: Annotated[str, PLAIN, Field(max_length=120)]
    tag: Literal["strong", "lean", "thin", "pass", "tipped"] | None = None
    subtitle: Annotated[str | None, PLAIN, Field(max_length=240)] = None
    key: Annotated[str | None, PLAIN, Field(max_length=240)] = None
    body: Annotated[list[Annotated[str, PLAIN, Field(max_length=1500)]], Field(max_length=6)] = []
    bullets: Annotated[
        list[
            tuple[Annotated[str, PLAIN, Field(max_length=80)], Annotated[str, PLAIN, Field(max_length=300)]]
        ],
        Field(max_length=10, description="[label, text] pairs."),
    ] = []
    watch: Annotated[str | None, PLAIN, Field(max_length=500)] = None
    cards: Annotated[list[CallId], Field(max_length=8, description="Ids of calls in `calls`.")] = []
    sources: Annotated[
        list[tuple[Annotated[str, PLAIN, Field(max_length=200)], SourceUrl]],
        Field(max_length=12, description="[fact, http(s) URL] pairs."),
    ] = []


class Tab(_Strict):
    title: Annotated[str, PLAIN, Field(max_length=30)]
    layout: Literal["tiles", "rows", "list"]
    items: Annotated[list[Item], Field(max_length=60)] = []


# A block document (crf04/statsplus#380): an ordered list of blocks, each with an id unique across the whole
# document. Text marked "light formatting" may use **bold**, *italic* and lines starting "- ".
BlockId = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")]
Grade = Literal["strong", "lean", "thin", "pass", "tipped"]
MAX_BLOCKS = 120


class Heading(_Strict):
    id: BlockId
    type: Literal["heading"]
    text: Annotated[str, PLAIN, Field(max_length=120)]


class Paragraph(_Strict):
    id: BlockId
    type: Literal["paragraph"]
    text: Annotated[str, PLAIN, Field(max_length=1500, description="Light formatting.")]
    lede: StrictBool | None = None


class ListBlock(_Strict):
    id: BlockId
    type: Literal["list"]
    items: Annotated[list[Annotated[str, PLAIN, Field(max_length=300)]], Field(min_length=1, max_length=12)]
    ordered: StrictBool | None = None


class Callout(_Strict):
    id: BlockId
    type: Literal["callout"]
    title: Annotated[str | None, PLAIN, Field(max_length=40)] = None
    text: Annotated[str, PLAIN, Field(max_length=1000, description="Light formatting.")]
    tone: Literal["warn", "plain"] | None = None


class CardBlock(_Strict):
    id: BlockId
    type: Literal["card"]
    card: Annotated[CallId, Field(description="The id of a call in `calls`.")]


class CardsBlock(_Strict):
    id: BlockId
    type: Literal["cards"]
    cards: Annotated[
        list[CallId], Field(min_length=2, max_length=3, description="A row of 2-3 call ids from `calls`.")
    ]


class Spot(_Strict):
    id: BlockId
    type: Literal["spot"]
    tag: Grade | None = None
    title: Annotated[str, PLAIN, Field(max_length=120)]
    subtitle: Annotated[str | None, PLAIN, Field(max_length=240)] = None
    key: Annotated[str | None, PLAIN, Field(max_length=240)] = None
    cards: Annotated[list[CallId] | None, Field(max_length=8, description="Ids of calls in `calls`.")] = None


class Table(_Strict):
    id: BlockId
    type: Literal["table"]
    columns: Annotated[list[Annotated[str, PLAIN, Field(max_length=40)]], Field(min_length=1, max_length=6)]
    rows: Annotated[
        list[list[Annotated[str, PLAIN, Field(max_length=200)]]],
        Field(min_length=1, max_length=20, description="Each row has one cell per column."),
    ]


class ItemsBlock(_Strict):
    id: BlockId
    type: Literal["items"]
    layout: Literal["tiles", "rows", "list"]
    items: Annotated[list[Item], Field(max_length=60)] = []


class SourcesBlock(_Strict):
    id: BlockId
    type: Literal["sources"]
    sources: Annotated[
        list[tuple[Annotated[str, PLAIN, Field(max_length=200)], SourceUrl]],
        Field(min_length=1, max_length=12, description="[fact, http(s) URL] pairs."),
    ]


class BlockTab(_Strict):
    title: Annotated[str, PLAIN, Field(max_length=30)]
    blocks: Annotated[list[Block], Field(min_length=1, max_length=60)]


class TabsBlock(_Strict):
    id: BlockId
    type: Literal["tabs"]
    tabs: Annotated[list[BlockTab], Field(min_length=2, max_length=5, description="Top level only.")]


Block = Annotated[
    Heading
    | Paragraph
    | ListBlock
    | Callout
    | CardBlock
    | CardsBlock
    | Spot
    | Table
    | ItemsBlock
    | SourcesBlock
    | TabsBlock,
    Field(discriminator="type"),
]
BlockTab.model_rebuild()


class Report(_Strict):
    title: Annotated[str, PLAIN, Field(max_length=120)]
    date: Annotated[
        str | None,
        Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD."),
        AfterValidator(_iso_date),
    ] = None
    opening: Annotated[list[Annotated[str, PLAIN, Field(max_length=600)]], Field(max_length=3)] = []
    skill: Skill | None = None
    footnote: Annotated[str | None, PLAIN, Field(max_length=300)] = None
    tabs: Annotated[
        list[Tab] | None, Field(min_length=1, max_length=5, description="A tab document; or send `blocks`.")
    ] = None
    blocks: Annotated[
        list[Block] | None,
        Field(
            min_length=1,
            max_length=MAX_BLOCKS,
            description=f"A block document; or send `tabs`. At most {MAX_BLOCKS} blocks, counting those in tabs.",
        ),
    ] = None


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
    """What the models cannot check alone: unique call ids, every card naming a listed call, and for a block
    document unique block ids, no tabs inside tabs, the block count and each table row's width."""

    problems = [
        f"call id {i!r} is used more than once" for i, n in Counter(c.id for c in calls).items() if n > 1
    ]
    if (report.tabs is None) == (report.blocks is None):
        return [*problems, "a report has exactly one of `tabs` or `blocks`"]
    listed = {c.id for c in calls}

    def unlisted(where: str, cards: list[str] | None) -> list[str]:
        return [
            f"{where} card {card!r} names no call in `calls`" for card in cards or [] if card not in listed
        ]

    for t, tab in enumerate(report.tabs or []):
        for i, item in enumerate(tab.items):
            problems += unlisted(f"tabs[{t}].items[{i}]", item.cards)

    ids: list[str] = []

    def walk(blocks: list[Any], where: str, in_tabs: bool) -> None:
        nonlocal problems
        for b, block in enumerate(blocks):
            at = f"{where}[{b}]"
            ids.append(block.id)
            if isinstance(block, CardBlock):
                problems += unlisted(at, [block.card])
            elif isinstance(block, CardsBlock | Spot):
                problems += unlisted(at, block.cards)
            elif isinstance(block, ItemsBlock):
                for i, item in enumerate(block.items):
                    problems += unlisted(f"{at}.items[{i}]", item.cards)
            elif isinstance(block, Table):
                problems += [
                    f"{at} table row {r} has {len(row)} cells for {len(block.columns)} columns"
                    for r, row in enumerate(block.rows)
                    if len(row) != len(block.columns)
                ]
            elif isinstance(block, TabsBlock):
                if in_tabs:
                    problems.append(
                        f"{at} is a tabs block inside a tabs block; tabs go at the top level only"
                    )
                for t, tab in enumerate(block.tabs):
                    walk(tab.blocks, f"{at}.tabs[{t}].blocks", True)

    walk(report.blocks or [], "blocks", False)
    problems += [f"block id {i!r} is used more than once" for i, n in Counter(ids).items() if n > 1]
    if len(ids) > MAX_BLOCKS:
        problems.append(f"the report has {len(ids)} blocks, counting those inside tabs; at most {MAX_BLOCKS}")
    return problems


def log_arguments(
    report: Report, calls: list[Call], show_author: bool, listed: bool, notes: str | None = None
) -> dict[str, Any]:
    """The call log's view: counts only, never the report's free text or a call's arguments."""

    return {
        "title_chars": len(report.title),
        **(
            {"blocks": len(report.blocks)}
            if report.blocks is not None
            else {"tabs": len(report.tabs or []), "items": sum(len(tab.items) for tab in report.tabs or [])}
        ),
        "calls": len(calls),
        "tools": dict(sorted(Counter(c.tool for c in calls).items())),
        "show_author": show_author,
        "listed": listed,
        "notes_chars": len(notes or ""),
    }


@dataclass(frozen=True)
class Refusal:
    """Why a card call cannot be a card: `code` for a program (the web routes), `message` in words (the
    publish_report text). `details` carries what the code needs, e.g. a `needs_choice` call's choices."""

    call: str  # the call's id
    code: str  # invalid_input, call_failed, needs_choice, no_card, unavailable
    message: str
    details: dict[str, Any] | None = None
    backend: APIError | None = None  # the backend's refusal that failed the call


@dataclass(frozen=True)
class CardCalls:
    """What reruns a card call and draws its card, shared by publish_report and the web routes."""

    prepare: Prepare
    card_of: Mapping[str, str]
    card_html: Mapping[str, str]
    now: Callable[[], datetime]
    data_age: bool = True


Rerun = Callable[[], Awaitable[ToolOutput]]


def _not_published(limits: list[str], *, limited: bool = False) -> ToolOutput:
    return ToolOutput(
        {"published": False, "limits": limits},
        ["The report was not published; nothing was stored.", *limits],
        limited=limited,
    )


def limit_refusal(decision: LimitDecision) -> ToolOutput:
    """The publish call itself over the caller's limit (the dispatch's check), in this tool's shape."""

    return _not_published([limit_reached_output(decision).text])


def day_limit_words(count: int, decision: LimitDecision) -> str:
    return (
        f"Its {count} card calls would pass your daily limit of {decision.limit} CourtAI calls; "
        f"try again in {decision.retry_after_seconds}s, or publish fewer cards."
    )


def _card_refusal(call: Call, output: ToolOutput, card_of: Mapping[str, str]) -> Refusal | None:
    named = f"Call {call.id} ({call.tool})"
    if output.error:
        return Refusal(call.id, "call_failed", f"{named} failed when rerun: {output.text}")
    if "needs_choice" in output.data:
        choices = output.data["needs_choice"]
        names = ", ".join(
            f"{c.get('name')}" + (f" ({c['team']})" if c.get("team") else "")
            if isinstance(c, dict)
            else str(c)
            for c in choices
        )
        return Refusal(
            call.id,
            "needs_choice",
            f"{named} needs a choice when rerun ({names}); name one in its args.",
            {"choices": choices},
        )
    # A report keeps its cards forever; one frozen in an outage would say "unavailable" for good.
    if output.unavailable == "all":
        return Refusal(
            call.id,
            "unavailable",
            f"{named} is unavailable right now, so its card would show no data; try again later or drop it.",
        )
    if not output.card or call.tool not in card_of:
        return Refusal(
            call.id, "no_card", f"{named} draws no card with these args, so it cannot be a report card."
        )
    return None


def _unpublishable(call: Call, output: ToolOutput) -> Refusal | None:
    """Why a card that draws cannot be published as it is: part of its data is unavailable right now."""

    if output.unavailable is None:
        return None
    return Refusal(
        call.id,
        "unavailable",
        f"Call {call.id} ({call.tool}) is partly unavailable right now, so its card would show the missing part "
        "as unavailable for good; try again later or drop it.",
    )


def prepare_calls(calls: list[Call], prepare: Prepare) -> tuple[list[Rerun], list[Refusal]]:
    """Every call's rerun, its arguments checked as its tool checks them, and a refusal for each call they
    fail: all before any is metered or run."""

    works: list[Rerun] = []
    invalid: list[Refusal] = []
    for call in calls:
        try:
            works.append(prepare(call.tool, call.args))
        except InvalidArguments as error:
            invalid.append(
                Refusal(call.id, "invalid_input", f"Call {call.id} ({call.tool}) has invalid args: {error}")
            )
    return works, invalid


async def run_calls(
    calls: list[Call], works: list[Rerun], cards: CardCalls, *, preview: bool = False
) -> tuple[list[dict[str, Any]], list[Refusal]]:
    """Rerun every call as the caller: the entry a report posts for each call that draws its card (its
    `structuredContent`, card `_meta` and card name), and a refusal for each that does not, in call order.
    A partly unavailable card is refused too, unless this is a `preview`: its entry then carries the refusal
    a publish would meet as `unpublishable`."""

    gate = asyncio.Semaphore(RERUN_CONCURRENCY)

    async def rerun(work: Rerun) -> ToolOutput | APIError:
        async with gate:
            try:
                return await work()
            except APIError as error:
                return error

    done = await asyncio.gather(*(rerun(w) for w in works))
    now = cards.now()
    refusals: list[Refusal] = []
    posted: list[dict[str, Any]] = []
    for call, output in zip(calls, done, strict=True):
        if isinstance(output, APIError):
            failed = f"CourtAI returned an error ({output.status} {output.code}): {output.message}"
            refusals.append(
                Refusal(
                    call.id,
                    "call_failed",
                    f"Call {call.id} ({call.tool}) failed when rerun: {failed}",
                    backend=output,
                )
            )
            continue
        if (refusal := _card_refusal(call, output, cards.card_of)) is not None:
            refusals.append(refusal)
            continue
        unpublishable = _unpublishable(call, output)
        if unpublishable is not None and not preview:
            refusals.append(unpublishable)
            continue
        result = to_result(output, structured=True, now=now, data_age=cards.data_age)
        entry: dict[str, Any] = {
            "id": call.id,
            "tool": call.tool,
            "args": call.args,
            "structured": result.structured_content,
            "card": cards.card_of[call.tool],
        }
        if result.meta:
            entry["meta"] = result.meta
        if unpublishable is not None:
            entry["unpublishable"] = unpublishable
        posted.append(entry)
    return posted, refusals


def report_body(
    report: Report,
    posted: list[dict[str, Any]],
    card_html: Mapping[str, str],
    *,
    show_author: bool,
    listed: bool,
    notes: str | None = None,
) -> dict[str, Any]:
    """The `POST /user/reports` body: the report, each rerun call and the HTML of each distinct card."""

    body = {
        "report": report.model_dump(mode="json", exclude_none=True),
        "calls": posted,
        "cards": {card: card_html[card] for card in dict.fromkeys(e["card"] for e in posted)},
        "show_author": show_author or listed,  # a listed report always shows its author
        "listed": listed,
    }
    if notes is not None:
        body["notes"] = notes  # the user's words, unchanged
    return body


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
    cards: CardCalls,
    charge_day: Callable[[int], LimitDecision],
) -> ToolOutput:
    if problems := request_problems(report, calls):
        return ToolOutput(
            {"error": "report"}, ["publish_report refused: " + "; ".join(problems) + "."], error=True
        )
    works, invalid = prepare_calls(calls, cards.prepare)
    if invalid:
        return _not_published([r.message for r in invalid])

    # Each rerun counts against the caller's daily limit (the publish itself took one per-minute call), all
    # or none: when the day's remainder cannot cover every call, none runs.
    if calls and not (decision := charge_day(len(calls))).allowed:
        return _not_published([day_limit_words(len(calls), decision)])

    posted, refused = await run_calls(calls, works, cards)
    if refused:
        limited = any(r.backend is not None and r.backend.code == "rate_limited" for r in refused)
        return _not_published([r.message for r in refused], limited=limited)

    body = report_body(report, posted, cards.card_html, show_author=show_author, listed=listed, notes=notes)
    try:
        created = await api.create_report(body)
    except APIError as error:
        return _not_published([_backend_refusal(error)], limited=error.code == "rate_limited")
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
