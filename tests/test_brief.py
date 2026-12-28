"""`brief: true` on every read tool (crf04/statsplus#501, crf04/statsplus-mcp#283): the text leaves out the Reading and
card lines, the team and game context, links, and all but one data-age line; every number, row and limit stays, and
the structured content and card are the same."""

from __future__ import annotations

import pytest

from fixture_api import NOW, FixtureTransport, text_of
from statsplus_mcp.provenance import brief_footer_lines
from test_board import NOW as BOARD_NOW
from test_board import board_api
from test_matchup_game_context import CONTEXT_LINES
from test_matchup_game_line import served
from test_reports import CALLS as REPORT_CALLS
from test_reports import publish_args
from test_rotation_lineup import FEED, INACTIVE, posted, serving, team_view
from test_selected_season import LOGS, NEXT_SEASON, SELECTED
from test_selected_season import serving as season_serving
from test_tools import CALLS, tool_name

pytestmark = pytest.mark.anyio

READ_TOOLS = [
    "backtest_draft_target",
    "get_bet_links",
    "get_board",
    "get_defense_ranks",
    "get_injuries",
    "get_injury_scenarios",
    "get_matchup",
    "get_minutes",
    "get_on_off",
    "get_position_defense",
    "get_rotation",
    "get_season_stats",
    "get_slate",
    "get_spot",
    "get_targets",
    "query_game_logs",
]
GAME = {"game": "DET @ CHA", "date": "2026-04-10"}
GAME_LINE = "Game line: DET -6.5, total 224.5; implied DET 115.5, CHA 109.0; DraftKings via ESPN, read 2026-04-10 17:00 ET."
OPENING = ("Reading: ", "The user sees this answer's card")


def lines_of(result) -> list[str]:
    return text_of(result).splitlines()


def every_read_call():
    """(case, tool, arguments, transport, clock): each read tool, and each view with its own text."""

    cases = [(key, tool_name(key), arguments, FixtureTransport, None) for key, arguments in CALLS.items()]
    cases += [
        ("get_matchup_context", "get_matchup", {**GAME, "player": "Cade Cunningham"}, served, None),
        ("get_matchup_game_context", "get_matchup", GAME, served, None),
        ("get_matchup_all_players", "get_matchup", {**GAME, "all_players": True}, served, None),
        ("get_matchup_diets", "get_matchup", {**GAME, "all_players_diets": True}, FixtureTransport, None),
        ("get_rotation_player", "get_rotation", {"player": "Ausar Thompson"}, FixtureTransport, None),
        ("get_rotation_team", "get_rotation", {"team": "DET"}, FixtureTransport, None),
        ("get_rotation_game", "get_rotation", GAME, FixtureTransport, None),
        (
            "query_game_logs_line",
            "query_game_logs",
            {"player": "Cade Cunningham", "line": 25.5},
            FixtureTransport,
            None,
        ),
        ("get_board_index", "get_board", {"date": "2026-10-29"}, board_api, BOARD_NOW.timestamp),
        (
            "get_board_market",
            "get_board",
            {"date": "2026-10-29", "market": "PTS"},
            board_api,
            BOARD_NOW.timestamp,
        ),
    ]
    return [
        pytest.param(tool, arguments, stale(make), clock, id=case)
        for case, tool, arguments, make, clock in cases
    ]


def stale(make):
    """`make`'s transport with the `stale` provenance scenario on the routes it covers."""

    def transport():
        served = make()
        served.provenance = "stale"
        return served

    return transport


async def both(call, tool, arguments, transport, clock=None, **options):
    """The answer without and with `brief`, each from a fresh transport."""

    clock_option = {"clock": clock} if clock else {}
    full = await call(tool, arguments, via=transport(), **clock_option, **options)
    brief = await call(tool, {**arguments, "brief": True}, via=transport(), **clock_option, **options)
    return full, brief


# --- the parameter ------------------------------------------------------------


async def test_every_read_tool_takes_brief_and_no_write_tool_does(server_for, transport):
    tools = await server_for(transport).list_tools()
    assert sorted(t.name for t in tools if "brief" in t.input_schema["properties"]) == READ_TOOLS
    # The watchlist tools have no Reading line, context or link to leave out (crf04/statsplus#558).
    assert sorted(t.name for t in tools if t.name not in READ_TOOLS) == [
        "delete_target",
        "get_changes",
        "get_watchlist",
        "publish_report",
        "save_filter_set",
        "save_target",
        "unwatch_players",
        "update_target",
        "watch_players",
    ]


