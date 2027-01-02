"""The defense by position card (crf04/statsplus#668): `get_defense_ranks` with a position Base draws a row per team
and a column per position from `_meta["courtai/positions"]`, one stat at a time. Every other answer draws nothing.
The card is run under Node from the served HTML."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import FixtureTransport, load, text_of
from statsplus_mcp.results import CARD_LINE

pytestmark = pytest.mark.anyio

GROUPS = {"base": "Position groups"}
VIEW = "courtai/positions"
# The card's click and change handlers, kept so a test can press a button or pick a stat.
CAPTURE = "document.addEventListener = (type, fn) => { (window.handlers ??= {})[type] = fn; };"
RENDER = """(() => {
  window.renderCard(input.d, input.meta);
  for (const [type, data] of input.steps) {
    const target = { dataset: data, value: data.v, closest: () => ({ dataset: data }) };
    window.handlers[type]({ target });
  }
  const root = document.getElementById("root");
  return [root.innerHTML, root.className];
})()"""


def render(result: Any, *steps: tuple[str, str, str]) -> tuple[str, str]:
    payload = {
        "d": result.structured_content,
        "meta": result.meta,
        "steps": [(event, {"k": k, "v": v}) for event, k, v in steps],
    }
    html, cls = run_js([CAPTURE, *card_scripts("positions")], RENDER, payload)
    return html, cls


def words(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def rows(html: str) -> list[str]:
    """Each table row's words, in the order drawn, the column heads first."""

    return [words(r) for r in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)]


def league(stat: str, *columns: tuple[str, float]) -> FixtureTransport:
    """Thirty teams, T01 to T30, each column ranking team Tn at n; Wing ranks them the other way round."""

    def teams(position: str, allowed: float) -> list[dict[str, Any]]:
        ranked = [
            {
                "tricode": f"T{31 - rank if position == 'Wing' else rank:02d}",
                "rank": rank,
                "vs_expected": (rank - 15) / 100,
                "allowed_per_game": allowed,
                "games": 30,
            }
            for rank in range(30, 0, -1)
        ]
        return ranked

    body = deepcopy(load("position-defense-group.json"))
    body["rows"] = [{"position": p, "stat": stat, "teams": teams(p, a)} for p, a in columns]
    return FixtureTransport({"/teams/position-defense": lambda request: httpx.Response(200, json=body)})


async def test_the_answer_carries_every_stat_for_the_card_and_keeps_its_text(call):
    result = await call("get_defense_ranks", GROUPS)
    plain = await call("get_defense_ranks", GROUPS, apps=False)

    view = result.meta[VIEW]
    assert view["opens_on"] == "PTS"
    assert view["main"] == ["PTS", "REB", "AST", "3PM", "PRA"]
    assert list(view["stats"]) == [
        "PTS", "REB", "AST", "3PM", "PRA", "3PA", "FTA", "STL", "BLK", "TOV", "PR", "PA", "RA", "SB", "FGA",
        "FGM", "FG2A", "FG2M", "FTM", "OREB", "DREB",
    ]  # fmt: skip
    # The All row stays in the text; the card shows positions only.
    assert [c["position"] for c in view["stats"]["REB"]] == ["Guard", "Wing", "Big"]
    assert view["stats"]["REB"][2] == {
        "position": "Big",
        "thin": False,
        "teams": [["WAS", 30, "+16%"], ["NOP", 29, "+10%"], ["CHA", 1, "-14%"]],
    }
    assert VIEW not in result.structured_content
    assert CARD_LINE in text_of(result)
    # A client without cards gets neither the data nor the card line, and the same answer.
    assert (plain.meta or {}).get(VIEW) is None
    assert text_of(plain) == text_of(result).replace(CARD_LINE + "\n", "")


