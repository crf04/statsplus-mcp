from __future__ import annotations

import pytest

from remote.client_store_behavior import check_client_store_behavior
from statsplus_mcp.remote.clients import InMemoryClientStore


@pytest.mark.anyio
async def test_in_memory_client_store_behavior() -> None:
    await check_client_store_behavior(InMemoryClientStore())
