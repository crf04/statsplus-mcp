"""get_season_stats (crf04/statsplus#277, crf04/statsplus-mcp#133), against a fake `/players/season_stats`.

The fixture season has six players: Jokic (DEN, GP 79, PTS 2085), Brunson, two Williamses (Jalen on OKC, Grant on
CHA), Joe Ingles, who is not in `/players` (a player outside the current pool), and Mitchell Robinson, who never
attempted a three and has no AST% in his advanced row.
"""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, strip_opening
from parity import missing_from_text

pytestmark = pytest.mark.anyio

JOKIC = {"player": "Nikola Jokic", "season": "2023-24"}
JOKIC_TEXT = "\n".join(
    [
        "Nikola Jokić, 2023-24 Regular Season: team DEN, age 29; GP 79, W 55, L 24.",
        "Per game: PTS 26.4, REB 12.4, AST 9.0, STL 1.4, BLK 0.9, TOV 3.0, MIN 34.6, 3PM 1.1.",
        "Shooting: FG 58.3%, 3P 35.9%, FT 81.7%.",
        "Advanced: TS 65.0%, REB% 18.2%, AST% 39.1%, USG 28.8%.",
        "Totals: PTS 2085, REB 976, AST 708, STL 108, BLK 68, TOV 237, MIN 2737, 3PM 83, 3PA 231, FGM 822, "
        "FGA 1411, FTM 358, FTA 438.",
        "Limit: 2023-24 regular season only: season-level stats, with no game logs for the season.",
        "Limit: DEN is the last team NBA lists for him in 2023-24; if he was traded, the figures combine every "
        "team he played for that season.",
    ]
)


def text_of(result) -> str:
    return result.content[0].text


async def test_resolves_the_player_and_leads_with_per_game_averages(call, transport):
    result = await call("get_season_stats", JOKIC)
    assert not result.is_error
    assert strip_opening(text_of(result)) == JOKIC_TEXT
    assert transport.season_stats_params() == [{"season": "2023-24"}]


async def test_structured_content_carries_the_totals_and_states_every_value_in_the_text(call):
    result = await call("get_season_stats", JOKIC)
    data = result.structured_content
    assert data["totals"]["PTS"] == 2085
    assert data["per_game"]["PTS"] == 26.4
    assert data["shooting_pct"] == {"FG": 58.3, "3P": 35.9, "FT": 81.7}
    assert data["advanced"] == {"TS": 65.0, "REB%": 18.2, "AST%": 39.1, "USG": 28.8}
    assert (data["GP"], data["W"], data["L"], data["team"]) == (79, 55, 24, "DEN")
    assert missing_from_text(data, text_of(result)) == []
    assert "203999" not in text_of(result) + json.dumps(data)  # ids stay server-side


async def test_a_player_without_an_advanced_row_gets_no_advanced_line_and_a_limit(call):
    ingles = {"player": "Joe Ingles", "season": "2024-25"}
    result = await call("get_season_stats", ingles)
    assert not result.is_error
    assert strip_opening(text_of(result)) == "\n".join(
        [
            "Joe Ingles, 2024-25 Regular Season: team ORL, age 36; GP 66, W 40, L 26.",
            "Per game: PTS 3.5, REB 2.3, AST 3.5, STL 0.4, BLK 0.1, TOV 0.9, MIN 15.3, 3PM 0.7.",
            "Shooting: FG 45.1%, 3P 42.5%, FT 80.6%.",
            "Totals: PTS 233, REB 151, AST 229, STL 26, BLK 7, TOV 61, MIN 1011, 3PM 48, 3PA 113, FGM 78, "
            "FGA 173, FTM 29, FTA 36.",
            "Limit: 2024-25 regular season only: season-level stats, with no game logs for the season.",
            "Limit: ORL is the last team NBA lists for him in 2024-25; if he was traded, the figures combine "
            "every team he played for that season.",
            "Limit: NBA lists no advanced stats for Joe Ingles in 2024-25.",
        ]
    )
    assert result.structured_content["advanced"] is None
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_the_answer_opens_with_the_reading_line(call):
    text = text_of(await call("get_season_stats", JOKIC))
    assert text.splitlines()[0].startswith("Reading: say the season, then lead with his per-game points")


