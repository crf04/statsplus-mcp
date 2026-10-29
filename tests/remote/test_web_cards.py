"""The Report Builder's routes over HTTP (crf04/statsplus#382): the web app previews a Card and publishes a
Report with Cards as the signed-in user, against the fixture backend."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy

import httpx
import pytest
from cryptography.fernet import Fernet
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from fixture_api import NOW, TODAY, FixtureTransport, load
from remote.test_firebase import PROJECT_ID, _jwk, _token, keypair  # noqa: F401
from statsplus_mcp.ops.limits import LimiterSettings, RateLimiter
from statsplus_mcp.remote.app import build_remote_server
from statsplus_mcp.remote.clients import InMemoryClientStore
from statsplus_mcp.remote.firebase import StaticJWKS
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.issued_tokens import InMemoryIssuedTokenStore
from statsplus_mcp.remote.settings import RemoteSettings
from statsplus_mcp.server import build_card
from test_reports import CALLS, CARD, DATE, URL, on_off_unavailable

pytestmark = pytest.mark.anyio

ISSUER = "https://mcp.statsplus.test"
WEB = "https://courtai.app"
LOCAL = "http://localhost:3000"
PREVIEW, PUBLISH = "/web/cards/preview", "/web/reports"
BLOCKS = [
    {"id": "lede", "type": "paragraph", "lede": True, "text": "Cade's usage rises when Ivey sits."},
    {"id": "logs", "type": "card", "card": "c1"},
    {"id": "row", "type": "cards", "cards": ["c2", "c3"]},
    {"id": "risks", "type": "callout", "title": "What loses it", "text": "A blowout.", "tone": "warn"},
    {"id": "sources", "type": "sources", "sources": [["Ivey questionable", "https://www.nba.com/injuries"]]},
]


def remote_server(
    public_key,
    transport: FixtureTransport,
    *,
    limiter: RateLimiter | None = None,
    web_origins: tuple[str, ...] | None = (WEB, LOCAL),  # None: the settings' defaults
) -> MCPServer:
    settings = RemoteSettings(
        api_base_url="https://statsplus.test",
        firebase_api_key="web-api-key",
        firebase_project_id=PROJECT_ID,
        database_url="postgresql://unused",
        encryption_key=Fernet.generate_key(),
        issuer_url=ISSUER,
        sheet_filters=True,
        **({} if web_origins is None else {"web_origins": web_origins}),
    )
    return build_remote_server(
        settings=settings,
        grant_store=(grants := InMemoryGrantStore()),
        client_store=InMemoryClientStore(),
        issued_token_store=InMemoryIssuedTokenStore(grants),
        jwks=StaticJWKS({"key-1": _jwk("key-1", public_key)}),
        api_transport=transport,
        limiter=limiter or RateLimiter(LimiterSettings(per_minute=100, per_day=100), clock=NOW.timestamp),
        today=lambda: TODAY,
        clock=NOW.timestamp,
    )


def client_for(server: MCPServer) -> httpx.AsyncClient:
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ISSUER)


@pytest.fixture
def web(keypair):  # noqa: F811 (the fixture imported above)
    _, public_key = keypair

    def build(transport: FixtureTransport, **options) -> httpx.AsyncClient:
        return client_for(remote_server(public_key, transport, **options))

    return build


@pytest.fixture
def signed_in(keypair):  # noqa: F811
    private_key, _ = keypair

    def headers(uid: str = "uid-a", **extra: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {_token(private_key, 'key-1', uid=uid)}", "Origin": WEB, **extra}

    return headers


def limiter(per_minute: int = 100, per_day: int = 100) -> RateLimiter:
    return RateLimiter(LimiterSettings(per_minute=per_minute, per_day=per_day), clock=NOW.timestamp)


def tool_reads(transport: FixtureTransport) -> list[str]:
    """The backend requests a tool's run made: the account gate's profile read and the publish left out."""

    return [
        r.url.path for r in transport.requests if r.url.path not in ("/api/user/profile", "/api/user/reports")
    ]


def calls(*tools: str) -> list[dict]:
    return [{"id": f"c{n}", "tool": tool, "args": CALLS[tool]} for n, tool in enumerate(tools, 1)]


def publish_body(*tools: str, **extra) -> dict:
    return {
        "report": {"title": "Cade without Ivey", "date": DATE, "blocks": BLOCKS},
        "calls": calls(*tools),
        **extra,
    }


# --- who may call -----------------------------------------------------------------------


@pytest.mark.parametrize("path", [PREVIEW, PUBLISH])
@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer ", "Basic dXNlcjpwYXNz", "Bearer not-a-jwt"],
    ids=["missing", "empty", "not bearer", "garbage"],
)
async def test_a_missing_or_unreadable_token_is_refused_before_anything_runs(web, path, authorization):
    transport = FixtureTransport()
    headers = {"Authorization": authorization} if authorization else {}
    async with web(transport) as client:
        response = await client.post(path, json={"tool": "get_injuries", "args": {}}, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert transport.requests == []


@pytest.mark.parametrize(
    "claims",
    [{"aud": "someone-elses-project"}, {"iss": "https://securetoken.google.com/someone-else"}, {"exp": 1}],
    ids=["audience", "issuer", "expired"],
)
async def test_a_token_that_fails_verification_is_refused(web, keypair, claims):  # noqa: F811
    private_key, _ = keypair
    transport = FixtureTransport()
    token = _token(private_key, "key-1", **claims)
    async with web(transport) as client:
        response = await client.post(
            PREVIEW, json={"tool": "get_injuries", "args": {}}, headers={"Authorization": f"Bearer {token}"}
        )

    assert (response.status_code, response.json()["error"]["code"]) == (401, "unauthorized")
    assert transport.requests == []


async def test_a_token_signed_by_another_key_is_refused(web):
    from cryptography.hazmat.primitives.asymmetric import rsa

    forged = _token(rsa.generate_private_key(public_exponent=65537, key_size=2048), "key-1")
    transport = FixtureTransport()
    async with web(transport) as client:
        response = await client.post(
            PREVIEW, json={"tool": "get_injuries", "args": {}}, headers={"Authorization": f"Bearer {forged}"}
        )

    assert response.status_code == 401
    assert transport.requests == []


@pytest.mark.parametrize("path", [PREVIEW, PUBLISH])
async def test_a_waitlisted_account_gets_the_backends_refusal_and_nothing_runs(web, signed_in, path):
    waitlisted = {"error": {"code": "waitlisted", "message": "You are on the waitlist."}}
    transport = FixtureTransport({"/user/profile": lambda request: httpx.Response(403, json=waitlisted)})
    body = (
        {"tool": "get_injuries", "args": {}}
        if path == PREVIEW
        else publish_body("get_injuries", "get_injuries", "get_injuries")
    )
    async with web(transport, limiter=(limits := limiter(per_day=3))) as client:
        response = await client.post(path, json=body, headers=signed_in())

    assert response.status_code == 403
    assert response.json() == {"error": {"code": "waitlisted", "message": "You are on the waitlist."}}
    assert [r.url.path for r in transport.requests] == ["/api/user/profile"]
    assert limits.charge_day("uid-a", 3).allowed  # nothing was charged


WAITLISTED = {"error": {"code": "waitlisted", "message": "You are on the waitlist."}}


class Waitlisting(FixtureTransport):
    """The fixture backend, until `waitlisted` is set: then the waitlist's 403 to every request."""

    waitlisted = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self.waitlisted:
            return await super().handle_async_request(request)
        self.requests.append(request)
        return httpx.Response(403, json=WAITLISTED)


