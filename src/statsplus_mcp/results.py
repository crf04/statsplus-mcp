"""Turning a tool's trimmed data into a `CallToolResult`.

Claude reasons from the text, never from a card, so the text states every fact
in the structured data (crf04/statsplus#83). `structuredContent` goes only to a
client that negotiated MCP Apps, and so does a card's card-only `_meta` (`ToolOutput.meta`)
unless the caller asked for it (`meta_requested`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from mcp_types import CallToolResult, TextContent

from statsplus_mcp.provenance import block_of, brief_footer_lines, footer_lines, raw_block
from statsplus_mcp.provenance import data_age as data_age_of
from statsplus_mcp.season_choice import context_of, for_selection

MAX_RESULT_CHARS = 150_000
# Shown as the second line to a client that negotiated MCP Apps, for a tool that renders a card.
CARD_LINE = (
    "The user sees this answer's card with the full breakdown, so this overrides the Reading line: answer in "
    "1-3 sentences with the takeaway and one next step; no tables, bullets or lists of the card's numbers."
)


class Aside(str):
    """A line that frames the answer rather than states it (a team's context before the game, a link):
    `brief` leaves it out of the text (crf04/statsplus#501)."""


@dataclass
class ToolOutput:
    data: dict[str, Any]
    lines: list[str] = field(default_factory=list)
    error: bool = False  # an invalid argument: returned as a tool error, like an invalid date
    # Data a transient backend problem kept out of the answer: "all" when there is none to show (the injury
    # provider did not answer), "part" when it answered without some (get_slate's Matchup for one game,
    # get_on_off's full-season comparison). Not a tool error, but ops.cache never holds onto it, since the next call
    # might not hit the same problem (crf04/statsplus-mcp review O1), and no report publishes it, since a
    # report keeps its cards for good (crf04/statsplus#382).
    unavailable: Literal["part", "all"] | None = None
    # The backend's `provenance` object the answer was read from, exactly as received
    # (provenance.raw_block), or None from an older backend; structuredContent carries it unchanged.
    provenance: dict[str, Any] | None = None
    # The `generation`/`sources` view the as-of footer renders from (provenance.block_of, or
    # provenance.merged for an answer read from several responses). Both are kept on the output, so
    # a cached entry keeps the provenance it was built from.
    as_of: dict[str, Any] | None = None
    # The backend's `season_context` under a season named on the request (crf04/statsplus#330), with
    # CourtAI's default season when it is not the Published Season, or None: the footer labels streams
    # against the selected season and says which season the answer read (`provenance.chosen_words`).
    season_context: dict[str, str] | None = None
    # The `Reading:` line that opens the text (crf04/statsplus#143): set only on an answer, never on an
    # error or a needs_choice. Kept apart from `lines` so the cache stores no per-call text.
    reading: str | None = None
    # The tool renders a card: an MCP Apps client is told so per call (`to_result`), never in the cache.
    card: bool = False
    # The card line for a tool whose card must not cut its answer short (get_spot, get_minutes);
    # None is CARD_LINE.
    card_line: str | None = None
    # A backend `429 rate_limited` refused it, though the tool answered with data (publish_report): the
    # dispatch logs and posts the call as `limit`, as it does a rate limit raised to it.
    limited: bool = False
    # Card-only data (crf04/statsplus#154): sent as the result's `_meta` to an MCP Apps client only, and
    # never in the text or `structuredContent`, so it is exempt from text parity and from the result cap
    # (e.g. `_meta["courtai/record"]`, a Backtest's per-game rows). Kept on the output, so a cached
    # entry keeps it.
    meta: dict[str, Any] | None = None
    # What a tool that composes this answer reads (get_spot, from the board's rows); never sent.
    parts: Any = None
    # The query for a picture of this answer's chart (query_game_logs, one player); never sent.
    picture: list[tuple[str, str]] | None = None
    # The caller asked for `meta` (get_rotation `game_logs`): sent to every client, Apps or not.
    meta_requested: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def to_result(
    output: ToolOutput,
    *,
    structured: bool,
    now: datetime,
    data_age: bool = True,
    brief: bool = False,
    json_card: bool = False,
) -> CallToolResult:
    """The one place every tool's result is built: the text, then the as-of footer rendered from
    the output's own (possibly cached) provenance. `structuredContent` carries the backend's block
    unchanged (`provenance`), the footer's lines (`data_as_of`) and the cards' one-line summary of
    them (`data_age`: oldest date and fresh/stale, crf04/statsplus#155) for the cards. `data_age=False`
    (STATSPLUS_HIDE_DATA_AGE) drops the footer from both, so neither the text nor a card states it.
    `brief` (crf04/statsplus#501) changes the text of an answer only, an output with a Reading line or a card:
    no Reading or card line, no `Aside` line, and the footer in one line. A refusal, a not-found or a
    needs_choice has neither and is left as it is."""

    if output.error:
        return error_result(output.text)
    content, structured_content = _parts(output, structured, now, data_age, brief, json_card)
    size = _chars(content, structured_content)
    if size > MAX_RESULT_CHARS:  # pragma: no cover - guarded by trimming; a safety net only
        raise ValueError(f"tool result is {size} chars, over the {MAX_RESULT_CHARS} limit")
    return CallToolResult(
        content=content,
        structured_content=structured_content,
        meta=output.meta if output.meta and (structured or output.meta_requested) else None,
    )


def answer_size(output: ToolOutput) -> int:
    """The answer's own characters: the text and the structured content as JSON."""

    return len(output.text) + len(json.dumps(output.data))


def result_chars(output: ToolOutput, *, structured: bool, now: datetime) -> int:
    """The size `to_result` holds under MAX_RESULT_CHARS for the same arguments: every text block, plus the
    structured content as JSON (escaped, so 'é' counts six characters)."""

    return _chars(*_parts(output, structured, now, True, False, False))


def _parts(
    output: ToolOutput, structured: bool, now: datetime, data_age: bool, brief: bool, json_card: bool
) -> tuple[list[TextContent], dict[str, Any] | None]:
    footer = footer_lines(output.as_of, now, output.season_context) if data_age else []
    if brief and (output.reading or output.card):
        lines = [line for line in output.lines if not isinstance(line, Aside)]
        told = brief_footer_lines(output.as_of, now, output.season_context) if data_age else []
        text = "\n".join([*lines, *told])
    else:
        opening = [output.reading] if output.reading else []
        if opening and output.card and structured and not json_card:
            opening.append(output.card_line or CARD_LINE)
        text = "\n".join([*opening, *output.lines, *footer])
    data = output.data
    if output.provenance is not None:
        data = {**data, "provenance": output.provenance}
    if output.as_of is not None and data_age:
        data = {**data, "data_as_of": footer}
        if (age := data_age_of(output.as_of, now, output.season_context)) is not None:
            data = {**data, "data_age": age}
    content = [TextContent(type="text", text=text)]
    # Google Connected Apps expects JSON in TextContent. Replace the structured
    # payload only for a negotiated card. Keep private card-only rows in _meta.
    encoded = structured and output.card and json_card
    if encoded:
        content.append(
            TextContent(type="text", text=json.dumps({"courtai/card": data}, separators=(",", ":")))
        )
    return content, data if structured and not encoded else None


def _chars(content: list[TextContent], structured_content: dict[str, Any] | None) -> int:
    return sum(len(block.text) for block in content) + (
        len(json.dumps(structured_content)) if structured_content is not None else 0
    )


def error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def read_from(
    body: dict[str, Any] | None, output: ToolOutput, default_season: str | None = None
) -> ToolOutput:
    """The answer, carrying the provenance of the one /api response it was read from. `default_season`
    is CourtAI's default season for the read when it is not the Published Season (crf04/statsplus#348)."""

    output.provenance = raw_block(body)
    output.as_of = block_of(body)
    output.season_context = context_of(body, default_season)
    # A tool that states its own season choice (game logs) sets it first; every other answer states
    # the generic one in its text, never only in the footer.
    if "season_choice" not in output.data and (choice := for_selection(body, default_season)) is not None:
        output.data["season_choice"] = choice
        output.lines[1:1] = choice["words"]
    return output


def limit_lines(limits: list[str]) -> list[str]:
    return [f"Limit: {limit}" for limit in limits]