async def test_a_player_outside_the_current_pool_resolves_from_the_season_rows(call):
    ingles = {"player": "Joe Ingles", "season": "2024-25"}
    result = await call("get_season_stats", ingles)
    assert not result.is_error
    assert strip_opening(text_of(result)).splitlines()[0] == (
        "Joe Ingles, 2024-25 Regular Season: team ORL, age 36; GP 66, W 40, L 26."
    )


async def test_a_name_without_accents_or_the_full_name_still_resolves(call):
    result = await call("get_season_stats", {"player": "brunson", "season": "2023-24"})
    assert strip_opening(text_of(result)).splitlines()[0].startswith("Jalen Brunson, 2023-24 Regular Season")


async def test_an_ambiguous_name_asks_the_user_to_choose(call):
    result = await call("get_season_stats", {"player": "Williams", "season": "2023-24"})
    assert not result.is_error
    assert strip_opening(text_of(result)) == (
        '"Williams" matches 2 players. Ask the user which one they mean:\n'
        "- Grant Williams (CHA)\n"
        "- Jalen Williams (OKC)"
    )
    assert result.structured_content == {
        "needs_choice": [
            {"name": "Grant Williams", "team": "CHA"},
            {"name": "Jalen Williams", "team": "OKC"},
        ],
        "reason": "ambiguous",
    }


async def test_a_team_suffix_picks_between_namesakes(call):
    result = await call("get_season_stats", {"player": "Williams (OKC)", "season": "2023-24"})
    assert strip_opening(text_of(result)).splitlines()[0].startswith("Jalen Williams, 2023-24 Regular Season")


async def test_a_player_with_no_attempts_has_no_percentage(call):
    result = await call("get_season_stats", {"player": "Mitchell Robinson", "season": "2023-24"})
    assert "Shooting: FG 69.5%, 3P n/a, FT 38.3%." in text_of(result)
    assert result.structured_content["shooting_pct"] == {"FG": 69.5, "3P": None, "FT": 38.3}
    assert "Advanced: TS 58.4%, REB% 19.6%, AST% n/a, USG 11.9%." in text_of(result)
    assert result.structured_content["advanced"] == {"TS": 58.4, "REB%": 19.6, "AST%": None, "USG": 11.9}


async def test_an_unknown_player_is_said_with_close_names(call):
    result = await call("get_season_stats", {"player": "Nikola Jokik", "season": "2023-24"})
    assert not result.is_error
    assert strip_opening(text_of(result)) == (
        "Limit: Couldn't resolve Nikola Jokik to a player with 2023-24 regular-season stats.\n"
        "Players with close names in 2023-24: Nikola Jokić."
    )


async def test_season_not_loaded_names_the_loaded_seasons_and_points_to_game_logs(call):
    result = await call("get_season_stats", {"player": "Nikola Jokic", "season": "2025-26"})
    assert not result.is_error
    assert strip_opening(text_of(result)) == (
        "Limit: No player season stats are stored for 2025-26. Loaded seasons: 2023-24, 2024-25. "
        "The current season's averages come from query_game_logs."
    )
    assert result.structured_content == {
        "season": "2025-26",
        "loaded_seasons": ["2023-24", "2024-25"],
        "limits": [
            "No player season stats are stored for 2025-26. Loaded seasons: 2023-24, 2024-25. "
            "The current season's averages come from query_game_logs."
        ],
    }


