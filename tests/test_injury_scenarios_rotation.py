"""get_injury_scenarios rotation context (crf04/statsplus#239, crf04/statsplus-mcp#102), against a fixture in the
backend's shape: teammate rows carry `rotation`, scenarios `rotation_starts`, `replacement_starters`,
`minutes_jumps`."""

from __future__ import annotations

import re
from copy import deepcopy

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
CADE = "Cade Cunningham (DET, Questionable, report time 2026-04-10T17:00:00-04:00)"
DUREN = "Jalen Duren (DET, Out, report time 2026-04-10T17:00:00-04:00)"


def served(mutate=None) -> FixtureTransport:
    body = load("injury-scenarios-rotation-2026-04-10.json")
    if mutate:
        mutate(body)
    return FixtureTransport({"/injury_scenarios": lambda r: httpx.Response(200, json=deepcopy(body))})


def lines_of(result) -> list[str]:
    return strip_opening(result.content[0].text).splitlines()


def scenario(body, player):
    return next(s for s in body["scenarios"] if s["injured"]["player"] == player)


async def test_a_flagged_spot_adds_the_teammates_rotation_shift_with_its_games(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served())
    lines = lines_of(result)
    assert (
        "Tobias Harris PTS, if Cade Cunningham (Questionable) sits: avg 19.2 in 5 games without him (2025-26) vs "
        "15.1 in 30 games with him (2025-26), +27%; per 36 21.4 in 420 off-floor minutes (2025-26) vs 17 in 1200 "
        "on-floor minutes (2025-26), +26%; beat 17.5 (prizepicks) in 4 of 5 games without him; rotation: starts 4 "
        "in 5 games without him vs starts 22 in 30 games with him; 31.4 min a game without vs 27.9 with, +3.5 min "
        "(2025-26); context MIN 27.9 with him vs 31.4 without, FGA 11.2 with him vs 13.8 without, usage 21.5% on "
        "floor vs 24.8% off floor."
    ) in lines


async def test_an_insufficient_split_and_missing_stored_rotations_are_stated_beside_the_numbers(call):
    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served()))
    thompson = next(line for line in lines if line.startswith("Ausar Thompson REB, if Cade"))
    assert (
        "rotation (insufficient: under 3 games without him, so not a finding): starts 2 in 2 games without him "
        "vs starts 20 in 28 games with him; 33 min a game without vs 25 with, +8.0 min (2025-26); "
        "1 game without him has no stored rotation; context MIN"
    ) in thompson
    stewart = next(line for line in lines if line.startswith("Isaiah Stewart REB, with Jalen Duren (Out)"))
    assert (
        "rotation: starts 2 in 6 games without him vs starts 1 in 25 games with him; 29.5 min a game without vs "
        "22 with, +7.5 min (2024-25 to 2025-26); 2 games without him have no stored rotation; context MIN"
    ) in stewart


async def test_a_regular_starter_gets_a_started_in_his_place_line_and_minutes_jumps(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served())
    lines = lines_of(result)
    at = lines.index(next(line for line in lines if line.startswith("Cade Cunningham (")))
    assert lines[at].endswith("; he starts 58 of his 70 games played.")
    assert lines[at + 1 : at + 7] == [
        "Started in his place (he starts 58 of his 70 games played), teammates who started more "
        "often without him, most starts without him first:",
        "- Tobias Harris: started 4 of 5 games without him vs 22 of 30 games with him",
        "- Caris LeVert: started 2 of 5 games without him vs 3 of 30 games with him",
        "Minutes jumps if Cade Cunningham (Questionable) sits: teammates outside the 15-minute rotation set (no "
        "scored markets, never flagged), largest change first:",
        "- Marcus Sasser: starts 0 in 5 games without him vs starts 0 in 30 games with him; 16.2 min a game "
        "without vs 7.4 with, +8.8 min (2025-26).",
        "- Daniss Jenkins: starts 0 in 4 games without him vs starts 0 in 30 games with him; 12.5 min a game "
        "without vs 5.1 with, +7.4 min (2024-25 to 2025-26); 1 game without him has no stored rotation.",
    ]
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_a_player_who_mostly_came_off_the_bench_gets_no_started_in_his_place_claim(call):
    result = await call("get_injury_scenarios", {"date": DATE}, via=served())
    text = result.content[0].text
    duren = next(
        g for g in result.structured_content["games"][0]["scenarios"] if g["player"] == "Jalen Duren"
    )
    assert "rotation_starts" not in duren and "replacement_starters" not in duren
    assert "Jalen Duren starts" not in text
    assert "in his place" in text  # Cade's line only
    assert text.count("Started in his place") == 1


async def test_exactly_half_his_games_is_not_most_of_them(call):
    def half(body):
        scenario(body, "Cade Cunningham")["rotation_starts"] = {"starts": 35, "games": 70}

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(half))
    assert "Started in his place" not in result.content[0].text
    assert "Cade Cunningham starts 35" not in result.content[0].text