NO_CARDS = {
    "report": {"title": "Notes", "blocks": [{"id": "p", "type": "paragraph", "text": "Words."}]},
    "calls": [],
}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (PREVIEW, {"tool": "get_injuries", "args": {}}),
        (PUBLISH, publish_body("get_injuries", "get_injuries", "get_injuries")),
        (PUBLISH, NO_CARDS),
    ],
    ids=["a preview's call", "a publish's rerun", "the publish itself"],
)
async def test_the_waitlist_met_anywhere_ends_the_accounts_admission_to_cached_cards(
    web, signed_in, path, body
):
    transport = Waitlisting()
    matchup = {"tool": "get_matchup", "args": CALLS["get_matchup"]}
    async with web(transport) as client:
        warm = await client.post(PREVIEW, json=matchup, headers=signed_in())
        transport.waitlisted = True
        refused = await client.post(path, json=body, headers=signed_in())
        start = len(transport.requests)
        cached = await client.post(PREVIEW, json=matchup, headers=signed_in())

    assert warm.status_code == 200
    assert (refused.status_code, refused.json()) == (403, WAITLISTED)
    assert (cached.status_code, cached.json()) == (403, WAITLISTED)
    assert [r.url.path for r in transport.requests[start:]] == ["/api/user/profile"]


RATE_LIMITED = {"error": {"code": "rate_limited", "message": "Slow down."}}


