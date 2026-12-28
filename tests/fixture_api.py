"""An /api stand-in: an httpx transport that serves tests/fixtures and records every request."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, date, datetime
from difflib import get_close_matches
from pathlib import Path
from typing import Any

import httpx

from statsplus_mcp.api import Settings, StatsPlusAPI

FIXTURES = Path(__file__).parent / "fixtures"
TODAY = date(2026, 9, 24)
# "Now" for the as-of footer's retrieval ages: noon US Eastern on TODAY.
NOW = datetime(2026, 9, 24, 16, 0, tzinfo=UTC)
# The route each provenance fixture's blocks belong to (tests/fixtures/provenance-*.json).
PROVENANCE_ROUTES = {
    "/games/slate": "slate",
    "/games/matchup": "matchup",
    "/matchups/unscheduled": "unscheduled",
    "/games/game_logs": "game_logs",
    "/user/targets/resolve": "targets",
    # The preview composes today's Matchups the way Resolve does, so it is served the same block.
    "/user/targets/preview": "targets",
}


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


# Players who never shared a game with the fixture player (Cade Cunningham): a `players_on[]` name
# resolving to one of them leaves no games.
NEVER_TEAMMATES = {"Jayson Tatum"}


def _unknown_teammate(request: httpx.Request, catalog: list[str]) -> bool:
    """Whether `GameService` fails to resolve a teammate name, as it does an unknown player.

    `get_common_games` resolves `players_on[]` names in order and stops once the intersection is
    empty, so a name after a `NEVER_TEAMMATES` player is never resolved; `get_games_to_exclude`
    resolves every `players_off[]` name.
    """

    for name in request.url.params.get_list("players_on[]"):
        resolved = backend_resolve(name, catalog)
        if resolved is None:
            return True
        if resolved in NEVER_TEAMMATES:
            break
    return any(backend_resolve(n, catalog) is None for n in request.url.params.get_list("players_off[]"))


def _no_games_left(request: httpx.Request, catalog: list[str]) -> bool:
    return any(
        backend_resolve(n, catalog) in NEVER_TEAMMATES for n in request.url.params.get_list("players_on[]")
    )


# The backend's 201 for `POST /api/user/reports` (crf04/statsplus#342).
CREATED_REPORT = {
    "success": True,
    "report": {
        "id": "k3x9q2mtzr",
        "url": "https://courtai.app/reports/k3x9q2mtzr",
        "created_at": "2026-09-24T16:00:00Z",
    },
}

# The watchlist and changes routes (crf04/statsplus#558): one fixture per method and path, whatever the body.
WATCHLIST_FIXTURES = {
    "/user/watchlist": {"GET": "watchlist.json", "POST": "watchlist-add.json"},
    "/user/watchlist/remove": {"POST": "watchlist-remove.json"},
    "/user/changes": {"POST": "changes-2026-12-17.json"},
}

Handler = Callable[[httpx.Request], httpx.Response | None]


class FixtureTransport(httpx.AsyncBaseTransport):
    """Routes /api paths to fixture files. `overrides` maps a path (or path?game_id=...) to a handler.

    `provenance` names a `tests/fixtures/provenance-<name>.json` scenario: every 200 response from a
    route that scenario covers gains that route's block under `provenance` (merged into the object
    an older Matchup fixture already carries, as the backend adds `generation`/`sources` beside its
    stream-keyed entries). None, the default, serves the fixtures as an older backend did: no block.
    It may be changed between calls.
    """

    def __init__(self, overrides: dict[str, Handler] | None = None, *, provenance: str | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.overrides = overrides or {}
        self.provenance = provenance
        self.matchups: dict[str, Any] = {}
        # The usage events every tool call posts in the background (tests/test_usage_events.py). Kept apart
        # from `requests`, which stays the work a tool did, so its assertions do not race the posts.
        self.usage_requests: list[httpx.Request] = []
        self.resolved: list[str | None] = []  # whom each /games/game_logs request resolved to

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/usage/mcp-tool-calls":
            assert request.headers["X-CourtAI-Client"] == "mcp"
            self.usage_requests.append(request)
            return httpx.Response(204)
        response = await self._handle(request)
        route = PROVENANCE_ROUTES.get(request.url.path.removeprefix("/api"))
        if self.provenance is None or route is None or response.status_code != 200:
            return response
        block = load(f"provenance-{self.provenance}.json").get(route)
        if block is None:
            return response
        body = json.loads(response.content)
        body["provenance"] = {**(body.get("provenance") or {}), **block}
        return httpx.Response(200, json=body)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        # A real yield point: without it, concurrent tool calls made via asyncio.gather never
        # actually interleave (each coroutine runs to completion before the next starts), so a
        # backend-call counter that leaked between concurrent calls (e.g. a process global instead
        # of a per-task contextvar) would still pass every existing assertion by accident.
        await asyncio.sleep(0)
        self.requests.append(request)
        # `token-<uid>` is a per-caller token (tests/test_ops_access.py), a signed JWT a browser's own
        # Firebase ID token (tests/remote/test_web_cards.py), and `id-token-for-` an OAuth grant's
        # (tests/remote/test_waitlist_races.py); every other test uses one.
        path = request.url.path.removeprefix("/api")
        if path == "/games/game_logs/preview.png":
            assert "Authorization" not in request.headers  # an anonymous route
            return self.overrides[path](request)
        authorization = request.headers["Authorization"]
        assert (
            authorization == "Bearer test-id-token"
            or authorization.startswith("Bearer token-")
            or authorization.startswith("Bearer eyJ")
            or authorization.startswith("Bearer id-token-for-")
        )
        key = f"{path}?game_id={request.url.params.get('game_id')}" if path == "/games/matchup" else path
        for candidate in (key, path):
            if candidate in self.overrides:
                response = self.overrides[candidate](request)
                if response is not None:
                    return response
        if path == "/games/slate":
            # 2026-03-30 is DET @ OKC in overtime; any other date is the 2026-04-10 Slate.
            day = "2026-03-30" if request.url.params.get("date") == "2026-03-30" else "2026-04-10"
            return httpx.Response(200, json=load(f"slate-{day}.json"))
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
        if path == "/games/board" and request.url.params.get("links") and "team" not in request.url.params:
            return httpx.Response(200, json=load("board-2026-12-27-pts-links.json"))
        if path == "/games/game_logs":
            # Like the backend, resolve `player_name` itself, silently: an exact
            # (case-insensitive) catalog name, else the closest catalog name at
            # difflib cutoff 0.8, else 404 resource_not_found. The body is the same
            # for anyone; `resolved` records whom it picked.
            catalog = load("players.json")
            resolved = backend_resolve(request.url.params.get("player_name", ""), catalog)
            self.resolved.append(resolved)
            if resolved is None or _unknown_teammate(request, catalog):
                return httpx.Response(
                    404,
                    json={
                        "error": {
                            "code": "resource_not_found",
                            "message": "The requested player was not found.",
                        }
                    },
                )
            body = load("game-logs-cade-cunningham.json")
            if _no_games_left(request, catalog):
                body = {**body, "game_logs": [], "averages": []}
            return httpx.Response(200, json=body)
        if path == "/matchups/unscheduled":
            return _unscheduled(request)
        if path == "/games/rotation":
            return _rotation(request)
        if path == "/players":
            return httpx.Response(200, json=load("players.json"))
        if path == "/games/seasons":
            return httpx.Response(200, json=load("seasons.json"))
        if path == "/players/season_stats":
            return _season_stats(request)
        if path == "/user/targets/resolve":
            return httpx.Response(200, json=load("targets-resolve-2026-04-10.json"))
        if path == "/user/targets" and request.method == "GET":
            return httpx.Response(200, json=load("targets-list.json"))
        if (one := re.fullmatch(r"/user/targets/(\d+)", path)) is not None:
            return _edit_target(request, int(one.group(1)))
        if path == "/user/targets/backtests":
            return httpx.Response(200, json=target_backtests())
        if (backtest := re.fullmatch(r"/user/targets/(\d+)/backtest", path)) is not None:
            file = FIXTURES / f"targets-backtest-{backtest.group(1)}.json"
            if not file.exists():
                return _not_found("The requested target was not found.")
            return httpx.Response(200, json=load(file.name))
        if path == "/user/targets/preview" and request.method == "POST":
            return httpx.Response(200, json=load("targets-preview-okc.json"))
        if path == "/teams/OKC/season-minutes":
            return httpx.Response(200, json=load("teams-season-minutes-okc.json"))
        if path == "/teams/DEN/season-minutes":
            # Like the backend's roster read, only the two Backtest seasons; the default is 2025-26.
            season = request.url.params.get("season", "2025-26")
            if season not in ("2025-26", "2026-27"):
                message = "season must be 2025-26 or 2026-27."
                return httpx.Response(400, json={"error": {"code": "invalid_input", "message": message}})
            return httpx.Response(200, json={**load("teams-season-minutes-den.json"), "season": season})
        if path == "/user/profile":
            return httpx.Response(200, json={"success": True, "user": {}})
        if path == "/teams/defense-ranks":
            return _defense_ranks(request)
        if path == "/teams/position-defense":
            return _position_defense(request)
        if path == "/injuries":
            return _injuries(request)
        if path == "/on_off":
            return _on_off(request)
        if path == "/injury_scenarios":
            return _injury_scenarios(request)
        if path == "/teams/CHA/season-minutes":
            return httpx.Response(200, json=load("teams-season-minutes-cha.json"))
        if path == "/user/reports" and request.method == "POST":
            return httpx.Response(201, json=CREATED_REPORT)
        if path == "/minutes/slates":
            return httpx.Response(200, json=load("minutes-slates.json"))
        if (minutes := re.fullmatch(r"/minutes/slates/(\d{4}-\d{2}-\d{2})", path)) is not None:
            # Only the dates with a fixture document; any other is the contract's 404 (C).
            file = FIXTURES / f"minutes-slate-{minutes.group(1)}.json"
            if not file.exists():
                return httpx.Response(
                    404, json={"error": {"code": "not_found", "message": "No minutes slate for that date."}}
                )
            return httpx.Response(200, json=load(file.name))
        if path in WATCHLIST_FIXTURES:
            return httpx.Response(200, json=load(WATCHLIST_FIXTURES[path][request.method]))
        return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": "unknown"}})

    def rotation_params(self) -> list[dict[str, str]]:
        """The query of every /games/rotation request, in order."""

        return [dict(r.url.params) for r in self.requests if r.url.path == "/api/games/rotation"]

    def unscheduled_params(self) -> list[dict[str, str]]:
        """The query of every /matchups/unscheduled request, in order."""

        return [dict(r.url.params) for r in self.requests if r.url.path == "/api/matchups/unscheduled"]

    def preview_bodies(self) -> list[dict[str, Any]]:
        """The JSON body of every POST /user/targets/preview request, in order."""

        return [json.loads(r.content) for r in self.requests if r.url.path == "/api/user/targets/preview"]

    def on_off_params(self) -> list[list[tuple[str, str]]]:
        """The query of every /on_off request, in order."""

        return [list(r.url.params.multi_items()) for r in self.requests if r.url.path == "/api/on_off"]

    def season_stats_params(self) -> list[dict[str, str]]:
        """The query of every /players/season_stats request, in order."""

        return [dict(r.url.params) for r in self.requests if r.url.path == "/api/players/season_stats"]

    def injuries_params(self) -> list[dict[str, str]]:
        """The query of every /injuries request, in order."""

        return [dict(r.url.params) for r in self.requests if r.url.path == "/api/injuries"]

    def injury_scenarios_params(self) -> list[dict[str, str]]:
        """The query of every /injury_scenarios request, in order."""

        return [dict(r.url.params) for r in self.requests if r.url.path == "/api/injury_scenarios"]

    def bodies(self, path: str) -> list[dict[str, Any]]:
        """The JSON body of every POST to `path` (an /api path such as /user/changes), in order."""

        return [
            json.loads(r.content) for r in self.requests if r.url.path == f"/api{path}" and r.method == "POST"
        ]

    def report_bodies(self) -> list[dict[str, Any]]:
        """The JSON body of every POST /user/reports request, in order."""

        return [json.loads(r.content) for r in self.requests if r.url.path == "/api/user/reports"]

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def game_log_params(self) -> list[list[tuple[str, str]]]:
        """The query of every /games/game_logs request, in order."""

        return [
            list(r.url.params.multi_items()) for r in self.requests if r.url.path == "/api/games/game_logs"
        ]


# game-logs-cade-cunningham.json, newest first, with the closing line each test fixture gives that game.
# The season average (the fallback line) is 25.8.
#
#   date        PTS  closing line        counted against  over?
#   2026-04-12   33  DraftKings 30.5     30.5             yes
#   2026-03-27   28  DraftKings 28       28               no (exactly on the line)
#   2026-03-18   31  none                25.8             yes
#   2026-03-06   24  DraftKings 26.5     26.5             no
#   2026-02-22   36  FanDuel 33.5        33.5             yes
#   2026-02-09   27  none                25.8             yes
#   2026-01-28   22  DraftKings 22.5     22.5             no
#   2026-01-15   30  DraftKings 31.5     31.5             no
#   2025-12-30   32  DraftKings 28.5     28.5             yes
#   2025-12-12   29  none                25.8             yes
#   2025-11-21   31  DraftKings 32.5     32.5             no
#
# Over: 6 of 11. Newest 5: 3 of 5, oldest 5: 2 of 5; newest 10: 6 of 10, oldest 10: 5 of 10. Against the
# season average alone it is 9 of 11.
# The backend's `posted_line` (crf04/statsplus#238): PTS 27.5 from PrizePicks, REB 5.5 from DraftKings.
POSTED_LINE = {
    "game_id": "0022600012",
    "game_date": "2026-09-24",
    "matchup": "DET vs CHA",
    "lines": {
        "PTS": {"value": 27.5, "provider": "prizepicks"},
        "REB": {"value": 5.5, "provider": "draftkings"},
    },
}
# The same `posted_line` from a backend that sends every provider's line and price and the sportsbooks'
# lines (crf04/statsplus#265): PTS at PrizePicks (no per-pick price), Underdog and Dabble (the even -122),
# and three books (two at 27.5 with best flags, one alone at 28.5); REB at PrizePicks only; 3PM at 2.5 priced
# by Underdog; PRA at 38.5 where Underdog prices only the Over. Underdog's PTS pair is asymmetric on purpose.
POSTED_LINE_PRICED = {
    **POSTED_LINE,
    "lines": {
        "PTS": {"value": 27.5, "provider": "prizepicks"},
        "REB": {"value": 5.5, "provider": "prizepicks"},
        "3PM": {"value": 2.5, "provider": "prizepicks"},
        "PRA": {"value": 38.5, "provider": "prizepicks"},
    },
    "provider_lines": {
        "prizepicks": {"PTS": 27.5, "REB": 5.5, "3PM": 2.5, "PRA": 38.5},
        "underdog": {"PTS": 27.5, "3PM": 2.5, "PRA": 38.5},
        "dabble": {"PTS": 27.5},
    },
    "line_prices": {
        "underdog": {
            "PTS": {"over": -118, "under": -104},
            "3PM": {"over": -108, "under": -112},
            "PRA": {"over": -125, "under": None},
        },
        "dabble": {"PTS": {"over": -122, "under": -122}},
    },
    "book_lines": {
        "PTS": {
            "as_of": "2026-09-24T21:04:11Z",
            "closing": False,
            "books": [
                {
                    "book": "draftkings",
                    "line": 27.5,
                    "over": -115,
                    "under": 105,
                    "updated_at": "2026-09-24T21:02:40Z",
                    "best_over": False,
                    "best_under": True,
                },
                {
                    "book": "fanduel",
                    "line": 27.5,
                    "over": -110,
                    "under": -110,
                    "updated_at": "2026-09-24T21:03:02Z",
                    "best_over": True,
                    "best_under": False,
                },
                {
                    "book": "betmgm",
                    "line": 28.5,
                    "over": -125,
                    "under": 100,
                    "updated_at": "2026-09-24T21:04:11Z",
                    "best_over": False,
                    "best_under": False,
                },
            ],
        }
    },
}
MIXED_CLOSING_LINES = {
    "2026-04-12": (30.5, "draftkings"),
    "2026-03-27": (28.0, "draftkings"),
    "2026-03-18": None,
    "2026-03-06": (26.5, "draftkings"),
    "2026-02-22": (33.5, "fanduel"),
    "2026-02-09": None,
    "2026-01-28": (22.5, "draftkings"),
    "2026-01-15": (31.5, "draftkings"),
    "2025-12-30": (28.5, "draftkings"),
    "2025-12-12": None,
    "2025-11-21": (32.5, "draftkings"),
}


# A `posted_line` whose sources disagree (crf04/statsplus#274): five providers and two books post PTS 29.5,
# BetRivers alone 30.5, so the backend's majority line is 29.5 and its first source is Dabble.
POSTED_LINE_SPLIT = {
    "game_id": "0022600012",
    "game_date": "2026-09-24",
    "matchup": "DET vs CHA",
    "lines": {"PTS": {"value": 29.5, "provider": "dabble"}},
    "provider_lines": {key: {"PTS": 29.5} for key in ("dabble", "underdog", "kalshi", "polymarket", "novig")},
    "line_prices": {
        "dabble": {"PTS": {"over": -122, "under": -122}},
        "underdog": {"PTS": {"over": -118, "under": -104}},
        "kalshi": {"PTS": {"over": -127, "under": 108}},
        "polymarket": {"PTS": {"over": -120, "under": 102}},
        "novig": {"PTS": {"over": -115, "under": -105}},
    },
    "book_lines": {
        "PTS": {
            "as_of": "2026-09-24T21:04:11Z",
            "closing": False,
            "books": [
                {"book": "draftkings", "line": 29.5, "over": -115, "under": -105},
                {"book": "fanduel", "line": 29.5, "over": -112, "under": -108},
                {"book": "betrivers", "line": 30.5, "over": 102, "under": -128},
            ],
        }
    },
}


# Rebounds closing lines by market (crf04/statsplus#429), sent in `closing_lines`. His season REB average is 6.2.
#
#   date        REB  closing REB line  default path (fallback 6.2)  closing: true
#   2026-04-12    5  DraftKings 5.5    under                        under
#   2026-03-27    7  DraftKings 6.5    over                         over
#   2026-03-18    4  none              under 6.2                    not counted
#   2026-03-06    6  FanDuel 6         not over (exactly on it)     not over
#   2026-02-22    8  DraftKings 6.5    over                         over
#   2026-02-09    6  none              under 6.2                    not counted
#   2026-01-28    5  DraftKings 5.5    under                        under
#   2026-01-15    7  DraftKings 6.5    over                         over
#   2025-12-30    6  DraftKings 5.5    over                         over
#   2025-12-12    5  none              under 6.2                    not counted
#   2025-11-21    6  DraftKings 6.5    under                        under
#
# Default path: 4 of 11, newest 5 2 of 5, newest 10 4 of 10. `closing: true`: 4 of the 8 games with a close,
# its newest 5 (back to 2026-01-28) 2 of 5, newest 10 (all 8) 4 of 8.
REB_CLOSING_LINES = {
    "2026-04-12": (5.5, "draftkings"),
    "2026-03-27": (6.5, "draftkings"),
    "2026-03-06": (6.0, "fanduel"),
    "2026-02-22": (6.5, "draftkings"),
    "2026-01-28": (5.5, "draftkings"),
    "2026-01-15": (6.5, "draftkings"),
    "2025-12-30": (5.5, "draftkings"),
    "2025-11-21": (6.5, "draftkings"),
}


def game_logs_with_closing(
    closing: dict[str, tuple[float, str] | None] | None = None,
    *,
    closing_lines: dict[str, dict[str, tuple[float, str]]] | None = None,
    every_row=None,
    drop_key: bool = False,
    games: int | None = None,
    season_average: bool = True,
    season_pts: float | None = None,
    posted_line: dict | None = None,
    null_posted_line: bool = False,
) -> FixtureTransport:
    """The Cade Cunningham logs where each game's `closing_line` is `closing[date]` (None: null), or
    `every_row` on all of them; `drop_key` removes the key as a backend before #216 did. With `closing_lines`
    each row also carries `closing_lines`, `{market: {value, book}}` from `closing_lines[date]` (else `{}`)."""

    body = load("game-logs-cade-cunningham.json")
    rows = []
    for row in body["game_logs"][:games]:
        row = {k: v for k, v in row.items() if k != "closing_line"}
        if not drop_key:
            if every_row is not None:
                row["closing_line"] = every_row
            else:
                found = (closing or {}).get(row["GAME_DATE"])
                row["closing_line"] = None if found is None else {"value": found[0], "book": found[1]}
        if closing_lines is not None:
            by_market = closing_lines.get(row["GAME_DATE"], {})
            row["closing_lines"] = {m: {"value": v, "book": b} for m, (v, b) in by_market.items()}
        rows.append(row)
    body = {**body, "game_logs": rows}
    if posted_line is not None:
        body["posted_line"] = posted_line
    elif null_posted_line:
        body["posted_line"] = None
    if games == 0:
        body["averages"] = []
    if season_pts is not None:
        body["season_averages"] = [{**body["season_averages"][0], "PTS": season_pts}]
    if not season_average:
        body = {**body, "season_averages": [], "season_game_count": 0}
    return FixtureTransport({"/games/game_logs": lambda r: httpx.Response(200, json=body)})


# The batch route's view of the resolve fixture's two Targets (newest first, as `GET /user/targets`
# lists them): the CHA Target (7) held in the backend's result cache, the MIA Target (8) not.
CACHED_TARGETS = (7,)
UNCACHED_TARGETS = (8,)


def target_backtests(
    cached: tuple[int, ...] = CACHED_TARGETS, uncached: tuple[int, ...] = UNCACHED_TARGETS
) -> dict[str, Any]:
    """`GET /api/user/targets/backtests`: each cached item is exactly its single-route body minus
    `success`, as the backend documents; the season fields are the request's own."""

    items: list[dict[str, Any]] = []
    for target_id in (*cached, *uncached):
        if target_id in uncached:
            items.append({"target_id": target_id, "status": "uncached"})
            continue
        body = load(f"targets-backtest-{target_id}.json")
        body.pop("success")
        items.append({"target_id": target_id, "status": "ok", "backtest": body})
    return {
        "success": True,
        "season": "2025-26",
        "season_reason": "default",
        "published_season": "2025-26",
        "backtests": items,
    }


