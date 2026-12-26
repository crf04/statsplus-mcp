"""get_minutes (crf04/statsplus#574): CourtAI's own minutes read from the stored Minutes Slates.

The fixtures (tests/fixtures/README.md) store 2026-12-14 (unfinished, CHI @ TOR, CHI with two questionable players)
and 2026-12-13 (finished, NYK @ CHA, OG Anunoby sat), and the index lists 2026-12-10 too, with no document.
"""

from __future__ import annotations

import json
import re

import httpx
import pytest
from mcp import Client

from fixture_api import FixtureTransport, load
from parity import missing_from_text
from statsplus_mcp.resolve import TEAM_NAMES
from statsplus_mcp.results import MAX_RESULT_CHARS
from statsplus_mcp.tools.minutes import CARD_LINE

pytestmark = pytest.mark.anyio

OPENING = [
    "CourtAI's minutes read for 2026-12-14, made 11:42 AM ET (games not finished).",
    "CourtAI's track record over finished dates: 12 players read at 10+ minutes who played; CourtAI's read "
    "missed by 2.48 min on average (their last-five average missed by 3.65); 0 of 1 flags hit.",
]
CHI_BLOCK = [
    "## CHI (CHI @ TOR, tip 7:30 PM ET): questionable Norman Powell, Coby White",
    "With every questionable player playing:",
    "- Coby White, starter: 32.0 min (28.0–36.0), last five 31.4. Why: starting guard; 31.4 last five",
    "- Josh Giddey, starter: 33.0 min (29.0–37.0), last five 34.1. Why: primary ball handler",
    "- Norman Powell, starter: 28.0 min (22.0–32.0), last five 27.5. Why: back from a hamstring strain, minutes "
    "held near 28",
    "- Matas Buzelis, starter: 30.0 min (26.0–34.0), last five 24.2, role or minutes changed. Why: moves into the starting five",
    "- Nikola Vucevic, starter: 29.0 min (25.0–33.0), last five 29.8. Why: starting center",
    "- Jordan Hawkins, bench: 9.0 min (4.0–14.0), last five 10.2. Why: fringe wing",
    "- Buddy Hield, bench: 20.0 min (14.0–26.0), last five 21.3. Why: bench wing; 21.3 last five",
    "- Kevin Huerter, bench: 0.0 min (0.0–6.0), no last five. Why: out of the rotation",
    "If Norman Powell sits (Coby White plays); 4+ minute gains: Jordan Hawkins, Kevin Huerter, Buddy Hield:",
    "- Coby White: 32.0 → 33.0 min (29.0–37.0)",
    "- Matas Buzelis: 30.0 → 31.0 min (27.0–35.0)",
    "- Jordan Hawkins: 9.0 → 17.0 min (13.0–21.0)",
    "- Buddy Hield: 20.0 → 24.0 min (18.0–30.0)",
    "- Kevin Huerter: 0.0 → 6.0 min (2.0–10.0)",
    "If Coby White sits (Norman Powell plays); 4+ minute gains: Josh Giddey:",
    "- Josh Giddey: 33.0 → 37.0 min (33.0–40.0)",
    "- Norman Powell: 28.0 → 31.0 min (25.0–35.0)",
    "- Jordan Hawkins: 9.0 → 12.0 min (7.0–17.0)",
    "- Buddy Hield: 20.0 → 22.0 min (16.0–28.0)",
    "If Norman Powell and Coby White sit:",
    "- Josh Giddey: 33.0 → 38.0 min (34.0–41.0)",
    "- Matas Buzelis: 30.0 → 32.0 min (28.0–36.0)",
    "- Nikola Vucevic: 29.0 → 30.0 min (26.0–34.0)",
    "- Jordan Hawkins: 9.0 → 20.0 min (15.0–25.0)",
    "- Buddy Hield: 20.0 → 27.0 min (21.0–32.0)",
    "- Kevin Huerter: 0.0 → 12.0 min (6.0–18.0)",
    "Out:",
    "- Ayo Dosunmu: Right Ankle Sprain, new tonight, last five 29.2 before the absence",
    "- Zach Collins: Left Wrist Fracture, out 12 games",
]
CHI_FLAG = "- Matas Buzelis (CHI): 30.0 min vs last five 24.2 (gap +5.8), role or minutes changed. Why: moves into the starting five"
TOR_FLAG = "- Allen Graves (TOR): 16.0 min vs last five 28.4 (gap -12.4), role or minutes changed. Why: returns to second unit"
FLAGS_HEAD = "Flags (read at 10+ minutes, 4+ minutes off the last five):"
# No betting language and no line: the documents carry none, and the answer adds none (crf04/statsplus#574).
NO_BETTING = re.compile(r"\b(bets?|betting|edges?|locks?|lines?)\b", re.IGNORECASE)


