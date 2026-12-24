from __future__ import annotations

import os

import pytest
from mcp import Client
from mcp.client import advertise
from mcp.server.mcpserver.tools.base import Tool

import gate_slot
from fixture_api import NOW, TODAY, FixtureTransport, make_api
from statsplus_mcp.server import build_server
from statsplus_mcp.tools import on_off

# Every test builds its own server, and the SDK derives each tool's argument model and JSON schema
# from the function's signature on every build: the same result each time, and most of the suite's
# CPU. Memoize per signature and registration kwargs; each server still gets its own closure as `fn`.
_tool_definitions: dict[tuple[object, ...], Tool] = {}
_from_function = Tool.from_function.__func__


def _signature_key(fn) -> tuple:
    """The function and, through `functools.wraps`, each function it wraps: the SDK reads the
    signature and defaults from the innermost one."""

    parts = []
    while fn is not None:
        parts.append(
            (
                fn.__code__,
                fn.__doc__,
                repr(fn.__annotations__),
                repr(fn.__defaults__),
                repr(fn.__kwdefaults__),
            )
        )
        fn = getattr(fn, "__wrapped__", None)
    return tuple(parts)


def _memoized_from_function(cls, fn, **kwargs):
    key = (_signature_key(fn), *((name, repr(value)) for name, value in sorted(kwargs.items())))
    tool = _tool_definitions.get(key)
    if tool is None:
        tool = _tool_definitions[key] = _from_function(cls, fn, **kwargs)
    return tool.model_copy(update={"fn": fn})


Tool.from_function = classmethod(_memoized_from_function)


def pytest_xdist_auto_num_workers(config):
    """Queue full runs: outside CI, `-n auto` over a test directory takes this machine's gate slot
    and holds it until the run exits. None keeps xdist's worker count."""

    full = any((config.invocation_params.dir / arg).is_dir() for arg in config.args)
    if full and not config.option.collectonly and not os.environ.get("CI"):
        config._statsplus_gate_slot = gate_slot.take()
    return None


APPS = advertise("io.modelcontextprotocol/ui", {"mimeTypes": ["text/html;profile=mcp-app"]})


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Keep only slice i of n when CI sets TEST_SHARD=i/n: every n-th collected test, so the slices
    are even and together hold each test exactly once."""

    if shard := os.environ.get("TEST_SHARD"):
        index, count = map(int, shard.split("/"))
        if not 1 <= index <= count:
            raise pytest.UsageError(f"TEST_SHARD must look like 2/3, got {shard!r}")
        items[:] = items[index - 1 :: count]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def transport() -> FixtureTransport:
    return FixtureTransport()


@pytest.fixture
def server_for(monkeypatch):
    """build_server over the fixture transport.

    `send_date_to` mirrors STATSPLUS_GAME_LOGS_DATE_TO and `sheet_filters` STATSPLUS_SHEET_FILTERS, `hide_data_age` STATSPLUS_HIDE_DATA_AGE.
    """

    # get_on_off reads an unavailable split again after two real seconds; tests/test_on_off_slot.py
    # covers that wait on its own clock.
    monkeypatch.setattr(on_off, "SLOT_SECONDS", 0)

    def build(
        transport: FixtureTransport,
        *,
        send_date_to: bool = False,
        sheet_filters: bool = False,
        hide_data_age: bool = False,
        limiter=None,
        cache=None,
        clock=NOW.timestamp,
        today=TODAY,
    ):
        return build_server(
            lambda: make_api(transport, send_date_to=send_date_to, sheet_filters=sheet_filters),
            today=lambda: today,
            clock=clock,
            sheet_filters=sheet_filters,
            hide_data_age=hide_data_age,
            limiter=limiter,
            cache=cache,
        )

    return build


@pytest.fixture
def call(server_for, transport):
    """Call a tool over an in-process MCP client. `apps=True` negotiates MCP Apps.

    `limiter`/`cache` let ops tests inject a `RateLimiter`/`SharedCache` with a fake clock and small
    caps; by default each call builds a fresh (unshared) real one, matching the other tools' tests.
    """

    async def run(
        name: str,
        arguments: dict,
        *,
        apps: bool = True,
        send_date_to: bool = False,
        sheet_filters: bool = False,
        hide_data_age: bool = False,
        via=None,
        limiter=None,
        cache=None,
        clock=NOW.timestamp,
        today=TODAY,
    ):
        server = server_for(
            via or transport,
            send_date_to=send_date_to,
            sheet_filters=sheet_filters,
            hide_data_age=hide_data_age,
            limiter=limiter,
            cache=cache,
            clock=clock,
            today=today,
        )
        async with Client(server, extensions=[APPS] if apps else None) as client:
            return await client.call_tool(name, arguments)

    return run
