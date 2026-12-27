"""The Targets tools read CourtAI's default season (crf04/statsplus#446).

With no `season`, `get_targets` resolves its fits and reads its Backtests in the newest season
`/games/seasons` offers up to the Slate date's, and `backtest_draft_target` backtests in the newest up to
today's, as the Targets page and the Target Lab do. A default the backend refuses is read again with no
season named, and the answer says so.
"""

from __future__ import annotations

import json

import httpx
import pytest

from fixture_api import FixtureTransport, load, target_backtests
from test_default_season import DEFAULT, IN_OCTOBER, offering

pytestmark = pytest.mark.anyio

CORNER_3 = {"base": "shot_zones", "slice_key": "Corner 3", "comparator": "at_or_above", "threshold": 0.4}
DRAFT = {"opponent": "OKC", "qualifiers": [CORNER_3]}
UNAVAILABLE_MESSAGE = (
    "The 2026-27 season is unavailable: no retained grouped_shot_types Publication can be read."
)


def text_of(result) -> str:
    return result.content[0].text


def params(transport: FixtureTransport, path: str) -> list[dict[str, str]]:
    return [dict(r.url.params) for r in transport.requests if r.url.path == f"/api{path}"]


def refused(code: str, status: int, details: dict) -> httpx.Response:
    message = (
        UNAVAILABLE_MESSAGE
        if code == "season_unavailable"
        else "2026-27 evidence can't score a 2025-26 game."
    )
    return httpx.Response(status, json={"error": {"code": code, "message": message, "details": details}})


def in_season(body: dict, season: str | None) -> dict:
    """A Backtest body as the backend answers it: a named season is `requested`, none is the default."""

    if season is None:
        return body
    return {**body, "season": season, "season_reason": "requested", "published_season": "2025-26"}


def targets_by_season() -> FixtureTransport:
    """Resolve and the Backtests answer a named season with that season's echo; none named reads 2025-26."""

    def resolve(request: httpx.Request) -> httpx.Response:
        body = load("targets-resolve-2026-04-10.json")
        if season := request.url.params.get("season"):
            body["season_context"] = {"selected_season": season, "published_season": "2025-26"}
        return httpx.Response(200, json=body)

    def batch(request: httpx.Request) -> httpx.Response:
        body = target_backtests()
        season = request.url.params.get("season")
        for item in body["backtests"]:
            if "backtest" in item:
                item["backtest"] = in_season(item["backtest"], season)
        return httpx.Response(200, json=in_season(body, season))

    def single(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=in_season(load("targets-backtest-8.json"), request.url.params.get("season"))
        )

    return offering(
        FixtureTransport(
            {
                "/user/targets/resolve": resolve,
                "/user/targets/backtests": batch,
                "/user/targets/8/backtest": single,
            }
        )
    )


async def test_get_targets_reads_the_default_season_for_fits_and_backtests(call):
    via = targets_by_season()

    result = await call("get_targets", {}, via=via, **IN_OCTOBER)

    assert params(via, "/user/targets/resolve") == [{"season": "2026-27"}]
    assert params(via, "/user/targets/backtests") == [{"season": "2026-27"}]
    assert params(via, "/user/targets/8/backtest") == [{"season": "2026-27"}]
    lines = text_of(result).splitlines()
    assert lines[1] == DEFAULT
    backtests = [line for line in lines if "Backtest (season reason" in line]
    assert len(backtests) == 2
    assert all("2026-27 Backtest (season reason: default)" in line for line in backtests)
    assert "2025-26 Backtest" not in text_of(result)


async def test_get_targets_footer_names_the_same_default_season_as_its_opening(call):
    via = targets_by_season()
    via.provenance = "fresh"

    lines = text_of(await call("get_targets", {}, via=via, **IN_OCTOBER)).splitlines()

    assert any(line.startswith("Data as of") for line in lines)
    assert lines.count(DEFAULT) == 2
    assert not any("was chosen" in line for line in lines)


async def test_get_targets_names_the_published_season_on_backtests_while_2026_27_is_not_offered(
    call, transport
):
    result = await call("get_targets", {}, **IN_OCTOBER)

    assert params(transport, "/user/targets/resolve") == [{}]
    assert params(transport, "/user/targets/backtests") == [{"season": "2025-26"}]
    assert "2025-26 Backtest (season reason: default)" in text_of(result)
    assert "default season" not in text_of(result).splitlines()[1]


