"""Answers that mix seasons name each input's season (crf04/statsplus#304, crf04/statsplus-mcp#144).

After a Season Cutover a family whose Readiness Rule does not hold yet keeps serving its previous
season: the Matchup and the Slate carry `trailing`, a Matchup's defense sections and Base windows carry
`season`. The fixtures are the stored ones moved past an opening-week cutover by
`fixture_api.after_cutover`; a payload with nothing trailing reads exactly as before.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import httpx
import pytest

from card_js import needs_node, render_card
from fixture_api import FixtureTransport, after_cutover, load, strip_opening, trailing
from parity import missing_from_text

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
PLAYER = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham", "market": "PTS"}
# Every market in the text too, for the parity check (an asked market's answer states only that one).
EVERY_MARKET = {k: v for k, v in PLAYER.items() if k != "market"}
UNSCHEDULED = {"player": "Cade Cunningham", "opponent": "CHA"}
# DET @ CHA as a scheduled game for get_matchup; the Slate reads the stored Matchups the fixture /api serves.
GAMES = {"0022501151": "matchup-injuries-0022501151.json", "0022501152": "matchup-0022501152.json"}
SLATE_GAMES = {"0022501151": "matchup-0022501151.json", "0022501152": "matchup-0022501152.json"}

DIETS_AND_DEFENSE = (
    "Scores use 2025-26 Diets and team defense until every team has played 10 games; every other input "
    "is 2026-27."
)


def text_of(result) -> str:
    return result.content[0].text


def served(matchups=None, *, slate=None, unscheduled=None) -> FixtureTransport:
    """The fixture /api with game Matchups, the Slate and the Unscheduled Matchup replaced as given."""

    overrides = {}
    if slate is not None:
        overrides["/games/slate"] = lambda _request: httpx.Response(200, json=slate)
    if unscheduled is not None:
        overrides["/matchups/unscheduled"] = lambda _request: httpx.Response(200, json=unscheduled)
    transport = FixtureTransport(overrides)
    for game_id, body in (matchups or {}).items():
        transport.matchups[game_id] = deepcopy(body)
    return transport


def stored(game_id: str = "0022501151") -> dict:
    return load(GAMES[game_id])


async def test_a_mixed_season_matchup_labels_each_trailing_base_and_says_what_trails(call):
    today = await call("get_matchup", PLAYER, via=served({"0022501151": stored()}))
    mixed = await call(
        "get_matchup",
        PLAYER,
        via=served({"0022501151": after_cutover(stored(), "player_diets", "team_defense")}),
    )

    old, new = text_of(today).splitlines(), text_of(mixed).splitlines()
    # The note is the one added line, a limit; every other change is a Base's label.
    assert new.count(f"Limit: {DIETS_AND_DEFENSE}") == 1
    new.remove(f"Limit: {DIETS_AND_DEFENSE}")
    assert [(o, n) for o, n in zip(old, new, strict=True) if o != n] == [
        (
            "  PTS Shot types, CHA by slice of his Diet: Pull-ups ranks 4, -15% vs league; Less Than 10 ft "
            "ranks 22, +8% vs league; Catch & shoot ranks 16, +0.7% vs league.",
            "  PTS Shot types (2025-26 season), CHA by slice of his Diet: Pull-ups ranks 4, -15% vs league; "
            "Less Than 10 ft ranks 22, +8% vs league; Catch & shoot ranks 16, +0.7% vs league.",
        ),
        (
            "  PTS Shot zones, CHA by slice of his Diet: Restricted area ranks 25, +12% vs league; Above-break "
            "3 ranks 29, +18% vs league; Mid-range ranks 18, +3% vs league; Paint (non-RA) ranks 13, -3% vs "
            "league; Corner 3 ranks 2, -18% vs league.",
            "  PTS Shot zones (2025-26 season), CHA by slice of his Diet: Restricted area ranks 25, +12% vs "
            "league; Above-break 3 ranks 29, +18% vs league; Mid-range ranks 18, +3% vs league; Paint "
            "(non-RA) ranks 13, -3% vs league; Corner 3 ranks 2, -18% vs league.",
        ),
    ]
    every = await call(
        "get_matchup",
        EVERY_MARKET,
        via=served({"0022501151": after_cutover(stored(), "player_diets", "team_defense")}),
    )
    assert missing_from_text(every.structured_content, text_of(every)) == []


async def test_the_matchup_note_names_every_other_inputs_season_only_when_the_backend_sends_it(call):
    """A game Matchup from a backend before crf04/statsplus-backend#552 has no `as_of`: the note then
    names the trailing families only, never a guessed Published Season."""

    with_as_of = await call(
        "get_matchup",
        EVERY_MARKET,
        via=served({"0022501151": after_cutover(stored(), "synergy")}),
    )
    without = await call(
        "get_matchup",
        EVERY_MARKET,
        via=served({"0022501151": after_cutover(stored(), "synergy", as_of=False)}),
    )

    note = (
        "Scores use 2025-26 play types until NBA has published the season and every team has played 10 games"
    )
    assert f"Limit: {note}; every other input is 2026-27." in text_of(with_as_of).splitlines()
    assert f"Limit: {note}." in text_of(without).splitlines()
    assert "  PTS Play types (2025-26 season), CHA by slice of his Diet: " in text_of(without)
    assert "Shot types (2025-26" not in text_of(without)
    for result in (with_as_of, without):
        assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_team_matchup_states_the_note_once(call):
    game = {"game": "DET @ CHA", "date": DATE}
    result = await call(
        "get_matchup",
        game,
        via=served({"0022501151": after_cutover(stored(), "player_diets", "team_defense")}),
    )

    assert text_of(result).count("Scores use") == 1
    assert f"Limit: {DIETS_AND_DEFENSE}" in text_of(result).splitlines()
    assert missing_from_text(result.structured_content, text_of(result)) == []


@pytest.mark.parametrize(
    ("game_id", "args"),
    [
        ("0022501151", EVERY_MARKET),
        ("0022501151", PLAYER),
        ("0022501152", {"game": "BOS @ WAS", "date": DATE}),
    ],
)
async def test_before_a_cutover_the_new_fields_change_nothing(call, game_id, args):
    """crf04/statsplus-backend#551/#552 before any cutover: `trailing: []`, every section and Base window on
    the Published Season, and a game `as_of`. Text and structured content match today's byte for byte."""

    today = await call("get_matchup", args, via=served({game_id: stored(game_id)}))
    new = await call(
        "get_matchup", args, via=served({game_id: after_cutover(stored(game_id), published="2025-26")})
    )

    assert text_of(new) == text_of(today)
    assert new.structured_content == today.structured_content