# --- every read tool ------------------------------------------------------------


@pytest.mark.parametrize("apps", [True, False])
@pytest.mark.parametrize(("tool", "arguments", "transport", "clock"), every_read_call())
async def test_brief_keeps_every_answer_line_the_structured_content_and_the_card_data(
    call, tool, arguments, transport, clock, apps
):
    full, brief = await both(call, tool, arguments, transport, clock, apps=apps)
    clock_option = {"clock": clock} if clock else {}
    footer = (await call(tool, arguments, via=transport(), **clock_option)).structured_content.get(
        "data_as_of", []
    )

    assert not full.is_error and not brief.is_error, text_of(full)
    assert brief.structured_content == full.structured_content
    assert brief.meta == full.meta
    body = lines_of(full)[: len(lines_of(full)) - len(footer)]
    kept = [line for line in body if not line.startswith(OPENING) and not dropped(line)]
    assert len(kept) > 1
    assert lines_of(brief)[: len(kept)] == kept
    age = lines_of(brief)[len(kept) :]
    assert len(age) == (1 if footer else 0)
    if age:
        assert age[0].startswith(("Data as of 2", "Stale: "))


def dropped(line: str) -> bool:
    """The lines `brief` leaves out of an answer's body: Matchup's team context and game line, the game-log link."""

    return line in CONTEXT_LINES or line == GAME_LINE or line.startswith("Log Workspace link")


# --- what it leaves out -----------------------------------------------------------


@pytest.mark.parametrize("arguments", [GAME, {**GAME, "player": "Cade Cunningham"}], ids=["team", "player"])
async def test_brief_leaves_out_the_matchup_game_context_and_game_line_and_keeps_the_rest_in_order(
    call, arguments
):
    full, brief = await both(call, "get_matchup", arguments, served)

    dropped = {*CONTEXT_LINES, GAME_LINE}
    assert dropped <= set(lines_of(full))
    body = [line for line in lines_of(full) if line not in dropped and not line.startswith(OPENING)]
    assert lines_of(brief) == body


async def test_brief_game_logs_leave_out_the_link_and_say_the_data_age_in_one_line(call):
    stale = lambda: FixtureTransport(provenance="stale")  # noqa: E731
    full, brief = await both(call, "query_game_logs", CALLS["query_game_logs"], stale)

    link = next(line for line in lines_of(full) if line.startswith("Log Workspace link"))
    assert "https://courtai.app/?player_name=Cade+Cunningham" in link
    assert lines_of(full)[-2:] == [
        "Data as of the 2026-09-23 Diets, the 2026-09-22 play-type defense, and the 2026-09-09 game logs.",
        "Stale: game logs (as of 9/9/2026). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
    ]
    body = [line for line in lines_of(full)[:-2] if line != link and not line.startswith(OPENING)]
    assert lines_of(brief) == [
        *body,
        "Stale: game logs (as of 9/9/2026).",
    ]
    assert "courtai.app" not in text_of(brief)


async def test_brief_keeps_tonights_lineup_on_a_team_rotation(call):
    lineup = lambda: serving(team_view(posted(*["Confirmed"] * 5)))  # noqa: E731
    full, brief = await both(call, "get_rotation", {"team": "DET"}, lineup)

    assert FEED in lines_of(full)
    assert lines_of(brief) == [line for line in lines_of(full) if not line.startswith(OPENING)]
    assert [FEED, INACTIVE] == [line for line in lines_of(brief) if line in (FEED, INACTIVE)]


# --- the one data-age line ------------------------------------------------------


@pytest.mark.parametrize(
    ("provenance", "line"),
    [
        ("fresh", "Data as of 2026-09-22 at the oldest; nothing stale or unavailable."),
        ("stale", "Stale: Diets (as of 9/15/2026)."),
        ("unavailable", "Data as of 2026-09-22 at the oldest; unavailable: team defense, injuries."),
    ],
)
async def test_brief_says_the_data_age_in_one_line_naming_anything_stale_or_missing(call, provenance, line):
    full, brief = await both(
        call,
        "get_matchup",
        {**GAME, "player": "Cade Cunningham"},
        lambda: FixtureTransport(provenance=provenance),
    )

    footer = full.structured_content["data_as_of"]
    assert lines_of(full)[-len(footer) :] == footer
    assert lines_of(brief)[-1] == line
    assert [x for x in lines_of(brief) if x.startswith(("Data as of", "Stale: ", "Unavailable: "))] == [line]