# `updated_at` of a Target the fixture backend edits.
EDITED_AT = "2026-12-25T12:00:00+00:00"


def _edit_target(request: httpx.Request, target_id: int) -> httpx.Response:
    """`PATCH` and `DELETE /api/user/targets/<id>` over `targets-list.json`, as the backend answers them:
    each PATCH key replaces its whole stored value (the title stays, since the fixture cannot derive one);
    a Target not listed is the backend's 404."""

    stored = next((t for t in load("targets-list.json")["targets"] if t["id"] == target_id), None)
    if stored is None:
        return _not_found("The requested target was not found.")
    if request.method == "DELETE":
        return httpx.Response(200, json={"success": True, "message": "Target deleted"})
    changes = json.loads(request.content)
    edited = {**stored, **changes, "updated_at": EDITED_AT}
    return httpx.Response(200, json={"success": True, "target": edited})


def _defense_ranks(request: httpx.Request) -> httpx.Response:
    """The Base's `defense-ranks-<base>.json`, narrowed by `metric` (a row reference, or a stat in every
    slice) as the backend narrows it, a metric that is no Sheet row (such as FG_PCT) a 400; Shot types has no
    fixture and is unpublished here."""

    base = request.url.params["base"]
    if base == "shot_types":
        body = {**load("defense-ranks-shot-zones.json"), "base": base, "status": "unavailable"}
        return httpx.Response(200, json={**body, "reason": "unpublished", "rows": []})
    body = load(f"defense-ranks-{base.replace('_', '-')}.json")
    if metric := request.url.params.get("metric"):
        body["rows"] = [r for r in body["rows"] if metric in (r["row"], r["metric"])]
        if not body["rows"]:
            message = f"Unsupported defense ranks metric for {base}: {metric}."
            error = {"code": "invalid_input", "message": message, "details": {"parameters": ["metric"]}}
            return httpx.Response(400, json={"error": error})
    return httpx.Response(200, json=body)


