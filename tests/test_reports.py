"""publish_report: a report's card calls rerun as the caller, then posted to /user/reports (crf04/statsplus#342)."""

from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest
from mcp import Client

from conftest import APPS
from fixture_api import NOW, FixtureTransport, make_api
from parity import missing_from_text
from statsplus_mcp.ops.limits import LimitDecision, LimiterSettings, RateLimiter
from statsplus_mcp.results import ToolOutput
from statsplus_mcp.tools import reports

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
URL = "https://courtai.app/reports/k3x9q2mtzr"
# One call per card tool, each with arguments that exercise its own adaptation: query_game_logs' `with`
# alias and default market, get_injuries' omitted date (today, US Eastern), get_rotation's game view.
CALLS = {
    "query_game_logs": {
        "player": "Cade Cunningham",
        "vs": [{"filter": "Play type: PnR ball handler", "ranks": [1, 8]}],
        "with": ["Jalen Duren"],
        "stats": [{"stat": "PTS", "min": 20}],
        "date": DATE,
    },
    "get_on_off": {"team": "Nuggets", "off": ["Nikola Jokic"]},
    "get_matchup": {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"},
    "get_rotation": {"game": "DET @ CHA", "date": DATE},
    "get_injuries": {},
}
CARD = {
    "query_game_logs": "game-logs",
    "get_on_off": "on-off",
    "get_matchup": "matchup",
    "get_rotation": "rotation",
    "get_injuries": "injuries",
}


def text_of(result) -> str:
    return result.content[0].text


def report(*cards: str, **item) -> dict:
    return {
        "title": "Injury brief: April 10",
        "date": DATE,
        "opening": ["Two games, one spot worth a look."],
        "skill": {"name": "CourtAI injury brief", "url": "https://courtai.app/connect"},
        "footnote": "A spot is a place to look, not a pick.",
        "tabs": [
            {
                "title": "Spots",
                "layout": "rows",
                "items": [
                    {
                        "title": "Cade Cunningham points",
                        "tag": "lean",
                        "subtitle": "DET @ CHA",
                        "key": "Beat 6 of 11 <b>without</b> Duren",
                        "body": ["His usage rises when Ivey sits."],
                        "bullets": [["Line", "27.5 at PrizePicks"]],
                        "watch": "Ivey's status at 5 pm ET.",
                        "cards": list(cards),
                        "sources": [["Ivey questionable", "https://www.nba.com/injuries"]],
                        **item,
                    }
                ],
            }
        ],
    }


def call_list(*tools: str) -> list[dict]:
    return [{"id": f"c{n}", "tool": tool, "args": CALLS[tool]} for n, tool in enumerate(tools, 1)]


def publish_args(*tools: str, show_author: bool = False, **extra) -> dict:
    calls = call_list(*tools)
    return {
        "report": report(*(c["id"] for c in calls)),
        "calls": calls,
        "show_author": show_author,
        **extra,
    }


def backend_reads(transport: FixtureTransport) -> list[tuple[str, str]]:
    return [(r.method, str(r.url)) for r in transport.requests if r.url.path != "/api/user/reports"]


def refusing(status: int, code: str, message: str, headers: dict | None = None) -> FixtureTransport:
    body = {"error": {"code": code, "message": message}}
    return FixtureTransport(
        {"/user/reports": lambda request: httpx.Response(status, json=body, headers=headers)}
    )


# --- publishing -------------------------------------------------------------------


async def test_publish_posts_the_report_its_reruns_and_each_cards_html_and_returns_the_link(
    call, transport, server_for
):
    arguments = publish_args(*CALLS, show_author=True)
    result = await call("publish_report", arguments)

    assert not result.is_error, text_of(result)
    assert result.structured_content == {
        "published": True,
        "id": "k3x9q2mtzr",
        "url": URL,
        "listed": False,
    }
    assert f"Published the CourtAI report k3x9q2mtzr: {URL}" in text_of(result)
    assert "Give the user this link" in text_of(result)

    [body] = transport.report_bodies()
    assert set(body) == {"report", "calls", "cards", "show_author", "listed"}
    assert body["report"] == arguments["report"]  # every field the contract names, as given
    assert body["show_author"] is True
    assert body["listed"] is False
    assert [(c["id"], c["tool"], c["card"]) for c in body["calls"]] == [
        ("c1", "query_game_logs", "game-logs"),
        ("c2", "get_on_off", "on-off"),
        ("c3", "get_matchup", "matchup"),
        ("c4", "get_rotation", "rotation"),
        ("c5", "get_injuries", "injuries"),
    ]
    for posted, given in zip(body["calls"], arguments["calls"], strict=True):
        assert set(posted) == {"id", "tool", "args", "structured", "card"}  # none of these has card `_meta`
        assert posted["args"] == given["args"]
    async with Client(server_for(transport), extensions=[APPS]) as client:
        served = {
            card: (await client.read_resource(f"ui://statsplus/{card}.html")).contents[0].text
            for card in CARD.values()
        }
    assert body["cards"] == served


async def test_optional_report_fields_left_out_are_not_posted(call, transport):
    minimal = {"title": "Slate notes", "tabs": [{"title": "Games", "layout": "tiles"}]}
    result = await call("publish_report", {"report": minimal, "calls": []})

    assert result.structured_content["published"] is True
    assert transport.report_bodies() == [
        {
            "report": {
                "title": "Slate notes",
                "opening": [],
                "tabs": [{"title": "Games", "layout": "tiles", "items": []}],
            },
            "calls": [],
            "cards": {},
            "show_author": False,
            "listed": False,
        }
    ]


@pytest.mark.parametrize("tool", list(CALLS))
async def test_a_rerun_sends_the_requests_and_keeps_the_answer_the_direct_call_gives(call, tool):
    direct_transport, publish_transport = FixtureTransport(), FixtureTransport()
    direct = await call(tool, CALLS[tool], via=direct_transport)
    published = await call("publish_report", publish_args(tool), via=publish_transport)

    assert published.structured_content["published"] is True
    assert backend_reads(publish_transport) == backend_reads(direct_transport)
    [posted] = publish_transport.report_bodies()[0]["calls"]
    assert posted["structured"] == direct.structured_content
    # The card's own `_meta`; the SDK adds its server info to every result.
    card_meta = {k: v for k, v in (direct.meta or {}).items() if k != "io.modelcontextprotocol/serverInfo"}
    assert posted.get("meta") == (card_meta or None)


async def test_a_rerun_without_a_date_reads_today_us_eastern_as_the_tool_does(call, transport):
    await call("publish_report", publish_args("get_injuries"))
    assert transport.injuries_params() == [{"date": "2026-09-24"}]


async def test_each_distinct_card_is_posted_once(call, transport):
    calls = [
        {"id": "pts", "tool": "query_game_logs", "args": CALLS["query_game_logs"]},
        {"id": "reb", "tool": "query_game_logs", "args": {**CALLS["query_game_logs"], "market": "REB"}},
        {"id": "last-5", "tool": "query_game_logs", "args": {"player": "Cade Cunningham", "last_n": 5}},
        {"id": "report", "tool": "get_injuries", "args": {"date": DATE}},
    ]
    result = await call("publish_report", {"report": report("pts", "reb", "last-5"), "calls": calls})

    assert result.structured_content["published"] is True
    [body] = transport.report_bodies()
    assert list(body["cards"]) == ["game-logs", "injuries"]
    assert [c["card"] for c in body["calls"]] == ["game-logs", "game-logs", "game-logs", "injuries"]


async def test_a_38_card_report_publishes_under_the_size_cap(call, transport):
    calls = [
        {"id": f"logs-{n}", "tool": "query_game_logs", "args": {"player": "Cade Cunningham", "last_n": n}}
        for n in range(1, 31)
    ] + [
        {
            "id": f"matchup-{market.lower()}",
            "tool": "get_matchup",
            "args": {**CALLS["get_matchup"], "market": market},
        }
        for market in ("PTS", "REB", "AST", "3PM")
    ]
    calls += [
        {"id": "on-off", "tool": "get_on_off", "args": CALLS["get_on_off"]},
        {"id": "rotation", "tool": "get_rotation", "args": CALLS["get_rotation"]},
        {"id": "injuries", "tool": "get_injuries", "args": {"date": DATE}},
        {"id": "injuries-det", "tool": "get_injuries", "args": {"date": DATE, "team": "DET"}},
    ]
    assert len(calls) == 38
    tiles = [{"title": f"Card {n}", "cards": [c["id"] for c in calls[n : n + 8]]} for n in range(0, 38, 8)]
    document = {"title": "Every card", "tabs": [{"title": "Games", "layout": "tiles", "items": tiles}]}

    # At the default caps, 20 a minute and 300 a day: the reruns count against the day only.
    default_caps = RateLimiter(LimiterSettings(per_minute=20, per_day=300))
    result = await call("publish_report", {"report": document, "calls": calls}, limiter=default_caps)

    assert result.structured_content == {
        "published": True,
        "id": "k3x9q2mtzr",
        "url": URL,
        "listed": False,
    }
    [request] = [r for r in transport.requests if r.url.path == "/api/user/reports"]
    body = json.loads(request.content)
    assert [c["id"] for c in body["calls"]] == [c["id"] for c in calls]
    assert list(body["cards"]) == ["game-logs", "matchup", "on-off", "rotation", "injuries"]
    assert len(request.content) < 2 * 1024 * 1024


# --- metering ---------------------------------------------------------------------


async def test_each_rerun_counts_against_the_callers_daily_limit(server_for, transport):
    limiter = RateLimiter(LimiterSettings(per_minute=1000, per_day=4))
    async with Client(server_for(transport, limiter=limiter), extensions=[APPS]) as client:
        published = await client.call_tool("publish_report", publish_args("get_injuries", "get_on_off"))
        assert published.structured_content["published"] is True
        # The publish and its two reruns used 3 of the 4 calls a day; one is left.
        last = await client.call_tool("get_injuries", {"date": DATE})
        assert "limit_reached" not in last.structured_content and "injuries" in last.structured_content
        capped = await client.call_tool("get_injuries", {"date": DATE})
    assert capped.structured_content["limit_reached"]["window"] == "day"


async def test_reruns_never_count_against_the_per_minute_limit(server_for, transport):
    limiter = RateLimiter(LimiterSettings(per_minute=2, per_day=1000))
    async with Client(server_for(transport, limiter=limiter), extensions=[APPS]) as client:
        published = await client.call_tool("publish_report", publish_args(*CALLS))
        assert published.structured_content["published"] is True
        # The publish took 1 of the 2 calls a minute, its five reruns none: the next call is answered.
        research = await client.call_tool("get_injuries", {"date": DATE})
        assert (
            "limit_reached" not in research.structured_content and "injuries" in research.structured_content
        )
        capped = await client.call_tool("get_injuries", {"date": DATE})
    assert capped.structured_content["limit_reached"]["window"] == "minute"


async def test_a_day_too_short_for_every_rerun_refuses_before_any_runs(server_for, transport):
    limiter = RateLimiter(LimiterSettings(per_minute=1000, per_day=3))
    async with Client(server_for(transport, limiter=limiter), extensions=[APPS]) as client:
        # The publish takes 1 of the 3; the 2 left cannot cover 3 reruns.
        result = await client.call_tool(
            "publish_report", publish_args("get_injuries", "get_on_off", "get_matchup")
        )
        assert transport.requests == []  # no rerun ran and nothing was posted
        # Nothing was charged for the refused reruns: the 2 calls are still there.
        for _ in range(2):
            answered = await client.call_tool("get_injuries", {"date": DATE})
            assert "limit_reached" not in answered.structured_content
    assert result.structured_content == {
        "published": False,
        "limits": [
            "Its 3 card calls would pass your daily limit of 3 CourtAI calls; try again in 86400s, or publish "
            "fewer cards."
        ],
    }


async def test_a_publish_over_the_per_minute_limit_is_refused_in_its_own_shape(server_for, transport):
    limiter = RateLimiter(LimiterSettings(per_minute=1, per_day=1000))
    async with Client(server_for(transport, limiter=limiter), extensions=[APPS]) as client:
        assert not (await client.call_tool("get_injuries", {"date": DATE})).is_error
        result = await client.call_tool("publish_report", publish_args("get_injuries"))
        other = await client.call_tool("get_injuries", {"date": DATE})

    assert not result.is_error
    assert result.structured_content == {
        "published": False,
        "limits": ["CourtAI MCP minute limit reached (1 calls per minute); try again in 60s."],
    }
    assert transport.report_bodies() == []
    assert "limit_reached" in other.structured_content  # every other tool keeps its shape


async def test_card_meta_is_posted_with_its_call(transport):
    meta = {"courtai/record": [{"date": "2026-04-10", "PTS": 31}]}

    def prepare(tool, args):
        async def work():
            return ToolOutput({"games": 1}, ["1 games"], card=True, meta=meta)

        return work

    calls = [reports.Call(id="c1", tool="get_injuries", args={})]
    output = await reports.run(
        make_api(transport),
        report=reports.Report.model_validate(report("c1")),
        calls=calls,
        show_author=False,
        prepare=prepare,
        charge_day=lambda count: LimitDecision(True),
        card_of={"get_injuries": "injuries"},
        card_html={"injuries": "<html></html>"},
        now=NOW,
    )

    assert output.data["published"] is True
    [posted] = transport.report_bodies()[0]["calls"]
    assert posted["meta"] == meta
    assert posted["structured"] == {"games": 1}


async def test_a_card_whose_data_is_unavailable_refuses_the_publish(transport):
    def prepare(tool, args):
        async def work():
            return ToolOutput({"status": "unavailable", "players": []}, ["unavailable"], card=True)

        return work

    output = await reports.run(
        make_api(transport),
        report=reports.Report.model_validate(report("c1")),
        calls=[reports.Call(id="c1", tool="get_on_off", args={"team": "ORL", "off": ["Paolo Banchero"]})],
        show_author=False,
        prepare=prepare,
        charge_day=lambda count: LimitDecision(True),
        card_of={"get_on_off": "on-off"},
        card_html={"on-off": "<html></html>"},
        now=NOW,
    )

    assert output.data == {
        "published": False,
        "limits": [
            "Call c1 (get_on_off) is unavailable right now, so its card would show no data; try again later or drop it."
        ],
    }
    assert transport.report_bodies() == []


# --- refusals before any rerun ---------------------------------------------------------


def _replace_item(arguments: dict, **item) -> dict:
    arguments = deepcopy(arguments)
    arguments["report"]["tabs"][0]["items"][0].update(item)
    return arguments


VALID = publish_args("get_injuries")


def _over(path: str, value) -> dict:
    arguments = deepcopy(VALID)
    target = arguments
    *parents, last = path.split(".")
    for key in parents:
        target = target[int(key)] if key.isdigit() else target[key]
    target[last] = value
    return arguments


OVER_LIMIT = {
    "49 calls": {
        **VALID,
        "calls": [{"id": f"c{n}", "tool": "get_injuries", "args": {}} for n in range(49)],
    },
    "title over 120": _over("report.title", "x" * 121),
    "no tabs": _over("report.tabs", []),
    "six tabs": _over("report.tabs", [{"title": "T", "layout": "list"}] * 6),
    "tab title over 30": _over("report.tabs.0.title", "x" * 31),
    "unknown layout": _over("report.tabs.0.layout", "grid"),
    "61 items": _over("report.tabs.0.items", [{"title": "x"}] * 61),
    "four opening paragraphs": _over("report.opening", ["x"] * 4),
    "opening over 600": _over("report.opening", ["x" * 601]),
    "footnote over 300": _over("report.footnote", "x" * 301),
    "not a date": _over("report.date", "April 10"),
    "not a calendar date": _over("report.date", "2026-02-30"),
    "skill name over 60": _over("report.skill", {"name": "x" * 61}),
    "skill link off courtai.app": _over("report.skill", {"name": "x", "url": "https://evil.example/"}),
    "skill link over http": _over("report.skill", {"name": "x", "url": "http://courtai.app/connect"}),
    "unknown grade": _replace_item(VALID, tag="smash"),
    "item title over 120": _replace_item(VALID, title="x" * 121),
    "subtitle over 240": _replace_item(VALID, subtitle="x" * 241),
    "key over 240": _replace_item(VALID, key="x" * 241),
    "seven body paragraphs": _replace_item(VALID, body=["x"] * 7),
    "body over 1500": _replace_item(VALID, body=["x" * 1501]),
    "eleven bullets": _replace_item(VALID, bullets=[["a", "b"]] * 11),
    "bullet label over 80": _replace_item(VALID, bullets=[["x" * 81, "b"]]),
    "bullet text over 300": _replace_item(VALID, bullets=[["a", "x" * 301]]),
    "watch over 500": _replace_item(VALID, watch="x" * 501),
    "nine cards": _replace_item(VALID, cards=["c1"] * 9),
    "13 sources": _replace_item(VALID, sources=[["fact", "https://nba.com"]] * 13),
    "a javascript source": _replace_item(VALID, sources=[["fact", "javascript:alert(1)"]]),
    "a source fact over 200": _replace_item(VALID, sources=[["x" * 201, "https://nba.com"]]),
    "a source URL over 500": _replace_item(VALID, sources=[["fact", "https://nba.com/" + "x" * 490]]),
    "an unknown item field": _replace_item(VALID, html="<b>x</b>"),
    "a call id with capitals": _over("calls.0.id", "Injuries"),
    "a call id over 40": _over("calls.0.id", "x" * 41),
    "a call id over 40 that its card names": _replace_item(_over("calls.0.id", "x" * 41), cards=["x" * 41]),
    "a call id outside [a-z0-9-] that its card names": _replace_item(
        _over("calls.0.id", "Bane_PTS"), cards=["Bane_PTS"]
    ),
    "a tool that cannot be a card call": _over("calls.0.tool", "get_slate"),
    "a save tool": _over("calls.0.tool", "save_target"),
    "get_injury_scenarios, which draws no card": _over("calls.0.tool", "get_injury_scenarios"),
}


@pytest.mark.parametrize("case", list(OVER_LIMIT))
async def test_over_limit_input_is_refused_before_any_rerun_or_post(call, transport, case):
    result = await call("publish_report", OVER_LIMIT[case])
    assert result.is_error
    assert transport.requests == []


async def test_input_exactly_at_every_limit_publishes(call, transport):
    item = {
        "title": "x" * 120,
        "tag": "tipped",
        "subtitle": "x" * 240,
        "key": "x" * 240,
        "body": ["x" * 1500] * 6,
        "bullets": [["x" * 80, "x" * 300]] * 10,
        "watch": "x" * 500,
        "cards": ["c1"] * 8,
        "sources": [["x" * 200, "http://nba.com/" + "x" * 485]] * 12,
    }
    tabs = [{"title": "x" * 30, "layout": "list", "items": [item] * 60}] * 5
    document = {
        "title": "x" * 120,
        "date": DATE,
        "opening": ["x" * 600] * 3,
        "skill": {"name": "x" * 60, "url": "https://courtai.app/skills/injury-brief"},
        "footnote": "x" * 300,
        "tabs": tabs,
    }
    calls = [{"id": "c1", "tool": "get_injuries", "args": {"date": DATE}}] + [
        {"id": f"{'x' * 38}{n:02d}", "tool": "get_injuries", "args": {"date": DATE}} for n in range(47)
    ]

    result = await call("publish_report", {"report": document, "calls": calls})
    assert result.structured_content["published"] is True, text_of(result)


async def test_html_in_the_text_is_posted_as_plain_text(call, transport):
    script = "<script>alert(1)</script>"
    await call("publish_report", _replace_item(VALID, title=script, body=[script]))
    item = transport.report_bodies()[0]["report"]["tabs"][0]["items"][0]
    assert (item["title"], item["body"]) == (script, [script])


@pytest.mark.parametrize(
    ("calls", "card", "problem"),
    [
        ([{"id": "c1", "tool": "get_injuries", "args": {}}] * 2, "c1", "call id 'c1' is used more than once"),
        ([{"id": "c1", "tool": "get_injuries", "args": {}}], "c2", "card 'c2' names no call in `calls`"),
    ],
)
async def test_call_ids_must_be_unique_and_every_card_must_name_one(call, transport, calls, card, problem):
    result = await call("publish_report", {"report": report(card), "calls": calls})
    assert result.is_error
    assert problem in text_of(result)
    assert transport.requests == []


@pytest.mark.parametrize(
    ("args", "problem"),
    [
        (
            {"team": "Nuggets", "on": ["A", "B", "C", "D", "E", "F"]},
            "Call c1 (get_on_off) has invalid args: on:",
        ),
        ({"on": ["Nikola Jokic"]}, "Call c1 (get_on_off) has invalid args: team: Field required"),
    ],
)
async def test_a_call_whose_args_the_tool_would_refuse_refuses_before_any_rerun(
    call, transport, args, problem
):
    calls = [{"id": "c1", "tool": "get_on_off", "args": args}]
    result = await call("publish_report", {"report": report("c1"), "calls": calls})

    assert result.structured_content["published"] is False
    assert result.structured_content["limits"][0].startswith(problem)
    assert transport.requests == []


async def test_a_bad_date_in_a_calls_args_refuses_as_the_tool_does(call, transport):
    calls = [{"id": "c1", "tool": "get_injuries", "args": {"date": "April 10"}}]
    result = await call("publish_report", {"report": report("c1"), "calls": calls})
    assert result.structured_content["limits"] == [
        "Call c1 (get_injuries) has invalid args: date must be YYYY-MM-DD, got 'April 10'."
    ]
    assert transport.requests == []


# --- refusals after a rerun --------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args", "reason"),
    [
        ("get_rotation", {"team": "DET"}, "draws no card with these args"),
        ("get_rotation", {"player": "Ausar Thompson"}, "draws no card with these args"),
        ("get_matchup", {"game": "DET @ CHA", "date": DATE}, "draws no card with these args"),
        (
            "get_rotation",
            {"player": "Jalen Williams"},
            "needs a choice when rerun (Jalen Williams (DEN), Jalen Williams (OKC))",
        ),
        # A game with no rotation, or a player not found, is an answer that draws no card.
        ("get_rotation", {"game": "DET @ BOS", "date": DATE}, "draws no card with these args"),
        ("query_game_logs", {"player": "Nobody Atall"}, "draws no card with these args"),
        ("query_game_logs", {"player": "Cade Cunningham", "from_date": "Jan 2"}, "failed when rerun: "),
    ],
)
async def test_a_call_that_fails_needs_a_choice_or_draws_no_card_refuses_the_publish(
    call, transport, tool, args, reason
):
    calls = [
        {"id": "fine", "tool": "get_injuries", "args": {"date": DATE}},
        {"id": "bad-call", "tool": tool, "args": args},
    ]
    result = await call("publish_report", {"report": report("fine", "bad-call"), "calls": calls})

    assert not result.is_error
    data = result.structured_content
    assert data["published"] is False
    [limit] = data["limits"]
    assert limit.startswith(f"Call bad-call ({tool}) ")
    assert reason in limit
    assert transport.report_bodies() == []


