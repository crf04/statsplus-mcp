"""The get_spot card (crf04/statsplus#582): his season against the line with the game's team context, drawn by the
served card under Node from `_meta["courtai/spot"]`, and the card line that keeps get_spot a preview."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import GAME_CONTEXT, GAME_LINE, FixtureTransport, load, with_game_context
from parity import missing_from_text
from test_spot import POSTED, SPOT, spot_api, text_of
from test_spot_minutes import DETROIT, MINUTES_PATH

pytestmark = pytest.mark.anyio

RENDER = '(window.askHost = input.asks ? () => {} : null, window.renderCard(input.d, input.meta), document.getElementById("root").innerHTML + document.getElementById("plot").innerHTML)'


def rich_api(**overrides: Any) -> FixtureTransport:
    """Cade's spot with his posted lines, both teams' context and the game line in the Matchup."""

    via = spot_api(**overrides)
    block = {**copy.deepcopy(GAME_CONTEXT), "game_line": copy.deepcopy(GAME_LINE)}
    via.matchups["0022501151"] = with_game_context(load("matchup-injuries-0022501151.json"), block)
    return via


def closing_logs(request: httpx.Request) -> httpx.Response:
    """No posted line: his first game (31 points) closed at 32.5, the others count against his 25.8 average."""

    body = load("game-logs-cade-cunningham.json")
    first = min(body["game_logs"], key=lambda r: r["GAME_DATE"])
    first["closing_line"] = {"value": 32.5, "book": "draftkings"}
    return httpx.Response(200, json=body)


def render(result, *, asks: bool = False) -> str:
    payload = {"d": result.structured_content, "meta": result.meta, "asks": asks}
    return run_js(card_scripts("spot"), RENDER, payload)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


async def test_the_text_states_every_card_fact_but_the_game_rows(call):
    result = await call("get_spot", SPOT, via=rich_api())
    view = result.meta["courtai/spot"]

    assert [(g["date"], g["value"], g["MIN"], g["line"]) for g in view["games"]][:2] == [
        ("2025-11-21", 31, 38, 27.5),
        ("2025-12-12", 29, 35, 27.5),
    ]
    assert len(view["games"]) == 11
    # The rows are card-only: the text and the structured data hold the season's count, never his last few games.
    assert "2025-11-21" not in text_of(result)
    assert "courtai/spot" not in json.dumps(result.structured_content)
    # Every other fact is said, whatever part of the text says it. `last_5` is the text's results, a letter each.
    facts = {
        k: view[k] for k in ("season", "posted", "drivers", "game_line", "injuries", "minutes", "missing")
    }
    assert view["posted"] and view["drivers"] and view["injuries"] and view["missing"] and view["game_line"]
    text = text_of(result)
    assert [(p["source"], p["line"], p["over"], p["under"]) for p in view["posted"]] == [
        ("PrizePicks", 27.5, None, None),
        ("Underdog", 26.5, 110, -136),
        ("DraftKings", 26.5, -115, -105),
    ]
    row = next(line for line in text.splitlines() if "| DET | 27.5 |" in line)
    assert "| 26.5 +110/-136 |" in row and "26.5 -115/-105" in row
    assert missing_from_text({k: facts[k] for k in ("season", "drivers", "minutes")}, text) == []
    for m in facts["missing"]:  # the games each teammate missed are game rows, so only their count is said
        split = next(line for line in text.splitlines() if line.startswith(f"Without {m['player']} (Out"))
        assert f"{len(m['missed'])} games; PTS average {m['average']}" in split
        assert f"in {m['over_line']}." in split
    for team in view["teams"]:
        assert f"pace {team['pace']:.1f}, offensive rating {team['off_rating']:.1f}" in text
        assert f"defensive rating {team['def_rating']:.1f}" in text
    for listed in facts["injuries"]:
        assert re.search(rf"{listed['player']}.*{listed['status']}", text)


async def test_a_client_without_cards_gets_no_card_data(call):
    result = await call("get_spot", SPOT, via=rich_api(), apps=False)

    assert "courtai/spot" not in result.meta
    assert "The user sees this answer's card" not in text_of(result)


async def test_the_card_line_keeps_the_further_calls_for_a_judgment(call):
    lines = text_of(await call("get_spot", SPOT, via=rich_api())).splitlines()

    assert lines[0].startswith("Reading: this is a preview.")
    assert lines[1].startswith("The user sees this answer's card")
    assert (
        "It changes nothing for a judgment, a deep dive or prop research: make the further calls first."
        in lines[1]
    )
    # The other cards' line tells the assistant to answer at once.
    assert "this overrides the Reading line: answer in" not in lines[1]


@needs_node
async def test_the_card_shows_the_season_the_teams_and_the_matchup(call):
    html = render(await call("get_spot", SPOT, via=rich_api()))
    seen = words(html)

    assert "Cade Cunningham · Points" in seen
    assert "DET @ CHA · Fri, Apr 10 · DET −6.5 · total 224.5" in seen
    assert "8/11 over 25.8 points" in seen and "Minutes 27.9 avg" in seen
    assert re.search(r"<tr><th></th><th>DET</th><th>CHA</th></tr>", html)
    for name in ("Pace", "Offense", "Defense", "Days rest", "Last 5", "CHA allows"):
        assert name in seen
    assert "CHA out Brandon Miller" in seen
    # His own status leads the card, once.
    assert seen.count("Questionable") == 1 and "questionable Cade" not in seen


@needs_node
async def test_one_bar_per_game_is_coloured_by_the_line(call):
    result = await call("get_spot", SPOT, via=rich_api())
    plot = run_js(
        card_scripts("spot"),
        '(window.renderCard(input.d, input.meta), document.getElementById("plot").innerHTML)',
        {"d": result.structured_content, "meta": result.meta},
    )

    assert plot.count('class="bar over"') == 8
    assert plot.count('class="bar under"') == 3
    assert plot.count('class="mark"') == 1
    assert 'class="tick"' not in plot


@needs_node
async def test_a_tapped_line_recounts_with_the_servers_rule(call):
    view = (await call("get_spot", SPOT, via=rich_api())).meta["courtai/spot"]
    values = [g["value"] for g in view["games"]]
    assert 31 in values

    # Exactly on the line is not over, and a missing stat counts as 0.
    view["games"][1]["value"] = None
    counted = run_js(card_scripts("spot"), "[overCount(input, null), overCount(input, 31)]", view)
    assert counted == ["8/11", f"{sum(v > 31 for i, v in enumerate(values) if i != 1)}/11"]


@needs_node
async def test_each_game_keeps_its_own_closing_line_when_none_is_posted(call):
    result = await call("get_spot", SPOT, via=rich_api(**{"/games/game_logs": closing_logs}))
    view = result.meta["courtai/spot"]

    assert view["line"] == {"value": None, "source": "closing"}
    assert [g["line"] for g in view["games"]][:3] == [32.5, 25.8, 25.8]
    assert "over that day's line" in words(render(result))


def reports(*rows: tuple[str, str, str, float | None]) -> dict[str, Any]:
    """The day's injury report as (player, team, status, minutes per game) rows, in the report's order."""

    body = load("injuries-2026-04-10.json")
    first = body["injuries"][0]
    body["injuries"] = [
        first | {"player": p, "team": t, "status": s, "average_minutes": m, "games_played": 20}
        for p, t, s, m in rows
    ]
    return {"/injuries": lambda r: httpx.Response(200, json=body)}


def without(games: dict[str, int]) -> dict[str, Any]:
    """His logs, with the first `games[teammate]` of his 11 games as the ones without that teammate."""

    def logs(request: httpx.Request) -> httpx.Response:
        body = load("game-logs-cade-cunningham.json") | {"posted_line": POSTED}
        if off := request.url.params.get_list("players_off[]"):
            body["game_logs"] = sorted(body["game_logs"], key=lambda r: r["GAME_DATE"])[: games[off[0]]]
        return httpx.Response(200, json=body)

    return {"/games/game_logs": logs}


@needs_node
async def test_a_teammate_out_marks_the_games_they_missed_under_his_games(call):
    result = await call("get_spot", SPOT, via=rich_api())
    lane = result.meta["courtai/spot"]["missing"]
    html = render(result)

    assert [(m["player"], len(m["missed"]), m["over_line"]) for m in lane] == [("Jalen Duren", 4, "4/4")]
    assert lane[0]["missed"] == ["2025-11-21", "2025-12-12", "2025-12-30", "2026-01-15"]
    # One column per game: the first 4 of his 11 marked, the others not, each under its own bar.
    lane_svg = html[html.index("data-lane") :]
    columns = re.findall(r'class="(missed|track)" x="([\d.]+)"', lane_svg)
    bars = re.findall(r'class="bar \w+" data-bar="\d+" x="([\d.]+)"', html)
    assert [kind for kind, _ in columns] == ["missed"] * 4 + ["track"] * 7
    assert [x for _, x in columns] == bars
    assert "Duren 4/4 29.4" in words(html)
    assert "Jalen Duren" not in words(html.split("<svg")[0])  # drawn, so not listed again


@needs_node
async def test_a_small_role_or_a_season_long_absence_is_listed_not_drawn(call):
    via = rich_api(
        **reports(
            ("Tobias Harris", "DET", "Out", 31.0),
            ("Jalen Duren", "DET", "Out", 28.0),
            ("Ausar Thompson", "DET", "Out", 26.0),
            ("Paul Reed", "DET", "Out", 9.9),
        ),
        **without({"Tobias Harris": 11, "Jalen Duren": 0, "Ausar Thompson": 2, "Paul Reed": 5}),
    )
    result = await call("get_spot", SPOT, via=via)
    seen = words(render(result))

    assert [(m["player"], len(m["missed"])) for m in result.meta["courtai/spot"]["missing"]] == [
        ("Jalen Duren", 0),
        ("Ausar Thompson", 2),
    ]
    assert "DET also out Tobias Harris, Paul Reed" in seen
    # Under 3 games there is no count over the line, as in the text.
    assert "Duren 0 games" in seen and "Thompson 2 games" in seen


@needs_node
async def test_a_tapped_teammate_recounts_and_dims_the_other_games(call):
    result = await call("get_spot", SPOT, via=rich_api())
    picked = run_js(
        card_scripts("spot"),
        """(() => {
          const v = input.meta["courtai/spot"], el = { clientWidth: 600 };
          chart(v, null, "Jalen Duren", el);
          return [stats(v, null, "Jalen Duren"), laneCount(v, v.missing[0], 30), el.innerHTML];
        })()""",
        {"meta": result.meta},
    )

    assert words(picked[0]).strip() == "4/4 over 29.4 points in 4 games without Jalen Duren"
    assert [g["value"] for g in result.meta["courtai/spot"]["games"]][:4] == [31, 29, 32, 30]
    assert picked[1] == "2/4"  # exactly on the line is not over
    assert len(re.findall(r'class="bar \w+ dim"', picked[2])) == 7
    assert 'aria-pressed="true"' in picked[2]


@needs_node
async def test_a_failed_matchup_leaves_its_part_out(call):
    down = {"/games/matchup": lambda r: httpx.Response(503, json={"error": {"code": "unavailable"}})}
    seen = words(render(await call("get_spot", SPOT, via=rich_api(**down))))

    assert "8/11 over" in seen
    assert "27.5 PrizePicks" in seen and "26.5 Underdog +110/−136 · DraftKings −115/−105" in seen
    assert "Matchup unavailable" in seen
    assert "Pace" not in seen and "allows" not in seen


@needs_node
async def test_an_unread_injury_report_is_said_to_be_unavailable(call):
    down = {"/injuries": lambda r: httpx.Response(503, json={"error": {"code": "unavailable"}})}
    seen = words(render(await call("get_spot", SPOT, via=rich_api(**down))))

    assert "Injury report unavailable" in seen
    assert "Nobody out" not in seen


def minutes_read(document: dict[str, Any] = DETROIT) -> dict[str, Any]:
    return {MINUTES_PATH: lambda r: httpx.Response(200, json=document)}


@needs_node
async def test_his_projected_minutes_show_with_their_range_and_a_teammate_in_doubt(call):
    result = await call("get_spot", SPOT, via=rich_api(**minutes_read()))
    seen = words(render(result))

    assert result.meta["courtai/spot"]["projected"] == [
        {"min": 35.0, "lo": 32.0, "hi": 38.0, "without": []},
        {"min": 36.5, "lo": 33.0, "hi": 39.0, "without": ["Ausar Thompson"]},
    ]
    assert "projected 35 32–38" in seen
    assert "if out: 36.5 min, 33–39" in seen
    assert "Minutes projection made 10:15 AM ET" in seen
    assert "made 10:15 AM ET, is 35.0 min (32.0–38.0)" in text_of(result)


@needs_node
@pytest.mark.parametrize(("status", "minutes"), [("Out", 36.5), ("Available", 35.0)])
async def test_the_injury_report_settles_which_projection_shows(call, status, minutes):
    """The minutes read was made with Thompson questionable; the report has since said."""

    via = rich_api(
        **minutes_read(),
        **reports(("Ausar Thompson", "DET", status, 26.0)),
        **without({"Ausar Thompson": 4}),
    )
    result = await call("get_spot", SPOT, via=via)

    assert [(c["min"], c["without"]) for c in result.meta["courtai/spot"]["projected"]] == [(minutes, [])]
    assert "if out:" not in words(render(result))


def scenarios(*cases: tuple[dict[str, bool], tuple[float, float, float]]) -> dict[str, Any]:
    """Cade's minutes read as (who plays, (min, lo, hi)) cases, the first with everyone playing."""

    document = copy.deepcopy(DETROIT)
    cade = document["teams"]["DET"]["scenarios"][0]["players"][0]
    document["teams"]["DET"]["questionable"] = list(cases[0][0])
    document["teams"]["DET"]["scenarios"] = [
        {"if": plays, "players": [cade | dict(zip(("min", "lo", "hi"), numbers, strict=True))]}
        for plays, numbers in cases
    ]
    return minutes_read(document)


