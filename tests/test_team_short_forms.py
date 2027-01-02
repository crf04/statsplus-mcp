"""A tool argument that names a team reads the short forms other sites use (crf04/statsplus#669)."""

from __future__ import annotations

import pytest

from fixture_api import FixtureTransport, text_of
from statsplus_mcp.resolve import TEAM_NAMES, Candidate, resolve_game, resolve_player, resolve_team

DATE = "2026-04-10"
SHORT_FORMS = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "PHO": "PHX", "SA": "SAS", "WSH": "WAS"}
QUALIFIERS = [{"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}]

# Places a tool takes a team, with TEAM standing for it. get_minutes is left out: its fixture Slate has no WAS.
CALLS = [
    ("get_matchup", {"date": DATE, "game": "BOS @ TEAM"}),
    ("get_matchup", {"date": DATE, "player": "Cade Cunningham (TEAM)"}),
    ("get_matchup", {"player": "Cade Cunningham", "opponent": "TEAM"}),
    ("get_matchup", {"player": "Cade Cunningham (TEAM)", "opponent": "CHA"}),
    ("get_matchup", {"team": "TEAM", "opponent": "CHA"}),
    ("get_board", {"date": DATE, "market": "PTS", "team": "TEAM"}),
    ("query_game_logs", {"player": "Cade Cunningham", "opponent": "TEAM"}),
    (
        "query_game_logs",
        {"players": [{"player": "Cade Cunningham", "opponent": "TEAM"}, {"player": "Jalen Duren"}]},
    ),
    ("save_filter_set", {"name": "x", "player": "Cade Cunningham", "opponent": "TEAM"}),
    ("get_targets", {"date": DATE, "opponent": "TEAM"}),
    ("backtest_draft_target", {"opponent": "TEAM", "qualifiers": QUALIFIERS}),
    ("save_target", {"opponent": "TEAM", "qualifiers": QUALIFIERS}),
    ("get_injuries", {"date": DATE, "team": "TEAM"}),
    ("get_injury_scenarios", {"date": DATE, "game": "BOS @ TEAM"}),
    ("get_on_off", {"team": "TEAM", "off": ["Nikola Jokic"]}),
    ("get_rotation", {"team": "TEAM"}),
    ("get_rotation", {"player": "Cade Cunningham (TEAM)"}),
    ("get_rotation", {"date": DATE, "game": "BOS @ TEAM"}),
]


def named(value, team):
    if isinstance(value, str):
        return value.replace("TEAM", team)
    if isinstance(value, list):
        return [named(item, team) for item in value]
    if isinstance(value, dict):
        return {key: named(item, team) for key, item in value.items()}
    return value


@pytest.mark.anyio
@pytest.mark.parametrize(("tool", "arguments"), CALLS, ids=lambda v: v if isinstance(v, str) else "-".join(v))
async def test_wsh_gets_the_answer_was_gets(call, tool, arguments):
    sent, answers = {}, {}
    for team in ("WSH", "WAS"):
        transport = FixtureTransport()
        result = await call(tool, named(arguments, team), via=transport)
        # A miss may quote the words asked for.
        answers[team] = text_of(result).replace("WSH", "WAS")
        assert "validation error" not in answers[team]
        sent[team] = [(r.method, str(r.url), r.content) for r in transport.requests]
    assert sent["WSH"] == sent["WAS"] != []
    assert answers["WSH"] == answers["WAS"]


@pytest.mark.anyio
async def test_a_game_asked_for_as_wsh_prints_was(call):
    answer = text_of(await call("get_matchup", {"date": DATE, "game": "BOS @ WSH"}))
    assert "BOS @ WAS" in answer and "WSH" not in answer


@pytest.mark.parametrize(("short", "tricode"), SHORT_FORMS.items())
def test_a_short_form_names_its_one_team(short, tricode):
    assert resolve_team(short) == resolve_team(short.lower()) == tricode
    # Every team plays, so a short form that is also the start of a name ("SA") must still pick one game.
    codes = [tricode, *(code for code in TEAM_NAMES if code != tricode)]
    games = [
        {"away_team": {"tricode": away}, "home_team": {"tricode": home}}
        for away, home in zip(codes[::2], codes[1::2], strict=True)
    ]
    assert resolve_game(short, games).game is games[0]
    namesakes = [Candidate("Jalen Williams", tricode), Candidate("Jalen Williams", "MEM")]
    assert resolve_player(f"Jalen Williams ({short})", namesakes).player == namesakes[0]


@pytest.mark.anyio
@pytest.mark.parametrize("opponent", ["WSX", "New", ""])
async def test_a_name_of_no_one_team_is_still_refused(call, transport, opponent):
    result = await call("query_game_logs", {"player": "Cade Cunningham", "opponent": opponent})
    assert result.is_error
    assert "Washington Wizards (WAS)" in text_of(result)
    assert transport.requests == []


@pytest.mark.anyio
async def test_game_logs_take_the_opponent_by_name(call, transport):
    await call("query_game_logs", {"player": "Cade Cunningham", "opponent": "Thunder"})
    sent = [
        r.url.params.get("opponent_tricode") for r in transport.requests if r.url.path.endswith("/game_logs")
    ]
    assert sent == ["OKC"]
