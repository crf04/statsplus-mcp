"""The Targets (T2) and Backtest (B1) cards (crf04/statsplus#154): a real tool call's structuredContent
and card-only `_meta` record rendered by the served card under Node, with clicks and hovers driven
through the card's own document listeners."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import FixtureTransport, load
from statsplus_mcp.results import ToolOutput, to_result

pytestmark = [pytest.mark.anyio, needs_node]

DATE = "2026-04-10"
DRAFT = {
    "opponent": "OKC",
    "qualifiers": [
        {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
    ],
    "defender": {"name": "Chet Holmgren", "comparator": "under", "minutes": 20},
}

# Capture the card's document listeners so a test can fire them; the waffle tip writes to one stub.
CAPTURE = """
globalThis.__on = {};
globalThis.__tip = { textContent: "" };
document.addEventListener = (type, fn) => (__on[type] = __on[type] || []).push(fn);
document.querySelector = () => __tip;
document.querySelectorAll = () => [];
"""
DRIVE = """(() => {
  const root = document.getElementById("root"), out = [];
  window.renderCard(input.d, input.meta);
  out.push(root.innerHTML);
  for (const a of input.actions) {
    const el = { dataset: a.data, parentElement: { dataset: a.parent || {} }, classList: { add() {} } };
    const event = { target: { closest: (selector) => (selector.includes(a.match) ? el : null) } };
    for (const fn of __on[a.type || "click"] || []) fn(event);
    out.push(a.match === ".waffle li" ? __tip.textContent : root.innerHTML);
  }
  return out;
})()"""


def drive(card: str, structured, meta=None, actions=()) -> list[str]:
    """The card's HTML after rendering, then after each action (a tip's text for a waffle hover)."""

    return run_js(
        [CAPTURE, *card_scripts(card)], DRIVE, {"d": structured, "meta": meta, "actions": list(actions)}
    )


def click_row(i: int) -> dict:
    return {"match": "[data-row", "data": {"row": str(i)}}


def click_tile(target, column: str) -> dict:
    return {"match": "[data-grade", "data": {"grade": f"{target}|{column}"}}


def hover(target, i: int) -> dict:
    return {"type": "mouseover", "match": ".waffle li", "data": {"i": str(i)}, "parent": {"rec": str(target)}}


# --- get_targets: T2 -------------------------------------------------------------------------------


async def test_targets_rows_show_fits_first_with_the_graded_backtest(call):
    result = await call("get_targets", {"date": DATE})
    (html,) = drive("targets", result.structured_content, result.meta)

    assert '<div class="ctitle">Fri, Apr 10 · 1 of 2 playing · 1 player fits</div>' in html
    assert html.count('<div class="row-top"') == 2
    # The CHA Target has a fit, so it comes first; MIA, with nobody fitting and no game, second.
    assert html.index('<span class="opp">CHA</span>') < html.index('<span class="opp">MIA</span>')
    assert "<span>PnR ball handler <b>≥ 30%</b></span>" in html
    assert '<span class="gchip">DET @ CHA <small>· Final</small></span>' in html
    assert '<span class="nogame">no game</span>' in html
    assert '<span><b>Cade Cunningham</b> <span class="num">DET · 37%</span></span>' in html
    assert '<span class="dim">nobody fits every Qualifier tonight</span>' in html
    # The graded stat's figures are the tool's own strings; the strip is one square per player-game.
    assert (
        '<span class="mini"><b class="hit">+6.5</b> PTS/36 · hit <b>87%</b> <span class="dim">· 15 games</span></span>'
        in html
    )
    assert '<span class="mini"><b class="miss">-2.4</b> PTS/game · hit <b>33%</b>' in html
    cha_dist = html[html.index('title="15 player-games, worst to best on PTS/36"') :]
    assert cha_dist[: cha_dist.index("</span>")].count("<i class=") == 15
    # Closed rows show no record.
    assert 'class="strip"' not in html and 'class="waffle"' not in html


async def test_tapping_a_row_opens_the_web_record_and_a_tile_regrades_it(call):
    result = await call("get_targets", {"date": DATE})
    _, opened, regraded, tip, closed = drive(
        "targets",
        result.structured_content,
        result.meta,
        [click_row(0), click_tile(0, "TS%"), hover(0, 0), click_row(0)],
    )

    for chip in ("from Jan 1", "Bridges ≥ 25 min", "games &gt; 10 min"):
        assert f">{chip}</span>" in opened
    assert '<p class="note">Leaks PnR</p>' in opened
    assert (
        '<p class="btlabel">Backtest · 2025-26 season · <span class="num">29 of 82</span> CHA games kept · '
        '<span class="num">games over 10 min</span></p>'
    ) in opened
    assert '<li class="sample"><b>15</b> <small>player-games</small></li>' in opened
    assert opened.count('<li class="stat">') == 2
    assert 'aria-pressed="true" data-grade="0|PTS/36"' in opened
    assert "<small>+26.5% vs baseline</small>" in opened and "Hit rate <b>87%</b>" in opened
    assert opened.count('<li tabindex="0" data-i=') == 15
    assert "<summary>PTS/36 vs the player’s own season average</summary>" in opened
    # A tile regrades the record and the row's one-line summary.
    assert 'aria-pressed="true" data-grade="0|TS%"' in regraded
    assert '<b class="hit">+2.1</b> pp · hit <b>47%</b>' in regraded
    assert "<summary>TS% vs the player’s own season average</summary>" in regraded
    # Hover: date · player · value · season · margin, on the graded column (TS% now): 16 points on
    # 2 x (14 + 0.44 x 2) = 29.76 true-shot attempts = 53.8%, against 1531 / (2 x (1189 + 0.44 x 382)) = 56.4%.
    assert tip == "Jan 17 · Cade Cunningham · 53.8 TS% · season 56.4 · -2.6"
    assert 'class="strip"' not in closed


async def test_the_waffle_tip_reads_the_games_line_on_the_graded_column(call):
    result = await call("get_targets", {"date": DATE})
    _, tip = drive("targets", result.structured_content, result.meta, [hover(0, 0)])
    # Cade's Jan 17 game: 16 points in 21.23 minutes = 27.1 per 36, against 1531 / 2171.45 x 36 = 25.4.
    assert tip == "Jan 17 · Cade Cunningham · 27.1 PTS/36 · season 25.4 · +1.7"


async def test_an_unavailable_backtest_shows_its_message_in_place_of_the_record(call):
    transport = FixtureTransport(
        {
            "/user/targets/8/backtest": lambda r: httpx.Response(
                500, json={"error": {"code": "operation_failed", "message": "Failed to backtest the target."}}
            )
        }
    )
    result = await call("get_targets", {"date": DATE}, via=transport)
    first, opened = drive("targets", result.structured_content, result.meta, [click_row(1)])

    assert '<p class="unavailable">Backtest unavailable: Failed to backtest the target.</p>' in first
    assert opened.count("Backtest unavailable: Failed to backtest the target.") == 2
    assert 'class="waffle"' not in opened


async def test_an_empty_backtest_shows_the_web_apps_sentence(call):
    body = load("targets-backtest-7.json")
    body["players"] = []
    transport = FixtureTransport({"/user/targets/7/backtest": lambda r: httpx.Response(200, json=body)})
    transport.overrides["/user/targets/backtests"] = lambda r: httpx.Response(
        404, json={"error": {"code": "x", "message": "x"}}
    )
    result = await call("get_targets", {"date": DATE}, via=transport)
    _, opened = drive("targets", result.structured_content, result.meta, [click_row(0)])
    # The CHA Target's player-minutes Condition can be why no appearance is left.
    assert '<p class="none">No qualifying appearances match these backtest conditions.</p>' in opened
    assert '<li class="sample"><b>0</b> <small>player-games</small></li>' in opened


async def test_an_error_result_draws_nothing():
    assert drive("targets", None) == [""]


async def test_a_list_only_answer_draws_nothing(call):
    result = await call("get_targets", {"list_only": True})
    assert result.structured_content["saved_targets"]
    assert drive("targets", result.structured_content, result.meta) == [""]


async def test_an_opponent_with_no_targets_is_named_on_the_card(call):
    result = await call("get_targets", {"date": DATE, "opponent": "BOS"})
    (html,) = drive("targets", result.structured_content, result.meta)
    assert '<p class="none">You have no Targets against BOS.</p>' in html


# --- backtest_draft_target: B1 ---------------------------------------------------------------------


async def test_the_lab_shows_rails_record_and_newest_first_games(call):
    result = await call("backtest_draft_target", DRAFT)
    (html,) = drive("backtest", result.structured_content, result.meta)

    assert '<div class="eyebrow">Backtest · Draft Target</div><div class="ctitle">Not saved</div>' in html
    assert '<span class="opp">OKC</span>' in html and ">Holmgren &lt; 20 min</span>" in html
    # Threshold 40% and league 20% on a 0-60% rail; ≥ keeps the right of the dot.
    assert '<span class="fill" style="left:66.66666666666666%;right:0"></span>' in html
    assert '<span class="lgt" style="left:33.33333333333333%">league 20%</span>' in html
    assert '<span class="thr" style="left:66.66666666666666%">≥ 40%</span>' in html
    assert (
        '<p class="btlabel">Backtest · 2025-26 default season record · <span class="num">3 of 12</span> OKC games kept</p>'
        in html
    )
    assert html.count('<li class="stat">') == 4 and "Hit rate <b>33%</b>" in html
    assert html.count('<li tabindex="0" data-i=') == 3
    assert "<small>3 · newest first · graded on PTS</small>" in html
    games = html[html.index('<section class="games"') :]
    assert games.index("Jan 16") < games.index("Dec 8") < games.index("Nov 3")
    assert '<span class="mg hit">+5.0</span>' in games and "Show all" not in games


async def test_the_games_list_shows_twelve_then_all_and_a_tile_regrades_it(call):
    body = load("targets-backtest-7.json")
    body["target"]["stat_preferences"] = None
    via = FixtureTransport({"/user/targets/preview": lambda r: httpx.Response(200, json=body)})
    result = await call(
        "backtest_draft_target", {"opponent": "CHA", "qualifiers": DRAFT["qualifiers"]}, via=via
    )
    first, everything, regraded = drive(
        "backtest",
        result.structured_content,
        result.meta,
        [{"match": "[data-all", "data": {"all": ""}}, click_tile("draft", "FGA")],
    )

    games = lambda html: html[html.index('<section class="games"') :].count("<li>")  # noqa: E731
    assert games(first) == 12 and "Show all 15 games</button>" in first
    assert games(everything) == 15 and "Show first 12 games</button>" in everything
    assert "graded on FGA" in regraded and 'aria-pressed="true" data-grade="draft|FGA"' in regraded


async def test_an_empty_backtest_says_nobody_qualifying_has_faced_the_opponent(call):
    body = {**load("targets-preview-okc.json"), "players": []}
    via = FixtureTransport({"/user/targets/preview": lambda r: httpx.Response(200, json=body)})
    result = await call("backtest_draft_target", DRAFT, via=via)
    (html,) = drive("backtest", result.structured_content, result.meta)
    assert '<p class="none">Nobody qualifying has faced OKC yet.</p>' in html
    assert 'class="games"' not in html


async def test_a_result_that_is_not_a_backtest_renders_no_broken_card(call):
    ambiguous = await call(
        "backtest_draft_target", {**DRAFT, "defender": {**DRAFT["defender"], "name": "Williams"}}
    )
    unknown = await call("backtest_draft_target", {**DRAFT, "opponent": "Gotham"})
    assert drive("backtest", ambiguous.structured_content) == [
        "Several players match that defender. Enter the full name in your chat."
    ]
    assert drive("backtest", unknown.structured_content) == ['"Gotham" does not name one NBA team.']
    assert drive("backtest", None) == ["No Backtest."]


async def test_the_card_rounds_a_games_value_once_like_the_web(call):
    # Bobby Portis's real 2025-11-24 line against POR: 15 FGA in 26.666667 minutes = 20.249999746875
    # FGA/36, which the web's toFixed(1) shows as 20.2. Rounding it in `_meta` first (20.25) would show 20.3.
    body = load("targets-preview-okc.json")
    portis = body["players"][0]
    portis["games"] = portis["games"][:1]
    portis["games"][0]["line"].update(field_goals_attempted=15.0, minutes=26.666667)
    body["players"] = [portis]
    via = FixtureTransport({"/user/targets/preview": lambda r: httpx.Response(200, json=body)})
    result = await call("backtest_draft_target", {**DRAFT, "columns": ["FGA/36"]}, via=via)

    assert result.meta["courtai/record"]["games"][0]["values"]["FGA/36"] == 20.249999746875
    html, tip = drive("backtest", result.structured_content, result.meta, [hover("draft", 0)])
    assert '<span class="line"><b>20.2</b> FGA/36' in html and "<b>20.3</b>" not in html
    assert tip.startswith("Jan 16 · LeBron James · 20.2 FGA/36 · ")


async def test_neither_card_draws_a_definitions_footer(call):
    # crf04/statsplus#155: the cards end with the data-age footer only; the text keeps the definitions.
    targets = await call("get_targets", {"date": DATE})
    lab = await call("backtest_draft_target", DRAFT)
    for card, result in (("targets", targets), ("backtest", lab)):
        (html,) = drive(card, result.structured_content, result.meta)
        assert "Hit rate =" not in html and 'class="foot"' not in html and "Season Diet share" not in html
        assert "hit rate = the share of player-games above his own season average" in result.content[0].text


# --- Position and season-average Qualifiers (crf04/statsplus#351) -----------------------------------


async def test_the_targets_card_shows_a_position_rule_and_each_fits_position(call):
    from test_targets_backtest import position_transport

    result = await call("get_targets", {"date": DATE}, via=position_transport())
    (html,) = drive("targets", result.structured_content, result.meta)

    assert "<span>Position <b>Wing/Big</b></span><span>3PA avg <b>≥ 0.3</b></span>" in html
    assert (
        '<span><b>Jalen Duren</b> <span class="num">DET · Big</span></span>'
        '<span><b>Ausar Thompson</b> <span class="num">DET · Wing · low confidence</span></span>'
    ) in html


async def test_a_fit_with_no_position_and_no_shares_shows_only_his_team(call):
    from test_targets_backtest import position_transport

    result = await call("get_targets", {"date": DATE}, via=position_transport())
    data = result.structured_content
    data["targets"][0]["fits"][0].pop("position")
    (html,) = drive("targets", data, result.meta)

    assert '<span><b>Jalen Duren</b> <span class="num">DET</span></span>' in html


async def test_the_backtest_card_draws_a_position_and_an_average_rule_as_rows_not_rails(call):
    from test_backtest import BIG_AVERAGE_DRAFT, _position_preview

    result = await call("backtest_draft_target", BIG_AVERAGE_DRAFT, via=_position_preview())
    (html,) = drive("backtest", result.structured_content, result.meta)

    assert (
        '<div class="qrow"><span class="base">Position</span><span class="sl">Position</span>'
        '<span class="thr">Wing/Big</span></div>'
    ) in html
    assert (
        '<div class="qrow"><span class="base">Season average</span><span class="sl">3PA</span>'
        '<span class="thr">≥ 0.3</span></div>'
    ) in html
    assert 'class="rail"' not in html


async def test_the_draft_card_shows_each_players_position_in_games_and_tips(call):
    from test_backtest import BIG_AVERAGE_DRAFT, _position_preview

    result = await call("backtest_draft_target", BIG_AVERAGE_DRAFT, via=_position_preview())
    assert [p.get("position") for p in result.meta["courtai/record"]["players"]] == ["Wing", None]
    _, tip = drive("backtest", result.structured_content, result.meta, [hover("draft", 0)])
    (html,) = drive("backtest", result.structured_content, result.meta)

    assert '<span class="who"><b>LeBron James</b> <small>LAL · Wing</small></span>' in html
    assert '<span class="who"><b>Desmond Bane</b> <small>MEM</small></span>' in html
    assert tip.split(" · ")[1] == "LeBron James (Wing)"


async def test_the_saved_target_card_shows_position_in_its_record_and_waffle_tip(call):
    from test_targets_backtest import position_transport

    result = await call("get_targets", {"date": DATE}, via=position_transport())
    assert {p["position"] for p in result.meta["courtai/record"][0]["players"]} == {"Big"}
    _, tip = drive("targets", result.structured_content, result.meta, [hover(0, 0)])

    assert tip == "Jan 17 · Cade Cunningham (Big) · 27.1 PTS/36 · season 25.4 · +1.7"


async def test_gemini_backtest_draws_the_private_record_without_putting_it_in_text(call):
    original = await call("backtest_draft_target", DRAFT)
    output = ToolOutput(
        data=original.structured_content, lines=["Three games"], card=True, meta=original.meta
    )
    result = to_result(output, structured=True, json_card=True, now=datetime.now(UTC))
    assert result.structured_content is None
    assert result.content[0].text == "Three games"
    assert all(
        "courtai/record" not in block.text and "2026-01-16" not in block.text for block in result.content
    )
    listener = 'window.addEventListener = (name, fn) => { if (name === "message") window.receive = fn; };'
    html = run_js(
        [CAPTURE, listener, *card_scripts("backtest")],
        """(() => {
      window.receive({source:window.parent,data:{jsonrpc:"2.0",method:"ui/notifications/tool-result",params:input}});
      return document.getElementById("root").innerHTML;
    })()""",
        result.model_dump(mode="json", by_alias=True, exclude_none=True),
    )
    assert "3 of 12" in html and "Hit rate <b>33%</b>" in html
    assert html.count('<li tabindex="0" data-i=') == 3
    assert "Jan 16" in html and "Nov 3" in html


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (True, '{"courtai/card":{"draft":{}}}'),
        (False, '{"courtai/card":[]}'),
        (False, '{"courtai/card":'),
        (False, '{"other":"data"}'),
    ],
)
async def test_gemini_card_ignores_failed_or_malformed_results(error, text):
    listener = 'window.addEventListener = (name, fn) => { if (name === "message") window.receive = fn; };'
    shown = run_js(
        [listener, *card_scripts("backtest")],
        """(() => {
      const events = [];
      window.renderCard = value => events.push(value ?? "no card");
      const send = params => window.receive({source:window.parent,data:{jsonrpc:"2.0",method:"ui/notifications/tool-result",params}});
      send({structuredContent: {date:"2026-04-10"}});
      send(input);
      return events;
    })()""",
        {"isError": error, "content": [{"type": "text", "text": text}]},
    )
    assert shown == [{"date": "2026-04-10"}, "no card"]
