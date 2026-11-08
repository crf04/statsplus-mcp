"""get_on_off and the backend's busy PBPStats slot (crf04/statsplus-mcp#195 D7, D8).

The backend refuses a PBPStats read that finds its slot taken with the `unavailable` an outage gets. These
tests run on a loop whose clock moves only when every task waits, so each read's latency is exact and reads
in flight overlap as they do against the backend. Times are seconds since the tool started.
"""

from __future__ import annotations

import asyncio
import selectors
from datetime import UTC, datetime

import httpx
import pytest

from fixture_api import FixtureTransport, full_season, load, make_api
from statsplus_mcp.tools import on_off

pytestmark = pytest.mark.anyio


class _InstantSelector(selectors.DefaultSelector):
    def __init__(self, advance) -> None:
        super().__init__()
        self.advance = advance

    def select(self, timeout=None):
        if timeout is None:
            return super().select(None)
        events = super().select(0)
        if not events:
            self.advance(timeout)
        return events


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """A loop that, with nothing ready, jumps its clock to the next timer instead of waiting for it."""

    def __init__(self) -> None:
        self.virtual = 0.0
        super().__init__(_InstantSelector(self._advance))

    def _advance(self, seconds: float) -> None:
        self.virtual += seconds

    def time(self) -> float:
        return self.virtual


@pytest.fixture
def anyio_backend():
    return ("asyncio", {"loop_factory": VirtualTimeLoop})


T0 = datetime(2026, 4, 10, 18, 0, 0, tzinfo=UTC)
UNAVAILABLE = {"status": "unavailable", "cached_at": None, "stale": False, "players": []}
HANG = object()


def stamped(name: str, seconds_after_t0: float, **changes) -> dict:
    body = load(name)
    body["cached_at"] = datetime.fromtimestamp(T0.timestamp() + seconds_after_t0, UTC).isoformat()
    body.update(changes)
    return body


OFF = load("on-off-den-jokic-off.json")
SEASON = load("on-off-den-season.json")
STALE_OFF = stamped("on-off-den-jokic-off.json", -86400 - 60, stale=True)
STALE_SEASON = stamped("on-off-den-season.json", -86400 - 60, stale=True)


class Splits(FixtureTransport):
    """/on_off answering the Jokić-off split from `asked` and the full-season comparison from `compared`, each
    a list used in turn. An answer is a body sent at once, a `(seconds, body)` sent that long after the
    request, or `(seconds, HANG)`, which never answers."""

    def __init__(self, asked: list, compared: list) -> None:
        super().__init__()
        self.answers = {"off": list(asked), "season": list(compared)}
        self.reads: list[tuple[str, float]] = []

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/on_off":
            return await super()._handle(request)
        side = "season" if full_season(request) else "off"
        self.reads.append((side, asyncio.get_running_loop().time()))
        answer = self.answers[side].pop(0)
        seconds, answer = answer if isinstance(answer, tuple) else (0.0, answer)
        await asyncio.sleep(seconds)
        if answer is HANG:
            await asyncio.Event().wait()
        return httpx.Response(200, json=answer)


async def get_jokic_off(transport: Splits):
    """The tool's result and the second it arrived."""

    loop = asyncio.get_running_loop()
    result = await asyncio.wait_for(
        on_off.run(
            make_api(transport),
            team="DEN",
            on=None,
            off=["Jokic"],
            season=None,
            now=loop.time,
            sleep=asyncio.sleep,
        ),
        60,
    )
    return result, loop.time()


async def test_a_comparison_refused_beside_a_fresh_asked_split_is_read_again_one_slot_after_the_refusal():
    transport = Splits([(1.5, OFF)], [UNAVAILABLE, stamped("on-off-den-season.json", 2.0)])

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable is None
    assert transport.reads == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert arrived == 2.0
    assert result.data["compare"] == {
        "status": "ok",
        "cached_at": "2026-04-10T18:00:02+00:00",
        "stale": False,
    }
    assert result.data["players"][0]["compare"]["minutes"] == 2648


async def test_an_asked_split_refused_beside_a_fresh_comparison_is_read_again_one_slot_after_the_refusal():
    transport = Splits([UNAVAILABLE, OFF], [(0.4, SEASON)])

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable is None
    assert transport.reads == [("off", 0.0), ("season", 0.0), ("off", 2.0)]
    assert arrived == 2.0
    assert result.data["status"] == "ok"
    assert result.data["players"][0]["minutes"] == 946
    assert result.data["compare"]["status"] == "ok"


@pytest.mark.parametrize(
    ("asked", "compared", "reread"),
    [
        ([(12.0, OFF)], [UNAVAILABLE, (1.0, SEASON)], ("season", 2.0)),
        ([UNAVAILABLE, (1.0, OFF)], [(12.0, SEASON)], ("off", 2.0)),
    ],
    ids=["comparison refused", "asked split refused"],
)
async def test_a_refusal_beside_a_slow_read_is_read_again_alongside_it_and_the_answer_is_whole_when_it_lands(
    asked, compared, reread
):
    transport = Splits(asked, compared)

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable is None
    assert transport.reads == [("off", 0.0), ("season", 0.0), reread]
    assert arrived == 12.0
    assert result.data["status"] == "ok"
    assert result.data["compare"]["status"] == "ok"
    assert result.data["players"][0]["compare"]["minutes"] == 2648


