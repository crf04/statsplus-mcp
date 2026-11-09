"""get_defense_ranks (crf04/statsplus#473): every team's rank, % vs league and value for each row of one
Defense Sheet Base, in one call, worded and chained as get_matchup words and chains the same row."""

from __future__ import annotations

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS
from statsplus_mcp.server import instructions

pytestmark = pytest.mark.anyio

SHOT_ZONES = {"base": "Shot zones"}
RA_FGM = "sheet:shot_zones:Restricted Area:FGM"
TEAMS = load("defense-ranks-shot-zones.json")["rows"][0]["teams"]


def text_of(result) -> str:
    return result.content[0].text


def ranks_params(transport: FixtureTransport) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == "/api/teams/defense-ranks"]


def row_of(result, reference: str) -> dict:
    return next(r for r in result.structured_content["rows"] if r["reference"] == reference)


@pytest.mark.parametrize("sheet_filters", [False, True])
@pytest.mark.parametrize(
    "arguments",
    [SHOT_ZONES, {**SHOT_ZONES, "metric": "FGM"}, {"base": "Play types"}],
)
async def test_every_structured_value_appears_in_the_text(call, arguments, sheet_filters):
    result = await call("get_defense_ranks", arguments, sheet_filters=sheet_filters)
    assert not result.is_error, text_of(result)
    assert missing_from_text(result.structured_content, text_of(result)) == []


async def test_one_call_ranks_every_row_of_the_base_for_every_team(call, transport):
    result = await call("get_defense_ranks", SHOT_ZONES)
    data = result.structured_content
    assert ranks_params(transport) == [{"base": "shot_zones"}]
    assert (data["base"], data["season"], data["window"], data["as_of"]) == (
        "Shot zones",
        "2025-26",
        "Season",
        "2026-04-09",
    )
    assert [r["reference"].removeprefix("sheet:shot_zones:") for r in data["rows"]] == [
        f"{zone}:{stat}"
        for zone in ("Restricted Area", "In The Paint (Non-RA)", "Mid-Range", "Corner 3", "Above the Break 3")
        for stat in ("FGM", "FGA", "FG_PCT")
    ]
    first = data["rows"][0]
    assert {k: v for k, v in first.items() if k != "teams"} == {
        "slice": "Restricted area",
        "metric": "Restricted area field goals made allowed per 48",
        "unit": "per 48",
        "league_average": 2.5,
        "filter": "Shot type: Less Than 10 ft",
        "filter_match": "nearest",
        "nearest_reason": "Less Than 10 ft filter ranks 2PT makes allowed per 48; the Matchup ranked Restricted "
        "area field goals made allowed per 48",
        "reference": RA_FGM,
    }
    assert first["teams"][:2] == [
        {"team": "ATL", "rank": 30, "value": 3.2, "vs_league": "+28%"},
        {"team": "BOS", "rank": 29, "value": 3.2, "vs_league": "+28%"},
    ]
    assert [t["rank"] for t in first["teams"]] == list(range(30, 0, -1))
    text = strip_opening(text_of(result))
    assert text.splitlines()[:2] == [
        "Shot zones defense ranks, every team: 2025-26 season, Season window.",
        "Defense data as of 2026-04-09.",
    ]
    assert (
        "Ranks: 1-30, 30 = allows the most of the metric (1 = allows the fewest). Rows in the Base's order; "
        "teams in each row most allowed first."
    ) in text
    assert (
        "  Rank, value, vs league: ATL rank 30 3.2 +28%, BOS rank 29 3.2 +28%, BKN rank 28 3.1 +24%," in text
    )


async def test_a_percentage_row_keeps_the_backend_label_and_unit(call):
    result = await call("get_defense_ranks", {**SHOT_ZONES, "metric": "FG_PCT"})
    row = row_of(result, "sheet:shot_zones:Restricted Area:FG_PCT")
    assert (row["metric"], row["unit"], row["league_average"]) == (
        "Restricted Area FG% allowed",
        "percentage",
        0.452,
    )
    assert row["nearest_reason"] == (
        "Less Than 10 ft filter ranks 2PT makes allowed per 48; the Matchup ranked Restricted Area FG% allowed"
    )


async def test_a_team_with_no_rate_is_left_out_of_the_row_never_zero(call):
    result = await call("get_defense_ranks", {**SHOT_ZONES, "metric": "sheet:shot_zones:Mid-Range:FGM"})
    (row,) = result.structured_content["rows"]
    assert "MIA" not in {t["team"] for t in row["teams"]}
    assert (len(row["teams"]), row["no_rate_teams"]) == (29, 1)
    assert "1 team with no rate for this row left out (not zero)" in text_of(result)
    assert "MIA" not in text_of(result)


async def test_metric_is_sent_to_the_backend_and_narrows_the_answer(call, transport):
    one = await call("get_defense_ranks", {**SHOT_ZONES, "metric": RA_FGM})
    assert ranks_params(transport) == [{"base": "shot_zones", "metric": RA_FGM}]
    assert [r["reference"] for r in one.structured_content["rows"]] == [RA_FGM]
    per_slice = await call("get_defense_ranks", {**SHOT_ZONES, "metric": "FGM"})
    assert [r["slice"] for r in per_slice.structured_content["rows"]] == [
        "Restricted area",
        "Paint (non-RA)",
        "Mid-range",
        "Corner 3",
        "Above-break 3",
    ]


