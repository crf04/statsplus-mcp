"""get_matchup with `all_players_diets`: every player's Diet shares in one game (crf04/statsplus#475).

The fixture is DET @ CHA in current mode with an injury report: Cade Cunningham is Questionable and badged,
Jalen Duren is Out and has no row, Ron Holland II has only a Play types Diet and every Base flagged thin,
and Miles Bridges has no Assist locations Diet.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from fixture_api import FixtureTransport, load
from statsplus_mcp.vocabulary import SLICE_LABELS

pytestmark = pytest.mark.anyio

GAME = {"game": "DET @ CHA", "date": "2026-04-10"}


def text_of(result) -> str:
    return result.content[0].text


def served(matchup: dict) -> FixtureTransport:
    transport = FixtureTransport()
    transport.matchups["0022501151"] = deepcopy(matchup)
    return transport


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