@pytest.mark.parametrize(
    ("read", "report"), [("PJ Washington", "P.J. Washington Jr."), ("VJ Edgecombe", "V.J. Edgecombe")]
)
async def test_a_teammate_spelled_differently_on_the_report_is_still_out(call, read, report):
    via = rich_api(
        **scenarios(({read: True}, (35, 32, 38)), ({read: False}, (36.5, 33, 39))),
        **reports((report, "DET", "Out", 26.0)),
        **without({report: 4}),
    )
    result = await call("get_spot", SPOT, via=via)

    assert [(c["min"], c["without"]) for c in result.meta["courtai/spot"]["projected"]] == [(36.5, [])]


async def test_every_teammate_in_doubt_who_moves_his_minutes_has_a_row(call):
    names = ("Ausar Thompson", "Tobias Harris", "Duncan Robinson", "Caris LeVert")
    alone = [({n: n != out for n in names}, (36.0 + k, 30, 42)) for k, out in enumerate(names)]
    both = ({n: n not in names[:2] for n in names}, (41, 36, 44))
    via = rich_api(**scenarios(({n: True for n in names}, (35, 32, 38)), *alone, both))
    result = await call("get_spot", SPOT, via=via)

    projected = result.meta["courtai/spot"]["projected"]
    assert [(c["min"], c["without"]) for c in projected] == [
        (35, []),
        (36, ["Ausar Thompson"]),
        (37, ["Tobias Harris"]),
        (38, ["Duncan Robinson"]),
        (39, ["Caris LeVert"]),
    ]