def lines_of(result) -> list[str]:
    """The text without the line that only frames an answer drawn as a card (tests/test_card_minutes.py)."""

    return [line for line in result.content[0].text.splitlines() if line != CARD_LINE]


def minutes_paths(transport: FixtureTransport) -> list[str]:
    return [r.url.path for r in transport.requests if r.url.path.startswith("/api/minutes")]


async def test_no_arguments_read_the_newest_date_whole(call, transport):
    result = await call("get_minutes", {})
    lines = lines_of(result)

    assert not result.is_error
    assert lines[1:3] == OPENING  # after the Reading line
    assert lines[3:6] == [FLAGS_HEAD, CHI_FLAG, TOR_FLAG]
    assert lines[6 : 6 + len(CHI_BLOCK)] == CHI_BLOCK
    assert lines[6 + len(CHI_BLOCK) :][:5] == [
        "## TOR (CHI @ TOR, tip 7:30 PM ET)",
        "Read:",
        "- Scottie Barnes, starter: 35.0 min (31.0–38.0), last five 34.8. Why: starting forward",
        "- Jordan Walsh, starter: 22.0 min (17.0–27.0), last five 21.5. Why: starting wing",
        "- Allen Graves, bench: 16.0 min (12.0–20.0), last five 28.4, role or minutes changed. Why: returns to second unit",
    ]
    data = result.structured_content
    assert (data["date"], data["read_at"], data["finished"]) == ("2026-12-14", "11:42 AM ET", False)
    assert [t["team"] for t in data["teams"]] == ["CHI", "TOR"]
    assert data["record"] == {"players": 12, "read": 2.48, "l5": 3.65, "flags": 1, "flag_hits": 0}
    assert missing_from_text(data, result.content[0].text) == []
    assert minutes_paths(transport) == ["/api/minutes/slates", "/api/minutes/slates/2026-12-14"]


async def test_a_team_shows_case_0_and_each_sit_case_as_the_minutes_that_move(call):
    result = await call("get_minutes", {"team": "Bulls", "date": "2026-12-14"})
    lines = lines_of(result)

    assert lines[1:] == [*OPENING, FLAGS_HEAD, CHI_FLAG, *CHI_BLOCK]
    cases = result.structured_content["teams"][0]["cases"]
    assert [c["case"] for c in cases] == [
        "If Norman Powell sits (Coby White plays)",
        "If Coby White sits (Norman Powell plays)",
        "If Norman Powell and Coby White sit",
    ]
    assert [(p["player"], p["from"], p["min"]) for p in cases[0]["players"]] == [
        ("Coby White", 32.0, 33.0),
        ("Matas Buzelis", 30.0, 31.0),
        ("Jordan Hawkins", 9.0, 17.0),
        ("Buddy Hield", 20.0, 24.0),
        ("Kevin Huerter", 0.0, 6.0),
    ]
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_a_player_leads_with_his_read_in_each_case_and_his_team_with_his_row_first(call):
    result = await call("get_minutes", {"player": "Hawkins"})
    lines = lines_of(result)

    assert lines[3:7] == [
        "Jordan Hawkins (CHI): CourtAI's minutes read, made 11:42 AM ET, is 9.0 min (4.0–14.0) off the bench "
        "with every questionable player playing, last five 10.2. Why: fringe wing",
        "- If Norman Powell sits (Coby White plays): 17.0 min (13.0–21.0)",
        "- If Coby White sits (Norman Powell plays): 12.0 min (7.0–17.0)",
        "- If Norman Powell and Coby White sit: 20.0 min (15.0–25.0)",
    ]
    assert lines[7:9] == [FLAGS_HEAD, CHI_FLAG]  # his team's flags only
    team = lines[9:]
    assert team[:3] == [
        CHI_BLOCK[0],
        CHI_BLOCK[1],
        "- Jordan Hawkins, bench: 9.0 min (4.0–14.0), last five 10.2. Why: fringe wing",
    ]
    assert "## TOR" not in result.content[0].text
    assert result.structured_content["projection"]["cases"][2] == {
        "case": "If Norman Powell and Coby White sit",
        "min": 20.0,
        "lo": 15.0,
        "hi": 25.0,
    }
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_a_questionable_player_is_read_playing_with_the_cases_where_he_plays(call):
    result = await call("get_minutes", {"player": "Coby White (CHI)"})

    assert lines_of(result)[3:6] == [
        "Coby White (CHI): CourtAI's minutes read, made 11:42 AM ET, is 32.0 min (28.0–36.0) as a starter with "
        "every questionable player playing, last five 31.4. Why: starting guard; 31.4 last five",
        "Coby White is questionable: this read is for him playing.",
        "- If Norman Powell sits (Coby White plays): 33.0 min (29.0–37.0)",
    ]


