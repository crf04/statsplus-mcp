"""Turning a tool's trimmed data into a `CallToolResult`.

Claude reasons from the text, never from a card, so the text states every fact
in the structured data (crf04/statsplus#83). `structuredContent` goes only to a
client that negotiated MCP Apps.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from mcp_types import CallToolResult, TextContent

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

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def to_result(output: ToolOutput, *, structured: bool) -> CallToolResult:
    if output.error:
        return error_result(output.text)
    text = output.text
    size = len(text) + (len(json.dumps(output.data)) if structured else 0)
    if size > MAX_RESULT_CHARS:  # pragma: no cover - guarded by trimming; a safety net only
        raise ValueError(f"tool result is {size} chars, over the {MAX_RESULT_CHARS} limit")
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=output.data if structured else None,
    )


def error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def limit_lines(limits: list[str]) -> list[str]:
    return [f"Limit: {limit}" for limit in limits]
