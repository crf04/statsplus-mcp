"""Replay recorded production `get_matchup` calls through the real tool code (crf04/statsplus-mcp#168).

Three steps, each rerunnable:

  workload  Railway JSON log lines -> one JSONL row per recorded get_matchup call (start time,
            hashed uid, arguments), minus the uids passed to --exclude-uid.
  record    Run the workload once with the answer cache off and save every distinct backend
            response it needs, fetched once each, one at a time, from --backend (or a --route).
  run       Replay the workload against those responses. Each request waits a latency drawn
            from production's distribution for its endpoint (LATENCY_MS, Railway HTTP logs for
            MCP traffic, 2026-10-26/27) plus --network-ms, keyed on the call and the request,
            so a request costs the same in every run whatever else changed. Time is virtual:
            the event loop skips ahead whenever every task is waiting on a timer, so a week of
            traffic replays in minutes with its spacing, overlap and cache expiry intact, while
            the MCP's own CPU time still counts. `--live` sends the requests to a real backend in
            real time instead, with idle gaps over --max-gap-s cut short (the server's clock still
            sees the whole gap).

Every run checks each answer (text and structured content) against --answers, written by the
first run that names a file that does not exist yet, and prints p50, p95, cache-hit share, call
count, error count and answer mismatches as one JSON line.

The workload and recording hold user ids and queries: keep them out of the repository.
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import hashlib
import json
import logging
import selectors
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from mcp import Client
from mcp.client import advertise
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from statsplus_mcp.api import Settings, StatsPlusAPI
from statsplus_mcp.ops import call_log
from statsplus_mcp.ops.cache import CacheSettings, SharedCache
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter, caller_uid
from statsplus_mcp.server import build_server

EASTERN = ZoneInfo("America/New_York")
APPS = advertise("io.modelcontextprotocol/ui", {"mimeTypes": ["text/html;profile=mcp-app"]})
# Production's percentiles 0..100 of edge `totalDuration` (ms) for the MCP's 200s, Railway HTTP
# logs 2026-10-26 20:04 to 2026-10-27 03:52 UTC: /games/matchup n=1229, /games/slate n=1069,
# /players n=304. /matchups/unscheduled (n=2) borrows the Matchup's; /user/profile the players'.
LATENCY_MS = {
    "matchup": [
        314,
        348,
        356,
        361,
        365,
        368,
        371,
        374,
        375,
        378,
        381,
        385,
        388,
        390,
        392,
        394,
        396,
        398,
        399,
        401,
        403,
        405,
        408,
        410,
        412,
        415,
        417,
        419,
        421,
        423,
        425,
        426,
        428,
        431,
        434,
        436,
        438,
        440,
        442,
        445,
        447,
        449,
        451,
        454,
        457,
        459,
        460,
        462,
        465,
        468,
        470,
        473,
        476,
        479,
        483,
        484,
        487,
        491,
        494,
        497,
        500,
        504,
        508,
        511,
        517,
        520,
        526,
        532,
        537,
        545,
        550,
        556,
        563,
        568,
        573,
        580,
        588,
        593,
        598,
        603,
        610,
        620,
        626,
        633,
        643,
        654,
        667,
        677,
        689,
        702,
        716,
        735,
        758,
        785,
        814,
        838,
        883,
        909,
        1068,
        1567,
        3342,
    ],
    "slate": [
        67,
        78,
        83,
        100,
        109,
        113,
        115,
        116,
        118,
        119,
        120,
        121,
        122,
        123,
        124,
        124,
        125,
        126,
        127,
        127,
        128,
        129,
        130,
        131,
        132,
        133,
        134,
        135,
        136,
        137,
        138,
        139,
        141,
        142,
        143,
        145,
        146,
        147,
        147,
        148,
        150,
        152,
        153,
        156,
        158,
        160,
        162,
        164,
        166,
        168,
        170,
        172,
        175,
        177,
        179,
        182,
        184,
        188,
        190,
        196,
        201,
        204,
        211,
        215,
        219,
        224,
        228,
        231,
        235,
        238,
        242,
        245,
        249,
        254,
        258,
        262,
        264,
        269,
        273,
        278,
        281,
        285,
        290,
        295,
        301,
        307,
        314,
        323,
        332,
        338,
        348,
        356,
        370,
        378,
        396,
        407,
        421,
        438,
        482,
        634,
        3493,
    ],
    "players": [
        54,
        56,
        57,
        58,
        59,
        59,
        60,
        62,
        63,
        63,
        63,
        65,
        65,
        66,
        66,
        68,
        69,
        70,
        71,
        71,
        74,
        74,
        74,
        75,
        76,
        76,
        77,
        78,
        78,
        79,
        79,
        79,
        80,
        82,
        83,
        84,
        84,
        85,
        85,
        86,
        87,
        88,
        88,
        89,
        90,
        90,
        91,
        92,
        92,
        94,
        94,
        95,
        96,
        97,
        97,
        98,
        98,
        101,
        102,
        104,
        106,
        107,
        109,
        110,
        111,
        112,
        114,
        116,
        117,
        123,
        126,
        127,
        132,
        133,
        140,
        144,
        146,
        149,
        150,
        158,
        170,
        172,
        177,
        181,
        185,
        186,
        190,
        194,
        199,
        202,
        204,
        207,
        211,
        213,
        217,
        229,
        243,
        247,
        257,
        279,
        636,
    ],
}
LATENCY_TABLE = {
    "/api/games/matchup": "matchup",
    "/api/matchups/unscheduled": "matchup",
    "/api/games/slate": "slate",
    "/api/players": "players",
    "/api/user/profile": "players",
}
UNRECORDED = {"/api/usage/mcp-tool-calls": (204, b""), "/api/user/profile": (200, b"{}")}


@dataclass(frozen=True)
class Call:
    index: int
    start: float  # epoch seconds: the recorded log time minus the recorded latency
    uid: str
    arguments: dict[str, Any]

    @property
    def eastern_date(self) -> str:
        return datetime.fromtimestamp(self.start, tz=EASTERN).date().isoformat()


_CALL: contextvars.ContextVar[Call | None] = contextvars.ContextVar("replay_call", default=None)


def load_workload(path: Path, since: str | None, until: str | None, limit: int | None) -> list[Call]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    lo = _epoch(since) if since else float("-inf")
    hi = _epoch(until) if until else float("inf")
    rows = [row for row in rows if lo <= row["start"] < hi][:limit]
    return [Call(i, row["start"], row["uid"], row["arguments"]) for i, row in enumerate(rows)]


def _epoch(text: str) -> float:
    text = text.rstrip("Z")
    head, _, frac = text.partition(".")
    stamp = datetime.fromisoformat(head + (f".{frac[:6]}" if frac else "")).replace(tzinfo=UTC)
    return stamp.timestamp()


def request_key(request: httpx.Request, call: Call | None) -> str:
    params = sorted(request.url.params.multi_items())
    # A no-date Slate is "today" in US Eastern at the time of the call, not of the replay.
    if request.url.path == "/api/games/slate" and "date" not in request.url.params:
        params.append(("_today", call.eastern_date if call else ""))
    return json.dumps([request.method, request.url.path, params])


def _unit(*parts: object) -> float:
    digest = hashlib.sha256(json.dumps(parts).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def _quantile(table: list[int], u: float) -> float:
    position = u * (len(table) - 1)
    low = int(position)
    high = min(low + 1, len(table) - 1)
    return table[low] + (table[high] - table[low]) * (position - low)


def latency_seconds(path: str, call: Call | None, key: str, occurrence: int, network_ms: float) -> float:
    table = LATENCY_TABLE.get(path)
    if table is None:
        return 0.0
    u = _unit(call.index if call else -1, key, occurrence)
    return (_quantile(LATENCY_MS[table], u) + network_ms) / 1000


class Recording:
    def __init__(self, path: Path):
        self.path = path
        self.responses: dict[str, list[Any]] = json.loads(path.read_text()) if path.exists() else {}

    def save(self) -> None:
        self.path.write_text(json.dumps(self.responses))
        self.path.chmod(0o600)


class StubTransport(httpx.AsyncBaseTransport):
    """Recorded responses at production latency. A request the recording lacks is a 599."""

    def __init__(self, recording: Recording, network_ms: float):
        self.recording = recording
        self.network_ms = network_ms
        self.requests = 0
        self.missing: set[str] = set()
        self._seen: dict[tuple[int, str], int] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        call = _CALL.get()
        if request.url.path in UNRECORDED:
            status, body = UNRECORDED[request.url.path]
            await asyncio.sleep(latency_seconds(request.url.path, call, "", 0, self.network_ms))
            return httpx.Response(status, content=body, headers={"content-type": "application/json"})
        key = request_key(request, call)
        occurrence = self._seen.get((call.index if call else -1, key), 0)
        self._seen[(call.index if call else -1, key)] = occurrence + 1
        self.requests += 1
        await asyncio.sleep(latency_seconds(request.url.path, call, key, occurrence, self.network_ms))
        recorded = self.recording.responses.get(key)
        if recorded is None:
            self.missing.add(key)
            return httpx.Response(599, json={"error": {"code": "not_recorded", "message": key}})
        status, body = recorded
        return httpx.Response(status, json=body)


class RecordingTransport(httpx.AsyncBaseTransport):
    """Fetches each distinct request once, in order, from the backend its path routes to."""

    def __init__(self, recording: Recording, routes: list[tuple[str, str]], tokens: Any, pause_s: float):
        self.recording = recording
        self.routes = routes
        self.tokens = tokens
        self.pause_s = pause_s
        self.fetched = 0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(timeout=120)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path in UNRECORDED:
            status, body = UNRECORDED[request.url.path]
            return httpx.Response(status, content=body, headers={"content-type": "application/json"})
        call = _CALL.get()
        key = request_key(request, call)
        async with self._lock:
            if key not in self.recording.responses:
                params = list(request.url.params.multi_items())
                if request.url.path == "/api/games/slate" and "date" not in request.url.params:
                    # Every replayed day had games, so its next-game-day read is that day's Slate.
                    params = [("date", call.eastern_date), *[p for p in params if p[0] != "fallback"]]
                base = next(url for prefix, url in self.routes if request.url.path.startswith(prefix))
                headers = {"Authorization": f"Bearer {await self.tokens.token()}", "X-CourtAI-Client": "mcp"}
                response = await self._client.get(base + request.url.path, params=params, headers=headers)
                self.recording.responses[key] = [response.status_code, response.json()]
                self.fetched += 1
                print(f"fetched {response.status_code} {key}", file=sys.stderr)
                await asyncio.sleep(self.pause_s)
        status, body = self.recording.responses[key]
        return httpx.Response(status, json=body)


class UidTokens:
    async def token(self) -> str:
        return f"replay-{caller_uid()}"

    def invalidate(self, token: str) -> None:
        pass


class _ReplayAccessToken(AccessToken):
    uid: str


class _SkipIdleSelector(selectors.DefaultSelector):
    loop: VirtualTimeLoop

    def select(self, timeout: float | None = None):
        ready = super().select(0)
        if ready or timeout == 0:
            return ready
        if timeout is None:
            return super().select(None)
        self.loop.skew += timeout
        return []


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next timer whenever nothing else can run."""

    def __init__(self) -> None:
        self.skew = 0.0
        selector = _SkipIdleSelector()
        selector.loop = self
        super().__init__(selector)

    def time(self) -> float:
        return super().time() + self.skew