async def test_the_text_states_the_projection_the_report_settles(call):
    """Thompson out leaves the middle of the range as it was, so the read's own lines skip that case."""

    via = rich_api(
        **scenarios(({"Ausar Thompson": True}, (35, 32, 38)), ({"Ausar Thompson": False}, (35, 30, 40))),
        **reports(("Ausar Thompson", "DET", "Out", 26.0)),
        **without({"Ausar Thompson": 4}),
    )
    result = await call("get_spot", SPOT, via=via)

    assert result.meta["courtai/spot"]["projected"] == [{"min": 35.0, "lo": 30.0, "hi": 40.0, "without": []}]
    assert (
        "With Ausar Thompson Out on the day's injury report, CourtAI's minutes read is 35.0 min (30.0–40.0)."
    ) in text_of(result)


@needs_node
async def test_without_a_minutes_read_the_card_projects_nothing(call):
    down = {MINUTES_PATH: lambda r: httpx.Response(503, json={"error": {"code": "unavailable"}})}

    assert "project" not in words(render(await call("get_spot", SPOT, via=rich_api())))
    seen = words(render(await call("get_spot", SPOT, via=rich_api(**down))))
    assert "Minutes projection unavailable" in seen and "projected" not in seen


@needs_node
async def test_a_player_read_only_when_a_teammate_sits_has_no_headline_projection(call):
    document = copy.deepcopy(DETROIT)
    document["teams"]["DET"]["scenarios"][0]["players"].pop(0)
    via = rich_api(**{MINUTES_PATH: lambda r: httpx.Response(200, json=document)})
    seen = words(render(await call("get_spot", SPOT, via=via)))

    assert "if out: 36.5 min, 33–39" in seen
    assert "projected" not in seen