async def test_every_failing_call_is_named(call, transport):
    calls = [
        {"id": "team", "tool": "get_rotation", "args": {"team": "DET"}},
        {"id": "fine", "tool": "get_injuries", "args": {"date": DATE}},
        {"id": "game", "tool": "get_matchup", "args": {"game": "DET @ CHA", "date": DATE}},
    ]
    result = await call("publish_report", {"report": report("fine"), "calls": calls})
    assert [limit.split(" ")[1] for limit in result.structured_content["limits"]] == ["team", "game"]


async def test_a_rerun_the_backend_refuses_names_the_call_and_posts_nothing(call):
    waitlisted = FixtureTransport(
        {
            "/injuries": lambda request: httpx.Response(
                403, json={"error": {"code": "waitlisted", "message": "You are on the waitlist."}}
            )
        }
    )
    result = await call("publish_report", publish_args("get_injuries"), via=waitlisted)
    assert result.structured_content["limits"] == [
        "Call c1 (get_injuries) failed when rerun: CourtAI returned an error (403 waitlisted): "
        "You are on the waitlist."
    ]
    assert waitlisted.report_bodies() == []


# --- listing in the Research feed (crf04/statsplus#372) -----------------------------------


async def test_a_report_is_posted_unlisted_unless_listed_is_asked_for(call, transport):
    result = await call("publish_report", publish_args("get_injuries"))

    [body] = transport.report_bodies()
    assert body["listed"] is False
    assert body["show_author"] is False
    assert result.structured_content == {
        "published": True,
        "id": "k3x9q2mtzr",
        "url": URL,
        "listed": False,
    }
    assert "it is not listed anywhere" in text_of(result)