@dataclass
class Outcome:
    call: Call
    latency_ms: float
    cache_hit: bool
    error: bool
    limited: bool
    answer: str


def _answer_digest(result: Any) -> str:
    text = "\n".join(getattr(block, "text", "") for block in result.content)
    body = json.dumps([result.is_error, text, result.structured_content], sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


async def replay(
    calls: list[Call],
    transport: httpx.AsyncBaseTransport,
    *,
    cache_off: bool = False,
    max_gap_s: float | None = None,
    sequential: bool = False,
) -> list[Outcome]:
    loop = asyncio.get_running_loop()
    first = calls[0].start
    origin = loop.time()
    skipped = 0.0  # seconds of recorded idle time not waited for (--live only)

    def clock() -> float:
        call = _CALL.get()
        return call.start if call else first + skipped + loop.time() - origin

    cache = SharedCache(CacheSettings(max_entries=0) if cache_off else CacheSettings(), clock=clock)
    limiter = RateLimiter(LimiterSettings(per_minute=60, per_day=2000), clock=clock)
    apis: dict[str, StatsPlusAPI] = {}
    settings = Settings(base_url="http://replay.invalid", send_date_to=True, sheet_filters=True)

    def api_for_caller() -> StatsPlusAPI:
        uid = caller_uid()
        if uid not in apis:
            apis[uid] = StatsPlusAPI(settings, UidTokens(), transport=transport)
        return apis[uid]

    server = build_server(
        api_for_caller,
        today=lambda: datetime.fromtimestamp(clock(), tz=EASTERN).date(),
        clock=clock,
        sheet_filters=True,
        hide_data_age=False,
        limiter=limiter,
        cache=cache,
    )

    async def one(call: Call) -> Outcome:
        _CALL.set(call)
        auth_context_var.set(
            AuthenticatedUser(_ReplayAccessToken(token="t", client_id="replay", scopes=[], uid=call.uid))
        )
        async with Client(server, extensions=[APPS]) as client:
            started = loop.time()
            result = await client.call_tool("get_matchup", call.arguments)
            latency_ms = (loop.time() - started) * 1000
        limited = "limit_reached" in (result.structured_content or {})
        return Outcome(
            call,
            latency_ms,
            hits.pop(call.index, False),
            bool(result.is_error),
            limited,
            _answer_digest(result),
        )

    hits: dict[int, bool] = {}
    get = cache.get

    def counting_get(key):
        output = get(key)
        call = _CALL.get()
        if call is not None and output is not None:
            hits[call.index] = True
        return output

    cache.get = counting_get

    if sequential:
        return [await one(call) for call in calls]
    tasks = []
    for call in calls:
        delay = (call.start - first) - (loop.time() - origin) - skipped
        if max_gap_s is not None and delay > max_gap_s:
            skipped += delay - max_gap_s
            delay = max_gap_s
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(one(call)))
    return list(await asyncio.gather(*tasks))


