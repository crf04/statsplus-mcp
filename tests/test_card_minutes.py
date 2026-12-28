"""The get_minutes card (crf04/statsplus#574): the Slate's biggest changes and each game's lineup, drawn by the
served card under Node from `_meta["courtai/minutes"]`. Taps go through the card's own click handler."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest

from card_js import card_scripts, needs_node, run_js
from fixture_api import FixtureTransport, load
from statsplus_mcp.tools.minutes import CARD_LINE

pytestmark = pytest.mark.anyio

# `taps` are the data attributes of the buttons pressed in turn, e.g. {"sit": "CHI|Coby White"}.
RENDER = """(() => {
  window.renderCard(input.d, input.meta);
  const root = document.getElementById("root");
  for (const dataset of input.taps) root.onclick({ target: { closest: () => ({ dataset }) } });
  return root.innerHTML;
})()"""


def render(result, *taps: dict[str, str]) -> str:
    payload = {"d": result.structured_content, "meta": result.meta, "taps": list(taps)}
    return run_js(card_scripts("minutes"), RENDER, payload)


def words(html: str) -> str:
    html = re.sub(r'<span class="short">[^<]*</span>', "", html)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def rows(html: str) -> list[str]:
    """Each lineup row's words, in order: name, Q or Sits, change, played, read."""

    return [
        words('<div class="line">' + part.split('<div class="detail">')[0].split("</div>")[0])
        for part in html.split('<div class="line">')[1:]
    ]


def asked_rows(html: str) -> list[str]:
    """Each row's words in the views that open on what was asked."""

    return [
        words('<div class="' + part.split("</div>")[0])
        for part in re.split(r'<div class="(?=cmp|change moves|miss)', html)[1:]
    ]


def serving(date: str, change) -> FixtureTransport:
    body: dict[str, Any] = load(f"minutes-slate-{date}.json")
    change(body)
    return FixtureTransport({f"/minutes/slates/{date}": lambda _request: httpx.Response(200, json=body)})


async def test_the_card_line_keeps_the_read_attributed_and_the_further_calls(call):
    apps = (await call("get_minutes", {})).content[0].text.splitlines()
    plain = await call("get_minutes", {}, apps=False)

    assert apps[1] == CARD_LINE
    assert (
        "CourtAI's minutes read and when it was made" in CARD_LINE and "make the further calls" in CARD_LINE
    )
    assert CARD_LINE not in plain.content[0].text
    assert "courtai/minutes" not in (plain.meta or {})


@needs_node
async def test_a_slate_opens_on_its_biggest_changes_with_a_button_per_game(call):
    def second_game(body):
        body["games"].append({"away": "NYK", "home": "CHA", "tip_at": None})
        body["teams"]["NYK"] = load("minutes-slate-2026-12-13.json")["teams"]["NYK"]

    result = await call("get_minutes", {}, via=serving("2026-12-14", second_game))
    html = render(result)
    seen = words(html)

    assert "Projected minutes" in seen and "Mon, Dec 14 · read 11:42 AM ET" in seen
    assert re.findall(r'data-game="\d" aria-pressed="(\w+)">([^<]+)<span>([^<]*)', html) == [
        ("false", "CHI @ TOR", "7:30 PM · 2 Q"),
        ("false", "NYK @ CHA", "1 Q"),
    ]
    # Largest change first, whichever way it goes.
    assert re.findall(r'data-pick="([^"]+)"', html) == ["TOR|Allen Graves", "CHI|Matas Buzelis"]
    assert "28.4 → 16 −12.4" in seen and "24.2 → 30 +5.8" in seen
    assert 'class="line"' not in html

    opened = render(result, {"pick": "TOR|Allen Graves"})
    assert re.search(r'data-game="0" aria-pressed="true"', opened)
    assert "Allen Graves ↓12.4 16" in rows(opened)
    assert "returns to second unit" in words(opened) and "Range 12–20 · last five 28.4" in words(opened)

    assert render(result, {"game": "1"}, {"game": "1"}) == html  # a second tap closes the game


