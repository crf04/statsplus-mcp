"""get_matchup with `all_players_diets`: every player's Diet shares in one game (crf04/statsplus#475).

The fixture is DET @ CHA in current mode with an injury report: Cade Cunningham is Questionable and badged,
Jalen Duren is Out and has no row, Ron Holland II has only a Play types Diet and every Base flagged thin,
and Miles Bridges has no Assist locations Diet.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from mcp import Client

from conftest import APPS
from fixture_api import NOW, FixtureTransport, load
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.results import MAX_RESULT_CHARS
from statsplus_mcp.vocabulary import SLICE_LABELS

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
DIETS = {**GAME, "all_players_diets": True}
HEAD = (
    "DET @ CHA Matchup, 2026-04-10 Slate. Every player's Diet (all_players_diets): his share and the "
    "league-average share in every slice of every Base, largest share first, as whole percents, each marked "
    "above, below or equal to the league's before rounding; a Base marked thin rests on a small sample. This "
    "view has no Matchup Scores, softest or toughest slices or Defense Sheet: call get_matchup without "
    "`all_players_diets` for those."
)
POOL = (
    " Players are the game's Player Pool, the players with a posted line, so a rotation player with no posted "
    "line is not listed."
)
CADE = [
    "  - Cade Cunningham, Questionable (Left ankle soreness): last-10 minutes average 35.3.",
    "    Shot types: Pull-ups 47% (league 40%, above); Less Than 10 ft 35% (league 30%, above); Catch & shoot 18% (league 16%, above).",
    "    Shot zones: Restricted area 31% (league 27%, above); Above-break 3 26% (league 23%, above); Mid-range 21% (league 19%, above); Paint (non-RA) 18% (league 16%, above); Corner 3 4% (league 5%, below).",
    "    Play types: PnR ball handler 37% (league 32%, above); Isolation 14% (league 13%, above); Misc 14% (league 13%, above); Transition 13% (league 12%, above); Spot up 8% (league 8%, below); Handoff 5% (league 6%, below); Post up 3% (league 4%, below); Cut 2% (league 4%, below); Off screen 2% (league 4%, below); PnR roll man 1% (league 3%, below); Putback 1% (league 3%, below).",
    "    Assist locations: Rim 41% (league 35%, above); Arc 3 24% (league 21%, above); Short mid-range 13% (league 12%, above); Corner 3 12% (league 12%, above); Long mid-range 10% (league 10%, equal).",
]  # fmt: skip
HOLLAND = [
    "  - Ron Holland II: last-10 minutes average 35.3.",
    "    Play types (thin): Transition 40% (league 34%, above); Spot up 20% (league 18%, above); Cut 20% (league 18%, above); Misc 20% (league 18%, above); Isolation 0% (league 2%, below); PnR ball handler 0% (league 2%, below); PnR roll man 0% (league 2%, below); Putback 0% (league 2%, below); Handoff 0% (league 2%, below); Off screen 0% (league 2%, below); Post up 0% (league 2%, below).",
]  # fmt: skip


def text_of(result) -> str:
    return result.content[0].text


def served(matchup: dict) -> FixtureTransport:
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


def injuries_fixture() -> dict:
    return load("matchup-injuries-0022501151.json")


def player(matchup: dict, name: str) -> dict:
    return next(p for p in matchup["players"] if p["name"] == name)


def labels_sit_with_their_values(result) -> None:
    """Parity checks the slices' values, not their labels (dict keys): each label sits with its own values,
    on its Base's line right under its player's line."""

    lines = text_of(result).splitlines()
    at = 0
    for team in result.structured_content["teams"]:
        for row in team["players"]:
            at = next(n for n in range(at, len(lines)) if lines[n].startswith(f"  - {row['player']}"))
            for offset, base in enumerate(row["diet"], start=1):
                line = lines[at + offset]
                assert line.startswith(f"    {base['base']}"), line
                for label, s in base["slices"].items():
                    if s["league_share"] is None:
                        assert f"{label} {s['share']} (league not reported)" in line
                    else:
                        assert f"{label} {s['share']} (league {s['league_share']}, {s['vs_league']})" in line


async def read(call, matchup: dict, **arguments):
    transport = served(matchup)
    result = await call("get_matchup", {**DIETS, **arguments}, via=transport)
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert missing_from_text(result.structured_content, text) == []
    labels_sit_with_their_values(result)
    blob = text + json.dumps(result.structured_content)
    for identity in ("0022501151", "1630595", "canonical_id", "nba_official:"):
        assert identity not in blob
    assert [r.url.path for r in transport.requests].count("/api/games/matchup") == 1
    return result


def test_no_two_known_slices_of_a_base_share_a_label():
    for base, labels in SLICE_LABELS.items():
        assert len(set(labels.values())) == len(labels), base


def with_shot_type(key: str) -> dict:
    matchup = load("matchup-injuries-0022501151.json")
    cade = next(p for p in matchup["players"] if p["name"] == "Cade Cunningham")
    cade["diet_shares"]["shot_types"].append({"key": key, "season": {"share": 0.05}})
    return matchup


async def test_two_slices_with_one_label_fail_loudly_in_the_player_view(call):
    # An unknown key reads as itself, so a new one is listed; "Catch & shoot" is already the label of the
    # backend key "Catch and Shoot", so a key spelled that way would hide one share behind the other.
    new = await call(
        "get_matchup", {**GAME, "player": "Cade Cunningham"}, via=served(with_shot_type("Floaters"))
    )
    assert not new.is_error, text_of(new)
    assert "  Shot types: Pull-ups 47% (league 40%, +0.7 SD); Less Than 10 ft 35% (league 30%, +0.5 SD); Catch & shoot 18% (league 16%, +0.2 SD); Floaters 5% (league not reported)." in text_of(new).splitlines()  # fmt: skip
    clash = await call(
        "get_matchup", {**GAME, "player": "Cade Cunningham"}, via=served(with_shot_type("Catch & shoot"))
    )
    assert clash.is_error
    assert text_of(clash) == "Error executing tool get_matchup"


async def test_one_call_lists_every_player_of_both_teams_with_his_whole_diet(call):
    result = await read(call, injuries_fixture())
    lines = text_of(result).splitlines()
    assert (
        lines[1] == f"{HEAD}{POOL} A player named with no injury status is not listed on the injury report."
    )
    det = lines.index(
        "DET players vs CHA, each with his minutes averaged over his last 10 games and his Diet by Base:"
    )
    cha = lines.index(
        "CHA players vs DET, each with his minutes averaged over his last 10 games and his Diet by Base:"
    )
    assert lines[det + 1 : det + 3] == [
        "DET injury report: Cade Cunningham (Questionable, Left ankle soreness); Jalen Duren (Out, Right knee sprain).",
        "  Listed Out on the official NBA injury report, so the Matchup has no row for them: Jalen Duren (Right knee sprain).",
    ]  # fmt: skip
    assert lines[det + 3 : cha] == CADE + HOLLAND
    assert lines[cha + 2] == (
        "  Listed Out on the official NBA injury report, so the Matchup has no row for them: "
        "Brandon Miller (Left wrist surgery recovery)."
    )
    assert lines[cha + 3] == "  - LaMelo Ball: last-10 minutes average 35.3."
    # Miles Bridges has no Assist locations Diet: that Base is left out, the others listed, and he is last.
    miles = lines.index("  - Miles Bridges: last-10 minutes average 35.3.")
    assert [line.split(":")[0] for line in lines[miles + 1 :]] == [
        "    Shot types",
        "    Shot zones",
        "    Play types",
    ]

    data = result.structured_content
    assert [(t["team"], t["opponent"], [p["player"] for p in t["players"]]) for t in data["teams"]] == [
        ("DET", "CHA", ["Cade Cunningham", "Ron Holland II"]),
        ("CHA", "DET", ["LaMelo Ball", "Miles Bridges"]),
    ]
    assert data["teams"][0]["out"] == [{"player": "Jalen Duren", "reason": "Right knee sprain"}]
    cade = data["teams"][0]["players"][0]
    assert cade["injury"] == {"status": "Questionable", "reason": "Left ankle soreness"}
    assert cade["minutes_last_10"] == "35.3"
    assert [b["base"] for b in cade["diet"]] == ["Shot types", "Shot zones", "Play types", "Assist locations"]
    assert cade["diet"][3] == {
        "base": "Assist locations",
        "slices": {
            "Rim": {"share": "41%", "league_share": "35%", "vs_league": "above"},
            "Arc 3": {"share": "24%", "league_share": "21%", "vs_league": "above"},
            "Short mid-range": {"share": "13%", "league_share": "12%", "vs_league": "above"},
            "Corner 3": {"share": "12%", "league_share": "12%", "vs_league": "above"},
            "Long mid-range": {"share": "10%", "league_share": "10%", "vs_league": "equal"},
        },
    }
    holland = data["teams"][0]["players"][1]
    assert "injury" not in holland
    assert holland["diet"][0]["thin"] is True
    assert holland["diet"][0]["slices"]["Isolation"] == {
        "share": "0%",
        "league_share": "2%",
        "vs_league": "below",
    }
    # A separate view: none of the team view or the score grid.
    for key in ("all_players", "rank_scale"):
        assert key not in data
    for key in ("top_scores", "opponent_softest", "opponent_toughest", "opponent_sheet"):
        assert key not in data["teams"][0]
    assert "Season Matchup Score" not in text_of(result)
    assert text_of(result).startswith("Reading: the user asked for every player's Diet: ")


async def test_shares_that_round_alike_still_say_which_side_of_league_they_are(call):
    matchup = injuries_fixture()
    cade = player(matchup, "Cade Cunningham")
    rim = next(f for f in cade["diet_shares"]["assist_locations"] if f["key"] == "AtRimAssists")
    rim["season"].update(share=0.116, league_average_share=0.12)
    result = await read(call, matchup)
    slices = result.structured_content["teams"][0]["players"][0]["diet"][3]["slices"]
    # 0.12 vs 0.116 and 0.116 vs 0.12 both print "12% (league 12%)"; 0.1 vs 0.1 is level.
    assert slices["Corner 3"] == {"share": "12%", "league_share": "12%", "vs_league": "above"}
    assert slices["Rim"] == {"share": "12%", "league_share": "12%", "vs_league": "below"}
    assert slices["Long mid-range"] == {"share": "10%", "league_share": "10%", "vs_league": "equal"}
    assert (
        "    Assist locations: Arc 3 24% (league 21%, above); Short mid-range 13% (league 12%, above); "
        "Corner 3 12% (league 12%, above); Rim 12% (league 12%, below); Long mid-range 10% (league 10%, equal)."
    ) in text_of(result).splitlines()


async def test_a_missing_league_share_null_share_or_diet_is_said_and_a_zero_share_kept(call):
    matchup = injuries_fixture()
    cade = player(matchup, "Cade Cunningham")
    catch, pullups, _ = cade["diet_shares"]["shot_types"]
    pullups["season"]["league_average_share"] = None
    catch["season"]["share"] = None
    player(matchup, "LaMelo Ball")["diet_shares"] = {}
    result = await read(call, matchup)
    lines = text_of(result).splitlines()
    assert (
        "    Shot types: Pull-ups 47% (league not reported); Less Than 10 ft 35% (league 30%, above)."
        in lines
    )
    shot_types = result.structured_content["teams"][0]["players"][0]["diet"][0]
    assert shot_types == {
        "base": "Shot types",
        "slices": {
            "Pull-ups": {"share": "47%", "league_share": None},
            "Less Than 10 ft": {"share": "35%", "league_share": "30%", "vs_league": "above"},
        },
    }
    assert "  - LaMelo Ball: last-10 minutes average 35.3. Diet: none reported." in lines
    lamelo = result.structured_content["teams"][1]["players"][0]
    assert lamelo == {"player": "LaMelo Ball", "minutes_last_10": "35.3", "diet": []}


async def test_every_base_sent_is_listed_and_each_one_flagged_thin_says_so(call):
    matchup = load("matchup-rebound-types-0022501151.json")
    player(matchup, "Cade Cunningham")["diet_thin"].update(rebound_types=True, shot_zones=True)
    result = await read(call, matchup)
    lines = text_of(result).splitlines()
    cade = result.structured_content["teams"][0]["players"][0]
    assert [(b["base"], b.get("thin", False), len(b["slices"])) for b in cade["diet"]] == [
        ("Shot types", False, 3),
        ("Shot zones", True, 5),
        ("Play types", False, 11),
        ("Assist locations", False, 5),
        ("Rebound types", True, 6),
    ]
    assert any(
        line.startswith("    Shot zones (thin): Restricted area 31% (league 27%, above);") for line in lines
    )
    assert any(line.startswith("    Rebound types (thin): ") for line in lines)
    # Only Cade sends a Rebound types Diet; no other player gains an empty one.
    duren = result.structured_content["teams"][0]["players"][1]
    assert [b["base"] for b in duren["diet"]] == [
        "Shot types",
        "Shot zones",
        "Play types",
        "Assist locations",
    ]


async def test_minutes_are_his_last_10_average_and_no_player_is_filtered(call):
    matchup = injuries_fixture()
    player(matchup, "Ron Holland II")["last_10_minutes"] = [4.0, None, 6.0, 3.0]
    player(matchup, "Miles Bridges")["last_10_minutes"] = []
    result = await read(call, matchup)
    lines = text_of(result).splitlines()
    assert "  - Ron Holland II: last-10 minutes average 4.3." in lines
    assert "  - Miles Bridges: last-10 minutes average none reported." in lines
    rows = [p for t in result.structured_content["teams"] for p in t["players"]]
    assert [(p["player"], p["minutes_last_10"]) for p in rows] == [
        ("Cade Cunningham", "35.3"),
        ("Ron Holland II", "4.3"),
        ("LaMelo Ball", "35.3"),
        ("Miles Bridges", None),
    ]


async def test_a_past_game_keeps_the_grids_historical_wording(call):
    matchup = injuries_fixture()
    matchup["experience"]["mode"] = "historical"
    matchup["experience"]["player_source"] = "game_logs"
    matchup["experience"]["sections"]["injuries"]["context"] = "pregame"
    result = await read(call, matchup)
    lines = text_of(result).splitlines()
    assert lines[1] == (
        f"{HEAD} A past game marks no player's injury status here; each team's pregame injury report is listed "
        "above."
    )
    assert result.structured_content.get("player_pool") is None
    assert "DET pregame injury report: Cade Cunningham (Questionable, Left ankle soreness); Jalen Duren (Out, Right knee sprain)." in lines  # fmt: skip
    assert "  - Cade Cunningham: last-10 minutes average 35.3." in lines
    assert "Listed Out on the official NBA injury report" not in text_of(result)
    assert "not listed on the injury report" not in text_of(result)


@pytest.mark.parametrize(
    ("arguments", "conflict"),
    [
        ({"player": "Cade Cunningham"}, "`player`"),
        ({"all_players": True}, "`all_players`"),
        ({"market": "PTS"}, "`market`"),
        ({"all_players": True, "market": "REB"}, "`all_players` or `market`"),
        (
            {"team": "DET", "opponent": "CHA", "game": None, "date": None, "player": "Cade Cunningham"},
            "`player`",
        ),
    ],
)
async def test_a_conflicting_argument_is_refused_before_any_read(call, transport, arguments, conflict):
    result = await call("get_matchup", {**DIETS, **arguments})
    assert result.is_error
    assert text_of(result) == (
        f"`all_players_diets` cannot be combined with {conflict}: it is its own view, every player's whole Diet "
        "in the game. Call it with no `player`, `all_players` or `market`; for one player's Diet, pass "
        "`player` alone, and for every player's scores, `all_players`."
    )
    assert transport.requests == []


async def test_the_diet_view_is_cached_apart_and_a_cached_view_never_answers_a_refused_call(server_for):
    transport = served(injuries_fixture())
    cache = SharedCache(clock=NOW.timestamp)
    async with Client(server_for(transport, cache=cache), extensions=[APPS]) as client:
        plain = await client.call_tool("get_matchup", GAME)
        diets = await client.call_tool("get_matchup", DIETS)
        with_market = await client.call_tool("get_matchup", {**DIETS, "market": "PTS"})
        plain_again = await client.call_tool("get_matchup", {**GAME, "all_players_diets": False})
    assert "opponent_sheet" in plain.structured_content["teams"][0]
    assert "opponent_sheet" not in diets.structured_content["teams"][0]
    assert diets.structured_content["teams"][0]["players"][0]["diet"]
    assert with_market.is_error
    assert plain_again.structured_content == plain.structured_content
    assert [r.url.path for r in transport.requests].count("/api/games/matchup") == 1


def production_provenance(size: int) -> dict:
    """A provenance block whose JSON is `size` characters, the size production game answers carry."""

    block = {"generation": [], "sources": {}, "padding": ""}
    block["padding"] = "x" * (size - len(json.dumps(block)))
    return block


def dense(per_team: int) -> dict:
    """The Rebound types fixture with `per_team` players on each team, each with Cade's whole Diet (30 slices
    in five Bases) and every league share different, Cade first and badged Questionable."""

    matchup = load("matchup-rebound-types-0022501151.json")
    report = injuries_fixture()
    matchup["experience"] = report["experience"]
    matchup["injuries"] = report["injuries"]
    cade = player(matchup, "Cade Cunningham")
    cade["injury_badge_ref"] = "nba_official:2026-04-10:DET@CHA:cadecunningham"
    rows = [cade]
    for team in ("DET", "CHA"):
        for n in range(1, per_team + 1 - (team == "DET")):
            clone = deepcopy(cade)
            clone.update(name=f"{team} Player {n:02d}", tricode=team, canonical_id=9_000_000 + len(rows))
            clone["injury_badge_ref"] = None
            for facts in clone["diet_shares"].values():
                for i, fact in enumerate(facts):
                    fact["season"]["league_average_share"] = round(
                        fact["season"]["share"] - 0.001 * (n + i), 4
                    )
            rows.append(clone)
    matchup["players"] = rows
    return matchup


def size_of(result) -> int:
    return len(text_of(result)) + len(json.dumps(result.structured_content))


async def test_twenty_six_players_with_full_diets_fit_with_production_provenance(call):
    matchup = dense(13)
    matchup["provenance"] = production_provenance(27_000)
    result = await read(call, matchup)
    teams = result.structured_content["teams"]
    assert [len(t["players"]) for t in teams] == [13, 13]
    assert [sum(len(b["slices"]) for b in p["diet"]) for t in teams for p in t["players"]] == [30] * 26
    assert teams[1]["players"][-1]["player"] == "CHA Player 13"
    assert "  - CHA Player 13: last-10 minutes average 35.3." in text_of(result).splitlines()
    # Not an error, so the view measured itself under its budget; the result is under the cap.
    assert size_of(result) < MAX_RESULT_CHARS


async def test_a_diet_view_over_the_budget_is_an_error_with_no_player(call):
    matchup = dense(13)
    matchup["provenance"] = production_provenance(40_000)
    result = await call("get_matchup", DIETS, via=served(matchup))
    assert result.is_error
    assert text_of(result) == (
        "Every player's Diet in this game is over the answer size limit, so no player is returned (never part "
        "of the list). Call get_matchup with `player` for each player's Diet instead."
    )
    assert result.structured_content is None


async def test_the_player_view_and_the_diet_view_read_one_diet(call):
    single = await call("get_matchup", {**GAME, "player": "Cade Cunningham"}, via=served(injuries_fixture()))
    every = await read(call, injuries_fixture())
    one = [(b["base"], [s["slice"] for s in b["slices"]], [s["share"] for s in b["slices"]]) for b in single.structured_content["diet"]]  # fmt: skip
    cade = every.structured_content["teams"][0]["players"][0]["diet"]
    assert one == [(b["base"], list(b["slices"]), [s["share"] for s in b["slices"].values()]) for b in cade]
    assert [s["league_share"] for s in single.structured_content["diet"][2]["slices"]] == [
        s["league_share"] for s in cade[2]["slices"].values()
    ]


async def test_an_unscheduled_team_matchup_lists_its_own_players_diets(call, transport):
    result = await call("get_matchup", {"team": "DET", "opponent": "CHA", "all_players_diets": True})
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert missing_from_text(result.structured_content, text) == []
    labels_sit_with_their_values(result)
    data = result.structured_content
    assert [(t["team"], [p["player"] for p in t["players"]]) for t in data["teams"]] == [
        ("DET", ["Cade Cunningham", "Jalen Duren", "Ron Holland II"])
    ]
    assert text.splitlines()[1].startswith("Unscheduled Matchup (no scheduled game), data as of ")
    assert "Limit: Not applicable to an unscheduled matchup (no game): injuries, posted lines, participants and head-to-head rows." in text.splitlines()  # fmt: skip
    assert transport.unscheduled_params() == [{"team": "DET", "opponent": "CHA"}]


async def test_the_server_tells_the_model_when_to_ask_for_every_players_diet(server_for, transport):
    async with Client(server_for(transport)) as client:
        instructions = client.instructions
        tool = next(t for t in (await client.list_tools()).tools if t.name == "get_matchup")
    assert (
        "For every player's Diet shares in one game, call get_matchup once with that `game`, no `player` and "
        "`all_players_diets` true, never get_matchup once per player."
    ) in instructions
    assert tool.input_schema["properties"]["all_players_diets"]["default"] is False
    assert "pass `all_players_diets` true for every player's Diet in the game" in tool.description
