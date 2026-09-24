"""The SDK's OAuth model classes, extended with the one field each needs for StatsPlus.

`StatsPlusAccessToken` is Seam 1 of the parallel contract
(scratchpad `mcp-parallel-contract.md`): `crf04/statsplus-mcp#4` reads its `uid`
via `mcp.server.auth.middleware.auth_context.get_access_token()` and must not
import anything from `statsplus_mcp.remote`, so the field lives on a subclass of
`mcp.server.auth.provider.AccessToken`, never on a new unrelated type.
"""

from __future__ import annotations

from mcp.server.auth.provider import AccessToken, AuthorizationCode, RefreshToken


class StatsPlusAccessToken(AccessToken):
    uid: str


class StatsPlusAuthorizationCode(AuthorizationCode):
    grant_id: str
    # The grant's initial MCP refresh token, in the clear, held only until this
    # single-use code is exchanged (the grant itself stores just its hash).
    initial_refresh_token: str


class StatsPlusRefreshToken(RefreshToken):
    grant_id: str