@pytest.mark.parametrize(
    ("code", "status", "details", "cause"),
    [
        (
            "season_unavailable",
            503,
            {"selected_season": "2026-27", "published_season": "2025-26"},
            UNAVAILABLE_MESSAGE.rstrip("."),
        ),
        (
            "season_after_game",
            400,
            {"selected_season": "2026-27", "game_season": "2025-26"},
            "2026-27 evidence can't score a 2025-26 game",
        ),
    ],
)
async def test_a_refused_default_resolve_reads_again_with_no_season(call, code, status, details, cause):
    via = targets_by_season()
    answer = via.overrides["/user/targets/resolve"]
    via.overrides["/user/targets/resolve"] = lambda request: (
        refused(code, status, details) if request.url.params.get("season") else answer(request)
    )

    result = await call("get_targets", {}, via=via, **IN_OCTOBER)

    assert not result.is_error
    assert params(via, "/user/targets/resolve") == [{"season": "2026-27"}, {}]
    # The Backtests read the fits' season: the backend's default, named nowhere.
    assert params(via, "/user/targets/backtests") == [{}]
    assert params(via, "/user/targets/8/backtest") == [{}]
    lines = text_of(result).splitlines()
    assert lines[1] == (
        f"CourtAI's default season, 2026-27, could not be read ({cause}), so this reads CourtAI's published "
        "season instead."
    )
    assert DEFAULT not in lines
    assert "2025-26 Backtest (season reason: default)" in text_of(result)


async def test_refused_default_backtests_read_again_with_no_season(call):
    via = targets_by_season()
    answer = via.overrides["/user/targets/backtests"]
    unavailable = {"season": "2026-27", "published_season": "2025-26", "stream": "grouped_shot_types"}
    via.overrides["/user/targets/backtests"] = lambda request: (
        refused("season_unavailable", 503, unavailable)
        if request.url.params.get("season")
        else answer(request)
    )

    result = await call("get_targets", {}, via=via, **IN_OCTOBER)

    assert not result.is_error
    assert params(via, "/user/targets/resolve") == [{"season": "2026-27"}]
    assert params(via, "/user/targets/backtests") == [{"season": "2026-27"}, {}]
    assert params(via, "/user/targets/8/backtest") == [{}]
    lines = text_of(result).splitlines()
    assert lines[1:3] == [
        DEFAULT,
        "CourtAI's default season, 2026-27, could not be read (The 2026-27 season is unavailable: no retained "
        "grouped_shot_types Publication can be read), so this reads the season each Backtest line names instead.",
    ]
    assert "2025-26 Backtest (season reason: default)" in text_of(result)


# --- backtest_draft_target ------------------------------------------------------------------------


def preview_by_season(refuse_default: bool = False) -> FixtureTransport:
    """The preview echoes the Draft's season as the backend does; `today` is null off the published season."""

    def preview(request: httpx.Request) -> httpx.Response:
        season = json.loads(request.content).get("season")
        if refuse_default and season == "2026-27":
            details = {"season": "2026-27", "published_season": "2025-26", "stream": "grouped_shot_types"}
            return refused("season_unavailable", 503, details)
        body = in_season(load("targets-preview-okc.json"), season)
        if season and season != "2025-26":
            body["today"] = None
        return httpx.Response(200, json=body)

    return offering(FixtureTransport({"/user/targets/preview": preview}))


async def test_a_draft_with_no_season_backtests_the_default_season(call):
    via = preview_by_season()

    result = await call("backtest_draft_target", DRAFT, via=via, **IN_OCTOBER)

    assert via.preview_bodies() == [{**DRAFT, "season": "2026-27"}]
    lines = text_of(result).splitlines()
    assert lines[0].startswith("2026-27 Backtest of the Draft Target")
    assert lines[1] == (
        "2026-27 default season record: 2 players fit, over 3 games against OKC; OKC games: played 12, kept 3 "
        "by the Conditions."
    )
    assert (
        "Today: CourtAI sent no fit count (OKC may have no game on the current Slate, or CourtAI does not count "
        "today's fits for a 2026-27 Backtest yet)."
    ) in lines
    assert "nothing about today's players" not in text_of(result)


async def test_a_defender_is_found_in_the_default_seasons_roster(call):
    via = preview_by_season()
    draft = {**DRAFT, "defender": {"name": "Chet Holmgren", "comparator": "under", "minutes": 20}}

    await call("backtest_draft_target", draft, via=via, **IN_OCTOBER)

    assert params(via, "/teams/OKC/season-minutes") == [{"season": "2026-27"}]
    assert via.preview_bodies()[0]["season"] == "2026-27"


async def test_a_requested_2025_26_is_the_past_season_while_2026_27_is_the_default(call):
    via = preview_by_season()

    result = await call("backtest_draft_target", {**DRAFT, "season": "2025-26"}, via=via, **IN_OCTOBER)

    assert via.preview_bodies() == [{**DRAFT, "season": "2025-26"}]
    lines = text_of(result).splitlines()
    assert lines[1].startswith("2025-26 (the past season) record, as requested: 2 players fit")
    # The published season still has today's Slate count, and the record still says it is the past season.
    assert (
        "Today: OKC plays in LAL @ OKC (scheduled, 7:30 PM ET); 1 opposing player fitting every Qualifier."
        in lines
    )