@needs_node
async def test_a_team_opens_on_its_lineup_and_q_shows_it_without_him(call):
    result = await call("get_minutes", {"team": "CHI"})

    assert rows(render(result)) == [
        "Coby White Q 32",
        "Josh Giddey 33",
        "Norman Powell Q 28",
        "Matas Buzelis ↑5.8 30",
        "Nikola Vucevic 29",
        "Jordan Hawkins 9",
        "Buddy Hield 20",
    ]  # Kevin Huerter is read at 0
    assert rows(render(result, {"sit": "CHI|Norman Powell"})) == [
        "Coby White Q ↑1 33",
        "Josh Giddey 33",
        "Norman Powell Sits –",
        "Matas Buzelis ↑1 31",
        "Nikola Vucevic 29",
        "Jordan Hawkins ↑8 17",
        "Buddy Hield ↑4 24",
        "Kevin Huerter ↑6 6",
    ]
    white = rows(render(result, {"sit": "CHI|Coby White"}))
    assert "Josh Giddey ↑4 37" in white and "Norman Powell Q ↑3 31" in white and "Coby White Sits –" in white
    both = rows(render(result, {"sit": "CHI|Norman Powell"}, {"sit": "CHI|Coby White"}))
    assert "Josh Giddey ↑5 38" in both and "Kevin Huerter ↑12 12" in both
    assert render(result, *[{"sit": "CHI|Norman Powell"}] * 2) == render(result)
    assert "Ayo Dosunmu Right Ankle Sprain, new tonight, last five 29.2" in words(render(result))


@needs_node
async def test_a_player_opens_with_his_minutes_in_each_case_that_moves_him(call):
    result = await call("get_minutes", {"player": "Hawkins"})
    html = render(result)

    assert "Jordan Hawkins CHI @ TOR" in words(html) and "9 min bench · last five 10.2" in words(html)
    assert asked_rows(html) == [
        "Everyone plays 9 4–14",
        "N. Powell sits 17 13–21",
        "C. White sits 12 7–17",
        "N. Powell and C. White sit 20 15–25",
    ]
    assert "fringe wing" in words(html) and rows(html) == []

    html = render(result, {"full": "1"})
    detail = words(html.split('<div class="detail">')[1].split("</div>")[0])
    assert detail == (
        "Range 4–14 · last five 10.2 fringe wing N. Powell sits: 17 C. White sits: 12 "
        "N. Powell and C. White sit: 20"
    )
    assert html.count('class="detail"') == 1


@needs_node
async def test_a_finished_date_opens_on_the_case_that_happened_with_the_minutes_played(call):
    result = await call("get_minutes", {"date": "2026-12-13", "team": "NYK"})
    html = render(result)

    assert "played read" in words(html) and "· Final ·" in words(html)
    text = result.content[0].text
    happened = text.split("If OG Anunoby sits (what happened)")[1]
    for name, played in re.findall(r"- ([^,]+), \w+: .*?actual ([\d.]+) min", happened):
        assert any(row.startswith(name) and f" {float(played):g} " in row for row in rows(html)), name
    assert next(r for r in rows(html) if r.startswith("OG Anunoby")) == "OG Anunoby Sits DNP –"
    # The minutes played belong to that case only.
    assert "played" not in words(render(result, {"sit": "NYK|OG Anunoby"}))
    assert "Average miss this date 2.1 min · all dates 2.48 min over 12 reads" in words(html)


@needs_node
async def test_a_bench_player_who_starts_when_a_teammate_sits_is_listed_with_the_starters(call):
    def starts(body):
        case = body["teams"]["CHI"]["scenarios"][1]
        next(p for p in case["players"] if p["name"] == "Buddy Hield")["start"] = True

    result = await call("get_minutes", {"team": "CHI"}, via=serving("2026-12-14", starts))

    assert "- Buddy Hield: 20.0 → 24.0 min (18.0–30.0), now starting" in result.content[0].text
    starters, bench = render(result, {"sit": "CHI|Norman Powell"}).split('<div class="bench">')
    assert "Buddy Hield" in starters and "Buddy Hield" not in bench


@needs_node
@pytest.mark.parametrize("arguments", [{"player": "Jordan"}, {"date": "2026-12-12"}, {"team": "BOS"}])
async def test_an_answer_with_no_read_draws_nothing(call, arguments):
    result = await call("get_minutes", arguments)

    assert CARD_LINE not in result.content[0].text
    assert render(result) == ""