async def test_an_unscheduled_matchup_heading_dates_and_seasons_each_input(call):
    mixed = after_cutover(
        load("matchup-unscheduled-cade-cunningham-cha.json"), "player_diets", "team_defense"
    )
    result = await call("get_matchup", UNSCHEDULED, via=served(unscheduled=mixed))

    assert strip_opening(text_of(result)).splitlines()[0] == (
        "Unscheduled Matchup (no scheduled game), data as of 2026-04-14: Cade Cunningham (DET) vs CHA, "
        "2026-27 season (Season defense 2026-04-14 (2025-26 season), Last 15 defense none, player Diets "
        "2026-04-14 (2025-26 season)). In your answer, call this an Unscheduled Matchup and say its data is "
        "the 2026-27 season, with 2025-26 Diets and team defense; it is not a game, a projection or a "
        "prediction. Opponent ranks: 1-30, 30 = allows the most of the metric (1 = allows the fewest). Bases "
        "in order: Shot types, Shot zones, Play types, Assist locations, Traditional."
    )
    assert result.structured_content["input_seasons"] == {
        "season_defense": "2025-26",
        "player_diets": "2025-26",
    }
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_completed_season_unscheduled_matchup_with_trailing_inputs_names_no_single_season(call):
    """The single-season "completed season, the latest data" limit never sits beside a trailing note."""

    mixed = after_cutover(load("matchup-unscheduled-cade-cunningham-cha.json"), "team_defense")
    mixed["experience"]["sections"]["season_defense"]["context"] = "completed_season"
    result = await call("get_matchup", UNSCHEDULED, via=served(unscheduled=mixed))

    assert "the latest data" not in text_of(result) and "completed" not in text_of(result)
    assert (
        strip_opening(text_of(result))
        .splitlines()[0]
        .startswith(
            "Unscheduled Matchup (no scheduled game), data as of 2026-04-14: Cade Cunningham (DET) vs CHA, 2026-27 "
            "season (Season defense 2026-04-14 (2025-26 season), Last 15 defense none, player Diets 2026-04-14). In "
            "your answer, call this an Unscheduled Matchup and say its data is the 2026-27 season, with 2025-26 team "
            "defense; "
        )
    )
    assert (
        "Limit: Scores use 2025-26 team defense until every team has played 10 games; every other input is "
        "2026-27."
    ) in text_of(result).splitlines()