POSITION_STATS = (
    "PTS, REB, AST, 3PM, 3PA, FTA, STL, BLK, TOV, PRA, PR, PA, RA, SB, FGA, FGM, FG2A, FG2M, FTM, OREB, DREB"
)


def _position_defense(request: httpx.Request) -> httpx.Response:
    """`position-defense-group.json` narrowed by `stat` as the backend narrows it, an unknown stat its 400;
    `split=depth` is the recorded 2025-26 `labels_not_collected` answer."""

    params = request.url.params
    if params.get("split", "group") == "depth":
        return httpx.Response(200, json=load("position-defense-depth.json"))
    body = load("position-defense-group.json")
    if stat := params.get("stat"):
        if stat not in POSITION_STATS.split(", "):
            message = f"stat must be one of {POSITION_STATS}."
            error = {"code": "invalid_input", "message": message, "details": {"parameters": ["stat"]}}
            return httpx.Response(400, json={"error": error})
        body["rows"] = [r for r in body["rows"] if r["stat"] == stat]
    return httpx.Response(200, json=body)


def _injuries(request: httpx.Request) -> httpx.Response:
    """`GET /api/injuries?date=&team=`: the fixture reports for 2026-04-10 and 2026-10-22, filtered to `team`; any other
    date has no stored report (`injuries: []`), as the backend answers a date it never collected."""

    params = request.url.params
    if "date" not in params:
        message = "The injuries date must use YYYY-MM-DD."
        return httpx.Response(400, json={"error": {"code": "invalid_input", "message": message}})
    team = params.get("team")
    date = params["date"]
    # 2026-10-22 carries the minutes fields (crf04/statsplus-backend#441); 2026-04-10 is a backend without them.
    stored = load(f"injuries-{date}.json") if date in ("2026-04-10", "2026-10-22") else {"injuries": []}
    published = (
        {"minutes_published_season": stored["minutes_published_season"]}
        if "minutes_published_season" in stored
        else {}
    )
    entries = [e for e in stored["injuries"] if team is None or e["team"] == team]
    return httpx.Response(200, json={"date": date, "team": team, "injuries": entries, **published})