async def test_a_listed_report_is_posted_listed_with_its_author_shown(call, transport):
    result = await call("publish_report", publish_args("get_injuries", show_author=False, listed=True))

    [body] = transport.report_bodies()
    assert body["listed"] is True
    assert body["show_author"] is True  # listing always shows the author, whatever show_author says
    assert result.structured_content == {
        "published": True,
        "id": "k3x9q2mtzr",
        "url": URL,
        "listed": True,
    }
    assert text_of(result).splitlines()[1] == (
        "Give the user this link. It is listed in CourtAI's public Research feed, "
        "https://courtai.app/research, under the user's public handle; anyone can view it, signed in "
        "or not, and its author can unlist it with the List toggle on the report page or delete it."
    )


def contract_refusal(status: int, body: dict) -> FixtureTransport:
    """The backend's refusal in the #372 contract's own shape, `{"error": "<code>"}`."""

    return FixtureTransport({"/user/reports": lambda request: httpx.Response(status, json=body)})


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (
            409,
            {"error": "handle_required"},
            "The report was not listed because the user's CourtAI account has no public handle yet. "
            "The user sets one on courtai.app: open any of their report pages and use its List toggle, "
            "which asks for a handle the first time. Or publish it unlisted (listed false) now and "
            "list it from its report page later.",
        ),
        (
            429,
            {"error": "listed_limit"},
            "The report was not listed because the user has reached CourtAI's listing limit, 5 reports "
            "listed in any 24 hours. Publish it unlisted (listed false) now, and list it later with the "
            "List toggle on its report page at courtai.app.",
        ),
    ],
)
async def test_a_listing_refusal_comes_back_as_data_that_says_what_to_do(call, status, body, expected):
    result = await call(
        "publish_report", publish_args("get_injuries", listed=True), via=contract_refusal(status, body)
    )

    assert not result.is_error, text_of(result)
    assert result.structured_content == {"published": False, "limits": [expected]}
    assert text_of(result).splitlines() == ["The report was not published; nothing was stored.", expected]