@needs_node
async def test_the_buttons_show_only_where_the_host_takes_messages(call):
    result = await call("get_spot", SPOT, via=rich_api())

    assert "data-ask" not in render(result)
    names = re.findall(r'data-ask="\d">([^<]+)<', render(result, asks=True))
    assert names == ["Without Duren", "Defenses like CHA", "Minutes trend", "All lines"]


@needs_node
@pytest.mark.parametrize(("capabilities", "takes"), [({"message": {"text": {}}}, True), ({}, False)])
def test_a_card_can_message_the_chat_only_when_the_host_says_so(capabilities, takes):
    listen = "window.parent.postMessage = (m) => (window.sent ??= []).push(m); window.addEventListener = (type, f) => { if (type === 'message') window.host = f; };"
    answer = """(() => {
      window.host({ source: window.parent, data: { jsonrpc: "2.0", id: 1, result: { hostCapabilities: input } } });
      return new Promise((r) => setTimeout(r)).then(() => {
        if (window.askHost) window.askHost("Show his minutes");
        return window.sent.filter((m) => m.method === "ui/message").map((m) => m.params);
      });
    })()"""

    sent = run_js([listen, *card_scripts("spot")], answer, capabilities)
    asked = {"role": "user", "content": [{"type": "text", "text": "Show his minutes"}]}
    assert sent == ([asked] if takes else [])