class WaitlistedMidRequest(FixtureTransport):
    """The fixture backend until `waitlist_at` names a request; from it on, the account is waitlisted.
    `/injuries` answers its rate limit meanwhile when `rate_limit_injuries` is set."""

    waitlist_at: Callable[[httpx.Request], bool] = staticmethod(lambda request: False)
    rate_limit_injuries = False
    waitlisted = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.waitlisted = self.waitlisted or self.waitlist_at(request)
        if self.rate_limit_injuries and request.url.path == "/api/injuries":
            self.requests.append(request)
            return httpx.Response(429, json=RATE_LIMITED, headers={"Retry-After": "3"})
        if self.waitlisted:
            self.requests.append(request)
            return httpx.Response(403, json=WAITLISTED)
        return await super().handle_async_request(request)


def is_path(path: str) -> Callable[[httpx.Request], bool]:
    return lambda request: request.url.path == path


def is_on_off_comparison(request: httpx.Request) -> bool:
    """get_on_off's second read, Jokić on the floor, which the tool answers around when it fails."""

    return request.url.path == "/api/on_off" and request.url.params.get_list("on[]") == ["203999"]


@pytest.mark.parametrize(
    ("path", "body", "waitlist_at", "rate_limit_injuries"),
    [
        pytest.param(
            PUBLISH,
            publish_body("get_injuries", "get_on_off", "get_injuries"),
            is_path("/api/on_off"),
            True,
            id="a rerun after another the backend rate limited",
        ),
        pytest.param(
            PREVIEW,
            {"tool": "get_on_off", "args": CALLS["get_on_off"]},
            is_on_off_comparison,
            False,
            id="a read the tool answers around",
        ),
    ],
)
async def test_the_waitlist_outranks_any_other_answer_and_ends_the_accounts_admission(
    web, signed_in, path, body, waitlist_at, rate_limit_injuries
):
    transport = WaitlistedMidRequest()
    matchup = {"tool": "get_matchup", "args": CALLS["get_matchup"]}
    async with web(transport) as client:
        warm = await client.post(PREVIEW, json=matchup, headers=signed_in())
        transport.waitlist_at, transport.rate_limit_injuries = waitlist_at, rate_limit_injuries
        refused = await client.post(path, json=body, headers=signed_in())
        start = len(transport.requests)
        cached = await client.post(PREVIEW, json=matchup, headers=signed_in())

    assert warm.status_code == 200
    assert (refused.status_code, refused.json()) == (403, WAITLISTED)
    assert (cached.status_code, cached.json()) == (403, WAITLISTED)
    assert [r.url.path for r in transport.requests[start:]] == ["/api/user/profile"]


async def test_every_backend_request_carries_the_callers_own_token(web, keypair):  # noqa: F811
    private_key, _ = keypair
    token = _token(private_key, "key-1", uid="uid-a")
    transport = FixtureTransport()
    async with web(transport) as client:
        response = await client.post(
            PREVIEW,
            json={"tool": "get_on_off", "args": CALLS["get_on_off"]},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert {r.headers["Authorization"] for r in transport.requests} == {f"Bearer {token}"}


async def test_a_call_after_a_web_request_does_not_run_as_its_user(keypair, signed_in):  # noqa: F811
    _, public_key = keypair
    transport = FixtureTransport()
    server = remote_server(public_key, transport)
    async with client_for(server) as client:
        previewed = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())
    start = len(transport.requests)
    result = await server.call_tool("get_injuries", {})

    assert previewed.status_code == 200
    assert result.is_error
    assert result.content[0].text == (
        "CourtAI sign-in is required or was revoked: No signed-in CourtAI grant for this request."
    )
    assert transport.requests[start:] == []


async def test_each_request_writes_one_call_log_line_as_a_tool_call_does(web, signed_in, capsys):
    async with web(FixtureTransport(), limiter=limiter(per_minute=1)) as client:
        for _ in range(2):
            await client.post(
                PREVIEW, json={"tool": "get_injuries", "args": {"date": DATE}}, headers=signed_in()
            )
        await client.post(PUBLISH, json=NO_CARDS, headers=signed_in("uid-b"))
        await client.post(
            PREVIEW, json={"tool": "get_injuries", "args": {"date": "April 10"}}, headers=signed_in()
        )

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [
        (
            line["tool"],
            line["uid"],
            line["arguments"],
            line["backend_calls"],
            line["cache_hit"],
            line["outcome"],
        )
        for line in lines
    ] == [
        ("web_preview", "c1b41cff14418523", {"tool": "get_injuries", "args": {"date": DATE}}, 2, False, "ok"),
        (
            "web_preview",
            "c1b41cff14418523",
            {"tool": "get_injuries", "args": {"date": DATE}},
            0,
            False,
            "limit",
        ),
        (
            "web_publish",
            "482010b2fa2049d7",
            {
                "title_chars": 5,
                "blocks": 1,
                "calls": 0,
                "tools": {},
                "show_author": False,
                "listed": False,
                "notes_chars": 0,
            },
            2,
            False,
            "ok",
        ),
        (
            "web_preview",
            "c1b41cff14418523",
            {"tool": "get_injuries", "args": {"date": "April 10"}},
            0,
            False,
            "error",
        ),
    ]
    assert all(line["latency_ms"] >= 0 and line["response_size"] > 0 for line in lines)


