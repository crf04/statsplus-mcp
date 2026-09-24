"""An /api stand-in: an httpx transport that serves tests/fixtures and records every request."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from statsplus_mcp.api import Settings, StatsPlusAPI

FIXTURES = Path(__file__).parent / "fixtures"
TODAY = date(2026, 9, 24)


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


class StaticTokens:
    def __init__(self) -> None:
        self.invalidated = 0

    async def token(self) -> str:
        return "test-id-token"

    def invalidate(self, token: str) -> None:
        self.invalidated += 1


Handler = Callable[[httpx.Request], httpx.Response | None]


class FixtureTransport(httpx.AsyncBaseTransport):
    """Routes /api paths to fixture files. `overrides` maps a path (or path?game_id=...) to a handler."""

    def __init__(self, overrides: dict[str, Handler] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.overrides = overrides or {}
        self.matchups: dict[str, Any] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["Authorization"] == "Bearer test-id-token"
        path = request.url.path.removeprefix("/api")
        key = f"{path}?game_id={request.url.params.get('game_id')}" if path == "/games/matchup" else path
        for candidate in (key, path):
            if candidate in self.overrides:
                response = self.overrides[candidate](request)
                if response is not None:
                    return response
        if path == "/games/slate":
            return httpx.Response(200, json=load("slate-2026-04-10.json"))
        if path == "/games/matchup":
            game_id = request.url.params["game_id"]
            if game_id in self.matchups:
                return httpx.Response(200, json=deepcopy(self.matchups[game_id]))
            file = FIXTURES / f"matchup-{game_id}.json"
            if not file.exists():
                return httpx.Response(
                    404, json={"error": {"code": "resource_not_found", "message": "No game."}}
                )
            return httpx.Response(200, json=load(file.name))
        if path == "/games/game_logs":
            # Like the backend, resolve `player_name` itself: a full name it knows gets
            # logs (the same body for anyone), anything else is 404 resource_not_found.
            known = {name.casefold() for name in load("players.json")}
            if request.url.params.get("player_name", "").casefold() not in known:
                return httpx.Response(
                    404,
                    json={
                        "error": {
                            "code": "resource_not_found",
                            "message": "The requested player was not found.",
                        }
                    },
                )
            return httpx.Response(200, json=load("game-logs-cade-cunningham.json"))
        if path == "/players":
            return httpx.Response(200, json=load("players.json"))
        if path == "/user/targets/resolve":
            return httpx.Response(200, json=load("targets-resolve-2026-04-10.json"))
        return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": "unknown"}})

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def game_log_params(self) -> list[list[tuple[str, str]]]:
        """The query of every /games/game_logs request, in order."""

        return [
            list(r.url.params.multi_items()) for r in self.requests if r.url.path == "/api/games/game_logs"
        ]


def make_api(
    transport: FixtureTransport | None = None, *, send_date_to: bool = False, sheet_filters: bool = False
) -> StatsPlusAPI:
    return StatsPlusAPI(
        Settings(base_url="https://statsplus.test", send_date_to=send_date_to, sheet_filters=sheet_filters),
        StaticTokens(),
        transport=transport or FixtureTransport(),
    )
