"""get_minutes stays under the result cap for any document the contract allows (crf04/statsplus-mcp#326).

The generator puts every contract maximum on the first and last teams in game order (minutes-slates.md): 5
questionable players, 32 scenarios of 25 reads, every read moving in every sit case, 80-character names,
600-character whys, 25 Out players with 120-character reasons, a finished date. The first team carries all 120
flags, with whys the contract leaves unbounded, and the last all 60 swings. The other 28 teams read one player
each. Every string is written in one character class: JSON escapes some to 2, 6 or 12 characters in the
structured content `to_result` counts. The 1 MB document cap is ignored, so the answer cannot lean on it.
"""

from __future__ import annotations

import json
from functools import cache

import httpx
import pytest

from fixture_api import FixtureTransport
from parity import missing_from_text
from statsplus_mcp.resolve import TEAM_NAMES
from statsplus_mcp.results import MAX_RESULT_CHARS

pytestmark = pytest.mark.anyio

CHARACTERS = {"ascii": "w", "accented": "é", "quote": '"', "backslash": "\\", "emoji": "🏀"}
CODES = sorted(TEAM_NAMES)
FIRST, LAST = CODES[0], CODES[-1]
FLAG_WHY = 5000


def text(char: str, length: int, prefix: str = "") -> str:
    return prefix + char * (length - len(prefix))


def name(char: str, code: str, n: int) -> str:
    return text(char, 80, f"{code} {n:02d} ")


@cache
def largest(char: str) -> bytes:
    def read(player: str, minutes: float) -> dict:
        return {
            "name": player,
            "start": True,
            "min": minutes,
            "lo": 0.0,
            "hi": 60.0,
            "changed": True,
            "l5": 59.9,
            "why": text(char, 600),
            "actual": 69.9,
        }

    def full(code: str) -> dict:
        roster = [name(char, code, n) for n in range(30)]
        asked = roster[:5]
        scenarios = []
        for index in range(32):
            plays = {player: not (index >> bit) & 1 for bit, player in enumerate(asked)}
            playing = [p for p in roster if plays.get(p, True)][:25]
            scenarios.append(
                {"if": plays, "players": [read(p, 10 + index + n / 7) for n, p in enumerate(playing)]}
            )
        out = [
            {"name": name(char, code, 30 + n), "reason": text(char, 120), "missed": 5, "l5": 59.9}
            for n in range(25)
        ]
        return {"questionable": asked, "happened": 31, "scenarios": scenarios, "out": out}

    def single(code: str) -> dict:
        return {
            "questionable": [],
            "happened": None,
            "scenarios": [{"if": {}, "players": [read(name(char, code, 0), 20.0)]}],
        }

    flags = [
        {
            "team": FIRST,
            "name": name(char, FIRST, n % 25),
            "min": 30.0,
            "l5": 18.0,
            "gap": 12.0,
            "why": text(char, FLAG_WHY),
            "changed": True,
            "actual": 69.9,
        }
        for n in range(120)
    ]
    swings = [
        {
            "team": LAST,
            "out": name(char, LAST, s % 5),
            "gainers": [{"name": name(char, LAST, 5 + g), "from": 9.0, "to": 17.0} for g in range(25)],
        }
        for s in range(60)
    ]
    document = {
        "date": "2026-12-14",
        "updated_at": "2026-12-14T11:42:00-05:00",
        "finished": True,
        "games": [
            {"away": CODES[i], "home": CODES[i + 1], "tip_at": "2026-12-14T19:30:00-05:00"}
            for i in range(0, 30, 2)
        ],
        "teams": {code: full(code) if code in (FIRST, LAST) else single(code) for code in CODES},
        "flags": flags,
        "swings": swings,
        "score": {
            "players": 1_000_000,
            "read": 999.99,
            "l5": 999.99,
            "flags": 1_000_000,
            "flag_hits": 1_000_000,
        },
    }
    return json.dumps(document, ensure_ascii=False).encode()


def serving(char: str) -> FixtureTransport:
    body = largest(char)
    return FixtureTransport(
        {
            "/minutes/slates/2026-12-14": lambda r: httpx.Response(
                200, content=body, headers={"content-type": "application/json"}
            )
        }
    )