def _injury_scenarios(request: httpx.Request) -> httpx.Response:
    """`GET /api/injury_scenarios?date=&game_id=&player=`: the fixture scenarios for 2026-04-10, filtered by
    `game_id` and by `player` (a full name, case-insensitive, or the player id; surrounding whitespace is stripped, as the backend does); any other date
    has no stored report (`scenarios: []`)."""

    params = request.url.params
    if "date" not in params:
        message = "The injury scenarios date must use YYYY-MM-DD."
        return httpx.Response(400, json={"error": {"code": "invalid_input", "message": message}})
    body = load("injury-scenarios-2026-04-10.json")
    wanted = (params.get("player") or "").strip() or None
    scenarios = [
        s
        for s in body["scenarios"]
        if params["date"] == body["date"]
        and params.get("game_id", s["injured"]["game_id"]) == s["injured"]["game_id"]
        and (
            wanted is None
            or wanted.casefold() == s["injured"]["player"].casefold()
            or wanted == str(s["injured"]["player_id"])
        )
    ]
    return httpx.Response(200, json={"date": params["date"], "scenarios": scenarios})


def _on_off(request: httpx.Request) -> httpx.Response:
    """`GET /api/on_off`: Denver's Jokić-off splits for exactly `off[]=203999` and no `on[]`, its Jokić-on
    splits for exactly `on[]=203999` and no `off[]`, and its full season for a request with no player on
    either side (crf04/statsplus#460); any other lineup has no player with minutes."""

    params = request.url.params
    on, off = params.get_list("on[]"), params.get_list("off[]")
    lineup = (on, off)
    if full_season(request):
        body = load("on-off-den-season.json")
    else:
        body = load("on-off-den-jokic-on.json" if lineup == (["203999"], []) else "on-off-den-jokic-off.json")
        if lineup not in ((["203999"], []), ([], ["203999"])):
            body["players"] = []
    body["season"] = params["season"]
    body["on"], body["off"] = [int(i) for i in on], [int(i) for i in off]
    return httpx.Response(200, json=body)