async def test_a_requested_2025_26_without_a_fit_count_says_it_is_the_past_season(call):
    via = preview_by_season()
    respond = via.overrides["/user/targets/preview"]

    def no_today(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**json.loads(respond(request).content), "today": None})

    via.overrides["/user/targets/preview"] = no_today

    result = await call("backtest_draft_target", {**DRAFT, "season": "2025-26"}, via=via, **IN_OCTOBER)

    assert "Today: no fit count, because a 2025-26 Backtest says nothing about today's players." in (
        text_of(result).splitlines()
    )


async def test_a_refused_default_draft_backtest_reads_again_with_no_season(call):
    via = preview_by_season(refuse_default=True)

    result = await call("backtest_draft_target", DRAFT, via=via, **IN_OCTOBER)

    assert not result.is_error
    assert via.preview_bodies() == [{**DRAFT, "season": "2026-27"}, DRAFT]
    lines = text_of(result).splitlines()
    assert lines[1] == (
        "CourtAI's default season, 2026-27, could not be read (The 2026-27 season is unavailable: no retained "
        "grouped_shot_types Publication can be read), so this reads 2025-26 instead."
    )
    assert lines[2].startswith("2025-26 (the past season) default season record: 2 players fit")


async def test_a_refused_requested_2026_27_is_an_error_never_another_season(call):
    via = preview_by_season(refuse_default=True)

    result = await call("backtest_draft_target", {**DRAFT, "season": "2026-27"}, via=via, **IN_OCTOBER)

    assert result.is_error
    assert via.preview_bodies() == [{**DRAFT, "season": "2026-27"}]
    assert text_of(result) == (
        "That season's data is unavailable, so there is no Backtest to report: CourtAI cannot read the 2026-27 "
        "grouped_shot_types data. Its 2025-26 Backtest is available with `season` '2025-26'. This is not a "
        "finding that nobody fits."
    )


# --- once 2026-27 is the Published Season ----------------------------------------------------------

PUBLISHED_2026_27 = {
    "seasons": ["2026-27", "2025-26"],
    "default_season": "2026-27",
    "choices": [
        {
            "season": "2026-27",
            "mode": "published",
            "families": {"game_logs": {"served_season": "2026-27", "state": "serving"}},
        },
        {
            "season": "2025-26",
            "mode": "retained",
            "families": {"game_logs": {"served_season": "2025-26", "state": "serving"}},
        },
    ],
}


def published_2026_27(transport: FixtureTransport) -> FixtureTransport:
    transport.overrides["/games/seasons"] = lambda request: httpx.Response(200, json=PUBLISHED_2026_27)
    return transport


async def test_get_targets_names_the_published_2026_27_on_every_backtest(call):
    via = published_2026_27(targets_by_season())

    result = await call("get_targets", {}, via=via, **IN_OCTOBER)

    assert params(via, "/user/targets/resolve") == [{}]
    assert params(via, "/user/targets/backtests") == [{"season": "2026-27"}]
    assert params(via, "/user/targets/8/backtest") == [{"season": "2026-27"}]
    assert "2026-27 Backtest (season reason: default)" in text_of(result)
    assert "2025-26 Backtest" not in text_of(result)


def published_preview(today_missing: bool) -> FixtureTransport:
    """The preview once 2026-27 is published: the published season's echo, `today` nulled if asked."""

    def preview(request: httpx.Request) -> httpx.Response:
        season = json.loads(request.content).get("season")
        body = {**in_season(load("targets-preview-okc.json"), season), "published_season": "2026-27"}
        if today_missing:
            body["today"] = None
        return httpx.Response(200, json=body)

    return published_2026_27(FixtureTransport({"/user/targets/preview": preview}))


async def test_a_draft_names_the_published_2026_27_on_its_preview_and_roster(call):
    via = published_preview(today_missing=False)
    draft = {**DRAFT, "defender": {"name": "Chet Holmgren", "comparator": "under", "minutes": 20}}

    await call("backtest_draft_target", draft, via=via, **IN_OCTOBER)

    assert params(via, "/teams/OKC/season-minutes") == [{"season": "2026-27"}]
    assert via.preview_bodies()[0]["season"] == "2026-27"


async def test_a_published_2026_27_draft_without_a_fit_count_never_calls_it_retained(call):
    via = published_preview(today_missing=True)

    result = await call("backtest_draft_target", DRAFT, via=via, **IN_OCTOBER)

    lines = text_of(result).splitlines()
    assert lines[1].startswith("2026-27 default season record: 2 players fit")
    assert "Today: CourtAI sent no fit count (OKC may have no game on the current Slate)." in lines
    assert "retained data" not in text_of(result)
    assert "nothing about today's players" not in text_of(result)


async def test_a_requested_2025_26_is_the_past_season_once_2026_27_is_published(call):
    via = published_preview(today_missing=False)

    result = await call("backtest_draft_target", {**DRAFT, "season": "2025-26"}, via=via, **IN_OCTOBER)

    assert via.preview_bodies() == [{**DRAFT, "season": "2025-26"}]
    assert (
        text_of(result)
        .splitlines()[1]
        .startswith("2025-26 (the past season) record, as requested: 2 players fit")
    )
