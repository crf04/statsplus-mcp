"""An /api stand-in: an httpx transport that serves tests/fixtures and records every request."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from copy import deepcopy
from datetime import date
from difflib import get_close_matches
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


def backend_resolve(player_name: str, catalog: list[str]) -> str | None:
    """The backend's name resolution (crf04/statsplus-backend `GameService._resolve_from_catalog`)."""

    target = player_name.strip().casefold()
    exact = [name for name in catalog if name.strip().casefold() == target]
    if exact:
        return exact[0]
    closest = get_close_matches(player_name, list(dict.fromkeys(catalog)), n=1, cutoff=0.8)
    return closest[0] if closest else None


Handler = Callable[[httpx.Request], httpx.Response | None]


class FixtureTransport(httpx.AsyncBaseTransport):
    """Routes /api paths to fixture files. `overrides` maps a path (or path?game_id=...) to a handler."""

    def __init__(self, overrides: dict[str, Handler] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.overrides = overrides or {}
        self.matchups: dict[str, Any] = {}
        self.resolved: list[str | None] = []  # whom each /games/game_logs request resolved to

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # A real yield point: without it, concurrent tool calls made via asyncio.gather never
        # actually interleave (each coroutine runs to completion before the next starts), so a
        # backend-call counter that leaked between concurrent calls (e.g. a process global instead
        # of a per-task contextvar) would still pass every existing assertion by accident.
        await asyncio.sleep(0)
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
            # Like the backend, resolve `player_name` itself, silently: an exact
            # (case-insensitive) catalog name, else the closest catalog name at
            # difflib cutoff 0.8, else 404 resource_not_found. The body is the same
            # for anyone; `resolved` records whom it picked.
            resolved = backend_resolve(request.url.params.get("player_name", ""), load("players.json"))
            self.resolved.append(resolved)
            if resolved is None:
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
        if path == "/matchups/unscheduled":
            return _unscheduled(request)
        if path == "/players":
            return httpx.Response(200, json=load("players.json"))
        if path == "/user/targets/resolve":
            return httpx.Response(200, json=load("targets-resolve-2026-04-10.json"))
        if path == "/user/targets/preview" and request.method == "POST":
            return httpx.Response(200, json=load("targets-preview-okc.json"))
        if path == "/teams/OKC/season-minutes":
            return httpx.Response(200, json=load("teams-season-minutes-okc.json"))
        return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": "unknown"}})

    def unscheduled_params(self) -> list[dict[str, str]]:
        """The query of every /matchups/unscheduled request, in order."""

        return [dict(r.url.params) for r in self.requests if r.url.path == "/api/matchups/unscheduled"]

    def preview_bodies(self) -> list[dict[str, Any]]:
        """The JSON body of every POST /user/targets/preview request, in order."""

        return [json.loads(r.content) for r in self.requests if r.url.path == "/api/user/targets/preview"]

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def game_log_params(self) -> list[list[tuple[str, str]]]:
        """The query of every /games/game_logs request, in order."""

        return [
            list(r.url.params.multi_items()) for r in self.requests if r.url.path == "/api/games/game_logs"
        ]


def _not_found(message: str, reason: str | None = None) -> httpx.Response:
    error: dict[str, Any] = {"code": "resource_not_found", "message": message}
    if reason:
        error["details"] = {"reason": reason}
    return httpx.Response(404, json={"error": error})


def _unscheduled(request: httpx.Request) -> httpx.Response:
    """`GET /api/matchups/unscheduled`: exactly one of `player_name` or `team`, plus `opponent`
    (and an optional `player_team` narrowing `player_name`).

    The fixtures hold Cade Cunningham (DET) and the Pistons, each against Charlotte. A
    `player_name` is matched to the current-season catalog exactly (case-insensitive), as
    the backend matches `/players/profile`; any other player or opponent is not found.
    """

    params = request.url.params
    subjects = [k for k in ("player_id", "player_name", "team") if k in params]
    if len(subjects) != 1 or not params.get("opponent"):
        message = "Pass exactly one of player_id, player_name or team, plus opponent."
        return httpx.Response(400, json={"error": {"code": "invalid_input", "message": message}})
    if params["opponent"] != "CHA":
        return _not_found("No Unscheduled Matchup fixture for that opponent.", "team_not_found")
    if params.get("team") == "DET":
        return httpx.Response(200, json=load("matchup-unscheduled-det-cha.json"))
    if params.get("player_team", "DET") != "DET":
        return _not_found("The requested player was not found.", "player_not_found")
    if params.get("player_name", "").casefold() == "cade cunningham":
        return httpx.Response(200, json=load("matchup-unscheduled-cade-cunningham-cha.json"))
    return _not_found("The requested player has no current-season Player Diet.", "no_player_diet")


def make_api(
    transport: FixtureTransport | None = None, *, send_date_to: bool = False, sheet_filters: bool = False
) -> StatsPlusAPI:
    return StatsPlusAPI(
        Settings(base_url="https://statsplus.test", send_date_to=send_date_to, sheet_filters=sheet_filters),
        StaticTokens(),
        transport=transport or FixtureTransport(),
    )