def full_season(request: httpx.Request) -> bool:
    """Whether an `/api/on_off` request is get_on_off's comparison read: the full season, no players."""

    params = request.url.params
    return not params.get_list("on[]") and not params.get_list("off[]")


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


ROTATION_PLAYERS = {
    "ausar thompson": "rotation-player-ausar-thompson.json",
    "ron holland ii": "rotation-player-ron-holland-ii.json",
}


def _rotation(request: httpx.Request) -> httpx.Response:
    """`GET /api/games/rotation` (crf04/statsplus#223): exactly one of `player_name`, `team` or `game_id`.

    `game_id` (crf04/statsplus-backend#445, crf04/statsplus#233) reads one game's rotation: the fixtures
    hold the Slate's DET @ CHA (0022501151, 2026-04-10) and DET @ OKC in overtime (0022501097,
    2026-03-30); any other id is `404 no_rotation_data`, and `last_n` or `season` with it is a 400.

    The fixtures hold Ausar Thompson, Ron Holland II (a DNP in his recent games) and the Pistons in
    2025-26. `Jalen Williams` is a namesake (DEN and OKC) until narrowed by `player_team`; any other
    player or team answers the player-not-found 404 of `/games/game_logs`, and another season the
    `no_rotation_data` 404. A bad selector or `last_n` is `400 invalid_input`, as `/matchups/unscheduled`.
    """

    params = request.url.params

    def invalid(message: str, details: dict[str, Any] | None = None) -> httpx.Response:
        error: dict[str, Any] = {"code": "invalid_input", "message": message}
        if details:
            error["details"] = details
        return httpx.Response(400, json={"error": error})

    if "game_id" in params:
        if len({"game_id", "player_name", "team", "player_team"} & set(params)) > 1 or {
            "last_n",
            "season",
            "without",
        } & set(params):
            return invalid("game_id cannot be combined with another selector, last_n, season or without.")
        file = FIXTURES / f"rotation-game-{params['game_id']}.json"
        if not file.exists():
            return httpx.Response(404, json=load("rotation-real-404-season.json"))
        return httpx.Response(200, json=load(file.name))
    if ("player_name" in params) == ("team" in params):
        return invalid("Pass exactly one of player_name or team.")
    if "without" in params:
        # crf04/statsplus#239: valid with player_name or team, never with last_n; names resolve against the
        # subject team's box scores. The fixtures hold Cade Cunningham (and Jalen Duren) as DET's absentees.
        if "last_n" in params:
            return invalid("without covers the whole season; it cannot be combined with last_n.")
        for name in params.get_list("without"):
            if name.casefold() == params.get("player_name", "").casefold():
                return invalid("A player cannot be compared without himself.", {"parameter": "without"})
            if name.casefold() == "jalen williams":
                return invalid(
                    "The without name matches more than one player.",
                    {
                        "parameter": "without",
                        "parameters": ["without"],
                        "candidates": [
                            {"name": "Jalen Williams", "team": "DEN"},
                            {"name": "Jalen Williams", "team": "OKC"},
                        ],
                    },
                )
            if name.casefold() not in ("cade cunningham", "jalen duren"):
                return invalid(
                    f"No player named {name} has a box-score line for the team.", {"parameter": "without"}
                )
        if params.get("team") == "DET":
            return httpx.Response(200, json=load("rotation-without-team-det.json"))
        if params.get("player_name", "").casefold() == "ausar thompson":
            return httpx.Response(200, json=load("rotation-without-player-ausar-thompson.json"))
        message = "The requested player was not found."
        return httpx.Response(404, json={"error": {"code": "resource_not_found", "message": message}})
    if "player_team" in params and "player_name" not in params:
        return invalid("player_team needs player_name.")
    last_n = params.get("last_n", "5")
    if not last_n.isdigit() or not 1 <= int(last_n) <= 82:
        return invalid("last_n must be 1 to 82.")
    not_found = httpx.Response(
        404,
        json={"error": {"code": "resource_not_found", "message": "The requested player was not found."}},
    )
    if params.get("season", "2025-26") != "2025-26":
        return httpx.Response(404, json=load("rotation-real-404-season.json"))
    if params.get("team") == "DET":
        return httpx.Response(200, json=load("rotation-team-det.json"))
    name = params.get("player_name", "").casefold()
    if name == "jalen williams" and "player_team" not in params:
        return invalid(
            "The player_name matches more than one player; narrow it with player_team.",
            {
                "parameter": "player_name",
                "parameters": ["player_name"],
                "candidates": [
                    {"name": "Jalen Williams", "team": "DEN"},
                    {"name": "Jalen Williams", "team": "OKC"},
                ],
            },
        )
    if name in ROTATION_PLAYERS and params.get("player_team", "DET") == "DET":
        return httpx.Response(200, json=load(ROTATION_PLAYERS[name]))
    return not_found


