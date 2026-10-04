"""Turning a tool's trimmed data into a `CallToolResult`.

Claude reasons from the text, never from a card, so the text states every fact
in the structured data (crf04/statsplus#83). `structuredContent` goes only to a
client that negotiated MCP Apps.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from mcp_types import CallToolResult, TextContent

from statsplus_mcp.provenance import footer_lines

MAX_RESULT_CHARS = 150_000


@dataclass
class ToolOutput:
    data: dict[str, Any]
    lines: list[str] = field(default_factory=list)
    error: bool = False  # an invalid argument: returned as a tool error, like an invalid date
    # A result that answered anyway despite a transient backend problem (e.g. get_slate's per-game
    # Matchup fetch failing for one game): not a tool error, but ops.cache must never hold onto it,
    # since the next call might not hit the same problem (crf04/statsplus-mcp review O1).
    degraded: bool = False
    # The backend's `provenance` block the answer was read from (provenance.block_of), or None from
    # an older backend. Kept on the output, so a cached entry keeps the provenance it was built from.
    provenance: dict[str, Any] | None = None

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def to_result(output: ToolOutput, *, structured: bool, now: datetime) -> CallToolResult:
    """The one place every tool's result is built: the text, then the as-of footer rendered from
    the output's own (possibly cached) provenance. `structuredContent` carries that block unchanged
    and the footer's lines (`data_as_of`) for the cards."""

    if output.error:
        return error_result(output.text)
    footer = footer_lines(output.provenance, now)
    text = "\n".join([*output.lines, *footer])
    data = output.data
    if output.provenance is not None:
        data = {**data, "provenance": output.provenance, "data_as_of": footer}
    size = len(text) + (len(json.dumps(data)) if structured else 0)
    if size > MAX_RESULT_CHARS:  # pragma: no cover - guarded by trimming; a safety net only
        raise ValueError(f"tool result is {size} chars, over the {MAX_RESULT_CHARS} limit")
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=data if structured else None,
    )


def error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def limit_lines(limits: list[str]) -> list[str]:
    return [f"Limit: {limit}" for limit in limits]