async def test_a_regular_starter_with_no_replacement_says_none_is_listed(call):
    def none(body):
        scenario(body, "Cade Cunningham")["replacement_starters"] = []

    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served(none)))
    assert (
        "Cade Cunningham starts 58 of his 70 games played; no teammate is listed as starting in his place "
        "(none started more often without him, or under 3 games without him)."
    ) in lines


async def test_a_null_rotation_says_no_stored_rotation_game_falls_in_the_window(call):
    def null(body):
        for branch in scenario(body, "Cade Cunningham")["branches"]:
            for row in branch["rows"]:
                if row["player"] == "Tobias Harris":
                    row["rotation"] = None

    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served(null)))
    harris = next(line for line in lines if line.startswith("Tobias Harris PTS, if Cade"))
    assert (
        "beat 17.5 (prizepicks) in 4 of 5 games without him; no stored rotation game falls in the window; context MIN"
        in harris
    )


async def test_the_rotation_rule_is_a_limit_only_when_the_backend_sends_rotation(call, transport):
    with_rotation = await call("get_injury_scenarios", {"date": DATE}, via=served())
    assert (
        "Limit: Rotation figures are context from stored rotations (2025-26 onward, regular season): starts and "
        "minutes per game with a DNP counted as 0, in the games the injured player missed vs played; they never "
        "change which spots are flagged."
    ) in lines_of(with_rotation)
    without = await call("get_injury_scenarios", {"date": DATE})
    assert "Rotation figures" not in without.content[0].text
    assert "rotation_starts" not in str(without.structured_content)


async def test_rotation_context_never_changes_which_spots_are_flagged(call):
    plain = await call("get_injury_scenarios", {"date": DATE})
    rich = await call("get_injury_scenarios", {"date": DATE}, via=served())
    flagged = lambda r: [  # noqa: E731
        (s["teammate"], s["market"], s["injured"]) for s in r.structured_content["games"][0]["spots"]
    ]
    assert flagged(rich) == flagged(plain)
    assert len(flagged(rich)) == 4


EMPTY_SIDE = {"games": 0, "played": 0, "starts": 0, "minutes": None, "closed": 0}


async def test_a_teammate_with_no_games_with_the_injured_player_states_no_change(call):
    def empty(body):
        for branch in scenario(body, "Cade Cunningham")["branches"]:
            for row in branch["rows"]:
                if row["player"] == "Tobias Harris":
                    row["rotation"]["with"] = dict(EMPTY_SIDE)
                    row["rotation"]["minutes_change"] = None

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(empty))
    harris = next(line for line in lines_of(result) if line.startswith("Tobias Harris PTS, if Cade"))
    assert (
        "rotation: starts 4 in 5 games without him vs starts 0 in 0 games with him; 31.4 min a game without "
        "vs no minutes (0 games) with, no minutes change to state (2025-26); context MIN"
    ) in harris
    assert missing_from_text(result.structured_content, result.content[0].text) == []


async def test_an_injured_player_with_no_stored_games_or_no_resolution_claims_nothing(call):
    def none(body):
        scenario(body, "Cade Cunningham")["rotation_starts"] = {"starts": 0, "games": 0}
        scenario(body, "Jalen Duren")["rotation_starts"] = None

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(none))
    text = result.content[0].text
    assert "Started in his place" not in text and "he starts" not in text
    assert "no teammate is listed as starting in his place" not in text


async def test_a_questionable_players_plays_rows_do_not_print_rotation_a_second_time(call):
    lines = lines_of(await call("get_injury_scenarios", {"date": DATE}, via=served()))
    spots = [line for line in lines if " sits: avg " in line and "Cade Cunningham" in line]
    assert len(spots) == 3 and all(len(re.findall(r"rotation(?::| \()", line)) == 1 for line in spots)


async def test_the_backends_minutes_change_is_never_recomputed_from_the_rounded_sides(call):
    def odd(body):
        for branch in scenario(body, "Cade Cunningham")["branches"]:
            for row in branch["rows"]:
                if row["player"] == "Tobias Harris":
                    row["rotation"]["minutes_change"] = 3.4  # 31.4 - 27.9 is 3.5

    result = await call("get_injury_scenarios", {"date": DATE}, via=served(odd))
    harris = next(line for line in lines_of(result) if line.startswith("Tobias Harris PTS, if Cade"))
    assert "31.4 min a game without vs 27.9 with, +3.4 min (2025-26)" in harris
    spot = next(
        s
        for s in result.structured_content["games"][0]["spots"]
        if s["teammate"] == "Tobias Harris" and s["market"] == "PTS"
    )
    assert spot["rotation"]["minutes_change"] == 3.4
