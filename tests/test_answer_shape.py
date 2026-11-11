"""The answer shape (crf04/statsplus#143, decisions 3-13): server instructions, a `Reading:` first line on
Slate, Matchup and game-log results, and the card line for clients that render the card."""

from __future__ import annotations

import pytest
from mcp import Client

from conftest import APPS
from fixture_api import MIXED_CLOSING_LINES, NOW, game_logs_with_closing
from statsplus_mcp.ops.cache import SharedCache
from statsplus_mcp.tools import injuries

pytestmark = pytest.mark.anyio

ANSWER_SHAPE = (
    "How to answer: answer only the market asked; with none named, answer points (PTS), then one line "
    "listing any other market whose Season score is beyond ±5% vs league and is not low confidence. For one "
    "player's Matchup, open "
    "with the score and its label, then one bullet per Base the market has (for points: Shot types, Shot "
    "zones and Play types, whose equal average is the points score); a market scored only by Traditional is "
    "one line: score, opponent rank, % vs league. In each bullet name the drivers the tool lists for that "
    "Base (one or two slices, the largest contributions), each with his share, the opponent's rank, % vs "
    "league and its contribution where the tool gives them, and when the tool says a driver is pulling "
    "against the score, say so in its words; tag a driver as his signature, with its SD, only when his usage "
    "is at least +1 SD above league. A Base the tool lists no driver for is one line: its score (for "
    "Traditional, with the opponent's rank and % vs league). Add a Minutes line "
    "only when his season minutes average is already in the conversation and his last-10 average differs "
    "from it by more than 4. Always add a one-line Last 15: its score when given (Play types has no Last "
    "15), otherwise that it is unavailable. For a Slate, say which games or teams dominate and name 3-4 "
    "players with the one driving slice behind each, without usage SD or usage-outlier language; take them from its "
    "bottom 10 (least favourable) only when the user asks about unfavourable matchups, and from its top 10 "
    "otherwise; never re-list the "
    "Slate, and mention players left out for low-confidence scores only when asked or when a player the user named "
    "was left out. A Slate looks ahead: its next step is one named player's full Matchup against that "
    "opponent (get_matchup), never how he played that night. For game logs, the line is the standard "
    "every game is measured against: lead with the games over it (overall, last 5 and last 10), naming the "
    "line and its source, then give the filtered vs season average and the per-36 change, and call fewer "
    "than 8 games thin. "
    "Follow-ups are short prose that build on results already in the conversation without repeating them; "
    "call a tool again when the player, date or market changes. End with one offered next step. "
    "Keep a Matchup or Slate answer under 150 words and a follow-up under 120. Add no sections beyond these: "
    "no strategy, scheme or coaching explanations, no 'what it means' or 'why this might happen', and no "
    "'lean', 'smash' or 'spot' wording. Put limits in one short closing line, never a caveats section. Answer "
    "only what was asked; run an extra comparison only after offering it and the user accepting. When a result "
    "says the user sees its card, that overrides these shapes: give the takeaway in 1-3 sentences and one next "
    "step, with no tables, bullets or lists of the card's numbers."
)
READING_PLAYER = (
    "Reading: answer the asked market (points when none is named): its score, one bullet per Base naming the "
    "drivers listed for it, each with the share, opponent rank, % vs league and contribution the tool gives, "
    "and its words when one is pulling against the score (a Base with no driver listed: one line, its score); "
    "the other markets and slices are reference. End by offering one next step. Under 150 words, no extra "
    "sections."
)
READING_TEAM = (
    "Reading: name each team's top one or two scores and the opponent's softest slice behind them; the rest "
    "is reference. End by offering one next step. Under 150 words, no extra sections."
)
READING_SLATE = (
    "Reading: say which games or teams dominate and name 3-4 players with the one driving slice behind each, from "
    "the bottom 10 only when the user asked about unfavourable matchups and from the top 10 otherwise; the "
    "per-player lists are reference. End by offering one named player's full Matchup against that opponent "
    "(get_matchup), never how he played that night. Under 150 words, no extra sections."
)
READING_LOGS = (
    "Reading: the line is the standard, so lead with the games over it: overall, last 5 and last 10, naming "
    "the line (his season average when none was named); then the filtered vs season average and the per-36 "
    "change; fewer than 8 games is thin. The game list is reference. End by offering one next step. Under "
    "150 words, no extra sections."
)
READING_LOGS_LINE = (
    "Reading: the user named a line, so lead with the games over it: overall, last 5 and last 10, naming the "
    "line; then the filtered vs season average; fewer than 8 games is thin. The game list is reference. End by "
    "offering one next step. Under 150 words, no extra sections."
)
READING_LOGS_CLOSING = (
    "Reading: no line was named, so lead with the games over each game's own closing line: overall, last 5 "
    "and last 10, naming the book and how many of the games had a closing line (the rest used his season "
    "average); then the filtered vs season average; fewer than 8 games is thin. The game list is reference. "
    "End by offering one next step. Under 150 words, no extra sections."
)
CARD_LINE = (
    "The user sees this answer's card with the full breakdown, so this overrides the Reading line: answer in "
    "1-3 sentences with the takeaway and one next step; no tables, bullets or lists of the card's numbers."
)