# --- request bodies -------------------------------------------------------------------------


def chunks(body: bytes, count: int, pulled: list[int]):
    size = len(body) // count + 1

    async def stream():
        for start in range(0, len(body), size):
            pulled.append(start)
            yield body[start : start + size]

    return stream()


@pytest.mark.parametrize(("path", "cap"), [(PREVIEW, 32 * 1024), (PUBLISH, 2 * 1024 * 1024)])
@pytest.mark.parametrize("streamed", [False, True], ids=["one chunk", "streamed"])
async def test_a_body_over_its_routes_cap_is_refused_before_sign_in_or_reading_it_all(
    web, path, cap, streamed
):
    body = b'{"padding": "' + b"x" * (4 * cap) + b'"}'
    pulled: list[int] = []
    transport = FixtureTransport()
    async with web(transport) as client:
        response = await client.post(
            path,
            content=chunks(body, 16, pulled) if streamed else body,
            headers={"Content-Type": "application/json", "Origin": WEB},
        )

    assert response.status_code == 413
    assert response.json() == {
        "error": {
            "code": "payload_too_large",
            "message": f"The request body is over {cap} bytes.",
            "details": {"max_bytes": cap},
        }
    }
    assert response.headers["access-control-allow-origin"] == WEB
    if streamed:
        assert len(pulled) < 16
    assert transport.requests == []


async def test_a_publish_past_the_previews_cap_is_read(web, signed_in):
    paragraphs = [{"id": f"p{n}", "type": "paragraph", "text": "word " * 300} for n in range(30)]
    body = {"report": {"title": "Long notes", "blocks": paragraphs}, "calls": []}
    async with web(FixtureTransport()) as client:
        response = await client.post(PUBLISH, json=body, headers=signed_in())

    assert len(json.dumps(body)) > 32 * 1024
    assert response.status_code == 201, response.text


@pytest.mark.parametrize(
    "content",
    [
        '{"tool": "query_game_logs", "args": {"player": "Cade Cunningham", "line": NaN}}',
        '{"tool": "query_game_logs", "args": {"player": "Cade Cunningham", "line": Infinity}}',
        "[" * 16000 + "]" * 16000,
        "not json",
    ],
    ids=["NaN", "Infinity", "nested past the parser's depth", "not json"],
)
async def test_a_body_that_is_not_json_is_invalid(web, signed_in, content):
    transport = FixtureTransport()
    async with web(transport) as client:
        response = await client.post(PREVIEW, content=content, headers=signed_in())

    assert response.status_code == 400
    assert response.json() == {
        "error": {"code": "invalid_input", "message": "The request body must be JSON."}
    }
    assert transport.requests == []


# --- CORS -----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [PREVIEW, PUBLISH])
@pytest.mark.parametrize("origin", [WEB, LOCAL])
async def test_a_preflight_from_a_web_origin_is_answered_without_a_token(web, path, origin):
    async with web(FixtureTransport()) as client:
        response = await client.options(
            path,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization, content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert "POST" in response.headers["access-control-allow-methods"]
    allowed = {h.strip().lower() for h in response.headers["access-control-allow-headers"].split(",")}
    assert {"authorization", "content-type"} <= allowed


@pytest.mark.parametrize(
    "origin", ["https://courtai.app", "https://www.courtai.app", "https://staging.courtai.app"]
)
async def test_the_web_apps_own_origins_are_admitted_by_default(web, origin):
    async with web(FixtureTransport(), web_origins=None) as client:
        response = await client.options(
            PREVIEW,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization, content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


async def test_a_preflight_from_any_other_origin_is_refused(web):
    async with web(FixtureTransport()) as client:
        response = await client.options(
            PREVIEW,
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization",
            },
        )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


async def test_an_answer_names_its_web_origin_and_exposes_retry_after(web, signed_in):
    async with web(FixtureTransport(), limiter=limiter(per_minute=1)) as client:
        allowed = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())
        limited = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())

    for response in (allowed, limited):
        assert response.headers["access-control-allow-origin"] == WEB
        assert response.headers["access-control-expose-headers"] == "Retry-After"
    assert limited.headers["retry-after"] == "60"


