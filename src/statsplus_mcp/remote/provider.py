"""The OAuth authorization server the MCP runs for itself (crf04/statsplus-mcp#3).

Built on `mcp.server.auth.provider.OAuthAuthorizationServerProvider`: the SDK's
`create_auth_routes` / `MCPServer` own discovery, DCR, PKCE verification and the
token-endpoint mechanics (see AGENTS.md entry point 4). This provider supplies
StatsPlus's three specifics: Google sign-in through Firebase runs on `/login`
instead of a third-party redirect, the grant store persists one Firebase refresh
token per viewer, and every issued access token carries the viewer's Firebase
`uid` (Seam 1 of the parallel contract).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from statsplus_mcp.remote.crypto import encrypt_refresh_token, hash_refresh_token
from statsplus_mcp.remote.firebase import FirebaseVerificationError, JWKSSource, verify_id_token
from statsplus_mcp.remote.grants import GrantStore, utcnow
from statsplus_mcp.remote.oauth_models import (
    StatsPlusAccessToken,
    StatsPlusAuthorizationCode,
    StatsPlusRefreshToken,
)
from statsplus_mcp.remote.tokens import new_token

CLAUDE_AI_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
SCOPE = "statsplus.read"
ACCESS_TOKEN_TTL = timedelta(hours=1)
AUTH_CODE_TTL = timedelta(minutes=10)
PENDING_FLOW_TTL = timedelta(minutes=10)


class LoginFlowError(RuntimeError):
    """A `/login` or `/login/callback` request could not be completed."""


@dataclass(frozen=True)
class PendingAuthorization:
    """What `/authorize` handed off to `/login`, keyed by an opaque flow id."""

    flow_id: str
    client_id: str
    redirect_uri: AnyUrl
    redirect_uri_provided_explicitly: bool
    code_challenge: str
    state: str | None
    scopes: list[str]
    resource: str | None
    expires_at: datetime


def redirect_allowed(uri: AnyUrl) -> bool:
    """`https://claude.ai/api/mcp/auth_callback`, plus port-agnostic HTTP loopback
    (Claude Code picks a fresh local port each run)."""

    if str(uri) == CLAUDE_AI_CALLBACK:
        return True
    return uri.scheme == "http" and (uri.host or "") in LOOPBACK_HOSTS


class StatsPlusAuthProvider(
    OAuthAuthorizationServerProvider[StatsPlusAuthorizationCode, StatsPlusRefreshToken, StatsPlusAccessToken]
):
    def __init__(
        self,
        *,
        resource_url: str,
        login_base_url: str,
        firebase_project_id: str,
        firebase_api_key: str,
        grant_store: GrantStore,
        jwks: JWKSSource,
        encryption_key: bytes,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.resource_url = resource_url
        self.login_base_url = login_base_url.rstrip("/")
        self.firebase_project_id = firebase_project_id
        self.firebase_api_key = firebase_api_key
        self.grant_store = grant_store
        self.jwks = jwks
        self.encryption_key = encryption_key
        self._clock = clock

        self._clients: dict[str, OAuthClientInformationFull] = {}
        self._pending: dict[str, PendingAuthorization] = {}
        self._codes: dict[str, StatsPlusAuthorizationCode] = {}
        self._access_tokens: dict[str, StatsPlusAccessToken] = {}

    # -- DCR -----------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self._clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not redirect_allowed(uri):
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description=(
                        f"{uri} is not https://claude.ai/api/mcp/auth_callback or an http loopback redirect"
                    ),
                )
        self._clients[client_info.client_id] = client_info

    # -- /authorize -> our own /login -----------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource is not None and params.resource != self.resource_url:
            raise AuthorizeError(
                error="invalid_target", error_description=f"unknown resource {params.resource!r}"
            )
        flow_id = new_token("flow")
        self._pending[flow_id] = PendingAuthorization(
            flow_id=flow_id,
            client_id=client.client_id,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            code_challenge=params.code_challenge,
            state=params.state,
            scopes=params.scopes or [SCOPE],
            resource=params.resource,
            expires_at=self._clock() + PENDING_FLOW_TTL,
        )
        return f"{self.login_base_url}/login?flow={flow_id}"

    def pending_authorization(self, flow_id: str) -> PendingAuthorization:
        pending = self._pending.get(flow_id)
        if pending is None:
            raise LoginFlowError("This sign-in link was already used or has expired. Start over in Claude.")
        if pending.expires_at < self._clock():
            del self._pending[flow_id]
            raise LoginFlowError("This sign-in link has expired. Start over in Claude.")
        return pending

    async def complete_login(self, flow_id: str, *, id_token: str, firebase_refresh_token: str) -> str:
        """Verifies `id_token`, stores a grant for its `firebase_refresh_token`, and returns the
        `redirect_uri?code=...&state=...` the login page should send the browser to next."""

        pending = self.pending_authorization(flow_id)
        try:
            claims = await verify_id_token(id_token, project_id=self.firebase_project_id, jwks=self.jwks)
        except FirebaseVerificationError as error:
            raise LoginFlowError(f"Google sign-in could not be verified: {error}") from error
        uid = claims["uid"]

        initial_refresh_token = new_token("mrt")
        now = self._clock()
        grant = await self.grant_store.create(
            uid=uid,
            client_id=pending.client_id,
            scopes=tuple(pending.scopes),
            resource=pending.resource,
            encrypted_refresh_token=encrypt_refresh_token(firebase_refresh_token, self.encryption_key),
            refresh_token_hash=hash_refresh_token(initial_refresh_token),
            now=now,
        )

        code = new_token("code")
        del self._pending[flow_id]
        self._codes[code] = StatsPlusAuthorizationCode(
            code=code,
            scopes=pending.scopes,
            expires_at=time.time() + AUTH_CODE_TTL.total_seconds(),
            client_id=pending.client_id,
            code_challenge=pending.code_challenge,
            redirect_uri=pending.redirect_uri,
            redirect_uri_provided_explicitly=pending.redirect_uri_provided_explicitly,
            resource=pending.resource,
            subject=uid,
            grant_id=grant.id,
            initial_refresh_token=initial_refresh_token,
        )

        from mcp.server.auth.provider import construct_redirect_uri

        return construct_redirect_uri(str(pending.redirect_uri), code=code, state=pending.state)

    # -- /token: authorization_code -------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> StatsPlusAuthorizationCode | None:
        return self._codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: StatsPlusAuthorizationCode
    ) -> OAuthToken:
        del self._codes[authorization_code.code]  # single use
        access_token = self._mint_access_token(
            client_id=client.client_id,
            uid=authorization_code.subject or "",
            scopes=authorization_code.scopes,
            resource=authorization_code.resource,
            grant_id=authorization_code.grant_id,
        )
        return OAuthToken(
            access_token=access_token.token,
            token_type="Bearer",
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
            scope=" ".join(access_token.scopes),
            refresh_token=authorization_code.initial_refresh_token,
        )

    # -- /token: refresh_token -------------------------------------------

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> StatsPlusRefreshToken | None:
        grant = await self.grant_store.get_by_refresh_hash(hash_refresh_token(refresh_token))
        if grant is None or grant.client_id != client.client_id:
            return None
        return StatsPlusRefreshToken(
            token=refresh_token,
            client_id=grant.client_id,
            scopes=list(grant.scopes),
            # The SDK's TokenHandler refuses an expired refresh token itself (RFC 6749 §10.5), so
            # the grant's rolling 30-day idle expiry (crf04/statsplus-mcp#3) is enforced there.
            expires_at=int(grant.expires_at.timestamp()),
            resource=grant.resource,
            subject=grant.uid,
            grant_id=grant.id,
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: StatsPlusRefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        new_refresh_token = new_token("mrt")
        try:
            grant = await self.grant_store.rotate_refresh_token(
                refresh_token.grant_id, new_hash=hash_refresh_token(new_refresh_token), now=self._clock()
            )
        except LookupError as error:
            raise TokenError(error="invalid_grant", error_description="grant no longer exists") from error
        access_token = self._mint_access_token(
            client_id=client.client_id,
            uid=grant.uid,
            scopes=scopes,
            resource=grant.resource,
            grant_id=grant.id,
        )
        return OAuthToken(
            access_token=access_token.token,
            token_type="Bearer",
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
            scope=" ".join(scopes),
            refresh_token=new_refresh_token,
        )

    # -- resource-server side: verifying an access token -----------------

    async def load_access_token(self, token: str) -> StatsPlusAccessToken | None:
        access_token = self._access_tokens.get(token)
        if access_token is None:
            return None
        if access_token.expires_at and access_token.expires_at < int(time.time()):
            del self._access_tokens[token]
            return None
        return access_token

    async def revoke_token(self, token: StatsPlusAccessToken | StatsPlusRefreshToken) -> None:
        if isinstance(token, StatsPlusAccessToken):
            self._access_tokens.pop(token.token, None)
        else:
            await self.grant_store.delete(token.grant_id)

    # -- helpers -----------------------------------------------------

    def _mint_access_token(
        self, *, client_id: str, uid: str, scopes: list[str], resource: str | None, grant_id: str
    ) -> StatsPlusAccessToken:
        access_token = StatsPlusAccessToken(
            token=new_token("mat"),
            client_id=client_id,
            scopes=scopes,
            expires_at=int(time.time() + ACCESS_TOKEN_TTL.total_seconds()),
            resource=resource or self.resource_url,
            subject=uid,
            uid=uid,
            claims={"grant_id": grant_id},
        )
        self._access_tokens[access_token.token] = access_token
        return access_token
