"""get_spot's projected minutes (crf04/statsplus#574): his read from the date's Minutes Slate in the minutes
section when one is stored, the section as it was when none is, and a failed read said to be unavailable while the
rest of the spot answers. The spot is test_spot.py's: Cade Cunningham (DET) on 2026-04-10.
"""

from __future__ import annotations

import json

import httpx
import pytest

from parity import missing_from_text
from test_spot import SPOT, section_text, spot_api, text_of

pytestmark = pytest.mark.anyio

DETROIT = {
    "date": "2026-04-10",
    "updated_at": "2026-04-10T10:15:00-04:00",
    "finished": False,
    "games": [{"away": "DET", "home": "CHA", "tip_at": "2026-04-10T19:00:00-04:00"}],
    "teams": {
        "DET": {
            "questionable": ["Ausar Thompson"],
            "happened": None,
            "scenarios": [
                {
                    "if": {"Ausar Thompson": True},
                    "players": [
                        {
                            "name": "Cade Cunningham",
                            "start": True,
                            "min": 35.0,
                            "lo": 32.0,
                            "hi": 38.0,
                            "changed": False,
                            "l5": 34.2,
                            "why": "primary creator; 34.2 last five",
                        },
                        {
                            "name": "Ausar Thompson",
                            "start": True,
                            "min": 26.0,
                            "lo": 20.0,
                            "hi": 30.0,
                            "changed": False,
                            "l5": 25.1,
                            "why": "starting wing",
                        },
                    ],
                },
                {
                    "if": {"Ausar Thompson": False},
                    "players": [
                        {
                            "name": "Cade Cunningham",
                            "start": True,
                            "min": 36.5,
                            "lo": 33.0,
                            "hi": 39.0,
                            "changed": False,
                            "l5": 34.2,
                            "why": "primary creator; 34.2 last five",
                        }
                    ],
                },
            ],
            "out": [],
        }
    },
    "flags": [],
    "swings": [],
    "score": None,
}
MINUTES_PATH = "/minutes/slates/2026-04-10"
DRILL_MINUTES = "get_minutes(date='2026-04-10', player='Cade Cunningham')"
MINUTES_DRILLS = [
    "get_rotation(player='Cade Cunningham', last_n=10)",
    "get_injuries(date='2026-04-10', team='DET')",
]


async def test_a_stored_read_adds_his_projected_minutes_to_the_minutes_section(call):
    via = spot_api(**{MINUTES_PATH: lambda r: httpx.Response(200, json=DETROIT)})
    result = await call("get_spot", SPOT, via=via)
    text, minutes = text_of(result), result.structured_content["sections"]["minutes"]

    assert not result.is_error, text
    assert minutes["drill_in"] == [*MINUTES_DRILLS, DRILL_MINUTES]
    assert "unavailable" not in minutes
    section = section_text(text, "Minutes and role").splitlines()
    assert section[-2:] == [
        "Cade Cunningham (DET): CourtAI's minutes read, made 10:15 AM ET, is 35.0 min (32.0–38.0) as a starter "
        "with every questionable player playing, last five 34.2. Why: primary creator; 34.2 last five",
        "- If Ausar Thompson sits: 36.5 min (33.0–39.0)",
    ]
    assert minutes["projection"] == {
        "player": "Cade Cunningham",
        "team": "DET",
        "role": "starter",
        "min": 35.0,
        "lo": 32.0,
        "hi": 38.0,
        "l5": 34.2,
        "changed": False,
        "why": "primary creator; 34.2 last five",
        "cases": [{"case": "If Ausar Thompson sits", "min": 36.5, "lo": 33.0, "hi": 39.0}],
    }
    assert missing_from_text(result.structured_content, text) == []
    assert [r.url.path for r in via.requests].count(f"/api{MINUTES_PATH}") == 1


async def test_with_no_stored_read_the_minutes_section_is_unchanged(call):
    via = spot_api()  # the fixture backend stores no Minutes Slate for 2026-04-10: 404 not_found
    result = await call("get_spot", SPOT, via=via)
    text, minutes = text_of(result), result.structured_content["sections"]["minutes"]

    assert minutes == {"drill_in": MINUTES_DRILLS}
    assert "minutes read" not in text and "get_minutes" not in text
    assert f"/api{MINUTES_PATH}" in [r.url.path for r in via.requests]


async def test_a_failed_minutes_read_is_unavailable_and_the_spot_still_answers(call):
    down = {
        MINUTES_PATH: lambda r: httpx.Response(503, json={"error": {"code": "unavailable", "message": "x"}})
    }
    result = await call("get_spot", SPOT, via=spot_api(**down))
    text, sections = text_of(result), result.structured_content["sections"]

    assert not result.is_error, text
    assert sections["minutes"]["drill_in"] == [*MINUTES_DRILLS, DRILL_MINUTES]
    assert sections["minutes"]["unavailable"] == [
        f"{DRILL_MINUTES}: CourtAI returned an error (503 unavailable)"
    ]
    assert [key for key, s in sections.items() if "unavailable" in s] == ["minutes"]
    minutes = section_text(text, "Minutes and role")
    assert "Jalen Duren (DET): Out (Left ankle sprain)" in minutes
    assert f"Unavailable, {DRILL_MINUTES}: CourtAI returned an error (503 unavailable)." in minutes
    assert sections["game_logs"]["season"]["over_line"] == "8/11"


async def test_a_player_read_only_when_a_teammate_sits_shows_those_cases(call):
    document = json.loads(json.dumps(DETROIT))
    document["teams"]["DET"]["scenarios"][0]["players"].pop(0)  # Cade Cunningham, read only if Thompson sits
    via = spot_api(**{MINUTES_PATH: lambda r: httpx.Response(200, json=document)})
    result = await call("get_spot", SPOT, via=via)
    text, minutes = text_of(result), result.structured_content["sections"]["minutes"]

    assert section_text(text, "Minutes and role").splitlines()[-2:] == [
        "Cade Cunningham (DET): CourtAI's minutes read, made 10:15 AM ET, has no read with every questionable "
        "player playing"
        ", last five 34.2. Why: If Ausar Thompson sits: primary creator; 34.2 last five",
        "- If Ausar Thompson sits: 36.5 min (33.0–39.0)",
    ]
    assert minutes["projection"] == {
        "player": "Cade Cunningham",
        "team": "DET",
        "l5": 34.2,
        "why": "If Ausar Thompson sits: primary creator; 34.2 last five",
        "cases": [{"case": "If Ausar Thompson sits", "min": 36.5, "lo": 33.0, "hi": 39.0}],
    }
