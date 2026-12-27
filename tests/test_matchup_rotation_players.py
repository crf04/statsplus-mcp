"""Rotation Players (crf04/statsplus#459): a scheduled Matchup's players with no line in CourtAI's books who
played recent minutes. The backend lists them after the Player Pool with `player_source: "rotation"`, empty
line fields, `season_averages: {}` and `last_five_games` entries with `stats: {}`.

The fixture is DET @ CHA in current mode with an injury report (Cade Cunningham Questionable, Jalen Duren and
Brandon Miller Out). Marcus Sasser (DET) is Cade's scores and Diet with no line and no badge; Moussa Diabate
(CHA) is LaMelo Ball's with no provider line but Cade's sportsbook quotes.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, full_slate, load
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
NO_LINE = "no line in CourtAI's books, listed for recent minutes"
BOOKS_ONLY = "no provider line in CourtAI's books (sportsbook quotes only), listed for recent minutes"
LAMELO_CELLS = (
    "PTS +1% vs league (favourable) | AST +3% vs league (favourable) | 3PM +3% vs league (favourable)."
)


def text_of(result) -> str:
    return result.content[0].text


def player(matchup: dict, name: str) -> dict:
    return next(p for p in matchup["players"] if p["name"] == name)


def rotation(base: dict, name: str, canonical_id: int, *, book_lines: dict | None = None) -> dict:
    """`base`'s scores, Diet and minutes as the backend sends a Rotation Player row."""

    row = deepcopy(base)
    row.update(
        name=name,
        canonical_id=canonical_id,
        player_source="rotation",
        stat_categories=[],
        focal_game_line=None,
        posted_markets=[],
        provenance={},
        lines={},
        line_prices={},
        season_averages={},
        last_five_games=[
            {
                "game_id": "0022501140",
                "game_date": "2026-04-08",
                "matchup": "DET @ MIA",
                "minutes": 12.0,
                "stats": {},
            }
        ],
        injury_badge_ref=None,
        book_lines=deepcopy(book_lines) if book_lines else {},
    )
    return row


def with_rotation() -> dict:
    matchup = load("matchup-injuries-0022501151.json")
    # The fixture's rows say `game_logs`; a current Matchup's pool rows say `player_pool` (the other tests keep
    # the fixture's, so a row that is neither stays a pool row there).
    for row in matchup["players"]:
        row["player_source"] = "player_pool"
    cade, lamelo = player(matchup, "Cade Cunningham"), player(matchup, "LaMelo Ball")
    sasser = rotation(cade, "Marcus Sasser", 1631204)
    diabate = rotation(lamelo, "Moussa Diabate", 1631217, book_lines=cade["book_lines"])
    # As the backend sends them: each team's pool rows, then its Rotation Players.
    matchup["players"][2:2] = [sasser]
    matchup["players"].append(diabate)
    return matchup


def served(matchup: dict) -> FixtureTransport:
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


async def read(call, matchup: dict, tool: str = "get_matchup", **arguments):
    result = await call(tool, {**GAME, **arguments}, via=served(matchup))
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert missing_from_text(result.structured_content, text) == []
    blob = text + json.dumps(result.structured_content)
    for identity in ("1631204", "1631217", "canonical_id", "None", "posted markets", "targetable"):
        assert identity not in blob
    return result


# --- the player view -------------------------------------------------------------


async def test_a_rotation_player_answers_with_his_scores_and_diet_and_says_once_he_has_no_line(call):
    result = await read(call, with_rotation(), player="Marcus Sasser")
    text = text_of(result)
    lines = text.splitlines()
    data = result.structured_content
    assert data["player"]["rotation"] == NO_LINE
    assert "Marcus Sasser: no line in CourtAI's books, listed for recent minutes." in lines
    assert text.count("no line") == 1
    assert data["posted_lines"] == [] and "no_posted_lines" not in data
    assert [m["market"] for m in data["markets"]] == ["PTS", "REB", "AST", "3PM", "PRA", "TOV"]
    assert all(m["no_line"] for m in data["markets"])
    assert any(line.startswith("PTS: Season +8% vs league (favourable)") for line in lines)
    assert "His Diet by Base, largest share first (league-average share and usage SD in brackets):" in lines
    assert "Minutes, last 10 games, oldest first:" in text
    # His last five games carry no stat values: no row of blanks, no game-log line built from them.
    assert "2026-04-08" not in text and "DET @ MIA" not in text