def full_slate(
    games: int = 15, *, scenario: str = "qa-full-slate", matchup_blocks: list[dict[str, Any]] | None = None
) -> FixtureTransport:
    """A Slate of `games` copies of the fixture Slate's first game, the Slate sending `scenario`'s block
    and game i's Matchup sending `matchup_blocks[i]`, or else `scenario`'s Matchup block. The default is
    a full Slate as the QA backend served it (crf04/statsplus#107 round 2): 15 games whose Matchups each
    return the same ~22,000-character block (stream-keyed entries, `generation` and `sources`)."""

    blocks = load(f"provenance-{scenario}.json")
    slate = load("slate-2026-04-10.json")
    slate["games"] = [{**slate["games"][0], "game_id": f"00225012{i:02d}"} for i in range(games)]
    slate["provenance"] = blocks["slate"]
    matchup = load("matchup-0022501151.json")

    def game_matchup(request: httpx.Request) -> httpx.Response:
        index = int(request.url.params["game_id"][-2:])
        block = matchup_blocks[index] if matchup_blocks is not None else blocks["matchup"]
        # As the backend adds `generation`/`sources` beside the Matchup's stream-keyed entries.
        return httpx.Response(
            200, json={**matchup, "provenance": {**(matchup.get("provenance") or {}), **block}}
        )

    return FixtureTransport(
        {
            "/games/slate": lambda _request: httpx.Response(200, json=slate),
            "/games/matchup": game_matchup,
        }
    )


def make_api(
    transport: FixtureTransport | None = None, *, send_date_to: bool = False, sheet_filters: bool = False
) -> StatsPlusAPI:
    return StatsPlusAPI(
        Settings(base_url="https://statsplus.test", send_date_to=send_date_to, sheet_filters=sheet_filters),
        StaticTokens(),
        transport=transport or FixtureTransport(),
    )


SEASON_STATS_LOADED = ["2023-24", "2024-25"]


def _season_stats(request: httpx.Request) -> httpx.Response:
    """The backend's `GET /api/players/season_stats` (crf04/statsplus-backend#509): the same fixture rows
    for each loaded season, and for any other `YYYY-YY` its `404 season_not_loaded` with the loaded ones."""

    season = request.url.params.get("season", "")
    if season not in SEASON_STATS_LOADED:
        return httpx.Response(404, json={"error": "season_not_loaded", "loaded_seasons": SEASON_STATS_LOADED})
    return httpx.Response(200, json={**load("season-stats-2023-24.json"), "season": season})


def strip_opening(text: str) -> str:
    """A tool text without its answer-shape opening (the `Reading:` line and, for an Apps client, the
    card line), which test_answer_shape.py pins on its own."""

    lines = text.splitlines()
    if lines and lines[0].startswith("Reading: "):
        lines = lines[1:]
        if lines and lines[0].startswith("The user sees this answer's card"):
            lines = lines[1:]
    return "\n".join(lines)


def all_text_of(result) -> str:
    """Every block of an answer that returns more than one."""

    return "\n".join(block.text for block in result.content)


def text_of(result) -> str:
    return result.content[0].text


def lines_of(result) -> list[str]:
    """The text's lines without its answer-shape opening."""

    return strip_opening(text_of(result)).splitlines()


def size_of(result) -> int:
    return len(text_of(result)) + len(json.dumps(result.structured_content))


def player(matchup: dict, name: str) -> dict:
    return next(p for p in matchup["players"] if p["name"] == name)


def board_player(board: dict, name: str) -> dict:
    return next(p for g in board["games"] for p in g["players"] if p["name"] == name)


PUBLISHED_SEASON = "2026-27"
PREVIOUS_SEASON = "2025-26"
TRAILING_RULES = {
    "player_diets": "every team has played 10 games",
    "team_defense": "every team has played 10 games",
    "synergy": "NBA has published the season and every team has played 10 games",
}
# The family that serves each Base's opponent rows (backend `serving_season.READINESS_RULES`).
DEFENSE_FAMILY = {"play_types": "synergy"}


def trailing(*families: str) -> list[dict[str, str]]:
    """A `trailing` list, entries as the backend documents them (statsplus-backend 622a98b)."""

    return [{"family": f, "serving_season": PREVIOUS_SEASON, "rule": TRAILING_RULES[f]} for f in families]


def after_cutover(
    matchup: dict[str, Any], *families: str, as_of: bool = True, published: str = PUBLISHED_SEASON
) -> dict[str, Any]:
    """`matchup` after an opening-week Season Cutover to 2026-27 with `families` still on 2025-26, in the
    shape statsplus-backend documents at 622a98b (Trailing inputs; section and Base window `season` and
    `window_games`) plus crf04/statsplus-backend#552's game-Matchup `as_of.season`. `as_of=False` is a
    game Matchup from a backend before #552. `published="2025-26"` with no family is the same backend before
    any cutover: the new fields present, nothing trailing. Every number is the fixture's own."""

    out = deepcopy(matchup)
    out["trailing"] = trailing(*families)
    if as_of:
        out["as_of"] = {**(out.get("as_of") or {}), "season": published}
    seasons: dict[str, str] = {}
    for base, windows in ((out.get("league") or {}).get("surface_availability") or {}).items():
        family = DEFENSE_FAMILY.get(base, "team_defense")
        for name, state in windows.items():
            served = PREVIOUS_SEASON if name == "season" and family in families else published
            available = state.get("status") == "available"
            windows[name] = {**state, "season": served if available else None, "window_games": None}
            if available:
                seasons[name] = min(seasons.get(name, served), served)
    sections = (out.get("experience") or {}).get("sections") or {}
    for key, name in (("season_defense", "season"), ("last_15_defense", "last_15")):
        if key in sections:
            available = sections[key].get("status") == "available"
            sections[key] = {
                **sections[key],
                "season": seasons.get(name) if available else None,
                "window_games": None,
            }
    return out