def summarize(outcomes: list[Outcome], answers: list[str] | None, transport: Any) -> dict[str, Any]:
    latencies = sorted(o.latency_ms for o in outcomes)
    p95 = latencies[min(len(latencies) - 1, round(0.95 * (len(latencies) - 1)))]
    mismatches = (
        [o.call.index for o in outcomes if o.answer != answers[o.call.index]] if answers is not None else []
    )
    return {
        "calls": len(outcomes),
        "p50_ms": round(statistics.median(latencies), 1),
        "p95_ms": round(p95, 1),
        "cache_hit_share": round(sum(o.cache_hit for o in outcomes) / len(outcomes), 4),
        "errors": sum(o.error for o in outcomes),
        "rate_limited": sum(o.limited for o in outcomes),
        "backend_requests": getattr(transport, "requests", None),
        "not_recorded": len(getattr(transport, "missing", ())),
        "answer_mismatches": len(mismatches),
        "first_mismatches": mismatches[:5],
    }


def cmd_workload(args: argparse.Namespace) -> None:
    seen: set[tuple[str, str, str]] = set()
    rows = []
    for path in args.logs:
        for line in Path(path).read_text().splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("tool") != "get_matchup" or record.get("uid") in args.exclude_uid:
                continue
            key = (record["timestamp"], record["uid"], json.dumps(record["arguments"], sort_keys=True))
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "start": _epoch(record["timestamp"]) - record["latency_ms"] / 1000,
                    "uid": record["uid"],
                    "arguments": record["arguments"],
                    "recorded": {
                        k: record[k] for k in ("latency_ms", "cache_hit", "outcome", "backend_calls")
                    },
                }
            )
    rows.sort(key=lambda row: row["start"])
    args.out.write_text("".join(json.dumps(row) + "\n" for row in rows))
    args.out.chmod(0o600)
    print(json.dumps({"calls": len(rows), "excluded_uids": len(args.exclude_uid)}))