async def test_one_market_of_a_rotation_player_still_answers(call):
    result = await call(
        "get_matchup", {**GAME, "player": "Marcus Sasser", "market": "PTS"}, via=served(with_rotation())
    )
    assert not result.is_error, text_of(result)
    assert result.structured_content["asked_market"] == "PTS"
    assert (
        "Marcus Sasser: no line in CourtAI's books, listed for recent minutes."
        in text_of(result).splitlines()
    )


async def test_a_rotation_player_with_sportsbook_quotes_shows_them_and_says_no_provider_line(call):
    result = await read(call, with_rotation(), player="Moussa Diabate")
    text = text_of(result)
    lines = text.splitlines()
    assert result.structured_content["player"]["rotation"] == BOOKS_ONLY
    assert f"Moussa Diabate: {BOOKS_ONLY}." in lines
    posted = result.structured_content["posted_lines"]
    assert [(m["market"], m["providers"]) for m in posted] == [("PTS", []), ("REB", []), ("3PM", [])]
    assert "PTS posted lines, American odds as posted (sportsbooks as of 2026-04-10T21:04:11Z):" in lines


async def test_a_pool_players_view_does_not_mention_rotation(call):
    result = await read(call, with_rotation(), player="Cade Cunningham")
    assert "rotation" not in result.structured_content["player"]
    assert "listed for recent minutes" not in text_of(result)


async def test_a_player_listed_out_keeps_the_out_answer_with_rotation_rows_present(call):
    result = await call("get_matchup", {**GAME, "player": "Jalen Duren"}, via=served(with_rotation()))
    assert text_of(result).startswith(
        "Jalen Duren (DET) is listed Out on the official NBA injury report (Right knee sprain) for DET @ CHA "
        "(2026-04-10 Slate), so the Matchup has no row for him."
    )


# --- the team view and the grid --------------------------------------------------


async def test_the_team_view_marks_a_rotation_player_once_among_the_top_scores(call):
    result = await read(call, with_rotation())
    det = result.structured_content["teams"][0]
    assert [(s["player"], s["market"], s.get("rotation")) for s in det["top_scores"]] == [
        ("Cade Cunningham", "AST", None),
        ("Marcus Sasser", "AST", NO_LINE),
        ("Cade Cunningham", "PTS", None),
        ("Marcus Sasser", "PTS", None),
        ("Cade Cunningham", "TOV", None),
    ]
    line = next(x for x in text_of(result).splitlines() if x.startswith("DET top Season Matchup Scores"))
    assert (
        "; Marcus Sasser (no line in CourtAI's books, listed for recent minutes) AST +10% vs league" in line
    )
    assert line.count("no line") == 1


async def test_the_grid_lists_each_teams_pool_first_and_marks_each_rotation_row(call):
    result = await read(call, with_rotation(), all_players=True)
    lines = text_of(result).splitlines()
    grid = result.structured_content["all_players"]
    assert [[(p["player"], p.get("rotation")) for p in t["players"]] for t in grid["teams"]] == [
        [("Cade Cunningham", None), ("Ron Holland II", None), ("Marcus Sasser", NO_LINE)],
        [("LaMelo Ball", None), ("Miles Bridges", None), ("Moussa Diabate", BOOKS_ONLY)],
    ]
    assert f"  - Moussa Diabate, {BOOKS_ONLY}: {LAMELO_CELLS}" in lines
    assert any(x.startswith(f"  - Marcus Sasser, {NO_LINE}: PTS +8% vs league (favourable)") for x in lines)
    assert "left_out" not in grid


async def test_pool_rows_lead_whatever_order_the_payload_sends(call):
    matchup = with_rotation()
    sasser = matchup["players"].pop(2)
    matchup["players"].insert(0, sasser)
    result = await read(call, matchup, all_players=True)
    det = result.structured_content["all_players"]["teams"][0]["players"]
    assert [p["player"] for p in det] == ["Cade Cunningham", "Ron Holland II", "Marcus Sasser"]