async def test_a_name_matching_two_players_asks_which(call):
    result = await call("get_minutes", {"player": "Jordan"})

    assert result.structured_content == {
        "needs_choice": [{"name": "Jordan Hawkins", "team": "CHI"}, {"name": "Jordan Walsh", "team": "TOR"}],
        "reason": "ambiguous",
    }
    assert lines_of(result)[1:] == ["- Jordan Hawkins (CHI)", "- Jordan Walsh (TOR)"]


async def test_a_date_with_no_read_names_the_nearest_dates_and_is_not_an_error(call, transport):
    result = await call("get_minutes", {"date": "2026-12-12", "team": "CHI"})

    assert not result.is_error
    assert result.content[0].text == (
        "CourtAI has no minutes read for 2026-12-12. The nearest dates with one: 2026-12-10, 2026-12-13. For "
        "minutes already played, call get_rotation."
    )
    assert result.structured_content == {
        "date": "2026-12-12",
        "slate": False,
        "nearest_dates": ["2026-12-10", "2026-12-13"],
    }
    # A named date reads the index and the date at once.
    assert sorted(minutes_paths(transport)) == ["/api/minutes/slates", "/api/minutes/slates/2026-12-12"]


async def test_a_finished_date_shows_actual_minutes_on_the_case_that_happened_and_the_score(call):
    result = await call("get_minutes", {"date": "2026-12-13"})
    lines = lines_of(result)

    assert lines[1:4] == [
        "CourtAI's minutes read for 2026-12-13, made 10:05 AM ET (finished: actual minutes are in).",
        OPENING[1],
        "This date's score: 7 players read at 10+ minutes who played; CourtAI's read missed by 2.1 min on "
        "average (their last-five average missed by 3.4); 0 of 1 flags hit.",
    ]
    assert lines[4:] == [
        FLAGS_HEAD,
        "- Brandon Miller (CHA): 34.0 min vs last five 29.5 (gap +4.5); actual 30.5 min. Why: back to full minutes",
        "## NYK (NYK @ CHA, tip 7:00 PM ET): questionable OG Anunoby",
        "With every questionable player playing:",
        # OG Anunoby sat: actual minutes belong to the case that happened, not this one.
        "- Jalen Brunson, starter: 35.0 min (31.0–39.0), last five 35.5. Why: lead guard",
        "- OG Anunoby, starter: 32.0 min (27.0–36.0), last five 33.0. Why: starting forward if he plays",
        "- Mikal Bridges, starter: 34.0 min (30.0–38.0), last five 34.6. Why: starting wing",
        "- Miles McBride, bench: 18.0 min (13.0–23.0), last five 19.0. Why: backup guard",
        "If OG Anunoby sits (what happened); 4+ minute gains: Miles McBride:",
        "- Jalen Brunson, starter: 36.0 min (32.0–40.0), last five 35.5; actual 36.1 min. Why: lead guard",
        "- Mikal Bridges, starter: 37.0 min (33.0–41.0), last five 34.6; actual 38.2 min. Why: takes the forward "
        "minutes",
        "- Miles McBride, bench: 26.0 min (21.0–31.0), last five 19.0, role or minutes changed; actual 27.5 min. Why: moves up "
        "with Anunoby out",
        "## CHA (NYK @ CHA, tip 7:00 PM ET)",
        "Read:",
        "- LaMelo Ball, starter: 33.0 min (29.0–37.0), last five 32.4; actual 34.0 min. Why: lead guard",
        "- Brandon Miller, starter: 34.0 min (30.0–38.0), last five 29.5; actual 30.5 min. Why: back to full "
        "minutes",
        "- Kon Knueppel, starter: 30.0 min (26.0–34.0), last five 30.8; actual 31.0 min. Why: starting wing",
    ]
    data = result.structured_content
    assert data["score"] == {"players": 7, "read": 2.1, "l5": 3.4, "flags": 1, "flag_hits": 0}
    assert missing_from_text(data, result.content[0].text) == []


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"team": "CHI"},
        {"player": "Coby White"},
        {"players": ["Coby White", "Barnes"]},
        {"without": "Powell"},
        {"without": "Giddey"},
        {"track_record": True},
        {"date": "2026-12-13"},
        {"date": "2026-12-12"},
    ],
)
async def test_no_answer_uses_betting_words_or_a_line(call, arguments):
    result = await call("get_minutes", arguments)

    assert NO_BETTING.findall(result.content[0].text) == []


