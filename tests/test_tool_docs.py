"""Every registered tool is documented where readers look for it: a row in the README Tools table, and a
mention in the server instructions a client hands the model."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from mcp import Client

from statsplus_mcp.descriptions import DESCRIPTIONS, instructions

pytestmark = pytest.mark.anyio

README = Path(__file__).parent.parent / "README.md"


async def test_every_registered_tool_is_in_the_readme_table_and_the_instructions(server_for, transport):
    async with Client(server_for(transport)) as client:
        registered = {tool.name for tool in (await client.list_tools()).tools}
        instructions = client.instructions
    table = set(re.findall(r"^\| `(\w+)\(", README.read_text(), flags=re.MULTILINE))

    assert sorted(registered - table) == [], "registered tools missing from the README Tools table"
    assert sorted(name for name in registered if not re.search(rf"\b{name}\b", instructions)) == [], (
        "registered tools the server instructions never name"
    )


async def test_every_description_belongs_to_a_registered_tool(server_for, transport):
    served = {t.name: t.description for t in await server_for(transport).list_tools()}

    assert served == DESCRIPTIONS


def test_what_a_client_reads_first_stays_short_and_free_of_internal_references():
    """Claude Code cuts instructions off near 4,000 characters, and every chat pays for each description.
    What a description may drop is the routing eval's to say (harness/routing)."""

    told = instructions()
    assert len(told) < 3_000
    assert max(map(len, DESCRIPTIONS.values())) < 1_500
    for text in (told, *DESCRIPTIONS.values()):
        assert not re.search(r"crf04/|#\d{2,}|once it is offered", text)


@pytest.mark.parametrize(
    "tool",
    ["save_target", "save_filter_set", "update_target", "delete_target", "watch_players", "unwatch_players"],
)
def test_a_tool_that_changes_the_account_waits_to_be_asked(tool):
    assert "Call it only when the user asks" in DESCRIPTIONS[tool]