async def test_an_answer_to_any_other_origin_names_none(web, signed_in):
    async with web(FixtureTransport()) as client:
        response = await client.post(
            PREVIEW,
            json={"tool": "get_injuries", "args": {}},
            headers=signed_in(Origin="https://evil.example"),
        )

    assert "access-control-allow-origin" not in response.headers


# --- preview --------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", list(CALLS))
async def test_a_preview_returns_the_call_and_the_card_the_tool_draws(web, signed_in, call, tool):
    transport, direct_transport = FixtureTransport(), FixtureTransport()
    direct = await call(tool, CALLS[tool], sheet_filters=True, via=direct_transport)
    async with web(transport) as client:
        response = await client.post(PREVIEW, json={"tool": tool, "args": CALLS[tool]}, headers=signed_in())

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["call"] == {"tool": tool, "args": CALLS[tool]}
    assert answer["card"] == CARD[tool]
    assert answer["html"] == build_card(CARD[tool])
    assert answer["structured"] == direct.structured_content
    card_meta = {k: v for k, v in (direct.meta or {}).items() if k != "io.modelcontextprotocol/serverInfo"}
    assert answer["meta"] == (card_meta or None)
    assert (answer["publishable"], answer.get("unpublishable")) == (True, None)
    assert tool_reads(transport) == [r.url.path for r in direct_transport.requests]


PARTLY_UNAVAILABLE = (
    "is partly unavailable right now, so its card would show the missing part as unavailable for good; try "
    "again later or drop it."
)


async def test_a_partly_unavailable_card_is_drawn_and_said_to_be_unpublishable(web, signed_in):
    preview = {"tool": "get_on_off", "args": CALLS["get_on_off"]}
    async with web(FixtureTransport(on_off_unavailable(comparison_only=True))) as client:
        response = await client.post(PREVIEW, json=preview, headers=signed_in())

    assert response.status_code == 200, response.text
    answer = response.json()
    assert (answer["card"], answer["structured"]["compare"]["status"]) == ("on-off", "unavailable")
    assert (answer["publishable"], answer["unpublishable"]) == (
        False,
        {"code": "unavailable", "message": f"Call preview (get_on_off) {PARTLY_UNAVAILABLE}"},
    )


async def test_a_preview_the_shared_cache_answers_logs_a_cache_hit(web, signed_in, capsys):
    preview = {"tool": "get_matchup", "args": CALLS["get_matchup"]}
    async with web(FixtureTransport()) as client:
        for _ in range(2):
            await client.post(PREVIEW, json=preview, headers=signed_in())

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(line["backend_calls"], line["cache_hit"]) for line in lines] == [(4, False), (0, True)]


async def test_a_filter_set_preview_returns_the_converted_call_and_sends_the_same_ranks(web, signed_in, call):
    filter_set = {
        "player_name": "Cade Cunningham",
        "line_type": "FG3M",
        "teams_against[]": ["sheet:play_types:PRBallHandler:PTS", "OPP_PTS"],
        "rank_filter[]": ["1,8", 10],
        "players_on[]": ["Jalen Duren"],
        "self_filters[USG_PCT]": "0.2,0.5",
    }
    args = {
        "player": "Cade Cunningham",
        "market": "3PM",
        "with": ["Jalen Duren"],
        "vs": [
            {"row": "sheet:play_types:PRBallHandler:PTS", "ranks": [23, 30]},
            {"filter": "Traditional: Points allowed", "ranks": [21, 30]},
        ],
        "stats": [{"stat": "USG%", "min": 0.2, "max": 0.5}],
    }
    transport = FixtureTransport()
    async with web(transport) as client:
        response = await client.post(
            PREVIEW, json={"tool": "query_game_logs", "filter_set": filter_set}, headers=signed_in()
        )

    assert response.status_code == 200, response.text
    assert response.json()["call"] == {"tool": "query_game_logs", "args": args}
    sent = transport.game_log_params()[0]
    assert [v for k, v in sent if k == "teams_against[]"] == ["sheet:play_types:PRBallHandler:PTS", "OPP_PTS"]
    assert [v for k, v in sent if k == "rank_filter[]"] == ["1,8", "1,10"]
    assert ("self_filters[USG_PCT]", "0.2,0.5") in sent
    assert ("players_on[]", "Jalen Duren") in sent


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (
            {
                "tool": "query_game_logs",
                "filter_set": {"player_name": "Cade Cunningham", "playstyle_RTG_min": 80},
            },
            "playstyle_RTG_min",
        ),
        (
            {
                "tool": "query_game_logs",
                "filter_set": {"player_name": "Cade Cunningham", "self_filters[PLAYTYPE_RTG]": "80,120"},
            },
            "self_filters[PLAYTYPE_RTG]",
        ),
    ],
    ids=["playtype rating", "playtype rating stat"],
)
async def test_a_filter_set_filter_a_card_cannot_use_is_refused_naming_its_field(web, signed_in, body, field):
    transport = FixtureTransport()
    async with web(transport) as client:
        response = await client.post(PREVIEW, json=body, headers=signed_in())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert response.json()["error"]["details"] == {"field": field}
    assert transport.requests == []