async def test_the_view_holds_only_what_the_text_says(call):
    result = await call("get_minutes", {"team": "CHI"})
    view, text = result.meta["courtai/minutes"], result.content[0].text

    assert "courtai/minutes" not in json.dumps(result.structured_content)
    (game,) = view["games"]
    (team,) = game["teams"]
    assert [c["sitting"] for c in team["cases"]] == [
        [],
        ["Norman Powell"],
        ["Coby White"],
        ["Norman Powell", "Coby White"],
    ]
    base = {p["player"]: p for p in team["cases"][0]["players"]}
    for p in base.values():
        assert f"- {p['player']}, {p['role']}: {p['min']:.1f} min ({p['lo']:.1f}–{p['hi']:.1f})" in text
    for case in team["cases"][1:]:
        for p in case["players"]:
            was = base[p["player"]]["min"]
            moved = f"- {p['player']}: {was:.1f} → {p['min']:.1f} min ({p['lo']:.1f}–{p['hi']:.1f})"
            assert was == p["min"] or moved in text


@needs_node
async def test_a_player_read_to_play_who_did_not_is_a_dnp(call):
    def benched(body):
        body["teams"]["CHA"]["scenarios"][0]["players"][2]["actual"] = 0.0

    result = await call(
        "get_minutes", {"date": "2026-12-13", "team": "CHA"}, via=serving("2026-12-13", benched)
    )

    assert rows(render(result)) == [
        "LaMelo Ball 34 33",
        "Brandon Miller ↑4.5 30.5 34",
        "Kon Knueppel DNP 30",
    ]


@needs_node
async def test_a_player_read_at_0_still_opens_when_asked_for(call):
    result = await call("get_minutes", {"player": "Huerter"})
    assert "0 min bench" in words(render(result))
    html = render(result, {"full": "1"})

    assert "Kevin Huerter 0" in rows(html)
    assert "Range 0–6 out of the rotation N. Powell sits: 6" in words(html)


@needs_node
async def test_a_range_that_moves_without_the_minutes_is_in_the_text_too(call):
    def wider(body):
        case = body["teams"]["CHI"]["scenarios"][1]
        next(p for p in case["players"] if p["name"] == "Josh Giddey").update(min=33.0, lo=21.0, hi=45.0)

    result = await call("get_minutes", {"team": "CHI"}, via=serving("2026-12-14", wider))

    assert "- Josh Giddey: 33.0 → 33.0 min (21.0–45.0)" in result.content[0].text
    shown = render(result, {"sit": "CHI|Norman Powell"}, {"open": "CHI|Josh Giddey"})
    assert "Range 21–45" in words(shown)


@needs_node
async def test_a_player_asked_about_in_a_sit_case_opens_on_his_minutes_in_it(call):
    result = await call("get_minutes", {"player": "Hawkins", "without": "Powell"})
    html, text = render(result), result.content[0].text

    # The asked case leads the text, before his read with everyone playing.
    assert text.splitlines()[4].startswith(
        "If Norman Powell sits (Coby White plays), Jordan Hawkins (CHI): CourtAI's minutes read, made 11:42 AM ET, "
        "is 17.0 min (13.0–21.0) off the bench, last five 10.2"
    )
    assert text.splitlines()[5].startswith("Jordan Hawkins (CHI): CourtAI's minutes read")
    assert "17 min if N. Powell sits" in words(html)
    assert [words(r) for r in re.findall(r'class="cmp on">(.*?)</div>', html)] == ["N. Powell sits 17 13–21"]
    assert "Norman Powell Sits –" in rows(render(result, {"full": "1"}))

    # Coby White sitting leaves Vucevic where he was: the case is still answered.
    same = await call("get_minutes", {"player": "Vucevic", "without": "Coby White"})
    assert "is 29.0 min (25.0–33.0) as a starter" in same.content[0].text.splitlines()[4]
    assert "C. White sits 29 25–33" in asked_rows(render(same))

    himself = await call("get_minutes", {"player": "Norman Powell", "without": "Norman Powell"})
    assert "Norman Powell (CHI): he does not play in this case." in himself.content[0].text
    assert "Does not play in this case" in words(render(himself))