def full_game(pool: int, rotation_rows: int, provenance: int = 27_000) -> dict:
    """A production-sized game: `pool` Player Pool rows a team with every scored market, then `rotation_rows`
    Rotation Players a team, and a provenance block of `provenance` characters (27,000 on the 2026-11-09
    games)."""

    matchup = load("matchup-injuries-0022501151.json")
    cade = player(matchup, "Cade Cunningham")
    for market in (
        "PA",
        "PR",
        "RA",
        "FGA",
        "FGM",
        "FG2A",
        "FG2M",
        "FG3A",
        "FTA",
        "FTM",
        "STL",
        "BLK",
        "STKS",
    ):
        cade["scores"][market] = deepcopy(cade["scores"]["PRA"])
    cade["injury_badge_ref"] = None
    cade["player_source"] = "player_pool"
    rows = []
    for tricode, team_id in (("DET", 1610612765), ("CHA", 1610612766)):
        for n in range(pool):
            row = deepcopy(cade)
            row.update(
                name=f"{tricode} Pool {n:02d}", tricode=tricode, team_id=team_id, canonical_id=len(rows)
            )
            rows.append(row)
        for n in range(rotation_rows):
            row = rotation(cade, f"{tricode} Rotation {n:02d}", len(rows))
            row.update(tricode=tricode, team_id=team_id)
            rows.append(row)
    matchup["players"] = rows
    block = {"generation": [], "sources": {}, "padding": ""}
    block["padding"] = "x" * (provenance - len(json.dumps(block)))
    matchup["provenance"] = block
    return matchup


def size_of(result) -> int:
    return len(text_of(result)) + len(json.dumps(result.structured_content))


async def test_a_grid_over_budget_drops_rotation_rows_before_any_pool_row_and_names_them(call):
    # Pool rows alone fill about 123,000 characters here, so only some Rotation Players fit, and a cut in team
    # order would drop CHA's last pool rows while keeping DET's Rotation Players.
    matchup = full_game(pool=10, rotation_rows=6, provenance=65_000)
    result = await read(call, matchup, all_players=True)
    assert size_of(result) < MAX_RESULT_CHARS
    grid = result.structured_content["all_players"]
    shown = [p["player"] for t in grid["teams"] for p in t["players"]]
    left = [(e["player"], e["team"]) for e in grid["left_out"]]
    assert "left_out_unnamed" not in grid
    pool = [p["name"] for p in matchup["players"] if p["player_source"] != "rotation"]
    rotation_names = [
        (p["name"], p["tricode"]) for p in matchup["players"] if p["player_source"] == "rotation"
    ]
    assert [name for name in shown if "Pool" in name] == pool
    assert left and left == rotation_names[len(rotation_names) - len(left) :]
    assert [name for name in shown if "Rotation" in name] == [n for n, _ in rotation_names[: -len(left)]]
    line = next(x for x in text_of(result).splitlines() if x.startswith("Left out to keep this answer"))
    assert line.endswith(
        "CHA Rotation 05 (CHA); call get_matchup with `player` for each, or with `all_players` and `market` "
        "for one market across every player. Players with no line in CourtAI's books are left out before any "
        "player with a line."
    )


# --- every player's Diet ---------------------------------------------------------

DIETS_POOL = " Players are the game's Player Pool, the players with a line in CourtAI's books."
DIETS_ROTATION = (
    " Players with a line in CourtAI's books (the game's Player Pool) come first, then players with no line "
    "there, listed for recent minutes and marked so."
)


async def test_the_diet_view_lists_rotation_rows_after_the_pool_and_says_who_they_are(call):
    result = await read(call, with_rotation(), all_players_diets=True)
    lines = text_of(result).splitlines()
    head = next(x for x in lines if "`all_players_diets` for those." in x)
    assert head.endswith(
        f"`all_players_diets` for those.{DIETS_ROTATION} A player named with no injury status is not listed on "
        "the injury report."
    )
    teams = result.structured_content["teams"]
    assert [[p["player"] for p in t["players"]] for t in teams] == [
        ["Cade Cunningham", "Ron Holland II", "Marcus Sasser"],
        ["LaMelo Ball", "Miles Bridges", "Moussa Diabate"],
    ]
    assert f"  - Marcus Sasser, {NO_LINE}: last-10 minutes average 35.3." in lines
    assert "left_out" not in result.structured_content


