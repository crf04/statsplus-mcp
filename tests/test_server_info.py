"""What a client shows for the connector itself: CourtAI's name, site and brand mark."""

from __future__ import annotations

import pytest
from mcp import Client

from fixture_api import FixtureTransport

pytestmark = pytest.mark.anyio


async def test_initialize_names_courtai_with_its_site_and_icons(server_for) -> None:
    async with Client(server_for(FixtureTransport())) as client:
        info = client.server_info

    assert info.name == "CourtAI"
    assert info.title == "CourtAI"
    assert info.website_url == "https://courtai.app"
    assert [(icon.src, icon.mime_type) for icon in info.icons] == [
        ("https://courtai.app/logo512.png", "image/png"),
        ("https://courtai.app/logo.svg", "image/svg+xml"),
    ]