SLATE = ("get_slate", {"date": "2026-04-10"})
PLAYER = ("get_matchup", {"game": "DET @ CHA", "date": "2026-04-10", "player": "Cade Cunningham"})
TEAM = ("get_matchup", {"game": "DET @ CHA", "date": "2026-04-10"})
ALL_PLAYERS = ("get_matchup", {"game": "DET @ CHA", "date": "2026-04-10", "all_players": True})
ALL_DIETS = ("get_matchup", {"game": "DET @ CHA", "date": "2026-04-10", "all_players_diets": True})
LOGS = ("query_game_logs", {"player": "Cade Cunningham"})
LOGS_LINE = ("query_game_logs", {"player": "Cade Cunningham", "line": 27.5})


def _lines(result):
    return result.content[0].text.splitlines()


@pytest.mark.parametrize("hide_data_age", [False, True])
@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_the_server_instructions_carry_the_answer_shape(
    server_for, transport, sheet_filters, hide_data_age
):
    async with Client(server_for(transport, sheet_filters=sheet_filters, hide_data_age=hide_data_age)) as c:
        told = c.instructions
    assert ANSWER_SHAPE in told


@pytest.mark.parametrize(
    ("tool", "reading"),
    [
        (SLATE, READING_SLATE),
        (PLAYER, READING_PLAYER),
        (TEAM, READING_TEAM),
        (LOGS, READING_LOGS),
        (LOGS_LINE, READING_LOGS_LINE),
    ],
    ids=["slate", "matchup-player", "matchup-team", "game-logs", "game-logs-line"],
)
@pytest.mark.parametrize("apps", [False, True])
async def test_each_result_opens_with_its_reading_line(call, tool, reading, apps):
    result = await call(*tool, apps=apps)
    assert not result.is_error
    assert _lines(result)[0] == reading


@pytest.mark.parametrize("apps", [False, True])
async def test_game_logs_counted_against_closing_lines_open_with_their_own_reading(call, apps):
    closing = game_logs_with_closing(MIXED_CLOSING_LINES)
    result = await call("query_game_logs", {"player": "Cade Cunningham"}, via=closing, apps=apps)
    assert _lines(result)[0] == READING_LOGS_CLOSING
    # A named line still wins, with the reading for a named line.
    named = await call("query_game_logs", {"player": "Cade Cunningham", "line": 27.5}, via=closing, apps=apps)
    assert _lines(named)[0] == READING_LOGS_LINE


async def test_the_unscheduled_matchup_opens_with_the_reading_too(call):
    result = await call("get_matchup", {"player": "Cade Cunningham", "opponent": "Charlotte"})
    assert _lines(result)[0] == READING_PLAYER


@pytest.mark.parametrize("tool", [SLATE, PLAYER, LOGS], ids=["slate", "matchup-player", "game-logs"])
async def test_an_apps_client_gets_the_card_line_second_and_a_text_only_client_never(call, tool):
    with_card = await call(*tool, apps=True)
    text_only = await call(*tool, apps=False)
    assert _lines(with_card)[1] == CARD_LINE
    assert CARD_LINE not in text_only.content[0].text


async def test_an_apps_client_gets_the_injury_card_line_second_and_a_text_only_client_never(call):
    with_card = await call("get_injuries", {"date": "2026-10-22"}, apps=True)
    text_only = await call("get_injuries", {"date": "2026-10-22"}, apps=False)
    assert _lines(with_card)[0] == injuries.READING
    assert _lines(with_card)[1] == CARD_LINE
    assert _lines(text_only)[0] == injuries.READING
    assert CARD_LINE not in text_only.content[0].text


async def test_the_team_view_has_no_card_so_no_card_line(call):
    result = await call(*TEAM, apps=True)
    assert CARD_LINE not in result.content[0].text


async def test_the_card_line_is_added_per_call_not_baked_into_the_cache(server_for, transport):
    cache = SharedCache(clock=NOW.timestamp)
    server = server_for(transport, cache=cache)
    async with Client(server, extensions=[APPS]) as apps_client:
        first = await apps_client.call_tool(*PLAYER)
    async with Client(server) as text_client:
        second = await text_client.call_tool(*PLAYER)
    assert _lines(first)[1] == CARD_LINE
    assert CARD_LINE not in second.content[0].text
    assert _lines(second)[0] == READING_PLAYER


async def test_errors_and_needs_choice_carry_no_reading(call):
    ambiguous = await call("get_matchup", {"player": "Ball", "opponent": "Charlotte"})
    missing = await call("get_matchup", {"game": "NOPE @ NOPE", "date": "2026-04-10"})
    bad_date = await call("get_slate", {"date": "not-a-date"})
    assert ambiguous.structured_content["needs_choice"] == [{"name": "LaMelo Ball"}, {"name": "Lonzo Ball"}]
    for result in (ambiguous, missing, bad_date):
        assert "Reading:" not in result.content[0].text
        assert CARD_LINE not in result.content[0].text


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_nothing_the_model_reads_asks_for_his_largest_slices(
    server_for, transport, call, sheet_filters
):
    """crf04/statsplus#497, 2026-11-11: a Base bullet names the slices that moved the score, never the largest."""

    server = server_for(transport, sheet_filters=sheet_filters)
    async with Client(server) as c:
        texts = [c.instructions, (await c.read_resource("statsplus://vocabulary")).contents[0].text]
    texts += [t.description for t in await server.list_tools()]
    for name, arguments in (SLATE, PLAYER, TEAM, ALL_PLAYERS, ALL_DIETS, LOGS, LOGS_LINE):
        texts.append(_lines(await call(name, arguments, sheet_filters=sheet_filters))[0])
    assert len(texts) == 2 + len(await server.list_tools()) + 7
    for text in texts:
        assert text
        assert "largest slices by share" not in text
        assert "two largest" not in text
