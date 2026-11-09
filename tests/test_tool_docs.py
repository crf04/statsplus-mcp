"""Every registered tool is documented where readers look for it: a row in the README Tools table, and a
mention in the server instructions a client hands the model."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from mcp import Client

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