def full_slate(questionable: list[int], players: int, why: str, movers: int) -> dict:
    """Fifteen games; team t has questionable[t % len] questionable players and `players` reads per case, and in
    each case where someone sits `movers` teammates gain 3 minutes per case index."""

    codes = sorted(TEAM_NAMES)
    teams = {}
    for t, code in enumerate(codes):
        names = [f"{code} Player {n:02d}" for n in range(players)]
        asked = names[: questionable[t % len(questionable)]]
        scenarios = []
        for index in range(2 ** len(asked)):
            plays = {name: not (index >> bit) & 1 for bit, name in enumerate(asked)}
            reads = []
            for n, name in enumerate(names):
                if not plays.get(name, True):
                    continue
                bump = 3.0 * index if index and len(asked) <= n < len(asked) + movers else 0.0
                reads.append(
                    {
                        "name": name,
                        "start": n < 5,
                        "min": 30.0 - n + bump,
                        "lo": 20.0 - n,
                        "hi": 40.0 - n + bump,
                        "changed": False,
                        "l5": 25.5,
                        "why": why,
                    }
                )
            scenarios.append({"if": plays, "players": reads})
        out = [{"name": f"{code} Hurt", "reason": "Left Knee Soreness", "missed": 3, "l5": 22.1}]
        teams[code] = {"questionable": asked, "happened": None, "scenarios": scenarios, "out": out}
    games = [
        {"away": codes[i], "home": codes[i + 1], "tip_at": "2026-12-14T19:30:00-05:00"}
        for i in range(0, 30, 2)
    ]
    flags = [
        {
            "team": c,
            "name": f"{c} Player 06",
            "min": 24.0,
            "l5": 18.0,
            "gap": 6.0,
            "why": why,
            "changed": True,
        }
        | {"actual": None}
        for c in codes[:20]
    ]
    return {
        "date": "2026-12-14",
        "updated_at": "2026-12-14T11:42:00-05:00",
        "finished": False,
        "games": games,
        "teams": teams,
        "flags": flags,
        "swings": [],
        "score": None,
    }


def serving(document: dict) -> FixtureTransport:
    return FixtureTransport({"/minutes/slates/2026-12-14": lambda r: httpx.Response(200, json=document)})


async def test_a_full_slate_of_reads_answers_every_team_under_the_result_cap(call):
    # 13 reads a team, an 80-character why each, two teams in five with one questionable player and one with two.
    result = await call("get_minutes", {}, via=serving(full_slate([0, 0, 1, 1, 2], 13, "w" * 80, 4)))
    data = result.structured_content

    assert len(data["teams"]) == 30 and "teams_left_out" not in data
    assert len(result.content[0].text) + len(json.dumps(data)) <= MAX_RESULT_CHARS


async def test_a_slate_too_big_for_one_answer_names_the_teams_left_out(call):
    result = await call("get_minutes", {}, via=serving(full_slate([5], 20, "w" * 300, 20)))
    data = result.structured_content
    shown = [t["team"] for t in data["teams"]]

    assert 1 <= len(shown) < 30
    assert shown == sorted(TEAM_NAMES)[: len(shown)]  # in game order, each game's away team first
    assert data["teams_left_out"] == [
        f"get_minutes(date='2026-12-14', team='{code}')" for code in sorted(TEAM_NAMES)[len(shown) :]
    ]
    assert (
        f"{30 - len(shown)} teams left out to fit this answer, with their flags; read each with "
        in result.content[0].text
    )
    assert len(result.content[0].text) + len(json.dumps(data)) <= MAX_RESULT_CHARS