@pytest.mark.parametrize("location", [{}, ["Home"]], ids=["object", "list"])
async def test_a_filter_set_value_of_the_wrong_type_is_invalid_naming_its_field(web, signed_in, location):
    transport = FixtureTransport()
    body = {
        "tool": "query_game_logs",
        "filter_set": {"player_name": "Cade Cunningham", "location_filter": location},
    }
    async with web(transport) as client:
        response = await client.post(PREVIEW, json=body, headers=signed_in())

    assert response.status_code == 400
    assert response.json()["error"] == {
        "code": "invalid_input",
        "message": f"location_filter must be Home, Away or Both, got {location!r}.",
        "details": {"field": "location_filter"},
    }
    assert transport.requests == []


HUGE = "9" * 5000


@pytest.mark.parametrize(
    ("filter_set", "field"),
    [
        ({"line": 10**400}, "line"),
        ({"line": 1e300}, "line"),
        ({"line": HUGE}, "line"),
        ({"game_filter": 10**400}, "game_filter"),
        ({"game_filter": 1e300}, "game_filter"),
        ({"game_filter": HUGE}, "game_filter"),
        ({"minutes_filter": f"0,{HUGE}"}, "minutes_filter"),
        ({"self_filters[PTS]": f"0,{HUGE}"}, "self_filters[PTS]"),
        ({"self_filters[PTS]": "0,1e300"}, "self_filters[PTS]"),
        ({"teams_against[]": ["OPP_PTS"], "rank_filter[]": [10**400]}, "rank_filter[]"),
        ({"teams_against[]": ["OPP_PTS"], "rank_filter[]": [HUGE]}, "rank_filter[]"),
        ({"teams_against[]": ["OPP_PTS"], "rank_filter[]": [f"1,{HUGE}"]}, "rank_filter[]"),
    ],
    ids=[
        "line integer",
        "line float",
        "line digits",
        "last N integer",
        "last N float",
        "last N digits",
        "minutes digits",
        "stat digits",
        "stat float",
        "rank integer",
        "rank digits",
        "rank range digits",
    ],
)
async def test_a_huge_number_in_a_filter_set_is_invalid_naming_its_field(web, signed_in, filter_set, field):
    transport = FixtureTransport()
    body = {"tool": "query_game_logs", "filter_set": {"player_name": "Cade Cunningham", **filter_set}}
    async with web(transport) as client:
        response = await client.post(PREVIEW, json=body, headers=signed_in())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert response.json()["error"]["details"] == {"field": field}
    assert transport.requests == []


@pytest.mark.parametrize(
    "body",
    [
        {"tool": "get_injury_scenarios", "args": {}},
        {"tool": "get_injuries"},
        {"tool": "get_matchup", "filter_set": {"player_name": "Cade Cunningham"}},
        {"tool": "get_rotation", "args": {"game": "DET @ CHA", "date": DATE, "last_n": 99}},
        {"tool": "get_injuries", "args": {"date": "April 10"}},
    ],
    ids=["not a card tool", "no args", "filter set for another tool", "args the tool refuses", "bad date"],
)
async def test_input_the_tool_would_refuse_is_invalid_and_uncharged(web, signed_in, body):
    transport = FixtureTransport()
    async with web(transport, limiter=(limits := limiter(per_day=1))) as client:
        response = await client.post(PREVIEW, json=body, headers=signed_in())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert transport.requests == []
    assert limits.allow("uid-a").allowed


def _unavailable_on_off(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json=load("on-off-den-jokic-off.json") | {"status": "unavailable", "cached_at": None, "players": []},
    )


