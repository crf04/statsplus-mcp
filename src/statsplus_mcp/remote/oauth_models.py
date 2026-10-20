"""The SDK's OAuth model classes, extended with the one field each needs for StatsPlus.

`StatsPlusAccessToken.uid` is how the rest of the server (`server.py`'s dispatch,
`ops/limits.py`'s per-caller rate limiting) learns which viewer is calling,
via `mcp.server.auth.middleware.auth_context.get_access_token()`. That code must
not import anything from `statsplus_mcp.remote`, so `uid` lives on a subclass of
`mcp.server.auth.provider.AccessToken`, never on a new unrelated type.
"""

from __future__ import annotations

from mcp.server.auth.provider import AccessToken, AuthorizationCode, RefreshToken


class StatsPlusAccessToken(AccessToken):
    uid: str


class StatsPlusAuthorizationCode(AuthorizationCode):
    grant_id: str
    # The grant's initial MCP refresh token, held only until this single-use code is exchanged
    # (the grant itself stores just its hash), Fernet-encrypted like the Firebase refresh token.
    encrypted_initial_refresh_token: bytes


class StatsPlusRefreshToken(RefreshToken):
    grant_id: str