# --- the author's notes (crf04/statsplus#377) ----------------------------------------------

NOTES = "  My take: Ivey sitting is the whole spot.\n\nI'd wait for 5 pm ET \u2014 \u00e9 and all.  \n"


async def test_notes_are_posted_exactly_as_given(call, transport):
    result = await call("publish_report", publish_args("get_injuries", notes=NOTES))

    assert result.structured_content == {
        "published": True,
        "id": "k3x9q2mtzr",
        "url": URL,
        "listed": False,
    }
    [body] = transport.report_bodies()
    assert body["notes"] == (
        "  My take: Ivey sitting is the whole spot.\n\nI'd wait for 5 pm ET \u2014 \u00e9 and all.  \n"
    )
    assert "notes" not in body["report"]


@pytest.mark.parametrize("extra", [{}, {"notes": None}])
async def test_a_report_without_notes_posts_no_notes(call, transport, extra):
    await call("publish_report", publish_args("get_injuries", **extra))

    [body] = transport.report_bodies()
    assert set(body) == {"report", "calls", "cards", "show_author", "listed"}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            "notes_links",
            "CourtAI refused the report's notes because they contain a link (http://, https:// or www.); "
            "notes are plain text with no links. Ask the user to take the link out of their notes, or "
            "publish without notes.",
        ),
        (
            "notes_too_long",
            "CourtAI refused the report's notes because they are over 2,000 characters. Ask the user to "
            "shorten their notes (never shorten them yourself), or publish without notes.",
        ),
    ],
)
async def test_a_notes_refusal_comes_back_as_data_that_says_what_to_do(call, error, expected):
    result = await call(
        "publish_report",
        publish_args("get_injuries", notes="See https://example.com"),
        via=contract_refusal(400, {"error": error}),
    )

    assert not result.is_error, text_of(result)
    assert result.structured_content == {"published": False, "limits": [expected]}
    assert text_of(result).splitlines() == ["The report was not published; nothing was stored.", expected]