async def test_season_not_loaded_in_the_standard_error_shape_reads_the_same(call):
    standard = FixtureTransport(
        {
            "/players/season_stats": lambda r: httpx.Response(
                404,
                json={
                    "error": {
                        "code": "season_not_loaded",
                        "message": "No rows.",
                        "details": {"loaded_seasons": ["2024-25"]},
                    }
                },
            )
        }
    )
    result = await call("get_season_stats", {"player": "Nikola Jokic", "season": "2022-23"}, via=standard)
    assert strip_opening(text_of(result)) == (
        "Limit: No player season stats are stored for 2022-23. Loaded seasons: 2024-25. "
        "The current season's averages come from query_game_logs."
    )


async def test_nothing_loaded_says_so(call):
    empty = FixtureTransport(
        {
            "/players/season_stats": lambda r: httpx.Response(
                404, json={"error": "season_not_loaded", "loaded_seasons": []}
            )
        }
    )
    result = await call("get_season_stats", JOKIC, via=empty)
    assert strip_opening(text_of(result)).startswith(
        "Limit: No player season stats are stored for 2023-24. No seasons are loaded."
    )


async def test_a_malformed_season_is_refused_before_any_call(call, transport):
    result = await call("get_season_stats", {"player": "Nikola Jokic", "season": "2023"})
    assert result.is_error
    assert text_of(result) == "season must be 'YYYY-YY', e.g. '2023-24', got '2023'."
    assert transport.requests == []


async def test_another_backend_error_is_a_tool_error(call):
    failing = FixtureTransport(
        {
            "/players/season_stats": lambda r: httpx.Response(
                400, json={"error": {"code": "invalid_input", "message": "The season is invalid."}}
            )
        }
    )
    result = await call("get_season_stats", JOKIC, via=failing)
    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (400 invalid_input): The season is invalid."


async def test_a_season_is_fetched_once_for_every_player_asked_about_it(call, transport, server_for):
    from mcp import Client

    async with Client(server_for(transport)) as client:
        for player in ("Nikola Jokic", "Jalen Brunson", "Joe Ingles"):
            await client.call_tool("get_season_stats", {"player": player, "season": "2023-24"})
        await client.call_tool("get_season_stats", {"player": "Nikola Jokic", "season": "2024-25"})
    assert transport.season_stats_params() == [{"season": "2023-24"}, {"season": "2024-25"}]


async def test_a_held_season_is_fetched_again_after_an_hour(transport, server_for):
    from mcp import Client

    now = [1_000_000.0]
    async with Client(server_for(transport, clock=lambda: now[0])) as client:
        await client.call_tool("get_season_stats", JOKIC)
        now[0] += 3599
        await client.call_tool("get_season_stats", JOKIC)
        now[0] += 2
        await client.call_tool("get_season_stats", JOKIC)
    assert transport.season_stats_params() == [{"season": "2023-24"}, {"season": "2023-24"}]


async def test_a_season_not_loaded_is_asked_again_next_time(call, transport, server_for):
    from mcp import Client

    async with Client(server_for(transport)) as client:
        for _ in range(2):
            await client.call_tool("get_season_stats", {"player": "Nikola Jokic", "season": "2025-26"})
    assert transport.season_stats_params() == [{"season": "2025-26"}, {"season": "2025-26"}]


async def test_the_server_routes_a_past_season_question_here_and_this_one_to_game_logs(server_for, transport):
    from mcp import Client

    async with Client(server_for(transport)) as client:
        told = client.instructions
        tools = {t.name: t.description for t in (await client.list_tools()).tools}
    assert (
        'For how a player did over a whole past season ("how did X do in 2023-24", 2024-25, the last two '
        "seasons), call get_season_stats once per season; the current season's averages stay with "
        "query_game_logs." in told
    )
    description = tools["get_season_stats"]
    assert "2023-24 and 2024-25" in description
    assert "TS%, rebound %, assist % and usage" in description
    assert (
        "The current season's averages and any game-by-game question come from query_game_logs" in description
    )