async def test_a_game_too_big_for_one_answer_gives_up_sit_cases_before_a_team(call):
    # Either team fits whole on its own; the two together do not.
    document = full_slate([5], 25, "w" * 300, 25)
    game = document["games"][0]
    alone = await call("get_minutes", {"team": game["away"]}, via=serving(document))
    result = await call("get_minutes", {"game": f"{game['away']} @ {game['home']}"}, via=serving(document))
    data, text = result.structured_content, result.content[0].text

    assert "cases_left_out" not in alone.structured_content
    assert [t["team"] for t in data["teams"]] == [game["away"], game["home"]]
    assert len(data["cases_calls"]) == 2 and all(call in text for call in data["cases_calls"])
    assert len(text) + len(json.dumps(data)) <= MAX_RESULT_CHARS


async def test_the_routing_sends_future_minutes_to_get_minutes_and_past_minutes_to_get_rotation(
    server_for, transport
):
    async with Client(server_for(transport)) as client:
        told = client.instructions
        tools = {t.name: t for t in (await client.list_tools()).tools}

    assert told.startswith(
        "CourtAI reports NBA matchup facts and its own minutes reads from the user's own CourtAI account; it "
        "never says what to bet. "
    )
    assert "never predicts" not in told
    # "How many minutes will X play tonight" and "who gets minutes if Y sits"
    assert (
        "For how many minutes a player will play tonight or on a coming Slate date, or who gains minutes if a "
        "player sits, call get_minutes when that date has CourtAI's minutes read"
    ) in told
    assert "its track record answers how accurate CourtAI's minutes reads are." in told
    # "How many minutes has X played lately" stays with get_rotation.
    assert (
        "For who starts, when a player plays, how many minutes he has played or whose minutes changed lately, call "
        "get_rotation."
    ) in told
    assert tools["get_minutes"].annotations.read_only_hint
    assert set(tools["get_minutes"].input_schema["properties"]) == {
        "date",
        "team",
        "player",
        "players",
        "game",
        "without",
        "track_record",
        "brief",
    }
    assert "the minutes a player will play tonight (CourtAI's minutes read: get_minutes)" in (
        tools["get_rotation"].description
    )


async def test_a_player_lists_only_the_cases_that_move_him(call):
    result = await call("get_minutes", {"player": "Vucevic"})

    assert lines_of(result)[3:5] == [
        "Nikola Vucevic (CHI): CourtAI's minutes read, made 11:42 AM ET, is 29.0 min (25.0–33.0) as a starter with "
        "every questionable player playing, last five 29.8. Why: starting center",
        "- If Norman Powell and Coby White sit: 30.0 min (26.0–34.0)",
    ]
    assert lines_of(result)[5] == FLAGS_HEAD


async def test_a_sitting_player_listed_at_0_in_his_own_case_is_not_a_teammate_who_moves(call):
    document = load("minutes-slate-2026-12-14.json")
    sitting = {**document["teams"]["CHI"]["scenarios"][0]["players"][2], "min": 0.0, "lo": 0.0, "hi": 0.0}
    document["teams"]["CHI"]["scenarios"][1]["players"].insert(
        0, sitting
    )  # Norman Powell, who sits in case 1
    result = await call("get_minutes", {"team": "CHI"}, via=serving(document))

    assert lines_of(result)[1:] == [*OPENING, FLAGS_HEAD, CHI_FLAG, *CHI_BLOCK]