# The `<slice>:PTS` shot-type rows crf04/statsplus#315 adds to `defense_sheet.shot_types`, as literal
# Season cells on the opponent's rows: (rank, % vs league). The backend ranks them like `/api/teams/stats`'s
# "C&S points" (1 = allows the fewest, 30 = the most), and the MCP passes the rank through.
SHOT_TYPE_POINTS_CELLS: dict[str, tuple[int, float]] = {
    "Catch and Shoot": (16, 0.6),
    "Pullups": (28, 11.0),
    "Less Than 10 ft": (12, -3.2),
}
# The same two C&S makes rows as the issue's example: 2P made +15% and 3P made -0.1%, both off the Points row.
SHOT_TYPE_MAKES_CELLS: dict[str, tuple[int, float]] = {
    "Catch and Shoot:FG2M": (25, 15.0),
    "Catch and Shoot:FG3M": (15, -0.1),
}


def with_shot_type_points(matchup: dict[str, Any]) -> dict[str, Any]:
    """`matchup` as a backend that ships crf04/statsplus#315 sends it: every team's and the league's
    `defense_sheet.shot_types` gain one `<slice>:PTS` row per shot type (`markets` PTS, PA, PR, PRA;
    value allowed per 48 = 2·FG2M + 3·FG3M), and CHA's Catch and Shoot makes rows read +15% (2P) and
    -0.1% (3P). The cells are `SHOT_TYPE_POINTS_CELLS` and `SHOT_TYPE_MAKES_CELLS`."""

    out = deepcopy(matchup)
    for team in out["teams"]:
        rows = team["defense_sheet"]["shot_types"]
        by_key = {r["key"]: r for r in rows}
        for slice_key, (rank, percent) in SHOT_TYPE_POINTS_CELLS.items():
            made = [
                by_key[f"{slice_key}:FG2M"]["season"]["allowed_per_48"],
                by_key[f"{slice_key}:FG3M"]["season"]["allowed_per_48"],
            ]
            rows.append(
                {
                    "key": f"{slice_key}:PTS",
                    "label": f"{slice_key} PTS",
                    "markets": ["PTS", "PA", "PR", "PRA"],
                    "season": {
                        "allowed_per_48": round(2 * made[0] + 3 * made[1], 4),
                        "percent_vs_league_average": percent,
                        "sigma_deviation": round(percent / 8, 4),
                        "rank": rank,
                    },
                    "last_15": None,
                }
            )
        if team["tricode"] == "CHA":
            for key, (rank, percent) in SHOT_TYPE_MAKES_CELLS.items():
                by_key[key]["season"].update(
                    percent_vs_league_average=percent, sigma_deviation=round(percent / 8, 4), rank=rank
                )
    league_rows = out["league"]["defense_sheet"]["shot_types"]
    league = {r["key"]: r for r in league_rows}
    for slice_key in SHOT_TYPE_POINTS_CELLS:
        two, three = league[f"{slice_key}:FG2M"]["season"], league[f"{slice_key}:FG3M"]["season"]
        league_rows.append(
            {
                "key": f"{slice_key}:PTS",
                "season": {
                    "average_allowed_per_48": round(
                        2 * two["average_allowed_per_48"] + 3 * three["average_allowed_per_48"], 4
                    ),
                    "sigma": round(2 * two["sigma"] + 3 * three["sigma"], 4),
                },
                "last_15": None,
            }
        )
    return out


# The per-slice values crf04/statsplus#332 adds to a PTS market's `shot_types` cell: % vs league for the
# player's own mix of 2s and 3s (Robinson-like: almost all threes in the pull-up slice), with no rank.
SHOT_TYPE_MIX_SLICES: list[dict[str, Any]] = [
    {"key": "Catch and Shoot", "percent_vs_league_average": 0.07},
    {"key": "Pullups", "percent_vs_league_average": 20.84},
    {"key": "Less Than 10 ft", "percent_vs_league_average": 2.62},
]


def with_shot_type_mix(matchup: dict[str, Any], player: str = "Cade Cunningham") -> dict[str, Any]:
    """`matchup` as a backend that ships crf04/statsplus#332 sends it: the player's PTS Season `shot_types`
    cell gains `slices` (`SHOT_TYPE_MIX_SLICES`). He also gets a PA market (a copy of his PRA window, whose
    cells carry no `slices`, as the backend sends none outside PTS and FGA) and an FGA market whose
    `shot_types` cell carries its own `slices`. His 3PM `shot_types` cell stays as it was."""

    out = deepcopy(matchup)
    scores = next(p for p in out["players"] if p["name"] == player)["scores"]
    scores["PTS"]["season"]["components"]["shot_types"]["slices"] = deepcopy(SHOT_TYPE_MIX_SLICES)
    scores["PA"] = deepcopy(scores["PRA"])
    fga = deepcopy(scores["PTS"])
    fga["season"]["components"] = {"shot_types": fga["season"]["components"]["shot_types"]}
    fga["season"]["components"]["shot_types"]["slices"] = [
        {"key": "Catch and Shoot", "percent_vs_league_average": -1.5},
        {"key": "Pullups", "percent_vs_league_average": 9.25},
    ]
    fga["last_15"] = None
    fga["season"]["blend"] = {"value": 0.05, "thin": False}
    scores["FGA"] = fga
    return out


_SELECTED = {"selected_season": "2026-27", "published_season": "2025-26"}
_SELECTION_GAMES = {"0022501151": "matchup-0022501151.json", "0022501152": "matchup-0022501152.json"}


def _chosen(body: dict[str, Any]) -> dict[str, Any]:
    """`body` as the backend answers it with 2026-27 chosen and the Diets and team defense on 2025-26."""

    out = after_cutover(body, "player_diets", "team_defense", published="2026-27")
    out["as_of"]["season"] = "2025-26"
    out["season_context"] = dict(_SELECTED)
    for entry in out["trailing"]:
        entry["team_games"] = {"min": 2, "max": 4}
    return out


