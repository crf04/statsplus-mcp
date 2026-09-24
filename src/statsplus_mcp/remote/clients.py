"""The DCR client store: one row per client registered via Dynamic Client
Registration (crf04/statsplus-mcp#3 review round 1, R1).

Without this, every deploy or restart forgot every `client_id` the SDK's
in-memory `register_client` had accepted: the next refresh from an already
signed-in viewer's connector got `invalid_client` instead of a fresh access
token, breaking every viewer, not just new sign-ins. `ClientStore` is the
narrow interface both implementations satisfy, mirroring `grants.GrantStore`.
`InMemoryClientStore` is used by every test; `PostgresClientStore` is the one
Railway runs.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from mcp.shared.auth import OAuthClientInformationFull


class ClientStore(Protocol):
    async def get(self, client_id: str) -> OAuthClientInformationFull | None: ...

    async def put(self, client_info: OAuthClientInformationFull) -> None:
        """Stores (or replaces) the registered client, keyed by its `client_id`."""


class InMemoryClientStore:
    """A `ClientStore` for tests and single-process development."""

    def __init__(self) -> None:
        self._clients: dict[str, OAuthClientInformationFull] = {}
        self._lock = asyncio.Lock()

    async def get(self, client_id: str) -> OAuthClientInformationFull | None:
        return self._clients.get(client_id)

    async def put(self, client_info: OAuthClientInformationFull) -> None:
        async with self._lock:
            self._clients[client_info.client_id] = client_info