@pytest.mark.parametrize(
    ("tool", "args", "overrides", "code", "details"),
    [
        ("query_game_logs", {"player": "Cade Cunningham", "from_date": "Jan 2"}, {}, "call_failed", None),
        (
            "get_rotation",
            {"player": "Jalen Williams"},
            {},
            "needs_choice",
            {
                "choices": [
                    {"name": "Jalen Williams", "team": "DEN"},
                    {"name": "Jalen Williams", "team": "OKC"},
                ]
            },
        ),
        ("get_rotation", {"team": "DET"}, {}, "no_card", None),
        ("get_matchup", {"game": "DET @ CHA", "date": DATE}, {}, "no_card", None),
        (
            "get_on_off",
            {"team": "Nuggets", "off": ["Nikola Jokic"]},
            {"/on_off": _unavailable_on_off},
            "unavailable",
            None,
        ),
        (
            "get_injuries",
            {"date": DATE},
            {
                "/injuries": lambda r: httpx.Response(
                    500, json={"error": {"code": "internal", "message": "Boom."}}
                )
            },
            "call_failed",
            None,
        ),
        (
            "get_injuries",
            {"date": DATE},
            {
                "/injuries": lambda r: httpx.Response(
                    503, json={"error": {"code": "provider_unavailable", "message": "Down."}}
                )
            },
            "unavailable",
            None,
        ),
    ],
    ids=[
        "failed",
        "needs a choice",
        "no card (team view)",
        "no card (no player)",
        "unavailable",
        "backend error",
        "provider down",
    ],
)
async def test_a_preview_that_draws_no_card_returns_publish_reports_reason(
    web, signed_in, tool, args, overrides, code, details
):
    async with web(FixtureTransport(overrides)) as client:
        response = await client.post(PREVIEW, json={"tool": tool, "args": args}, headers=signed_in())

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert error.get("details") == details
    assert error["message"].startswith(f"Call preview ({tool}) ")


# --- limits ----------------------------------------------------------------------------------


async def test_each_preview_counts_once_against_the_daily_limit(web, signed_in):
    transport = FixtureTransport()
    async with web(transport, limiter=limiter(per_day=2)) as client:
        answers = [
            await client.post(
                PREVIEW, json={"tool": "get_injuries", "args": {"date": DATE}}, headers=signed_in()
            )
            for _ in range(3)
        ]
        other_user = await client.post(
            PREVIEW, json={"tool": "get_injuries", "args": {"date": DATE}}, headers=signed_in("uid-b")
        )

    assert [a.status_code for a in answers] == [200, 200, 429]
    assert answers[2].headers["retry-after"] == "86400"
    assert answers[2].json()["error"] == {
        "code": "rate_limited",
        "message": "CourtAI MCP day limit reached (2 calls per day); try again in 86400s.",
        "details": {"window": "day", "limit": 2},
    }
    assert other_user.status_code == 200  # limits are the verified uid's own
    assert tool_reads(transport) == ["/api/injuries"] * 3


async def test_each_preview_counts_against_the_per_minute_limit(web, signed_in):
    async with web(FixtureTransport(), limiter=limiter(per_minute=1)) as client:
        first = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())
        second = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())

    assert (first.status_code, second.status_code) == (200, 429)
    assert second.json()["error"]["details"] == {"window": "minute", "limit": 1}


async def test_each_publish_rerun_counts_against_the_daily_limit(web, signed_in):
    async with web(FixtureTransport(), limiter=limiter(per_day=4)) as client:
        published = await client.post(
            PUBLISH, json=publish_body("query_game_logs", "get_on_off", "get_matchup"), headers=signed_in()
        )
        last = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())
        over = await client.post(PREVIEW, json={"tool": "get_injuries", "args": {}}, headers=signed_in())

    assert published.status_code == 201, published.text
    assert (last.status_code, over.status_code) == (200, 429)


async def test_a_day_too_short_for_every_rerun_refuses_the_publish_before_any_runs(web, signed_in):
    transport = FixtureTransport()
    async with web(transport, limiter=limiter(per_day=2)) as client:
        response = await client.post(
            PUBLISH, json=publish_body("query_game_logs", "get_on_off", "get_matchup"), headers=signed_in()
        )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "86400"
    assert response.json()["error"] == {
        "code": "rate_limited",
        "message": "Its 3 card calls would pass your daily limit of 2 CourtAI calls; try again in 86400s, or "
        "publish fewer cards.",
        "details": {"window": "day", "limit": 2},
    }
    assert tool_reads(transport) == []
    assert transport.report_bodies() == []