async def test_an_unknown_metric_is_the_backends_refusal(call):
    result = await call("get_defense_ranks", {**SHOT_ZONES, "metric": "XYZ"})
    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (400 invalid_input): Unknown metric."


async def test_an_unpublished_league_says_so_and_ranks_no_team(call):
    result = await call("get_defense_ranks", {"base": "Play types"})
    assert not result.is_error
    data = result.structured_content
    assert (data["status"], data["reason"], "rows" in data) == ("unavailable", "unpublished", False)
    assert strip_opening(text_of(result)).splitlines()[2] == (
        "Unavailable (status unavailable): unpublished. The league is ranked only once every team is "
        "published, so no team's rank is shown."
    )


def _play_types_league() -> dict:
    """Eleven play types with five 30-team rows each: more than one answer can hold."""

    play_types = load("defense-ranks-shot-zones.json") | {"base": "play_types"}
    keys = ("Transition", "Isolation", "PRBallHandler", "PRRollMan", "Postup", "Spotup")
    keys += ("Handoff", "Cut", "OffScreen", "OffRebound", "Misc")
    stats = (
        ("POSS", "per48"),
        ("PTS", "per48"),
        ("PPP", "per_possession"),
        ("TOV", "per48"),
        ("FTT", "per48"),
    )
    teams = [
        {"tricode": t["tricode"], "value": 12.345678, "rank": t["rank"], "vs_league": 0.123} for t in TEAMS
    ]
    rows = [
        {
            "row": f"sheet:play_types:{key}:{stat}",
            "slice": key,
            "metric": stat,
            "label": f"{key} {stat} allowed",
            "unit": unit,
            "league_average": 1.234567,
            "teams": teams,
        }
        for key in keys
        for stat, unit in stats
    ]
    # Small enough to fit after the cut: it is still left out, so the answer never skips a row.
    rows[-1] = {**rows[-1], "teams": teams[:1]}
    play_types["rows"] = rows
    return play_types


async def test_an_over_budget_base_renders_whole_rows_and_names_the_rest(call):
    league = _play_types_league()
    via = FixtureTransport({"/teams/defense-ranks": lambda request: httpx.Response(200, json=league)})
    result = await call("get_defense_ranks", {"base": "Play types"}, via=via)
    data, text = result.structured_content, text_of(result)
    shown, left_out = data["rows"], data["rows_left_out"]
    assert len(text) + len(str(data)) < MAX_RESULT_CHARS
    assert shown and left_out
    assert [r["reference"] for r in shown] + left_out == [r["row"] for r in league["rows"]]
    assert all(len(r["teams"]) == 30 for r in shown)
    assert (
        f"Left out to fit the size cap ({len(left_out)} rows): {', '.join(left_out)}. Read each with `metric` "
        "set to its reference."
    ) in text
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_a_row_chains_and_ranks_as_get_matchup_reads_it(call, sheet_filters):
    """DET's Restricted area slice in get_matchup's team view reads its FGA row: the same filter, rank and
    % vs league as DET's cell in that row here."""

    matchup = await call(
        "get_matchup", {"game": "DET @ CHA", "date": "2026-04-10"}, sheet_filters=sheet_filters
    )
    sheet = next(t for t in matchup.structured_content["teams"] if t["opponent"] == "DET")["opponent_sheet"]
    zones = next(b["slices"] for b in sheet if b["base"] == "Shot zones")
    slice_ = next(s for s in zones if s["slice"] == "Restricted area")

    ranks = await call("get_defense_ranks", SHOT_ZONES, sheet_filters=sheet_filters)
    row = row_of(ranks, "sheet:shot_zones:Restricted Area:FGA")
    chain_keys = ("row", "filter", "filter_match", "nearest_reason")
    assert {k: row[k] for k in chain_keys if k in row} == {k: slice_[k] for k in chain_keys if k in slice_}
    assert row["metric"] == slice_["metric"] == "Restricted area field goal attempts allowed per 48"
    det = next(t for t in row["teams"] if t["team"] == "DET")
    assert (det["rank"], det["vs_league"]) == (slice_["opponent_rank"], slice_["vs_league"]) == (4, "-15%")


async def test_a_named_season_is_sent_and_stated(call, transport):
    result = await call("get_defense_ranks", {**SHOT_ZONES, "season": "2025-26"})
    assert ranks_params(transport) == [{"base": "shot_zones", "season": "2025-26"}]
    assert "2025-26 season" in text_of(result)


async def test_league_wide_defense_questions_route_here(server_for, transport):
    for sheet_filters in (False, True):
        assert (
            "For league-wide defense (who allows the most or the fewest of a stat, which teams are top 10 in a "
            "Defense Sheet row, ranking every team's defense in a category), call get_defense_ranks once with "
            "that Base, and `metric` for one row, never get_matchup once per team."
        ) in instructions(sheet_filters)
    tool = next(t for t in await server_for(transport).list_tools() if t.name == "get_defense_ranks")
    assert "who allows the most corner 3s" in tool.description
    assert "Never call get_matchup once per team" in tool.description
    assert tool.input_schema["required"] == ["base"]
    assert tool.input_schema["properties"]["base"]["enum"] == [
        "Shot types",
        "Shot zones",
        "Play types",
        "Assist locations",
        "Traditional",
        "Rebound types",
    ]