def mixed_slate_matchups() -> dict[str, dict]:
    return {
        "0022501151": after_cutover(load(SLATE_GAMES["0022501151"]), "player_diets", "team_defense"),
        "0022501152": after_cutover(load(SLATE_GAMES["0022501152"]), "team_defense", "synergy"),
    }


async def test_the_slate_states_one_note_from_its_own_trailing_list(call):
    slate = {**load("slate-2026-04-10.json"), "trailing": trailing("player_diets", "team_defense")}
    today = await call("get_slate", {"date": DATE}, via=served())
    result = await call("get_slate", {"date": DATE}, via=served(mixed_slate_matchups(), slate=slate))

    old, new = text_of(today).splitlines(), text_of(result).splitlines()
    ranking = next(i for i, line in enumerate(old) if line.startswith("Ranking: "))
    assert new == [*old[: ranking + 1], DIETS_AND_DEFENSE, *old[ranking + 1 :]]
    assert result.structured_content["season_note"] == DIETS_AND_DEFENSE
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_a_slate_from_a_backend_before_its_trailing_list_merges_its_matchups_lists(call):
    result = await call("get_slate", {"date": DATE}, via=served(mixed_slate_matchups()))

    lines = text_of(result).splitlines()
    ranking = next(i for i, line in enumerate(lines) if line.startswith("Ranking: "))
    assert lines[ranking + 1] == (
        "Scores use 2025-26 Diets and team defense until every team has played 10 games, and 2025-26 play "
        "types until NBA has published the season and every team has played 10 games; every other input is "
        "2026-27."
    )
    assert text_of(result).count("Scores use") == 1


async def test_a_slate_with_nothing_trailing_reads_as_today(call):
    slate = {**load("slate-2026-04-10.json"), "trailing": []}
    pre = {game_id: after_cutover(load(name), published="2025-26") for game_id, name in SLATE_GAMES.items()}
    today = await call("get_slate", {"date": DATE}, via=served())
    result = await call("get_slate", {"date": DATE}, via=served(pre, slate=slate))

    assert text_of(result) == text_of(today)
    assert result.structured_content == today.structured_content


def prior_season_reads(generation: list[dict]) -> list[dict]:
    """The provenance a Matchup reports after the cutover: game logs on 2026-27, the Diet and team-defense
    Season streams serving 2025-26 as `prior_season`, Last 15 not open yet (`window_not_ready`)."""

    trailing_streams = {
        "grouped_shot_types",
        "exact_shot_zones",
        "player_assist_locations",
        "synergy_play_types",
        "traditional_opponent_season",
        "grouped_shot_types_opponent_season",
        "exact_shot_zones_opponent_season",
        "assist_locations_season",
        "synergy_play_types_opponent_season",
    }
    out = []
    for read in generation:
        key = read["stream_key"]
        if key in trailing_streams:
            out.append(
                {
                    **read,
                    "status": "prior_season",
                    "season": "2025-26",
                    "coverage_cutoff": "2026-04-13T04:00:00+00:00",
                }
            )
        elif key.endswith("_l15"):
            out.append({**read, "freshness": "unavailable", "unavailable_reason": "window_not_ready"})
        else:
            out.append({**read, "season": "2026-27", "coverage_cutoff": "2026-10-27T09:00:00+00:00"})
    return out


async def test_the_footer_dates_prior_season_reads_under_their_own_season(call):
    block = load("provenance-fresh.json")["matchup"]
    matchup = after_cutover(stored(), "player_diets", "team_defense", "synergy")
    matchup["provenance"] = {**block, "generation": prior_season_reads(block["generation"]), "sources": {}}
    late_october = datetime(2026, 10, 27, 16, 0, tzinfo=UTC)

    result = await call(
        "get_matchup", PLAYER, via=served({"0022501151": matchup}), clock=late_october.timestamp
    )

    footer = (
        "Data as of the 2026-10-27 per-36 rates, and the 2025-26 season's 2026-04-13 Diets, Season team "
        "defense, play-type defense, Season shot-zone defense, Season shot-type defense and Season "
        "assist-location defense."
    )
    assert result.structured_content["data_as_of"][0] == footer
    assert footer in text_of(result).splitlines()