@pytest.mark.parametrize(
    ("diet_state", "expected"),
    [
        (
            "stale",
            "The 2025-26 season's Diets; stale: game logs (as of 9/23/2026), Diets (as of 9/20/2026)",
        ),
        (
            "fresh",
            "Data as of 2026-09-20 at the oldest; the 2025-26 season's Diets; stale: game logs (as of 9/23/2026)",
        ),
    ],
)
def test_brief_gives_the_oldest_date_once_even_when_a_newer_stream_is_stale(diet_state, expected):
    reads = [
        {
            "stream_key": "grouped_shot_types",
            "season": "2025-26",
            "coverage_cutoff": "2026-09-20T08:30:00+00:00",
            "freshness": diet_state,
        },
        {
            "stream_key": "player_game_logs",
            "season": "2026-27",
            "coverage_cutoff": "2026-09-23T08:30:00+00:00",
            "freshness": "stale",
        },
    ]
    block = {"generation": reads, "sources": {"injuries": {"status": "unavailable"}}}
    assert brief_footer_lines(block, NOW, SELECTED) == [
        f"Season 2026-27 was chosen; CourtAI's default season is still 2025-26. {expected}; unavailable: injuries."
    ]


def test_brief_keeps_an_unavailable_source_with_no_dates():
    assert brief_footer_lines({"sources": {"injuries": {"status": "unavailable"}}}, NOW) == [
        "Data age: unavailable: injuries."
    ]


async def test_brief_keeps_a_source_whose_freshness_is_not_reported(call):
    mixed = lambda: FixtureTransport(provenance="mixed-pool")  # noqa: E731
    full, brief = await both(call, "get_matchup", {**GAME, "player": "Cade Cunningham"}, mixed)

    assert "player pool retrieved 2 hours ago (freshness not reported)" in lines_of(full)[-1]
    assert lines_of(brief)[-1] == (
        "Data as of 2026-09-22 at the oldest; player pool retrieved 2 hours ago (freshness not reported)."
    )


async def test_brief_names_a_stale_source_and_an_unavailable_one_on_the_board(call):
    full, brief = await both(
        call, "get_board", {"date": "2026-10-29", "market": "PTS"}, board_api, BOARD_NOW.timestamp
    )

    assert lines_of(full)[-2:] == [
        "Stale: PrizePicks (retrieved 3 hours ago). Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
        "Unavailable: Kalshi.",
    ]
    assert lines_of(brief)[-1] == (
        "Data as of 2026-10-29 at the oldest; stale: PrizePicks (retrieved 3 hours ago); unavailable: Kalshi."
    )


async def test_brief_keeps_a_chosen_season_and_each_input_read_from_another_season(call):
    full, brief = await both(call, "query_game_logs", LOGS, lambda: season_serving(SELECTED, NEXT_SEASON))

    assert lines_of(full)[-2:] == [
        "Season 2026-27 was chosen; CourtAI's default season is still 2025-26.",
        "Data as of the 2026-09-24 game logs, the 2025-26 season's 2026-04-13 Diets, and the 2025-26 "
        "season's 2026-04-12 play-type defense.",
    ]
    assert lines_of(brief)[-1] == (
        "Season 2026-27 was chosen; CourtAI's default season is still 2025-26. Data as of 2026-04-12 at the "
        "oldest; the 2025-26 season's Diets and play-type defense; nothing stale or unavailable."
    )


async def test_brief_with_the_data_age_hidden_has_no_data_age_line(call):
    stale = lambda: FixtureTransport(provenance="stale")  # noqa: E731
    full, brief = await both(
        call, "get_matchup", {**GAME, "player": "Cade Cunningham"}, stale, hide_data_age=True
    )

    assert not [line for line in lines_of(full) if line.startswith(("Data as of", "Stale: "))]
    assert lines_of(brief) == [line for line in lines_of(full) if not line.startswith(OPENING)]


# --- answers that are not the answer -----------------------------------------------