@needs_node
async def test_the_card_opens_on_the_asked_stat_with_each_percent_and_rank(call):
    html, cls = render(await call("get_defense_ranks", {**GROUPS, "metric": "REB"}))

    assert cls == "card"
    assert "Rebounds allowed by position" in html
    assert "2025-26" in words(html)
    drawn = rows(html)
    assert drawn[0] == "Guards Wings Bigs"
    was = next(r for r in drawn if r.startswith("WAS"))
    assert was.startswith("WAS +7% 26 ")
    assert was.endswith("+16% 30")
    assert next(r for r in drawn if r.startswith("CHA")).endswith("−14% 1")


@needs_node
async def test_a_column_sorts_and_show_all_opens_the_middle(call):
    result = await call(
        "get_defense_ranks", GROUPS, via=league("PTS", ("Guard", 40), ("Wing", 40), ("All", 110))
    )

    def teams(html: str) -> list[str]:
        return [r.split()[0] for r in rows(html)[1:] if r]

    assert teams(render(result)[0]) == [
        "T30", "T29", "T28", "T27", "T26", "T05", "T04", "T03", "T02", "T01"
    ]  # fmt: skip
    by_wing = render(result, ("click", "by", "Wing"))[0]
    assert teams(by_wing) == ["T01", "T02", "T03", "T04", "T05", "T26", "T27", "T28", "T29", "T30"]
    assert rows(by_wing)[1] == "T01 −14% 1 +15% 30"
    opened = render(result, ("click", "open", "1"))[0]
    assert teams(opened) == [f"T{n:02d}" for n in range(30, 0, -1)]
    assert "Show fewer" in opened
    assert len(teams(render(result, ("click", "open", "1"), ("click", "open", ""))[0])) == 10


@needs_node
async def test_another_stat_is_picked_from_the_card(call):
    result = await call("get_defense_ranks", {**GROUPS, "metric": "REB"})

    assert "Assists allowed by position" in render(result, ("click", "stat", "AST"))[0]
    html = render(result, ("change", "stat", "TOV"))[0]
    assert "Turnovers allowed by position" in html
    assert '<option value="TOV" selected>' in html
    assert rows(html)[1].startswith("PHX +16% 30")
    assert 'aria-pressed="true"' not in html


@needs_node
async def test_a_position_under_two_a_game_is_greyed_without_colour(call):
    result = await call("get_defense_ranks", GROUPS, via=league("PTS", ("Guard", 2.0), ("Big", 1.9)))

    html = render(result)[0]
    top = re.search(r'<tr><th scope="row">T30</th>(.*?)</tr>', html).group(1)
    guard, big = re.findall(r"<td.*?</td>", top)
    assert "thin" not in guard and "background" in guard
    assert 'class="thin"' in big and "background" not in big
    assert words(big) == "+15% 30"
    assert "Grey: Bigs average under 2 a game, too few to read." in html


@needs_node
async def test_an_unranked_team_is_a_dash_and_sorts_last(call):
    body = load("position-defense-group.json")
    guard = next(r for r in body["rows"] if (r["position"], r["stat"]) == ("Guard", "REB"))
    guard["teams"][0] = {**guard["teams"][0], "vs_expected": None, "rank": None}
    via = FixtureTransport({"/teams/position-defense": lambda request: httpx.Response(200, json=body)})

    drawn = rows(render(await call("get_defense_ranks", {**GROUPS, "metric": "REB"}, via=via))[0])

    assert drawn[1].startswith("UTA +9% 29")
    dallas = next(i for i, r in enumerate(drawn) if r.startswith("DAL"))
    assert drawn[dallas].startswith("DAL —")
    assert dallas > next(i for i, r in enumerate(drawn) if r.startswith("NYK"))


@needs_node
@pytest.mark.parametrize(
    "arguments",
    [
        {"base": "Shot zones"},
        {**GROUPS, "metric": "rebounds"},
        {"base": "Five positions"},  # unavailable in the fixture's season
    ],
)
async def test_every_other_answer_draws_nothing(call, arguments):
    result = await call("get_defense_ranks", arguments)

    assert not result.is_error
    assert CARD_LINE not in text_of(result)
    assert render(result) == ("", "")