def cmd_record(args: argparse.Namespace) -> None:
    from statsplus_mcp.auth_local import FirebaseTokenProvider

    calls = load_workload(args.workload, args.since, args.until, args.limit)
    recording = Recording(args.out)
    routes = [tuple(route.split("=", 1)) for route in args.route] + [("/", args.backend.rstrip("/"))]
    transport = RecordingTransport(recording, routes, FirebaseTokenProvider.from_env(), args.pause_s)
    try:
        # One call at a time and the answer cache off: every call asks for what it needs, and never
        # more than one request is in flight.
        asyncio.run(replay(calls, transport, cache_off=True, sequential=True))
    finally:
        recording.save()
    print(json.dumps({"fetched": transport.fetched, "responses": len(recording.responses)}))


def cmd_run(args: argparse.Namespace) -> None:
    calls = load_workload(args.workload, args.since, args.until, args.limit)
    answers = json.loads(args.answers.read_text()) if args.answers and args.answers.exists() else None
    results = []
    for _ in range(args.runs):
        started = time.perf_counter()
        if args.live:
            transport = _LiveTransport(args.live.rstrip("/"))
            loop = asyncio.new_event_loop()
            outcomes = loop.run_until_complete(replay(calls, transport, max_gap_s=args.max_gap_s))
        else:
            transport = StubTransport(Recording(args.recording), args.network_ms)
            loop = VirtualTimeLoop()
            outcomes = loop.run_until_complete(replay(calls, transport))
        loop.close()
        if answers is None and args.answers:
            answers = [o.answer for o in sorted(outcomes, key=lambda o: o.call.index)]
            args.answers.write_text(json.dumps(answers))
            args.answers.chmod(0o600)
        summary = summarize(outcomes, answers, transport)
        summary["wall_s"] = round(time.perf_counter() - started, 1)
        print(json.dumps(summary), flush=True)
        results.append(summary)
    print(
        json.dumps(
            {
                "runs": len(results),
                "median_p50_ms": statistics.median(r["p50_ms"] for r in results),
                "median_p95_ms": statistics.median(r["p95_ms"] for r in results),
                "p50_range_ms": [min(r["p50_ms"] for r in results), max(r["p50_ms"] for r in results)],
                "p95_range_ms": [min(r["p95_ms"] for r in results), max(r["p95_ms"] for r in results)],
                "cache_hit_share": results[-1]["cache_hit_share"],
                "calls": results[-1]["calls"],
                "errors": max(r["errors"] for r in results),
                "answer_mismatches": max(r["answer_mismatches"] for r in results),
            }
        )
    )