def worst_slate(flag_why: int = 600) -> dict:
    """Every limit the contract allows at once (minutes-slates.md): 15 games, 30 teams with 5 questionable players
    and 32 scenarios of 25 reads each, every read moving in every sit case, 80-character names, 600-character
    whys, 25 Out players with 120-character reasons, 120 flags (25 on the last team), 60 swings with 24 gainers,
    and a finished date whose last case happened."""

    codes = sorted(TEAM_NAMES)
    why = "w" * 600

    def name(code: str, n: int) -> str:
        return f"{code} {n:02d} ".ljust(80, "n")

    def read(player: str, minutes: float) -> dict:
        return {
            "name": player,
            "start": True,
            "min": minutes,
            "lo": 0.0,
            "hi": 60.0,
            "changed": True,
            "l5": 25.5,
            "why": why,
            "actual": 33.3,
        }

    teams = {}
    for code in codes:
        roster = [name(code, n) for n in range(60)]
        asked = roster[:5]
        scenarios = []
        for index in range(32):
            plays = {player: not (index >> bit) & 1 for bit, player in enumerate(asked)}
            playing = [p for p in roster if plays.get(p, True)][:25]
            scenarios.append(
                {"if": plays, "players": [read(p, 10.0 + index + n / 10) for n, p in enumerate(playing)]}
            )
        out = [
            {"name": name(code, 60 + n), "reason": "r" * 120, "missed": 999, "l5": None} for n in range(25)
        ]
        teams[code] = {"questionable": asked, "happened": 31, "scenarios": scenarios, "out": out}
    flag_teams = [codes[-1]] * 25 + [c for c in codes[:-1] for _ in range(4)][:95]
    flags = [
        {
            "team": c,
            "name": name(c, n % 25),
            "min": 30.0,
            "l5": 18.0,
            "gap": 12.0,
            "why": "w" * flag_why,
            "changed": True,
        }
        | {"actual": 20.0}
        for n, c in enumerate(flag_teams)
    ]
    swings = [
        {
            "team": c,
            "out": name(c, s),
            "gainers": [{"name": name(c, 5 + g), "from": 9.0, "to": 17.0} for g in range(24)],
        }
        for c in codes
        for s in range(2)
    ]
    score = {"players": 1_000_000, "read": 999.99, "l5": 999.99, "flags": 1_000_000, "flag_hits": 1_000_000}
    return {
        "date": "2026-12-14",
        "updated_at": "2026-12-14T11:42:00-05:00",
        "finished": True,
        "games": [
            {"away": codes[i], "home": codes[i + 1], "tip_at": "2026-12-14T19:30:00-05:00"}
            for i in range(0, 30, 2)
        ],
        "teams": teams,
        "flags": flags,
        "swings": swings,
        "score": score,
    }


WASHINGTON = sorted(TEAM_NAMES)[-1]  # the last game's home team: shown last in a full answer


@pytest.mark.parametrize(
    "arguments",
    [{}, {"team": WASHINGTON}, {"player": f"{WASHINGTON} 07 ".ljust(80, "n") + f" ({WASHINGTON})"}],
    ids=["no-arg", "team", "player"],
)
async def test_the_largest_document_the_contract_allows_answers_every_call_under_the_cap(call, arguments):
    result = await call("get_minutes", arguments, via=serving(worst_slate()))
    data, text = result.structured_content, result.content[0].text

    assert not result.is_error, text
    assert len(text) + len(json.dumps(data)) <= MAX_RESULT_CHARS
    team = data["teams"][0]
    assert len(team["players"]) == 25  # case 0 stays whole
    if arguments:
        assert [t["team"] for t in data["teams"]] == [WASHINGTON] and "teams_left_out" not in data
        assert team["cases"][0]["case"].endswith("sit (what happened)")
        assert data["cases_left_out"] == 31 - len(team["cases"]) > 0
        assert (
            f"{data['cases_left_out']} cases left out to fit this answer; each player's read in every case: "
            f"get_minutes(date='2026-12-14', player='<name> ({WASHINGTON})')."
        ) in text
    else:
        assert len(data["teams"]) == 1 and len(data["teams_left_out"]) == 29
        assert {f["team"] for f in data["flags"]} == {data["teams"][0]["team"]}
    if "player" in arguments:
        assert len(data["projection"]["cases"]) == 31  # his read in every case he plays
    assert missing_from_text(data, text) == []


async def test_a_player_read_only_when_a_teammate_sits_shows_those_cases(call):
    document = load("minutes-slate-2026-12-14.json")
    williams = {
        "name": "Patrick Williams",
        "start": False,
        "min": 14.0,
        "lo": 10.0,
        "hi": 18.0,
        "changed": True,
        "l5": None,
        "why": "back into the rotation",
    }
    document["teams"]["CHI"]["scenarios"][1]["players"].append(williams)  # only when Norman Powell sits
    result = await call("get_minutes", {"player": "Patrick Williams"}, via=serving(document))

    assert lines_of(result)[3:5] == [
        "Patrick Williams (CHI): CourtAI's minutes read, made 11:42 AM ET, has no read with every questionable "
        "player playing"
        ". Why: If Norman Powell sits (Coby White plays): back into the rotation",
        "- If Norman Powell sits (Coby White plays): 14.0 min (10.0–18.0)",
    ]
    assert result.structured_content["projection"] == {
        "player": "Patrick Williams",
        "team": "CHI",
        "why": "If Norman Powell sits (Coby White plays): back into the rotation",
        "cases": [{"case": "If Norman Powell sits (Coby White plays)", "min": 14.0, "lo": 10.0, "hi": 18.0}],
    }


