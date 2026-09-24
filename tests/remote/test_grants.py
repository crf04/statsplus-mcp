from __future__ import annotations

import pytest

from remote.grant_store_behavior import check_grant_store_behavior
from statsplus_mcp.remote.grants import InMemoryGrantStore


@pytest.mark.anyio
async def test_in_memory_grant_store_behavior() -> None:
    await check_grant_store_behavior(InMemoryGrantStore())