# --- publish ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("show_author", "listed"), [(False, False), (True, False), (False, True)])
async def test_publish_posts_what_publish_report_would_with_origin_builder(
    web, signed_in, call, show_author, listed
):
    body = publish_body(
        "query_game_logs", "get_on_off", "get_matchup", show_author=show_author, listed=listed
    )
    tool_transport, transport = FixtureTransport(), FixtureTransport()
    published = await call("publish_report", deepcopy(body), sheet_filters=True, via=tool_transport)
    assert published.structured_content["published"] is True
    async with web(transport) as client:
        response = await client.post(PUBLISH, json=body, headers=signed_in())

    assert response.status_code == 201, response.text
    assert response.json() == {"report": {"id": "k3x9q2mtzr", "url": URL}}
    [tool_body] = tool_transport.report_bodies()
    assert transport.report_bodies() == [{**tool_body, "origin": "builder"}]


async def test_a_report_with_no_cards_posts_straight_to_the_backend(web, signed_in):
    transport = FixtureTransport()
    report = {"title": "Notes", "blocks": [{"id": "p", "type": "paragraph", "text": "Plain words."}]}
    async with web(transport) as client:
        response = await client.post(PUBLISH, json={"report": report, "calls": []}, headers=signed_in())

    assert response.status_code == 201
    assert transport.report_bodies() == [
        {
            "report": {**report, "opening": []},  # publish_report's own body: an empty opening is sent
            "calls": [],
            "cards": {},
            "show_author": False,
            "listed": False,
            "origin": "builder",
        }
    ]
    assert tool_reads(transport) == []


async def test_a_rerun_that_draws_no_card_refuses_the_publish_naming_the_call(web, signed_in):
    transport = FixtureTransport()
    body = publish_body("query_game_logs", "get_on_off", "get_matchup")
    body["calls"][2]["args"] = {"player": "Jalen Williams"}
    body["calls"][2]["tool"] = "get_rotation"
    async with web(transport) as client:
        response = await client.post(PUBLISH, json=body, headers=signed_in())

    assert response.status_code == 422
    error = response.json()["error"]
    assert (error["code"], error["details"]["call"]) == ("needs_choice", "c3")
    assert transport.report_bodies() == []


async def test_a_partly_unavailable_card_refuses_the_publish_naming_the_call(web, signed_in):
    transport = FixtureTransport(on_off_unavailable(comparison_only=True))
    async with web(transport) as client:
        response = await client.post(
            PUBLISH, json=publish_body("query_game_logs", "get_on_off", "get_matchup"), headers=signed_in()
        )

    assert response.status_code == 422, response.text
    assert response.json()["error"] == {
        "code": "unavailable",
        "message": f"Call c2 (get_on_off) {PARTLY_UNAVAILABLE}",
        "details": {"call": "c2"},
    }
    assert transport.report_bodies() == []


async def test_a_call_with_args_its_tool_refuses_is_invalid_naming_the_call(web, signed_in):
    transport = FixtureTransport()
    body = publish_body("query_game_logs", "get_on_off", "get_injuries")
    body["calls"][2]["args"] = {"date": "April 10"}
    async with web(transport) as client:
        response = await client.post(PUBLISH, json=body, headers=signed_in())

    assert response.status_code == 400
    assert response.json()["error"] == {
        "code": "invalid_input",
        "message": "Call c3 (get_injuries) has invalid args: date must be YYYY-MM-DD, got 'April 10'.",
        "details": {"call": "c3"},
    }
    assert transport.requests == []


async def test_a_report_whose_cards_name_no_call_is_invalid(web, signed_in):
    transport = FixtureTransport()
    body = publish_body("query_game_logs", "get_on_off")  # the `cards` block names c3
    async with web(transport) as client:
        response = await client.post(PUBLISH, json=body, headers=signed_in())

    assert response.status_code == 400
    assert response.json()["error"]["details"] == {
        "problems": ["blocks[2] card 'c3' names no call in `calls`"]
    }
    assert transport.requests == []


@pytest.mark.parametrize(
    ("status", "code", "headers"),
    [
        (409, "handle_required", {}),
        (429, "listed_limit", {"Retry-After": "3600"}),
        (400, "invalid_input", {}),
        (403, "waitlisted", {}),
    ],
)
async def test_the_backends_refusal_of_the_publish_passes_through(web, signed_in, status, code, headers):
    refusal = {"error": {"code": code, "message": "Refused.", "details": {"field": "listed"}}}
    transport = FixtureTransport(
        {"/user/reports": lambda r: httpx.Response(status, json=refusal, headers=headers)}
    )
    async with web(transport) as client:
        response = await client.post(
            PUBLISH,
            json=publish_body("query_game_logs", "get_on_off", "get_matchup", listed=True),
            headers=signed_in(),
        )

    assert response.status_code == status
    assert response.json() == refusal
    assert response.headers.get("retry-after") == headers.get("Retry-After")