async def test_each_read_and_flag_carries_the_documents_changed_even_near_his_last_five(call):
    document = load("minutes-slate-2026-12-14.json")
    vucevic = next(
        p for p in document["teams"]["CHI"]["scenarios"][0]["players"] if p["name"] == "Nikola Vucevic"
    )
    vucevic["changed"] = True  # 29.0 against a last five of 29.8: changed for his job, not his minutes
    document["flags"][1]["changed"] = False  # Allen Graves
    result = await call("get_minutes", {"team": "CHI"}, via=serving(document))
    data, lines = result.structured_content, lines_of(result)

    assert (
        "- Nikola Vucevic, starter: 29.0 min (25.0–33.0), last five 29.8, role or minutes changed. Why: starting center"
        in lines
    )
    assert [(p["player"], p["changed"]) for p in data["teams"][0]["players"]] == [
        ("Coby White", False),
        ("Josh Giddey", False),
        ("Norman Powell", False),
        ("Matas Buzelis", True),
        ("Nikola Vucevic", True),
        ("Jordan Hawkins", False),
        ("Buddy Hield", False),
        ("Kevin Huerter", False),
    ]
    assert data["flags"] == [
        {
            "player": "Matas Buzelis",
            "team": "CHI",
            "min": 30.0,
            "l5": 24.2,
            "gap": 5.8,
            "changed": True,
            "why": "moves into the starting five",
        }
    ]
    allen = await call("get_minutes", {"team": "TOR"}, via=serving(document))
    assert allen.structured_content["flags"][0]["changed"] is False
    assert (
        "- Allen Graves (TOR): 16.0 min vs last five 28.4 (gap -12.4). Why: returns to second unit"
        in lines_of(allen)
    )


async def test_a_document_without_out_reads_as_no_one_out(call):
    document = load("minutes-slate-2026-12-14.json")
    del document["teams"]["CHI"]["out"]  # documents built before crf04/statsplus#545
    result = await call("get_minutes", {"team": "CHI"}, via=serving(document))

    assert not result.is_error
    assert lines_of(result)[1:] == [*OPENING, FLAGS_HEAD, CHI_FLAG, *CHI_BLOCK[: CHI_BLOCK.index("Out:")]]
    assert "out" not in result.structured_content["teams"][0]


async def test_one_name_on_two_teams_asks_which(call):
    document = load("minutes-slate-2026-12-14.json")
    namesake = {**document["teams"]["CHI"]["scenarios"][0]["players"][5], "name": "Scottie Barnes"}
    document["teams"]["CHI"]["scenarios"][0]["players"].append(namesake)
    result = await call("get_minutes", {"player": "Scottie Barnes"}, via=serving(document))

    assert result.structured_content == {
        "needs_choice": [
            {"name": "Scottie Barnes", "team": "CHI"},
            {"name": "Scottie Barnes", "team": "TOR"},
        ],
        "reason": "identical_names",
    }


async def test_a_player_is_not_read_in_the_case_where_he_sits(call):
    document = load("minutes-slate-2026-12-14.json")
    sitting = {**document["teams"]["CHI"]["scenarios"][0]["players"][2], "min": 0.0, "lo": 0.0, "hi": 0.0}
    document["teams"]["CHI"]["scenarios"][1]["players"].insert(
        0, sitting
    )  # Norman Powell, who sits in case 1
    result = await call("get_minutes", {"player": "Norman Powell"}, via=serving(document))

    assert lines_of(result)[3:6] == [
        "Norman Powell (CHI): CourtAI's minutes read, made 11:42 AM ET, is 28.0 min (22.0–32.0) as a starter with "
        "every questionable player playing, last five 27.5. Why: back from a hamstring strain, minutes held near 28",
        "Norman Powell is questionable: this read is for him playing.",
        "- If Coby White sits (Norman Powell plays): 31.0 min (25.0–35.0)",
    ]
    assert [c["case"] for c in result.structured_content["projection"]["cases"]] == [
        "If Coby White sits (Norman Powell plays)"
    ]