@needs_node
async def test_a_sit_case_opens_on_who_gains_the_biggest_first(call):
    result = await call("get_minutes", {"without": ["Powell", "Coby White"]})
    html, lines = render(result), result.content[0].text.splitlines()

    assert "If Norman Powell and Coby White sit" in words(html)
    assert asked_rows(html) == [
        "Kevin Huerter 0 → 12 +12",
        "Jordan Hawkins 9 → 20 +11",
        "Buddy Hield 20 → 27 +7",
        "Josh Giddey 33 → 38 +5",
        "Matas Buzelis 30 → 32 +2",
        "Nikola Vucevic 29 → 30 +1",
    ]
    # The text opens on that case too, and lists it once.
    assert lines[4] == "Asked, from CourtAI's minutes read, made 11:42 AM ET:"
    assert [i for i, line in enumerate(lines) if line.startswith("If Norman Powell and Coby White sit")] == [
        5
    ]
    assert [line.split(":")[0] for line in lines[6:12]] == [
        "- Kevin Huerter",
        "- Jordan Hawkins",
        "- Buddy Hield",
        "- Josh Giddey",
        "- Matas Buzelis",
        "- Nikola Vucevic",
    ]
    assert "If Coby White sits (Norman Powell plays); 4+ minute gains: Josh Giddey:" in lines

    lineup = render(result, {"full": "1"})
    assert "Norman Powell Sits –" in rows(lineup) and "Coby White Sits –" in rows(lineup)
    assert render(result, {"full": "1"}, {"full": ""}) == html


@needs_node
async def test_players_are_compared_side_by_side_in_the_order_asked(call):
    names = ["Scottie Barnes", "Coby White", "Dosunmu", "Jordan", "Nobody Here"]
    result = await call("get_minutes", {"players": names})
    html, text = render(result), result.content[0].text

    assert asked_rows(html) == [
        "Scottie Barnes TOR 35 31–38",
        "Coby White CHI · Q 32 28–36 N. Powell sits: 33",
        "Ayo Dosunmu CHI Out: Right Ankle Sprain, new tonight, last five 29.2",
    ]
    assert "Scottie Barnes (TOR): CourtAI's minutes read, made 11:42 AM ET, is 35.0 min (31.0–38.0)" in text
    assert "Ayo Dosunmu (CHI) is listed Out" in text
    assert '"Jordan" matches 2 players, ask the user which: Jordan Hawkins (CHI), Jordan Walsh (TOR).' in text
    assert '"Nobody Here": no player matching it' in text
    assert "## CHI" not in text


@needs_node
async def test_players_on_a_finished_date_show_the_minutes_played(call):
    names = ["LaMelo Ball", "OG Anunoby"]
    result = await call("get_minutes", {"date": "2026-12-13", "players": names})
    html, text = render(result), result.content[0].text

    assert "Played 34" in asked_rows(html)[0] and ". Actual: 34.0 min" in text
    assert "Did not play" in asked_rows(html)[1] and ". Actual: did not play" in text
    assert [p["actual"] for p in result.structured_content["players"]] == [34.0, "did not play"]


@needs_node
async def test_a_game_opens_on_both_lineups(call):
    result = await call("get_minutes", {"game": "Bulls at Raptors"})
    html = render(result)

    assert "Josh Giddey 33" in rows(html) and "Scottie Barnes 35" in rows(html)
    assert "data-game" not in html

    wrong = await call("get_minutes", {"game": "BOS @ LAL"})
    assert "its games: CHI @ TOR." in wrong.content[0].text and render(wrong) == ""


@needs_node
async def test_the_track_record_is_told_and_draws_no_card(call, transport):
    result = await call("get_minutes", {"track_record": True})

    assert render(result) == ""
    assert "missed by 2.48 min on average (their last-five average missed by 3.65)" in result.content[0].text
    assert not any(r.url.path.startswith("/api/minutes/slates/") for r in transport.requests)

    dated = await call("get_minutes", {"track_record": True, "date": "2026-12-13"})
    assert render(dated) == ""
    assert "This date's score: 7 players" in dated.content[0].text


