"""A chosen Evidence season on get_matchup and get_slate (crf04/statsplus#330 AC5, AC8, AC9; M2).

Under a selection the backend keeps `as_of.season` on the Published Season and adds `season_context`, so
each input is named against the selected season. The fixtures are the stored Matchups and Slate read with
2026-27 chosen while the Diets and team defense still trail on 2025-26.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

import httpx
import pytest

from fixture_api import FixtureTransport, after_cutover, load, strip_opening
from parity import missing_from_text
from statsplus_mcp.ops.cache import SharedCache

pytestmark = pytest.mark.anyio

DATE = "2026-04-10"
SELECTED = {"selected_season": "2026-27", "published_season": "2025-26"}
GAMES = {"0022501151": "matchup-0022501151.json", "0022501152": "matchup-0022501152.json"}
PLAYER = {"game": "DET @ CHA", "date": DATE, "player": "Cade Cunningham"}
UNSCHEDULED = {"player": "Cade Cunningham", "opponent": "CHA"}
CHOSEN = "Season 2026-27 was chosen; CourtAI's default season is still 2025-26."
TRAILING_LINES = [
    "Trailing input: Diets, 2025-26 season, 2–4 games per team.",
    "Trailing input: team defense, 2025-26 season, 2–4 games per team.",
]


def chosen(body: dict) -> dict:
    """`body` as the backend answers it with 2026-27 chosen and the Diets and team defense on 2025-26."""

    out = after_cutover(body, "player_diets", "team_defense", published="2026-27")
    out["as_of"]["season"] = "2025-26"
    out["season_context"] = dict(SELECTED)
    for entry in out["trailing"]:
        entry["team_games"] = {"min": 2, "max": 4}
    return out


def selection_api() -> FixtureTransport:
    """The fixture /api answering every Slate, Matchup and Unscheduled Matchup as `chosen` when the request
    names `season`, and as today when it does not."""

    def by_season(today, selected):
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=selected() if "season" in request.url.params else today())

        return respond

    slate = lambda: load("slate-2026-04-10.json")  # noqa: E731
    selected_slate = lambda: {  # noqa: E731
        **slate(),
        "season_context": dict(SELECTED),
        "trailing": chosen(load(GAMES["0022501151"]))["trailing"],
    }
    unscheduled = lambda: load("matchup-unscheduled-cade-cunningham-cha.json")  # noqa: E731
    overrides = {
        "/games/slate": by_season(slate, selected_slate),
        "/matchups/unscheduled": by_season(unscheduled, lambda: chosen(unscheduled())),
    }
    for game_id, name in GAMES.items():
        overrides[f"/games/matchup?game_id={game_id}"] = by_season(
            lambda name=name: load(name), lambda name=name: chosen(load(name))
        )
    return FixtureTransport(overrides)


def refusing(path: str, status: int, code: str, details: dict) -> FixtureTransport:
    """The fixture /api refusing `path` when the request names a season, and answering as today without."""

    body = {"error": {"code": code, "message": "Refused.", "details": details}}

    def respond(request: httpx.Request) -> httpx.Response | None:
        return httpx.Response(status, json=body) if "season" in request.url.params else None

    return FixtureTransport({path: respond})


def sent(transport: FixtureTransport) -> list[tuple[str, dict[str, str]]]:
    return [
        (r.url.path.removeprefix("/api"), dict(parse_qsl(r.url.query.decode()))) for r in transport.requests
    ]


def text_of(result) -> str:
    return result.content[0].text


@pytest.mark.parametrize(
    ("tool", "args", "paths"),
    [
        ("get_slate", {"date": DATE}, ["/games/slate", "/games/matchup", "/games/matchup"]),
        ("get_matchup", PLAYER, ["/games/slate", "/games/matchup"]),
        ("get_matchup", {"game": "DET @ CHA", "date": DATE}, ["/games/slate", "/games/matchup"]),
        ("get_matchup", UNSCHEDULED, ["/players", "/matchups/unscheduled"]),
    ],
)
async def test_the_chosen_season_reaches_every_request_and_an_omitted_one_none(call, tool, args, paths):
    with_season, without = selection_api(), selection_api()
    await call(tool, {**args, "season": "2026-27"}, via=with_season)
    await call(tool, args, via=without)

    by_path = {"/players": None}
    assert [(p, q.get("season")) for p, q in sent(with_season)] == [
        (p, by_path.get(p, "2026-27")) for p in paths
    ]
    assert [(p, q.get("season")) for p, q in sent(without)] == [(p, None) for p in paths]


async def test_a_chosen_season_matchup_says_so_and_states_each_trailing_input_once(call):
    result = await call("get_matchup", {**PLAYER, "season": "2026-27"}, via=selection_api())

    assert not result.is_error, text_of(result)
    text = text_of(result)
    lines = strip_opening(text).splitlines()
    assert lines[1:4] == [CHOSEN, *TRAILING_LINES]
    for line in TRAILING_LINES:
        assert text.count(line) == 1
    # The trailing note says the same inputs; under a choice it is not said again.
    assert "Scores use" not in text
    # Each Base is named against 2026-27, not the Published Season `as_of` still carries.
    assert (
        "  PTS Shot types (2025-26 season), CHA by slice of his Diet: Pull-ups ranks 4, -15% vs league; Less "
        "Than 10 ft ranks 22, +8% vs league; Catch & shoot ranks 16, +0.7% vs league."
    ) in lines
    assert result.structured_content["season_choice"]["trailing"] == [
        {"input": "Diets", "season": "2025-26", "team_games": {"min": 2, "max": 4}},
        {"input": "team defense", "season": "2025-26", "team_games": {"min": 2, "max": 4}},
    ]
    assert missing_from_text(result.structured_content, text) == []


async def test_a_chosen_season_team_matchup_states_each_trailing_input_once(call):
    result = await call(
        "get_matchup", {"game": "DET @ CHA", "date": DATE, "season": "2026-27"}, via=selection_api()
    )

    text = text_of(result)
    assert text.count(CHOSEN) == 1
    for line in TRAILING_LINES:
        assert text.count(line) == 1
    assert "Scores use" not in text


async def test_a_chosen_season_unscheduled_matchup_names_inputs_against_the_chosen_season(call):
    result = await call("get_matchup", {**UNSCHEDULED, "season": "2026-27"}, via=selection_api())

    lines = strip_opening(text_of(result)).splitlines()
    assert lines[0].startswith(
        "Unscheduled Matchup (no scheduled game), data as of 2026-04-14: Cade Cunningham (DET) vs CHA, "
        "2026-27 season (Season defense 2026-04-14 (2025-26 season), Last 15 defense none, player Diets "
        "2026-04-14 (2025-26 season)). In your answer, call this an Unscheduled Matchup and say its data is "
        "the 2026-27 season, with 2025-26 Diets and team defense; "
    )
    assert lines[1:4] == [CHOSEN, *TRAILING_LINES]
    assert result.structured_content["input_seasons"] == {
        "season_defense": "2025-26",
        "player_diets": "2025-26",
    }
    assert "Scores use" not in text_of(result)


async def test_a_chosen_season_slate_says_so_once_with_each_trailing_input(call):
    today = await call("get_slate", {"date": DATE}, via=selection_api())
    result = await call("get_slate", {"date": DATE, "season": "2026-27"}, via=selection_api())

    text = text_of(result)
    lines = text.splitlines()
    ranking = next(i for i, line in enumerate(lines) if line.startswith("Ranking: "))
    assert lines[ranking + 1 : ranking + 4] == [CHOSEN, *TRAILING_LINES]
    for line in TRAILING_LINES:
        assert text.count(line) == 1
    assert "Scores use" not in text
    assert "season_note" not in result.structured_content
    assert result.structured_content["season_choice"]["words"] == [CHOSEN, *TRAILING_LINES]
    assert CHOSEN not in text_of(today)
    assert missing_from_text(result.structured_content, text) == []


async def test_a_chosen_season_slate_footer_dates_reads_against_the_chosen_season(call):
    via = selection_api()
    via.provenance = "mixed-pool"
    result = await call("get_slate", {"date": DATE, "season": "2026-27"}, via=via)

    footer = result.structured_content["data_as_of"]
    assert footer[0] == CHOSEN
    assert footer[1].startswith(
        "Data as of the 2025-26 season's 2026-09-23 per-36 rates, Diets, team defense and assist-location defense"
    )


@pytest.mark.parametrize(
    ("tool", "args"),
    [("get_slate", {"date": DATE}), ("get_matchup", PLAYER), ("get_matchup", UNSCHEDULED)],
)
async def test_the_shared_cache_keeps_a_chosen_season_apart(call, tool, args):
    """A past date is held for an hour; a 2026-27 answer is never served for the default, nor the reverse."""

    cache = SharedCache()
    first, second, third = selection_api(), selection_api(), selection_api()
    default = await call(tool, args, via=first, cache=cache)
    selected = await call(tool, {**args, "season": "2026-27"}, via=second, cache=cache)
    again = await call(tool, {**args, "season": "2026-27"}, via=third, cache=cache)

    assert CHOSEN not in text_of(default)
    assert CHOSEN in text_of(selected)
    assert second.requests, "the chosen season was served from the default's cache entry"
    assert text_of(again) == text_of(selected) and third.requests == []


@pytest.mark.parametrize(
    ("tool", "args", "path"),
    [
        ("get_slate", {"date": DATE}, "/games/slate"),
        ("get_matchup", PLAYER, "/games/matchup"),
    ],
)
async def test_2026_27_evidence_for_a_2025_26_game_is_refused_in_words(call, tool, args, path):
    via = refusing(path, 400, "season_after_game", {"selected_season": "2026-27", "game_season": "2025-26"})
    result = await call(tool, {**args, "season": "2026-27"}, via=via)

    assert result.is_error
    assert text_of(result) == (
        "2026-27 evidence can't score a 2025-26 game: a game is read with its own season's schedule, players, "
        "injuries and lines, so CourtAI gives no 2026-27 answer for it, and none from another season in its "
        "place. Ask again without `season` to read this game."
    )


@pytest.mark.parametrize(("tool", "args"), [("get_slate", {"date": DATE}), ("get_matchup", PLAYER)])
async def test_a_season_courtai_does_not_offer_is_said_and_not_answered_from_another(call, tool, args):
    path = "/games/slate"
    via = refusing(
        path, 503, "season_unavailable", {"selected_season": "2026-27", "published_season": "2025-26"}
    )
    result = await call(tool, {**args, "season": "2026-27"}, via=via)

    assert result.is_error
    assert text_of(result) == (
        "Season 2026-27 is not available in CourtAI yet, so there is no 2026-27 answer, and none from another "
        "season in its place. CourtAI's published season is 2025-26; ask again without `season` to read it."
    )
    assert [p for p, _ in sent(via)] == [path]


async def test_an_unoffered_season_on_a_matchup_is_refused_in_words(call):
    via = refusing(
        "/games/matchup",
        503,
        "season_unavailable",
        {"selected_season": "2026-27", "published_season": "2025-26"},
    )
    result = await call("get_matchup", {**PLAYER, "season": "2026-27"}, via=via)

    assert result.is_error
    assert text_of(result).startswith("Season 2026-27 is not available in CourtAI yet")


async def test_season_takes_only_the_two_offered_seasons(call):
    result = await call("get_matchup", {**PLAYER, "season": "2024-25"}, via=selection_api())

    assert result.is_error
    assert "2025-26" in text_of(result) and "2026-27" in text_of(result)
