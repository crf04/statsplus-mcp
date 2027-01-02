"""One player's Kalshi ladder for get_spot (crf04/statsplus#680): every line Kalshi posts for him in one market.

The backend adds `kalshi_ladder` to the board when asked with `ladder=true`. `LadderRead` stands in for the board
read get_spot already makes, so the ladder comes with the lines it sits beside and costs no read of its own, and
get_board never asks for it. A price is a posted fact, as in `line_prices`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from statsplus_mcp.api import APIError, Params
from statsplus_mcp.resolve import normalize
from statsplus_mcp.tools.board import Read
from statsplus_mcp.tools.line_prices import _number, _price, _sides, line_text, read_ago

NO_PRICE = "No price on a side: Kalshi has no offer there, or its two offers are too far apart to quote."


class LadderRead:
    """A board read that also asks for the Kalshi ladder and keeps it. A backend that does not take `ladder` yet
    answers the board as before, and the ladder stays None."""

    def __init__(self, read: Read, now: datetime) -> None:
        self._read, self._now = read, now
        self._ladder: dict[str, Any] | None = None

    async def __call__(self, params: Params) -> dict[str, Any]:
        if not any(key == "market" for key, _ in params):
            return await self._read(params)
        try:
            body = await self._read([*params, ("ladder", "true")])
        except APIError as error:
            if error.status == 400 and "ladder" in (error.details.get("parameters") or []):
                return await self._read(params)
            raise
        self._ladder = body.get("kalshi_ladder")
        return body

    def of(self, name: str, team: str | None, market: str) -> tuple[dict[str, Any], list[str]]:
        """His ladder's structured entry and its lines."""

        if self._ladder is None:
            why = "CourtAI does not serve it yet"
            return {"unavailable": why}, [f"Kalshi ladder unavailable: {why}."]
        age = read_ago(self._ladder["retrieved_at"], self._now)
        if age is None:
            why = "CourtAI has no Kalshi read from the last hour"
            return {"unavailable": why}, [f"Kalshi ladder unavailable: {why}."]
        found = next(
            (
                p["rungs"]
                for p in self._ladder["players"]
                if p["team"] == team and normalize(p["name"]) == normalize(name)
            ),
            [],
        )
        rungs = [
            {
                "line": line,
                "over": _price(rung["over"]),
                "under": _price(rung["under"]),
                "main": rung["main"] is True,
            }
            for rung in found
            if (line := _number(rung["line"])) is not None
        ]
        entry = {"read_ago": age, "rungs": rungs}
        if not rungs:
            return entry, [
                f"Kalshi ladder, {market}: Kalshi, read {age} ago, has no open line for him. A game that has started "
                "has none."
            ]
        return entry, [
            f"Kalshi ladder, {market}: every open line Kalshi posts for him, read {age} ago.",
            *(
                f"- {line_text(r['line'])}: {_sides(r['over'], r['under'], ['main line'] if r['main'] else [])}"
                for r in rungs
            ),
            *([NO_PRICE] if any(r["over"] is None or r["under"] is None for r in rungs) else []),
        ]