STALE = lambda: FixtureTransport(provenance="stale")  # noqa: E731
REFUSALS = [
    (
        "invalid-date",
        "get_matchup",
        {"game": "DET @ CHA", "date": "04/10"},
        FixtureTransport,
        "date must be YYYY-MM-DD",
    ),
    (
        "no-game",
        "get_matchup",
        {"market": "PTS"},
        FixtureTransport,
        "Name the game (e.g. 'DET @ CHA'",
    ),
    (
        "player-not-in-matchup",
        "get_matchup",
        {**GAME, "player": "Nobody"},
        STALE,
        'No player named "Nobody" in the',
    ),
    (
        "game-not-on-slate",
        "get_matchup",
        {"game": "LAL @ NYK", "date": "2026-04-10"},
        STALE,
        '"LAL @ NYK" does not name',
    ),
    (
        "refused",
        "get_matchup",
        {**GAME, "player": "Cade Cunningham", "all_players_diets": True},
        FixtureTransport,
        "`all_players_diets` cannot be combined with `player`",
    ),
    (
        "needs-choice",
        "get_rotation",
        {"player": "Jalen Williams"},
        FixtureTransport,
        '"Jalen Williams" matches 2 ',
    ),
    (
        "no-player",
        "get_rotation",
        {"player": "Nobody"},
        FixtureTransport,
        "CourtAI has no player Nobody with rotation",
    ),
    (
        "no-team",
        "get_injuries",
        {"date": "2026-04-10", "team": "Gotham"},
        FixtureTransport,
        '"Gotham" names no single',
    ),
    (
        "unresolved",
        "get_on_off",
        {"team": "DEN", "off": ["Aaron Gordan"]},
        FixtureTransport,
        "Limit: Couldn't resolve Aaron Gordan",
    ),
    (
        "no-season",
        "get_season_stats",
        {"player": "Nikola Jokic", "season": "2019-20"},
        FixtureTransport,
        "Limit: No player season stats are stored for 2019-20.",
    ),
    (
        "unknown-market",
        "get_board",
        {"date": "2026-10-29", "market": "ZZZ"},
        board_api,
        "ZZZ is not a board market. Markets with lines on 2026-10-29: PTS, FG3A.",
    ),
]


@pytest.mark.parametrize(
    ("tool", "arguments", "transport", "opening"), [pytest.param(*case[1:], id=case[0]) for case in REFUSALS]
)
async def test_brief_leaves_an_error_refusal_or_needs_choice_unchanged(
    call, tool, arguments, transport, opening
):
    full, brief = await both(call, tool, arguments, transport)

    assert lines_of(full)[0].startswith(opening)
    assert (text_of(brief), brief.is_error, brief.structured_content) == (
        text_of(full),
        full.is_error,
        full.structured_content,
    )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_matchup", {"game": "BOS @ WAS", "date": "2026-04-10", "player": "Jay"}),
        ("query_game_logs", {"player": "Ball"}),
    ],
)
async def test_a_needs_choice_is_unchanged_by_brief(call, tool, arguments):
    stale = lambda: FixtureTransport(provenance="stale")  # noqa: E731
    full, brief = await both(call, tool, arguments, stale)

    assert "needs_choice" in full.structured_content
    assert text_of(brief) == text_of(full)


async def test_unchanged_reading_and_footer_when_brief_is_false(call):
    stale = lambda: FixtureTransport(provenance="stale")  # noqa: E731
    arguments = {**GAME, "player": "Cade Cunningham"}
    omitted = await call("get_matchup", arguments, via=stale())
    explicit = await call("get_matchup", {**arguments, "brief": False}, via=stale())

    assert text_of(explicit) == text_of(omitted)
    assert lines_of(omitted)[0].startswith("Reading: ")


async def test_a_report_card_call_with_brief_publishes_the_card_it_draws_without(call):
    plain, briefed = FixtureTransport(), FixtureTransport()
    arguments = publish_args(*REPORT_CALLS)
    with_brief = {
        **arguments,
        "calls": [{**c, "args": {**c["args"], "brief": True}} for c in arguments["calls"]],
    }
    await call("publish_report", arguments, via=plain)
    result = await call("publish_report", with_brief, via=briefed)

    assert not result.is_error, text_of(result)
    [expected], [posted] = plain.report_bodies(), briefed.report_bodies()
    assert [c["structured"] for c in posted["calls"]] == [c["structured"] for c in expected["calls"]]
    assert [c["args"].pop("brief") for c in posted["calls"]] == [True] * 5