@needs_node
@pytest.mark.parametrize(
    ("without", "told"),
    [
        (
            "Giddey",
            "Josh Giddey plays in every case of CourtAI's minutes read for 2026-12-14. Its CHI cases are for "
            "Norman Powell or Coby White sitting. For past games missed, call "
            "get_rotation(team='CHI', without='Josh Giddey').",
        ),
        (
            "Scottie Barnes",
            "Scottie Barnes plays in every case of CourtAI's minutes read for 2026-12-14. It has no case with a "
            "TOR player sitting. For past games missed, call "
            "get_rotation(team='TOR', without='Scottie Barnes').",
        ),
        ("Nobody Here", 'No player matching "Nobody Here" is in CourtAI\'s minutes read for 2026-12-14.'),
    ],
)
async def test_a_sit_case_the_read_does_not_store_says_so(call, without, told):
    result = await call("get_minutes", {"without": without})

    assert result.content[0].text.splitlines() == [told]
    assert not result.is_error and render(result) == ""


async def test_a_player_already_out_is_counted_out_in_the_read(call):
    result = await call("get_minutes", {"without": "Dosunmu"})
    note = "Ayo Dosunmu is already listed Out, so every CHI minutes read here counts him out."

    assert note in result.content[0].text
    assert "sitting" not in result.meta["courtai/minutes"]
    both = await call("get_minutes", {"without": ["Dosunmu", "Powell"]})
    assert note in both.content[0].text
    assert both.meta["courtai/minutes"]["sitting"] == ["Norman Powell"]


@pytest.mark.parametrize(
    ("arguments", "told"),
    [
        ({"players": ["Coby White", "Barnes"], "team": "CHI"}, "`players` is its own view"),
        ({"game": "CHI @ TOR", "without": "Powell"}, "`game` is its own view"),
        ({"track_record": True, "player": "Hawkins"}, "`track_record` is its own view"),
        ({"players": ["Barnes", "Barnes"]}, "`players` takes 2 to 15 different names, got 1."),
        ({"without": ["Powell", "Anunoby"]}, "`without` takes players from one team"),
    ],
)
async def test_arguments_that_do_not_go_together_are_refused(call, arguments, told):
    def two_teams(body):
        body["teams"]["NYK"] = load("minutes-slate-2026-12-13.json")["teams"]["NYK"]

    result = await call("get_minutes", arguments, via=serving("2026-12-14", two_teams))

    assert result.is_error and told in result.content[0].text


def only_when_a_teammate_sits(team: str, name: str):
    def change(body):
        everyone = body["teams"][team]["scenarios"][0]
        everyone["players"] = [p for p in everyone["players"] if p["name"] != name]

    return change


@needs_node
async def test_the_asked_case_carries_its_own_why(call):
    def reason(body):
        case = body["teams"]["CHI"]["scenarios"][1]
        next(p for p in case["players"] if p["name"] == "Jordan Hawkins")["why"] = "takes the Powell minutes"

    result = await call(
        "get_minutes", {"player": "Hawkins", "without": "Powell"}, via=serving("2026-12-14", reason)
    )

    assert result.content[0].text.splitlines()[4].endswith("Why: takes the Powell minutes")
    seen = words(render(result))
    assert "takes the Powell minutes" in seen and "fringe wing" not in seen


@needs_node
async def test_a_player_read_only_in_a_sit_case_keeps_his_last_five_and_why(call):
    via = serving("2026-12-14", only_when_a_teammate_sits("CHI", "Jordan Hawkins"))
    asked = await call("get_minutes", {"player": "Hawkins", "without": "Powell"}, via=via)
    alone = await call("get_minutes", {"player": "Hawkins"}, via=via)

    assert "is 17.0 min (13.0–21.0) off the bench, last five 10.2" in asked.content[0].text
    assert "17 min if N. Powell sits · last five 10.2" in words(render(asked))
    assert "no read with every questionable player playing, last five 10.2" in alone.content[0].text
    assert "last five 10.2" in words(render(alone))


@needs_node
async def test_a_player_read_only_in_the_case_that_happened_shows_his_minutes_played(call):
    via = serving("2026-12-13", only_when_a_teammate_sits("NYK", "Miles McBride"))
    names = ["Miles McBride", "LaMelo Ball"]
    result = await call("get_minutes", {"date": "2026-12-13", "players": names}, via=via)

    assert ". Actual: 27.5 min" in result.content[0].text
    assert "Played 27.5" in asked_rows(render(result))[0]
