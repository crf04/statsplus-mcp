"""get_defense_ranks (crf04/statsplus#473): every team's rank, % vs league and value for each row of one
Defense Sheet Base, in one call, worded and chained as get_matchup words and chains the same row."""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load, strip_opening
from parity import missing_from_text
from statsplus_mcp.results import MAX_RESULT_CHARS
from statsplus_mcp.server import instructions

pytestmark = pytest.mark.anyio

SHOT_ZONES = {"base": "Shot zones"}
RA_FGM = "sheet:shot_zones:Restricted Area:FGM"


def text_of(result) -> str:
    return result.content[0].text


def ranks_params(transport: FixtureTransport) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == "/api/teams/defense-ranks"]


def row_of(result, reference: str) -> dict:
    return next(r for r in result.structured_content["rows"] if r["reference"] == reference)


@pytest.mark.parametrize("sheet_filters", [False, True])
@pytest.mark.parametrize(
    "arguments",
    [
        SHOT_ZONES,
        {**SHOT_ZONES, "metric": "FGM"},
        {"base": "Play types"},
        {"base": "Traditional"},
        {"base": "Assist locations"},
        {"base": "Rebound types"},
        {"base": "Shot types"},
    ],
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
        for stat in ("FGM", "FGA")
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


# The assistants' bare stats that production refused (crf04/statsplus-mcp#313): each is the one row key it names.
@pytest.mark.parametrize(
    ("base", "metric", "row_key"),
    [
        ("Traditional", "FTA", "OPP_FTA"),
        ("Traditional", "fg3m", "OPP_FG3M"),
        ("Traditional", "PTS", "OPP_PTS"),
        ("Shot zones", "fgm", "FGM"),
    ],
)
async def test_a_bare_stat_is_read_as_the_row_key_it_names(call, transport, base, metric, row_key):
    key = {"Traditional": "traditional", "Shot zones": "shot_zones"}[base]
    result = await call("get_defense_ranks", {"base": base, "metric": metric})

    assert not result.is_error
    assert ranks_params(transport) == [{"base": key, "metric": metric}, {"base": key}]
    data = result.structured_content
    assert data["metric"] == {"asked": metric, "read_as": row_key}
    expected = {
        "OPP_FTA": ["sheet:traditional:OPP_FTA"],
        "OPP_FG3M": ["sheet:traditional:OPP_FG3M"],
        "OPP_PTS": ["sheet:traditional:OPP_PTS"],
        # Every slice's row of the stat, in the Base's order.
        "FGM": [
            "sheet:shot_zones:Restricted Area:FGM",
            "sheet:shot_zones:In The Paint (Non-RA):FGM",
            "sheet:shot_zones:Mid-Range:FGM",
            "sheet:shot_zones:Corner 3:FGM",
            "sheet:shot_zones:Above the Break 3:FGM",
        ],
    }[row_key]
    assert [r["reference"] for r in data["rows"]] == expected
    assert f"Metric '{metric}' is read as the {base} row key {row_key}." in text_of(result).splitlines()
    assert missing_from_text(data, text_of(result)) == []


async def test_traditional_fta_answers_the_opp_fta_row_exactly_as_asking_for_it(call):
    bare = await call("get_defense_ranks", {"base": "Traditional", "metric": "FTA"})
    exact = await call("get_defense_ranks", {"base": "Traditional", "metric": "OPP_FTA"})

    assert [r["reference"] for r in bare.structured_content["rows"]] == ["sheet:traditional:OPP_FTA"]
    assert bare.structured_content["rows"] == exact.structured_content["rows"]


@pytest.mark.parametrize(
    ("base", "metric", "text"),
    [
        (
            "Play types",
            "PPP",
            "Play types has no Defense Sheet row for metric 'PPP' (2025-26 season). Its metrics: FTT, POSS, PTS, "
            "TOV. Call again with one of them (each slice's row of it), a row reference such as "
            "sheet:play_types:Cut:FTT, or no `metric` for every row.",
        ),
        (
            "Shot zones",
            "FG_PCT",  # on the team-stats panel, not the Defense Sheet
            "Shot zones has no Defense Sheet row for metric 'FG_PCT' (2025-26 season). Its metrics: FGM, FGA. "
            "Call again with one of them (each slice's row of it), a row reference such as "
            "sheet:shot_zones:Restricted Area:FGM, or no `metric` for every row.",
        ),
    ],
)
async def test_a_metric_the_base_has_no_row_for_lists_its_metrics(call, base, metric, text):
    result = await call("get_defense_ranks", {"base": base, "metric": metric})

    assert not result.is_error
    assert strip_opening(text_of(result)).splitlines()[0] == text
    metrics = text.split("Its metrics: ")[1].split(". Call")[0].split(", ")
    assert result.structured_content["metrics"] == metrics
    assert result.structured_content["metric_not_found"] == metric
    assert missing_from_text(result.structured_content, text_of(result)) == []


def _inventory(*metrics: str) -> FixtureTransport:
    """A backend whose Traditional Base publishes rows for exactly `metrics`, refusing any other metric."""

    template = load("defense-ranks-traditional.json")["rows"][0]
    rows = [{**template, "metric": m, "label": m, "row": f"sheet:traditional:{m}"} for m in metrics]

    def ranks(request):
        metric = request.url.params.get("metric")
        if metric is None:
            return httpx.Response(200, json={**load("defense-ranks-traditional.json"), "rows": rows})
        kept = [r for r in rows if metric in (r["row"], r["metric"])]
        if kept:
            return httpx.Response(200, json={**load("defense-ranks-traditional.json"), "rows": kept})
        error = {"code": "invalid_input", "message": "Unsupported.", "details": {"parameters": ["metric"]}}
        return httpx.Response(400, json={"error": error})

    return FixtureTransport({"/teams/defense-ranks": ranks})


@pytest.mark.parametrize(
    ("metrics", "asked", "listed"),
    [
        # Whatever the Base publishes is what is offered.
        (("OPP_PACE", "OPP_EFG"), "PTS", "OPP_PACE, OPP_EFG"),
        # Two keys a bare stat could name: neither is guessed.
        (("FTA", "OPP_FTA"), "fta", "FTA, OPP_FTA"),
    ],
)
async def test_the_metrics_offered_are_the_bases_published_rows(call, metrics, asked, listed):
    result = await call(
        "get_defense_ranks", {"base": "Traditional", "metric": asked}, via=_inventory(*metrics)
    )

    assert not result.is_error
    assert result.structured_content["metrics"] == list(metrics)
    assert strip_opening(text_of(result)).splitlines()[0] == (
        f"Traditional has no Defense Sheet row for metric '{asked}' (2025-26 season). Its metrics: {listed}. "
        "Call again with one of them (each slice's row of it), a row reference such as "
        f"sheet:traditional:{metrics[0]}, or no `metric` for every row."
    )


async def test_another_backend_refusal_is_still_a_tool_error(call):
    refusal = {
        "error": {"code": "invalid_input", "message": "Bad season.", "details": {"parameters": ["season"]}}
    }
    transport = FixtureTransport({"/teams/defense-ranks": lambda r: httpx.Response(400, json=refusal)})
    result = await call("get_defense_ranks", {**SHOT_ZONES, "metric": "FGM"}, via=transport)

    assert result.is_error
    assert text_of(result) == "CourtAI returned an error (400 invalid_input): Bad season."
    assert ranks_params(transport) == [{"base": "shot_zones", "metric": "FGM"}]


async def test_an_unpublished_league_says_so_and_ranks_no_team(call):
    result = await call("get_defense_ranks", {"base": "Shot types"})
    assert not result.is_error
    data = result.structured_content
    assert (data["status"], data["reason"], "rows" in data) == ("unavailable", "unpublished", False)
    assert strip_opening(text_of(result)).splitlines()[2] == (
        "Unavailable (status unavailable): unpublished. The league is ranked only once every team is "
        "published, so no team's rank is shown."
    )


@pytest.mark.parametrize(
    ("sheet_filters", "left_out"),
    [
        (
            False,
            [
                "sheet:play_types:Transition:POSS",
                "sheet:play_types:Transition:PTS",
                "sheet:play_types:Transition:TOV",
            ],
        ),
        (True, ["sheet:play_types:Transition:TOV"]),
    ],
)
async def test_the_whole_play_types_base_names_the_rows_past_the_budget(call, sheet_filters, left_out):
    """The backend's Play types response (11 play types x 4 rows x 30 teams) is over one answer's budget."""

    result = await call("get_defense_ranks", {"base": "Play types"}, sheet_filters=sheet_filters)
    data, text = result.structured_content, text_of(result)
    assert len(text) + len(json.dumps(data)) < MAX_RESULT_CHARS
    assert data["rows_left_out"] == left_out
    assert len(data["rows"]) == 44 - len(left_out)
    assert (
        f"Left out to fit the size cap ({len(left_out)} rows): {', '.join(left_out)}. Read each with `metric` "
        "set to its reference."
    ) in text


async def test_an_over_budget_base_renders_whole_rows_and_names_the_rest(call):
    league = load("defense-ranks-play-types.json")
    # Small enough to fit after the cut: it is still left out, so the answer never skips a row.
    league["rows"][-1]["teams"] = league["rows"][-1]["teams"][:1]
    via = FixtureTransport({"/teams/defense-ranks": lambda request: httpx.Response(200, json=league)})
    result = await call("get_defense_ranks", {"base": "Play types"}, via=via)
    data, text = result.structured_content, text_of(result)
    shown, left_out = data["rows"], data["rows_left_out"]
    assert len(text) + len(json.dumps(data)) < MAX_RESULT_CHARS
    assert shown and left_out[-1] == "sheet:play_types:Transition:TOV"
    assert [r["reference"] for r in shown] + left_out == [r["row"] for r in league["rows"]]
    assert all(len(r["teams"]) == 30 for r in shown)
    assert missing_from_text(data, text) == []


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_traditional_rows_have_no_slice_and_include_turnovers_steals_and_blocks(call, sheet_filters):
    result = await call("get_defense_ranks", {"base": "Traditional"}, sheet_filters=sheet_filters)
    rows = result.structured_content["rows"]
    assert [r["reference"].removeprefix("sheet:traditional:") for r in rows] == [
        "OPP_AST",
        "OPP_BLK",
        "OPP_FG3A",
        "OPP_FG3M",
        "OPP_FGA",
        "OPP_FGM",
        "OPP_FTA",
        "OPP_FTM",
        "OPP_PTS",
        "OPP_REB",
        "OPP_STL",
        "OPP_TOV",
    ]
    assert {r["slice"] for r in rows} == {None}
    turnovers = row_of(result, "sheet:traditional:OPP_TOV")
    assert (turnovers["metric"], turnovers["filter_match"]) == ("turnovers forced per 48", "exact")
    assert turnovers["teams"][0] == {"team": "CHA", "rank": 30, "value": 31.0, "vs_league": "+88%"}
    chain = "row sheet:traditional:OPP_TOV" if sheet_filters else "Traditional: Turnovers forced"
    assert (
        f"- turnovers forced per 48; unit per 48; league average 16.5; exact filter: {chain} (ranks the same "
        "Season metric); reference sheet:traditional:OPP_TOV."
    ) in text_of(result).splitlines()


async def test_assist_location_rows_chain_to_their_assist_location_filter(call):
    result = await call("get_defense_ranks", {"base": "Assist locations"})
    rows = result.structured_content["rows"]
    assert [(r["slice"], r["metric"], r["filter"], r["filter_match"]) for r in rows] == [
        (None, "arc 3 assists allowed per 48", "Assist location: Arc 3", "exact"),
        (None, "assists (assist locations) allowed per 48", "Traditional: Assists allowed", "nearest"),
        (None, "rim assists allowed per 48", "Assist location: Rim", "exact"),
        (None, "corner 3 assists allowed per 48", "Assist location: Corner 3", "exact"),
        (None, "long mid-range assists allowed per 48", "Assist location: Long mid-range", "exact"),
        (None, "short mid-range assists allowed per 48", "Assist location: Short mid-range", "exact"),
    ]
    assert rows[0]["teams"][:2] == [
        {"team": "BKN", "rank": 30, "value": 30.0, "vs_league": "+94%"},
        {"team": "CHA", "rank": 29, "value": 29.0, "vs_league": "+87%"},
    ]


@pytest.mark.parametrize("sheet_filters", [False, True])
async def test_rebound_type_rows_chain_to_rebounds_allowed_never_a_rebound_types_row(
    call, transport, sheet_filters
):
    """query_game_logs takes no `sheet:rebound_types:*` row (crf04/statsplus#234), even with Sheet filters on."""

    result = await call("get_defense_ranks", {"base": "Rebound types"}, sheet_filters=sheet_filters)
    rows = result.structured_content["rows"]
    assert len(rows) == 6
    for row in rows:
        assert "row" not in row
        assert (row["slice"], row["filter"], row["filter_match"]) == (
            None,
            "Traditional: Rebounds allowed",
            "nearest",
        )
        assert row["nearest_reason"] == (
            f"Rebounds allowed filter ranks rebounds allowed per 48; the Matchup ranked {row['metric']}"
        )

    logs = await call(
        "query_game_logs",
        {
            "player": "Cade Cunningham",
            "market": "REB",
            "vs": [{"filter": rows[0]["filter"], "ranks": [21, 30]}],
        },
        sheet_filters=sheet_filters,
    )
    assert not logs.is_error, text_of(logs)
    (request,) = [r for r in transport.requests if r.url.path == "/api/games/game_logs"]
    params = request.url.params.multi_items()
    assert [(k, v) for k, v in params if k in ("teams_against[]", "rank_filter[]")] == [
        ("teams_against[]", "OPP_REB"),
        ("rank_filter[]", "1,10"),
    ]
    assert not any(v.startswith("sheet:rebound_types:") for _, v in params)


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
