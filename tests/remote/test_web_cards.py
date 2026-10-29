"""The Report Builder's routes over HTTP (crf04/statsplus#382): the web app previews a Card and publishes a
Report with Cards as the signed-in user, against the fixture backend."""

from __future__ import annotations

from copy import deepcopy

import httpx
import pytest
from cryptography.fernet import Fernet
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
from test_reports import CALLS, CARD, DATE, URL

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


@pytest.fixture
def web(keypair):  # noqa: F811 (the fixture imported above)
    _, public_key = keypair

    def build(transport: FixtureTransport, *, limiter: RateLimiter | None = None) -> httpx.AsyncClient:
        settings = RemoteSettings(
            api_base_url="https://statsplus.test",
            firebase_api_key="web-api-key",
            firebase_project_id=PROJECT_ID,
            database_url="postgresql://unused",
            encryption_key=Fernet.generate_key(),
            issuer_url=ISSUER,
            sheet_filters=True,
            web_origins=(WEB, LOCAL),
        )
        server = build_remote_server(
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
        app = server.streamable_http_app(
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ISSUER)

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
    assert tool_reads(transport) == [r.url.path for r in direct_transport.requests]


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
    ],
    ids=[
        "failed",
        "needs a choice",
        "no card (team view)",
        "no card (no player)",
        "unavailable",
        "backend error",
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