# The longest read: in every case, behind five questionable teammates' names.
CALLS = [
    ({}, None),
    *(({"team": code}, code) for code in CODES),
    *(({"player": f"{{name}} ({code})"}, code) for code in (FIRST, LAST)),
]


@pytest.mark.parametrize("char", CHARACTERS.values(), ids=CHARACTERS.keys())
@pytest.mark.parametrize("shape", ["players", "without", "player-without", "game"])
async def test_every_shape_on_the_largest_document_answers_under_the_cap(call, char, shape):
    sits = [f"{name(char, FIRST, n)} ({FIRST})" for n in range(5)]
    reader = f"{name(char, FIRST, 5)} ({FIRST})"
    arguments = {
        "players": {"players": [f"{name(char, FIRST, n)} ({FIRST})" for n in range(5, 20)]},
        "without": {"without": sits},
        "player-without": {"player": reader, "without": sits},
        "game": {"game": f"{CODES[0]} @ {CODES[1]}"},
    }[shape]
    result = await call("get_minutes", arguments, via=serving(char))
    data, words = result.structured_content, result.content[0].text

    assert not result.is_error, words[:300]
    assert len(words) + len(json.dumps(data)) <= MAX_RESULT_CHARS
    assert missing_from_text(data, words) == []
    if shape == "players":
        assert [p["player"] for p in data["players"]] == [name(char, FIRST, n) for n in range(5, 20)]
        assert all(p["cases_left_out"] > 0 for p in data["players"])
    elif shape == "game":
        assert [t["team"] for t in data["teams"]] == CODES[:2] and "teams_left_out" not in data
    else:
        assert data["asked_case"]["case"].startswith(f"If {name(char, FIRST, 0)} and ")
        assert len(result.meta["courtai/minutes"]["sitting"]) == 5
        opened = [c["sitting"] for c in result.meta["courtai/minutes"]["games"][0]["teams"][0]["cases"]]
        assert shape != "without" or result.meta["courtai/minutes"]["sitting"] in opened


@pytest.mark.parametrize("char", CHARACTERS.values(), ids=CHARACTERS.keys())
@pytest.mark.parametrize(
    ("arguments", "team"), CALLS, ids=["no-arg", *CODES, f"player-{FIRST}", f"player-{LAST}"]
)
async def test_every_call_on_the_largest_document_answers_under_the_cap(call, char, arguments, team):
    arguments = {k: v.format(name=name(char, team, 5)) for k, v in arguments.items()}
    result = await call("get_minutes", arguments, via=serving(char))
    data, words = result.structured_content, result.content[0].text

    assert not result.is_error, words[:300]
    assert len(words) + len(json.dumps(data)) <= MAX_RESULT_CHARS
    assert missing_from_text(data, words) == []
    if team is None:  # each team shown or named with the call that reads it
        named = [call.split("team='")[1][:3] for call in data.get("teams_left_out", [])]
        assert [t["team"] for t in data["teams"]] + named == CODES
    else:
        assert [t["team"] for t in data["teams"]] == [team] and "teams_left_out" not in data
    if "player" in arguments:
        assert data["projection"]["player"] == name(char, team, 5)
        assert f"{name(char, team, 5)} ({team}): CourtAI's minutes read" in words


@pytest.mark.parametrize("char", CHARACTERS.values(), ids=CHARACTERS.keys())
async def test_a_name_matching_every_player_lists_thirty_and_counts_the_rest(call, char):
    # '0' starts the number of every player numbered 00-09: ten on each full team, one on each of the others.
    result = await call("get_minutes", {"player": "0"}, via=serving(char))
    data, words = result.structured_content, result.content[0].text

    assert len(words) + len(json.dumps(data)) <= MAX_RESULT_CHARS
    assert data["needs_choice"][:2] == [
        {"name": name(char, FIRST, 0), "team": FIRST},
        {"name": name(char, FIRST, 1), "team": FIRST},
    ]
    assert (len(data["needs_choice"]), data["players_left_out"]) == (30, 18)
    assert words.splitlines()[0] == '"0" matches 48 players. Ask the user which one they mean:'
    assert words.splitlines()[-1] == "18 players left out of this list; add more of the name to narrow it."