def selection_api() -> FixtureTransport:
    """The fixture /api answering every Slate, Matchup and Unscheduled Matchup with 2026-27 chosen (the
    Diets and team defense trailing on 2025-26, 2-4 games per team) when the request names `season`, and
    as today when it does not (crf04/statsplus#330)."""

    def by_season(today, selected):
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=selected() if "season" in request.url.params else today())

        return respond

    slate = lambda: load("slate-2026-04-10.json")  # noqa: E731
    selected_slate = lambda: {  # noqa: E731
        **slate(),
        "season_context": dict(_SELECTED),
        "trailing": _chosen(load(_SELECTION_GAMES["0022501151"]))["trailing"],
    }
    unscheduled = lambda: load("matchup-unscheduled-cade-cunningham-cha.json")  # noqa: E731
    overrides = {
        "/games/slate": by_season(slate, selected_slate),
        "/matchups/unscheduled": by_season(unscheduled, lambda: _chosen(unscheduled())),
    }
    for game_id, name in _SELECTION_GAMES.items():
        overrides[f"/games/matchup?game_id={game_id}"] = by_season(
            lambda name=name: load(name), lambda name=name: _chosen(load(name))
        )
    return FixtureTransport(overrides)


def _ratings(games: int, possession_games: int, pace, offensive, defensive, net) -> dict[str, Any]:
    return {
        "games": games,
        "possession_games": possession_games,
        "pace": pace,
        "offensive_rating": offensive,
        "defensive_rating": defensive,
        "net_rating": net,
    }


def _result(game_date: str, opponent: str, is_home: bool, points: int, allowed: int) -> dict[str, Any]:
    margin = points - allowed
    return {
        "game_date": game_date,
        "opponent_tricode": opponent,
        "is_home": is_home,
        "points": points,
        "opponent_points": allowed,
        "result": "W" if margin > 0 else "L",
        "margin": margin,
    }


#: `game_context` for DET @ CHA on 2026-04-10 as a backend that ships crf04/statsplus#466 sends it (the
#: issue's contract, not recorded). DET is on a back-to-back and one of CHA's Season games has no stored
#: possessions, and CHA's Season net (-6.5) is the backend's from unrounded ratings, not 110.0 - 116.6;
#: the numbers are invented.
GAME_CONTEXT: dict[str, Any] = {
    "status": "available",
    "computed_at": "2026-04-10T14:15:00+00:00",
    "teams": [
        {
            "team_id": 1610612765,
            "tricode": "DET",
            "is_home": False,
            "season": "2025-26",
            "through_game_date": "2026-04-09",
            "rest": {"previous_game_date": "2026-04-09", "rest_days": 0, "back_to_back": True},
            "ratings": {
                "season": _ratings(78, 78, 99.4, 117.2, 111.9, 5.3),
                "last_10": _ratings(10, 10, 101.0, 119.5, 112.4, 7.1),
            },
            "last_5": [
                _result("2026-04-09", "MIL", True, 121, 113),
                _result("2026-04-07", "NYK", False, 104, 110),
                _result("2026-04-05", "TOR", True, 130, 98),
                _result("2026-04-03", "IND", False, 115, 112),
                _result("2026-04-01", "BOS", True, 101, 118),
            ],
        },
        {
            "team_id": 1610612766,
            "tricode": "CHA",
            "is_home": True,
            "season": "2025-26",
            "through_game_date": "2026-04-08",
            "rest": {"previous_game_date": "2026-04-08", "rest_days": 1, "back_to_back": False},
            "ratings": {
                "season": _ratings(78, 77, 98.1, 110.0, 116.6, -6.5),
                "last_10": _ratings(10, 10, 97.7, 108.3, 117.0, -8.7),
            },
            "last_5": [_result("2026-04-08", "ORL", False, 99, 107)],
        },
    ],
}


#: `game_context.game_line` for DET @ CHA as a backend that ships crf04/statsplus#493 sends it (the
#: contract in crf04/statsplus-backend#784, not recorded): DET favoured by 6.5, read 17:00 ET on game day.
GAME_LINE: dict[str, Any] = {
    "status": "available",
    "source": "espn_scoreboard",
    "provider": "DraftKings",
    "read_at": "2026-04-10T21:00:00+00:00",
    "favorite_team_id": 1610612765,
    "favorite_tricode": "DET",
    "spread": -6.5,
    "total": 224.5,
    "teams": [
        {"team_id": 1610612765, "tricode": "DET", "is_home": False, "spread": -6.5, "implied_total": 115.5},
        {"team_id": 1610612766, "tricode": "CHA", "is_home": True, "spread": 6.5, "implied_total": 109.0},
    ],
}


def with_game_context(matchup: dict[str, Any], block: dict[str, Any] | None = None) -> dict[str, Any]:
    """`matchup` as a backend that ships crf04/statsplus#466 sends it: `GAME_CONTEXT`, or `block`."""

    return {**matchup, "game_context": deepcopy(GAME_CONTEXT if block is None else block)}


def with_two_season_minutes(report: dict[str, Any]) -> dict[str, Any]:
    """The 2026-10-22 `/injuries` report as a backend that ships crf04/statsplus#488 sends it: each row's minutes
    are 2026-27's with 2025-26's beside them as `prior_*`, and top-level `minutes_season` names 2026-27. Tatum and
    Edey have only 2025-26 minutes, Irving none; Brandon Miller reads 32.8 over 9 games then 28.9 over 36, and Kon
    Knueppel ties his 32.8 with 35.0 over 70 the season before."""

    body = deepcopy(report)
    body.update(minutes_season="2026-27", minutes_published_season="2025-26")
    prior = {"Brandon Miller": (28.9, 36), "Kon Knueppel": (35.0, 70)}
    for row in body["injuries"]:
        if row["minutes_season"] == "2025-26":
            row.update(
                prior_average_minutes=row["average_minutes"],
                prior_games_played=row["games_played"],
                prior_minutes_season="2025-26",
                average_minutes=None,
                games_played=0,
                minutes_season=None,
            )
            continue
        average, games = prior.get(row["player"], (None, 0))
        row.update(
            prior_average_minutes=average,
            prior_games_played=games,
            prior_minutes_season="2025-26" if average is not None else None,
        )
        if row["player"] in prior:
            row.update(average_minutes=32.8, games_played=9 if row["player"] == "Brandon Miller" else 7)
    return body


def serving(body: dict, status: int = 200) -> FixtureTransport:
    """`GET /api/games/rotation` answers `body`."""

    return FixtureTransport({"/games/rotation": lambda request: httpx.Response(status, json=body)})


def rotation_queries(via: FixtureTransport) -> list[list[tuple[str, str]]]:
    return [list(r.url.params.multi_items()) for r in via.requests if r.url.path == "/api/games/rotation"]


def board_params(transport: FixtureTransport) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == "/api/games/board"]