async def test_the_diet_view_without_rotation_rows_names_the_pool_without_promising_who_is_missing(call):
    result = await read(call, load("matchup-injuries-0022501151.json"), all_players_diets=True)
    assert f"`all_players_diets` for those.{DIETS_POOL} A player named" in text_of(result)
    assert "rotation" not in text_of(result)


async def test_a_diet_view_over_budget_returns_the_pool_and_names_the_rotation_rows_left_out(call):
    matchup = full_game(pool=13, rotation_rows=6)
    result = await read(call, matchup, all_players_diets=True)
    assert size_of(result) < MAX_RESULT_CHARS
    data = result.structured_content
    pool = [p["name"] for p in matchup["players"] if p["player_source"] != "rotation"]
    shown = [p["player"] for t in data["teams"] for p in t["players"]]
    assert [name for name in shown if "Pool" in name] == pool
    left = [(e["player"], e["team"]) for e in data["left_out"]]
    rotation_names = [
        (p["name"], p["tricode"]) for p in matchup["players"] if p["player_source"] == "rotation"
    ]
    assert left and left == rotation_names[len(rotation_names) - len(left) :]
    assert [name for name in shown if "Rotation" in name] == [n for n, _ in rotation_names[: -len(left)]]
    line = next(x for x in text_of(result).splitlines() if x.startswith("Left out to keep this answer"))
    assert line.startswith(
        "Left out to keep this answer under its size limit, players with no line in CourtAI's books: "
    )
    assert line.endswith("CHA Rotation 05 (CHA); call get_matchup with `player` for each one's Diet.")


async def test_a_diet_view_whose_pool_just_fits_returns_it_with_every_rotation_player_named(call):
    # The Player Pool alone measures 129,900 of the 130,000 budget here: the names of the Rotation Players left
    # out must not turn a fitting pool into an error.
    matchup = full_game(pool=13, rotation_rows=6, provenance=50_125)
    result = await read(call, matchup, all_players_diets=True)
    assert size_of(result) < MAX_RESULT_CHARS
    data = result.structured_content
    shown = [p["player"] for t in data["teams"] for p in t["players"]]
    assert shown == [p["name"] for p in matchup["players"] if p["player_source"] != "rotation"]
    assert [(e["player"], e["team"]) for e in data["left_out"]] == [
        (p["name"], p["tricode"]) for p in matchup["players"] if p["player_source"] == "rotation"
    ]


async def test_a_diet_view_whose_pool_alone_is_over_budget_is_still_an_error(call):
    matchup = full_game(pool=13, rotation_rows=6, provenance=57_000)
    result = await call("get_matchup", {**GAME, "all_players_diets": True}, via=served(matchup))
    assert result.is_error
    assert text_of(result).startswith("Every player's Diet in this game is over the answer size limit")


# --- get_slate --------------------------------------------------------------------


async def test_the_slate_ranks_a_rotation_player_by_his_score_and_says_he_has_no_line(call):
    for market in ("PTS", "AST"):
        result = await read(call, with_rotation(), tool="get_slate", market=market)
        top = result.structured_content["top"]
        sasser = next(e for e in top if e["player"] == "Marcus Sasser")
        assert sasser["rotation"] == NO_LINE
        assert all("rotation" not in e for e in top if e["player"] not in ("Marcus Sasser", "Moussa Diabate"))
        line = next(x for x in text_of(result).splitlines() if ". Marcus Sasser (" in x)
        assert line.count("no line") == 1
        assert f"; {NO_LINE}): +" in line


