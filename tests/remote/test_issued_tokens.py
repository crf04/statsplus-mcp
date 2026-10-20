from __future__ import annotations

import pytest

from remote.issued_token_store_behavior import check_issued_token_store_behavior
from statsplus_mcp.remote.grants import InMemoryGrantStore
from statsplus_mcp.remote.issued_tokens import InMemoryIssuedTokenStore


@pytest.mark.anyio
async def test_in_memory_issued_token_store_behavior() -> None:
    grants = InMemoryGrantStore()
    await check_issued_token_store_behavior(grants, InMemoryIssuedTokenStore(grants))