async def test_a_contribution_under_one_percent_still_ranks(call):
    result = await call("get_spot", SPOT | {"market": "3PM"}, via=rich_api())

    assert not result.is_error
    assert len(result.meta["courtai/spot"]["drivers"]) >= 1


@needs_node
async def test_a_probable_player_is_on_the_card(call):
    def report(request: httpx.Request) -> httpx.Response:
        body = load("injuries-2026-04-10.json")
        for row in body["injuries"]:
            row["status"] = "Probable" if row["status"] == "Out" else row["status"]
        return httpx.Response(200, json=body)

    seen = words(render(await call("get_spot", SPOT, via=rich_api(**{"/injuries": report}))))
    assert "DET probable Jalen Duren" in seen and "CHA probable Brandon Miller" in seen


@needs_node
async def test_players_listed_available_are_not_said_to_be_off_the_report(call):
    def report(request: httpx.Request) -> httpx.Response:
        body = load("injuries-2026-04-10.json")
        for row in body["injuries"]:
            row["status"] = "Available"
        return httpx.Response(200, json=body)

    seen = words(render(await call("get_spot", SPOT, via=rich_api(**{"/injuries": report}))))
    assert "Nobody else out, doubtful, questionable or probable" in seen and "Jalen Duren" not in seen


@needs_node
async def test_a_failed_board_leaves_out_the_prices_not_the_line(call):
    down = {"/games/board": lambda r: httpx.Response(503, json={"error": {"code": "unavailable"}})}
    result = await call("get_spot", SPOT, via=rich_api(**down))

    assert result.meta["courtai/spot"]["posted"] == []
    assert "8/11 over" in words(render(result))


@needs_node
async def test_an_answer_without_games_draws_nothing(call):
    result = await call("get_spot", {"player": "Jalen Williams", "date": SPOT["date"]})

    assert "courtai/spot" not in result.meta
    assert render(result) == ""