async def test_the_call_log_counts_the_notes_never_their_text(call, capsys):
    await call("publish_report", publish_args("get_injuries", notes="Ivey sitting is the spot."))

    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert logged[0]["arguments"]["notes_chars"] == 25
    assert "Ivey sitting" not in json.dumps(logged[0])


async def test_the_description_has_the_assistant_confirm_cards_and_never_write_notes(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "publish_report")
    notes = tool.input_schema["properties"]["notes"]

    assert notes["default"] is None
    assert (
        "Before you publish, confirm the list of cards with the user and ask whether they want to add "
        "notes." in tool.description
    )
    assert (
        "`notes` is the user's own words, passed exactly as they wrote them: never draft, rewrite or "
        "summarise notes, and leave `notes` out when the user gives none." in tool.description
    )
    assert "Never draft, rewrite or summarise them" in notes["description"]


# --- the backend's refusals ------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "message", "expected"),
    [
        (
            400,
            "invalid_input",
            "report.tabs[0].title is too long.",
            "CourtAI refused the report as invalid input: report.tabs[0].title is too long.",
        ),
        (
            409,
            "operation_conflict",
            "An account may hold at most 1000 reports.",
            "Your account holds the maximum number of stored reports: An account may hold at most 1000 reports.",
        ),
        (
            413,
            "payload_too_large",
            "Body over 2 MB.",
            "The report is over CourtAI's 2 MB size limit: Body over 2 MB.",
        ),
        (
            429,
            "rate_limited",
            "10 reports an hour.",
            "Report publishing is rate limited (10 an hour, 30 a day): 10 reports an hour. Retry in 120 seconds.",
        ),
        (
            403,
            "waitlisted",
            "You are on the waitlist.",
            "Your CourtAI account is on the beta waitlist, so it cannot publish: You are on the waitlist.",
        ),
    ],
)
async def test_a_backend_refusal_comes_back_as_data(call, status, code, message, expected):
    via = refusing(status, code, message, headers={"Retry-After": "120"} if status == 429 else None)
    result = await call("publish_report", publish_args("get_injuries"), via=via)

    assert not result.is_error
    assert result.structured_content == {"published": False, "limits": [expected]}
    assert text_of(result).splitlines()[0] == "The report was not published; nothing was stored."