@pytest.mark.parametrize(
    ("asked", "compared", "unavailable", "statuses"),
    [
        ([(12.0, UNAVAILABLE)], [UNAVAILABLE, (1.0, SEASON)], "all", ("unavailable", "unavailable")),
        ([UNAVAILABLE, (1.0, OFF)], [(12.0, UNAVAILABLE)], "all", ("unavailable", "unavailable")),
        ([(12.0, STALE_OFF)], [UNAVAILABLE, (1.0, SEASON)], "part", ("ok", "unavailable")),
        ([UNAVAILABLE, (1.0, OFF)], [(12.0, STALE_SEASON)], "all", ("unavailable", "ok")),
    ],
    ids=[
        "asked split slow then unavailable",
        "comparison slow then unavailable",
        "asked split slow then stale",
        "comparison slow then stale",
    ],
)
async def test_a_reread_that_answered_is_dropped_when_the_slow_side_ends_unavailable_or_stale(
    asked, compared, unavailable, statuses
):
    transport = Splits(asked, compared)

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable == unavailable
    assert len(transport.reads) == 3
    assert arrived == 12.0
    assert (result.data["status"], result.data["compare"]["status"]) == statuses


@pytest.mark.parametrize(
    "seconds_after_t0",
    [-86400 + 60, -3600, -3.0, 0.0, 3.0, 3600],
    ids=["a day old", "an hour old", "3 s behind", "now", "3 s ahead", "an hour ahead"],
)
async def test_whatever_the_fresh_sides_cached_at_the_refused_side_is_read_again_once(seconds_after_t0):
    transport = Splits([stamped("on-off-den-jokic-off.json", seconds_after_t0)], [UNAVAILABLE, SEASON])

    result, _ = await get_jokic_off(transport)

    assert result.unavailable is None
    assert transport.reads == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert result.data["compare"]["status"] == "ok"


async def test_an_outage_on_both_splits_is_not_read_again():
    transport = Splits([UNAVAILABLE], [UNAVAILABLE])

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable == "all"
    assert transport.reads == [("off", 0.0), ("season", 0.0)]
    assert arrived == 0.0


@pytest.mark.parametrize(
    ("asked", "compared", "unavailable"),
    [([STALE_OFF], [UNAVAILABLE], "part"), ([UNAVAILABLE], [STALE_SEASON], "all")],
    ids=["comparison refused beside a stale asked split", "asked split refused beside a stale comparison"],
)
async def test_a_split_unavailable_beside_a_stale_copy_is_not_read_again(asked, compared, unavailable):
    transport = Splits(asked, compared)

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable == unavailable
    assert transport.reads == [("off", 0.0), ("season", 0.0)]
    assert arrived == 0.0


@pytest.mark.parametrize(
    "asked", [[OFF], [(12.0, OFF)]], ids=["asked split answered first", "asked split still out"]
)
async def test_a_refused_side_is_read_again_once_even_when_the_reread_is_refused_too(asked):
    transport = Splits(asked, [UNAVAILABLE, UNAVAILABLE])

    result, _ = await get_jokic_off(transport)

    assert result.unavailable == "part"
    assert transport.reads == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert result.data["compare"]["status"] == "unavailable"


async def test_two_fresh_splits_answer_without_waiting():
    transport = Splits(
        [stamped("on-off-den-jokic-off.json", -3600)], [stamped("on-off-den-season.json", -3000)]
    )

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable is None
    assert transport.reads == [("off", 0.0), ("season", 0.0)]
    assert arrived == 0.0


async def test_a_refusal_with_less_than_a_slot_left_stays_partly_unavailable():
    # The refusal came 18.5 s into the 20 s, so the slot frees too late for a re-read.
    transport = Splits([(17.0, OFF)], [(18.5, UNAVAILABLE)])

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable == "part"
    assert transport.reads == [("off", 0.0), ("season", 0.0)]
    assert arrived == 18.5


async def test_a_reread_still_out_at_twenty_seconds_leaves_the_partly_unavailable_answer():
    transport = Splits([(19.5, OFF)], [UNAVAILABLE, (0.0, HANG)])

    result, arrived = await get_jokic_off(transport)

    assert result.unavailable == "part"
    assert transport.reads == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert arrived == 20.0


async def test_cancelling_the_tool_while_a_reread_is_out_cancels_both_reads_and_leaves_no_task():
    transport = Splits([(0.0, HANG)], [UNAVAILABLE, (0.0, HANG)])
    loop = asyncio.get_running_loop()
    before = asyncio.all_tasks()
    call = asyncio.ensure_future(get_jokic_off(transport))

    await asyncio.sleep(3.0)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert transport.reads == [("off", 0.0), ("season", 0.0), ("season", 2.0)]
    assert loop.time() == 3.0
    assert asyncio.all_tasks() - before == set()