async def test_no_view_errors_on_a_full_slate_with_rotation_rows(call):
    transport = full_slate()
    rows = with_rotation()["players"]
    # Above and below every pool score, so each list ranks a Rotation Player among 15 copies of the game.
    for name, shift in (("Marcus Sasser", 0.5), ("Moussa Diabate", -0.5)):
        for windows in player({"players": rows}, name)["scores"].values():
            if (windows["season"].get("blend") or {}).get("value") is not None:
                windows["season"]["blend"]["value"] += shift
    serve = transport.overrides["/games/matchup"]

    def with_rows(request):
        response = serve(request)
        body = response.json()
        body["players"] = deepcopy(rows)
        return type(response)(200, json=body)

    transport.overrides["/games/matchup"] = with_rows
    marked = {}
    for market in ("PTS", "REB", "AST", "PRA", "TOV"):
        result = await call("get_slate", {"date": "2026-04-10", "market": market}, via=transport)
        # The 15 copies of one game repeat every entry, which the parity checker cannot tell apart, so the
        # answer is checked for what this change adds: no error, under the cap, each Rotation Player marked.
        assert not result.is_error, text_of(result)
        assert size_of(result) < MAX_RESULT_CHARS
        data = result.structured_content
        ranked = {e["player"]: e.get("rotation") for e in data["top"] + data["bottom"]}
        marked[market] = {
            name: words for name, words in ranked.items() if name in ("Marcus Sasser", "Moussa Diabate")
        }
        assert "Cade Cunningham" not in marked[market]
    # TOV has no Blend to shift, so neither Rotation Player outranks the 15 copies of Cade there.
    assert marked == {
        "PTS": {"Marcus Sasser": NO_LINE, "Moussa Diabate": BOOKS_ONLY},
        "REB": {"Marcus Sasser": NO_LINE},
        "AST": {"Marcus Sasser": NO_LINE, "Moussa Diabate": BOOKS_ONLY},
        "PRA": {"Marcus Sasser": NO_LINE},
        "TOV": {},
    }


# --- get_targets ------------------------------------------------------------------


def targets_transport(state: str) -> FixtureTransport:
    """The fixture's live Target with its game in `state`: Cade a Player Pool fit with a posted market, and
    Marcus Sasser a fit with none."""

    import httpx

    resolve = load("targets-resolve-2026-04-10.json")
    target = resolve["targets"][0]
    target["game"]["status"]["state"] = state
    cade = target["players"][0]
    cade["posted_markets"] = ["PTS", "3PM"]
    target["players"].append(
        {**deepcopy(cade), "canonical_id": 1631204, "name": "Marcus Sasser", "posted_markets": []}
    )
    return FixtureTransport({"/user/targets/resolve": lambda request: httpx.Response(200, json=resolve)})


async def test_a_fit_with_no_posted_market_before_the_game_is_final_is_a_rotation_player(call):
    result = await call(
        "get_targets", {"date": "2026-04-10", "opponent": "CHA"}, via=targets_transport("scheduled")
    )
    assert not result.is_error, text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []
    fits = result.structured_content["targets"][0]["fits"]
    assert [(f["name"], f["posted_markets"], f.get("rotation")) for f in fits] == [
        ("Cade Cunningham", ["PTS", "3PM"], None),
        ("Marcus Sasser", [], NO_LINE),
    ]
    lines = text_of(result).splitlines()
    assert (
        "  Fit: Cade Cunningham (DET): PnR ball handler 37% (league 32%); posted markets PTS, 3PM." in lines
    )
    assert f"  Fit: Marcus Sasser (DET): PnR ball handler 37% (league 32%); {NO_LINE}." in lines
    assert "posted markets none" not in text_of(result)


async def test_a_final_games_fit_with_no_posted_market_says_only_that_courtai_has_no_line(call):
    result = await call(
        "get_targets", {"date": "2026-04-10", "opponent": "CHA"}, via=targets_transport("final")
    )
    fits = result.structured_content["targets"][0]["fits"]
    assert "rotation" not in fits[1]
    lines = text_of(result).splitlines()
    assert (
        "  Fit: Marcus Sasser (DET): PnR ball handler 37% (league 32%); no line in CourtAI's books." in lines
    )


# --- the cards ----------------------------------------------------------------------


@needs_node
async def test_the_cards_draw_a_rotation_player_through_their_own_code(call):
    view = await call("get_matchup", {**GAME, "player": "Marcus Sasser"}, via=served(with_rotation()))
    html = render_card("matchup", view.structured_content)
    assert "Marcus Sasser" in html
    # Every scored market carries the card's own "no line" mark; no price is drawn.
    assert html.count('<span class="nl">no line</span>') == 6
    slate = await call("get_slate", {"date": "2026-04-10"}, via=served(with_rotation()))
    html = render_card("slate", slate.structured_content)
    assert "Marcus Sasser" in html and "Moussa Diabate" in html
    targets = await call("get_targets", {"date": "2026-04-10"}, via=targets_transport("scheduled"))
    assert "<b>Marcus Sasser</b>" in render_card("targets", targets.structured_content, targets.meta)