async def test_a_backend_failure_is_a_tool_error(call):
    result = await call(
        "publish_report", publish_args("get_injuries"), via=refusing(500, "server_error", "Boom.")
    )
    assert result.is_error
    assert "500 server_error" in text_of(result)


# --- text, schema and log ------------------------------------------------------------


async def test_the_text_states_every_value_it_returns(call):
    published = await call("publish_report", publish_args("get_injuries"))
    refused = await call(
        "publish_report", publish_args("get_injuries"), via=refusing(413, "payload_too_large", "Big.")
    )
    no_card = await call(
        "publish_report",
        {"report": report("c1"), "calls": [{"id": "c1", "tool": "get_rotation", "args": {"team": "DET"}}]},
    )
    for result in (published, refused, no_card):
        assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_call_log_records_counts_never_the_text(call, transport, capsys):
    await call("publish_report", publish_args("get_injuries", "get_on_off"))

    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert [entry["tool"] for entry in logged] == ["publish_report"]  # reruns log no line of their own
    assert logged[0]["arguments"] == {
        "title_chars": 22,
        "tabs": 1,
        "items": 1,
        "calls": 2,
        "tools": {"get_injuries": 1, "get_on_off": 1},
        "show_author": False,
        "listed": False,
        "notes_chars": 0,
    }
    assert "Injury brief" not in json.dumps(logged[0]) and "Ivey" not in json.dumps(logged[0])


async def test_the_tool_takes_a_report_its_calls_show_author_and_listed(server_for, transport):
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "publish_report")
    schema = tool.input_schema
    assert set(schema["properties"]) == {"report", "calls", "show_author", "listed", "notes"}
    assert schema["required"] == ["report", "calls"]
    assert schema["properties"]["listed"]["default"] is False
    assert "unlisted unless the user asks to share it publicly" in tool.description
    assert schema["properties"]["calls"]["maxItems"] == 48
    call_tools = schema["$defs"]["Call"]["properties"]["tool"]["enum"]
    assert call_tools == [
        "query_game_logs",
        "get_on_off",
        "get_matchup",
        "get_rotation",
        "get_injuries",
    ]
    assert "give it to the user" in tool.description