class _LiveTransport(httpx.AsyncBaseTransport):
    """A real backend: requests go to `base` over HTTP, with a no-date Slate pinned to the call's day."""

    def __init__(self, base: str):
        self.base = base
        self.requests = 0
        self._inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path in UNRECORDED:
            status, body = UNRECORDED[request.url.path]
            return httpx.Response(status, content=body, headers={"content-type": "application/json"})
        call = _CALL.get()
        params = list(request.url.params.multi_items())
        if request.url.path == "/api/games/slate" and "date" not in request.url.params:
            params = [("date", call.eastern_date), *[p for p in params if p[0] != "fallback"]]
        self.requests += 1
        url = httpx.URL(self.base + request.url.path, params=params)
        forwarded = httpx.Request("GET", url, headers={"Authorization": "Bearer replay"})
        response = await self._inner.handle_async_request(forwarded)
        await response.aread()
        return httpx.Response(response.status_code, content=response.content, headers=response.headers)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    call_log._stdout = lambda line: None  # the server's own per-call log line; this script prints its own
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)

    workload = commands.add_parser("workload", help="Railway JSON log lines -> workload JSONL")
    workload.add_argument("logs", nargs="+")
    workload.add_argument("--out", type=Path, required=True)
    workload.add_argument("--exclude-uid", action="append", default=[], help="a hashed uid to leave out")
    workload.set_defaults(func=cmd_workload)

    for name, func in (("record", cmd_record), ("run", cmd_run)):
        command = commands.add_parser(name)
        command.add_argument("--workload", type=Path, required=True)
        command.add_argument("--since", help="ISO time: replay calls that started at or after it")
        command.add_argument("--until", help="ISO time: replay calls that started before it")
        command.add_argument("--limit", type=int)
        command.set_defaults(func=func)
        if name == "record":
            command.add_argument("--out", type=Path, required=True)
            command.add_argument("--backend", required=True, help="origin, e.g. https://host")
            command.add_argument(
                "--route", action="append", default=[], help="/api/prefix=https://other-origin"
            )
            command.add_argument("--pause-s", type=float, default=1.0, help="wait after each fetch")
        else:
            command.add_argument("--recording", type=Path)
            command.add_argument(
                "--answers", type=Path, help="baseline answers: written if absent, else compared"
            )
            command.add_argument("--runs", type=int, default=5)
            # Calibrated: with 90 ms per request the baseline replays production's week at p50 ~860 ms
            # (usage_report: 861 ms), the MCP-to-backend round trip the edge timings leave out.
            command.add_argument("--network-ms", type=float, default=90.0, help="added to every stub request")
            command.add_argument("--live", help="a real backend origin instead of the recording")
            command.add_argument("--max-gap-s", type=float, default=2.0, help="--live: longest idle wait")

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