async def test_an_answer_whose_text_and_data_fit_only_without_the_reading_line_still_fits(call):
    # 120-character flag whys put the answer with 10 sit cases within the Reading line's length of the cap.
    result = await call("get_minutes", {"team": WASHINGTON}, via=serving(worst_slate(flag_why=120)))
    data, text = result.structured_content, result.content[0].text

    assert not result.is_error, text
    assert text.startswith("Reading: ")
    assert len(text) + len(json.dumps(data)) <= MAX_RESULT_CHARS
    assert data["cases_left_out"] == 22  # 21 would fit only if the Reading line were not counted


async def test_a_date_with_no_games_reads_the_opening_and_no_teams(call):
    document = {
        "date": "2026-12-14",
        "updated_at": "2026-12-14T11:42:00-05:00",
        "finished": False,
        "games": [],
        "teams": {},
        "flags": [],
        "swings": [],
        "score": None,
    }
    result = await call("get_minutes", {}, via=serving(document))

    assert not result.is_error
    assert lines_of(result)[1:] == OPENING
    assert result.structured_content == {
        "date": "2026-12-14",
        "read_at": "11:42 AM ET",
        "finished": False,
        "record": {"players": 12, "read": 2.48, "l5": 3.65, "flags": 1, "flag_hits": 0},
        "teams": [],
    }


async def test_sit_cases_run_from_the_fewest_sitting(call):
    asked = ["Al Able", "Bo Baker", "Cy Cole"]

    def read(player: str, minutes: float) -> dict:
        return {
            "name": player,
            "start": False,
            "min": minutes,
            "lo": minutes - 5,
            "hi": minutes + 5,
            "changed": False,
            "l5": None,
            "why": "",
        }

    scenarios = []
    for index in range(8):
        plays = {p: not (index >> bit) & 1 for bit, p in enumerate(asked)}
        players = [read(p, 30.0) for p in asked if plays[p]] + [read("Di Dunn", 20.0 + index)]
        scenarios.append({"if": plays, "players": players})
    document = {
        "date": "2026-12-14",
        "updated_at": "2026-12-14T11:42:00-05:00",
        "finished": False,
        "games": [{"away": "CHI", "home": "TOR", "tip_at": "2026-12-14T19:30:00-05:00"}],
        "teams": {"CHI": {"questionable": asked, "happened": None, "scenarios": scenarios}},
        "flags": [],
        "swings": [],
        "score": None,
    }
    result = await call("get_minutes", {"team": "CHI"}, via=serving(document))

    assert lines_of(result)[3:] == [
        "## CHI (CHI @ TOR, tip 7:30 PM ET): questionable Al Able, Bo Baker, Cy Cole",
        "With every questionable player playing:",
        "- Al Able, bench: 30.0 min (25.0–35.0), no last five",
        "- Bo Baker, bench: 30.0 min (25.0–35.0), no last five",
        "- Cy Cole, bench: 30.0 min (25.0–35.0), no last five",
        "- Di Dunn, bench: 20.0 min (15.0–25.0), no last five",
        "If Al Able sits (Bo Baker and Cy Cole play):",
        "- Di Dunn: 20.0 → 21.0 min (16.0–26.0)",
        "If Bo Baker sits (Al Able and Cy Cole play):",
        "- Di Dunn: 20.0 → 22.0 min (17.0–27.0)",
        "If Cy Cole sits (Al Able and Bo Baker play):",
        "- Di Dunn: 20.0 → 24.0 min (19.0–29.0)",
        "If Al Able and Bo Baker sit (Cy Cole plays):",
        "- Di Dunn: 20.0 → 23.0 min (18.0–28.0)",
        "If Al Able and Cy Cole sit (Bo Baker plays):",
        "- Di Dunn: 20.0 → 25.0 min (20.0–30.0)",
        "If Bo Baker and Cy Cole sit (Al Able plays):",
        "- Di Dunn: 20.0 → 26.0 min (21.0–31.0)",
        "If Al Able and Bo Baker and Cy Cole sit:",
        "- Di Dunn: 20.0 → 27.0 min (22.0–32.0)",
    ]