@needs_node
async def test_the_matchup_card_badges_each_trailing_base_and_the_unscheduled_date(call):
    game = await call(
        "get_matchup",
        PLAYER,
        via=served({"0022501151": after_cutover(stored(), "player_diets", "team_defense")}),
    )
    unscheduled = await call(
        "get_matchup",
        UNSCHEDULED,
        via=served(
            unscheduled=after_cutover(
                load("matchup-unscheduled-cade-cunningham-cha.json"), "player_diets", "team_defense"
            )
        ),
    )
    today = await call("get_matchup", PLAYER, via=served({"0022501151": stored()}))

    html = render_card("matchup", game.structured_content)
    assert "<span>Shot zones · PTS · 2025-26 season</span>" in html
    assert "<span>Shot types · PTS · 2025-26 season</span>" in html
    assert "<span>Play types · PTS</span>" in html
    assert "season</span>" not in render_card("matchup", today.structured_content)
    assert "Unscheduled Matchup (no scheduled game) · data as of Apr 14 (2025-26 season)" in render_card(
        "matchup", unscheduled.structured_content
    )


async def test_an_unscheduled_matchup_with_nothing_trailing_reads_as_today(call):
    stored_unscheduled = load("matchup-unscheduled-cade-cunningham-cha.json")
    today = await call("get_matchup", UNSCHEDULED, via=served(unscheduled=stored_unscheduled))
    new = await call(
        "get_matchup",
        UNSCHEDULED,
        via=served(unscheduled=after_cutover(stored_unscheduled, published="2025-26")),
    )

    assert text_of(new) == text_of(today)
    assert new.structured_content == today.structured_content


@pytest.mark.parametrize(
    ("families", "as_of", "labels"),
    [
        (
            ("player_diets",),
            True,
            {"Shot types": "2025-26 Diet, 2026-27 defense", "Play types": None, "Traditional": None},
        ),
        (
            ("player_diets",),
            False,
            {"Shot types": "2025-26 Diet, 2026-27 defense", "Play types": None, "Traditional": None},
        ),
        (
            ("team_defense",),
            True,
            {
                "Shot types": "2026-27 Diet, 2025-26 defense",
                "Play types": None,
                "Traditional": "2025-26 defense",
            },
        ),
        (
            ("team_defense",),
            False,
            {"Shot types": "2025-26 defense", "Play types": None, "Traditional": "2025-26 defense"},
        ),
        (("synergy",), True, {"Shot types": None, "Play types": "2025-26 season", "Traditional": None}),
        (
            ("player_diets", "team_defense"),
            False,
            {"Shot types": "2025-26 season", "Play types": None, "Traditional": "2025-26 defense"},
        ),
    ],
)
async def test_a_base_names_which_side_trails_his_diet_or_the_opponents_rows(call, families, as_of, labels):
    """A Base's Diet and opponent rows switch with different families: each side is named on its own, the
    side on the Published Season only when the Matchup names that season (crf04/statsplus-backend#552)."""

    result = await call(
        "get_matchup",
        EVERY_MARKET,
        via=served({"0022501151": after_cutover(stored(), *families, as_of=as_of)}),
    )
    seasons = {b["base"]: b.get("season") for m in result.structured_content["markets"] for b in m["bases"]}
    assert {base: seasons[base] for base in labels} == labels
    for base, label in labels.items():
        assert (f" {base} ({label}), CHA" in text_of(result)) == bool(label)
    assert missing_from_text(result.structured_content, text_of(result)) == []

    # The card opens on PTS, whose Shot types and Play types sections it draws.
    html = render_card("matchup", result.structured_content)
    for base in ("Shot types", "Play types"):
        tag = f" · {labels[base]}" if labels[base] else ""
        assert f"<span>{base} · PTS{tag}</span>" in html


@pytest.mark.parametrize("as_of", [True, False])
async def test_the_opponents_side_follows_the_bases_own_window_season(call, as_of):
    """A Base window's own `season` decides the opponent's side, with or without the Matchup's `as_of`: a
    Shot types window already on 2026-27 is not labelled while team defense trails elsewhere."""

    mixed = after_cutover(stored(), "team_defense", as_of=as_of)
    mixed["league"]["surface_availability"]["shot_types"]["season"]["season"] = "2026-27"
    result = await call("get_matchup", PLAYER, via=served({"0022501151": mixed}))

    assert "  PTS Shot types, CHA by slice of his Diet: " in text_of(result)
    zones = "2026-27 Diet, 2025-26 defense" if as_of else "2025-26 defense"
    assert f"  PTS Shot zones ({zones}), CHA by slice of his Diet: " in text_of(result)
