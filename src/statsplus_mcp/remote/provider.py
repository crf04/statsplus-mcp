"""The OAuth authorization server the MCP runs for itself (crf04/statsplus-mcp#3).

Built on `mcp.server.auth.provider.OAuthAuthorizationServerProvider`: the SDK's
`create_auth_routes` / `MCPServer` own discovery, DCR, PKCE verification and the
token-endpoint mechanics (see `.venv/lib/*/site-packages/mcp/server/auth/`).
This provider supplies StatsPlus's three specifics: Google sign-in through
Firebase runs on `/login` instead of a third-party redirect, the grant store
persists one Firebase refresh token per viewer, and every issued access token
carries the viewer's Firebase `uid`.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import httpx
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from statsplus_mcp.firebase_tokens import ExchangeRefused, ExchangeUnavailable
from statsplus_mcp.firebase_tokens import exchange_refresh_token as firebase_exchange_refresh_token
from statsplus_mcp.remote.clients import ClientStore
from statsplus_mcp.remote.crypto import decrypt_refresh_token, encrypt_refresh_token, hash_refresh_token
from statsplus_mcp.remote.firebase import FirebaseVerificationError, JWKSSource, verify_id_token
from statsplus_mcp.remote.grants import GrantStore, utcnow
from statsplus_mcp.remote.issued_tokens import IssuedTokenStore
from statsplus_mcp.remote.oauth_models import (
    StatsPlusAccessToken,
    StatsPlusAuthorizationCode,
    StatsPlusRefreshToken,
)
from statsplus_mcp.remote.tokens import new_token

CLAUDE_AI_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
# ChatGPT's stable connector callback (developers.openai.com/plugins/build/auth).
CHATGPT_CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
# Grok Bot's custom-connector callback (its agents run on Cursor's backend).
GROK_BOT_CALLBACK = "https://www.cursor.com/agents/mcp/oauth/callback"
# Google Antigravity's callback, which shows the code for the user to paste back into the
# app (antigravity.google/docs/mcp).
ANTIGRAVITY_CALLBACK = "https://antigravity.google/oauth-callback"
# Cursor registers this app link with Grok Bot's callback and a loopback one in a single request,
# so refusing it stops the whole registration (forum.cursor.com/t/167608).
CURSOR_CALLBACK = "cursor://anysphere.cursor-mcp/oauth/callback"
# Muse, Meta's assistant. Meta doesn't document it; other MCP servers report it
# (github.com/koala73/worldmonitor/issues/9527).
MUSE_CALLBACK = "https://agent.meta.ai/api/hatch/oauth/callback"
FIXED_CALLBACKS = frozenset(
    {
        CLAUDE_AI_CALLBACK,
        CHATGPT_CALLBACK,
        GROK_BOT_CALLBACK,
        ANTIGRAVITY_CALLBACK,
        CURSOR_CALLBACK,
        MUSE_CALLBACK,
    }
)
# The name `/login` shows for the app asking for access; a loopback redirect has none.
CALLBACK_APP_NAMES = {
    CLAUDE_AI_CALLBACK: "Claude",
    CHATGPT_CALLBACK: "ChatGPT",
    GROK_BOT_CALLBACK: "Grok Bot",
    ANTIGRAVITY_CALLBACK: "Antigravity",
    CURSOR_CALLBACK: "Cursor",
    MUSE_CALLBACK: "Muse",
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
SCOPE = "statsplus.read"
ACCESS_TOKEN_TTL = timedelta(hours=1)
AUTH_CODE_TTL = timedelta(minutes=10)
PENDING_FLOW_TTL = timedelta(minutes=10)

# Bounds on what an unauthenticated caller can make this process or its database hold.
# Gemini sent 1,019 bytes of opaque state during account linking. Only a complete
# Google callback registration gets room for that value and some variation.
MAX_STATE_BYTES = 512
MAX_GEMINI_STATE_BYTES = 2048
# RFC 7636 S256: base64url of a 32-byte SHA-256 digest, unpadded, always 43 characters.
CODE_CHALLENGE_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
# Pending logins live in memory for PENDING_FLOW_TTL. A login holds one entry, so a client with
# more than this many in flight is abandoning flows: its oldest are evicted. The total is a hard
# ceiling. At capacity, Gemini state adds at most 3 MiB of encoded data over the default.
MAX_PENDING_PER_CLIENT = 20
MAX_PENDING_TOTAL = 2000
# Dynamic Client Registration is open and its documents persist, so each is small. Real
# registrations (Claude, ChatGPT, Grok Bot, Claude Code) are well under 1 KB.
MAX_CLIENT_NAME_CHARS = 100
MAX_REDIRECT_URIS = 5
# Google registers a single custom connector on all six endpoints at once.
# Only this exact set qualifies for the extra slot. Each URL is still bound
# individually to the SDK-issued client ID at authorization and code exchange.
_GOOGLE_CALLBACKS = tuple(
    f"https://oauth-redirect{env}.googleusercontent.com/{path}/user_bound_custom-mcp-"
    for env in ("", "-sandbox", "-test")
    for path in ("r", "a")
)
MAX_REDIRECT_URI_CHARS = 2048
MAX_CLIENT_DOCUMENT_BYTES = 4096

logger = logging.getLogger(__name__)

# `LoginFlowError` text reaches the sign-in page as is, so it never names a token or an
# exception; the cause is logged instead.
_START_AGAIN = "Go back to the app you were connecting and start again."
_NOT_VERIFIED = "We couldn't confirm your Google sign-in. Please try again."
_GOOGLE_UNAVAILABLE = "Google sign-in is temporarily unavailable. Please try again in a minute."


class LoginFlowError(RuntimeError):
    """A `/login` or `/login/callback` request could not be completed. The message is shown
    to the person signing in."""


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

    @property
    def app_name(self) -> str | None:
        if str(self.redirect_uri).startswith(_GOOGLE_CALLBACKS):
            return "Gemini"
        return CALLBACK_APP_NAMES.get(str(self.redirect_uri))


def redirect_allowed(uri: AnyUrl) -> bool:
    """The `FIXED_CALLBACKS`, matched exactly, plus port-agnostic HTTP
    loopback (Claude Code picks a fresh local port each run)."""

    if str(uri) in FIXED_CALLBACKS:
        return True
    return uri.scheme == "http" and (uri.host or "") in LOOPBACK_HOSTS


class StatsPlusAuthProvider(
    OAuthAuthorizationServerProvider[StatsPlusAuthorizationCode, StatsPlusRefreshToken, StatsPlusAccessToken]
):
    def __init__(
        self,
        *,
        resource_url: str,
        legacy_resource_urls: tuple[str, ...] = (),
        issuer: str,
        login_base_url: str,
        firebase_project_id: str,
        firebase_api_key: str,
        grant_store: GrantStore,
        client_store: ClientStore,
        issued_token_store: IssuedTokenStore,
        jwks: JWKSSource,
        encryption_key: bytes,
        clock: Callable[[], datetime] = utcnow,
        firebase_http_client: httpx.AsyncClient | None = None,
        on_grant_revoked: Callable[[str], Awaitable[None]] | None = None,
        on_refresh_exchanged: Callable[[str, bytes, str, int], None] | None = None,
    ) -> None:
        """`firebase_http_client` is a test seam for the Firebase calls this provider itself
        makes (login verification, the refresh-token exchange on `/token` refresh); `None` is
        a real `httpx.AsyncClient` (production). `on_grant_revoked(grant_id)` runs after a
        grant is deleted - because Firebase explicitly refused its refresh token, or because
        the SDK revoked the grant's refresh token directly - so the caller (`remote/app.py`)
        can drop anything else it is holding for that grant (a cached `StatsPlusAPI`).
        `on_refresh_exchanged(grant_id, encrypted_refresh_token, id_token, expires_in)` runs
        after a `/token` refresh's successful Firebase exchange, so the caller can warm that
        grant's own ID-token cache (`GrantTokenProvider.warm`) and skip repeating the exchange
        on the tool call that follows, and update that same cached provider's own copy of the
        encrypted refresh token if Firebase rotated it (`GrantTokenProvider.update_encrypted_refresh_token`)
        - otherwise a cached provider would keep exchanging a stale, Google-rotated token.
        """

        self.resource_url = resource_url
        self.legacy_resource_urls = frozenset(legacy_resource_urls)
        self.issuer = issuer
        self.login_base_url = login_base_url.rstrip("/")
        self.firebase_project_id = firebase_project_id
        self.firebase_api_key = firebase_api_key
        self.grant_store = grant_store
        self.client_store = client_store
        self.issued_token_store = issued_token_store
        self.jwks = jwks
        self.encryption_key = encryption_key
        self._clock = clock
        self._firebase_http_client = firebase_http_client
        self._on_grant_revoked = on_grant_revoked
        self._on_refresh_exchanged = on_refresh_exchanged

        self._pending: dict[str, PendingAuthorization] = {}
        # Flows whose `/login/callback` is awaiting Firebase. They are out of `_pending` (so
        # eviction cannot take them and a second callback cannot reuse them) but still count
        # toward both caps.
        self._claimed: dict[str, PendingAuthorization] = {}

    # -- DCR -----------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await self.client_store.get(client_id)

    def is_gemini(self, client: OAuthClientInformationFull) -> bool:
        uris = client.redirect_uris or []
        if len(uris) != len(_GOOGLE_CALLBACKS):
            return False
        # Current custom apps use an opaque key. Older registrations bind a
        # numeric ID to the server hostname. Never trust the client display name.
        key = str(uris[0]).rsplit("/user_bound_custom-mcp-", 1)[-1]
        domain = (urlsplit(self.resource_url).hostname or "").replace(".", "_")
        if not re.fullmatch(r"[0-9a-f]{24}|[0-9]{21}-" + re.escape(domain), key):
            return False
        return {str(uri) for uri in uris} == {prefix + key for prefix in _GOOGLE_CALLBACKS}

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self._check_client_metadata_size(client_info)
        if not self.is_gemini(client_info):
            if len(client_info.redirect_uris or []) > MAX_REDIRECT_URIS:
                raise RegistrationError(
                    error="invalid_client_metadata",
                    error_description=f"more than {MAX_REDIRECT_URIS} redirect_uris",
                )
            for uri in client_info.redirect_uris or []:
                if not redirect_allowed(uri):
                    # The only record of which callback an unsupported app needs. Credentials, query
                    # and fragment stay out: they can carry secrets.
                    parts = urlsplit(str(uri))
                    address = parts._replace(
                        netloc=parts.netloc.rpartition("@")[2], query="", fragment=""
                    ).geturl()
                    logger.warning("registration refused: redirect_uri %r", address[:200])
                    raise RegistrationError(
                        error="invalid_redirect_uri",
                        error_description="Use a supported CourtAI connector callback or an HTTP loopback redirect.",
                    )
        # Every sign-in issues a refresh token, but the SDK refuses to refresh for a client that
        # registered only `authorization_code`, as Antigravity does. The response echoes this.
        if "refresh_token" not in client_info.grant_types:
            client_info.grant_types = [*client_info.grant_types, "refresh_token"]
        await self.client_store.put(client_info)

    @staticmethod
    def _check_client_metadata_size(client_info: OAuthClientInformationFull) -> None:
        def refuse(description: str) -> RegistrationError:
            return RegistrationError(error="invalid_client_metadata", error_description=description)

        if client_info.client_name is not None and len(client_info.client_name) > MAX_CLIENT_NAME_CHARS:
            raise refuse(f"client_name is longer than {MAX_CLIENT_NAME_CHARS} characters")
        uris = client_info.redirect_uris or []
        if any(len(str(uri)) > MAX_REDIRECT_URI_CHARS for uri in uris):
            raise refuse(f"a redirect_uri is longer than {MAX_REDIRECT_URI_CHARS} characters")
        if len(client_info.model_dump_json().encode()) > MAX_CLIENT_DOCUMENT_BYTES:
            raise refuse(f"client metadata is larger than {MAX_CLIENT_DOCUMENT_BYTES} bytes")

    # -- /authorize -> our own /login -----------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource in self.legacy_resource_urls:
            params = params.model_copy(update={"resource": self.resource_url})
        if params.resource is not None and params.resource != self.resource_url:
            raise AuthorizeError(
                error="invalid_target", error_description=f"unknown resource {params.resource!r}"
            )
        state_limit = MAX_GEMINI_STATE_BYTES if self.is_gemini(client) else MAX_STATE_BYTES
        if params.state is not None and len(params.state.encode()) > state_limit:
            raise AuthorizeError(
                error="invalid_request", error_description=f"state is longer than {state_limit} bytes"
            )
        if not CODE_CHALLENGE_PATTERN.fullmatch(params.code_challenge):
            raise AuthorizeError(
                error="invalid_request", error_description="code_challenge must be 43 base64url characters"
            )
        # Every retained field is now bounded: state, challenge, scopes (only SCOPE exists, so
        # at most one), and the redirect URI and resource, which must match registered values.
        if len(str(params.redirect_uri)) > MAX_REDIRECT_URI_CHARS:
            # Registrations made before the DCR size cap reload unvalidated, and an omitted
            # redirect_uri selects the sole registered one.
            raise AuthorizeError(
                error="invalid_request",
                error_description=f"redirect_uri is longer than {MAX_REDIRECT_URI_CHARS} characters",
            )
        scopes = list(dict.fromkeys(params.scopes or [SCOPE]))
        if scopes != [SCOPE]:
            raise AuthorizeError(error="invalid_scope", error_description=f"only {SCOPE} is supported")
        await self._purge_expired()
        self._make_room_for_pending(client.client_id)
        flow_id = new_token("flow")
        self._pending[flow_id] = PendingAuthorization(
            flow_id=flow_id,
            client_id=client.client_id,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            code_challenge=params.code_challenge,
            state=params.state,
            scopes=scopes,
            resource=params.resource,
            expires_at=self._clock() + PENDING_FLOW_TTL,
        )
        return f"{self.login_base_url}/login?flow={flow_id}"

    def _in_flight(self, client_id: str | None = None) -> int:
        flows = [*self._pending.values(), *self._claimed.values()]
        return sum(1 for p in flows if client_id is None or p.client_id == client_id)

    def _make_room_for_pending(self, client_id: str) -> None:
        """Evicts this client's oldest unclaimed pending logins down to its cap, then refuses if
        its cap (claimed flows included) or the process-wide ceiling is still reached. Dicts keep
        insertion order, so the first match is the oldest."""

        own = [flow_id for flow_id, pending in self._pending.items() if pending.client_id == client_id]
        excess = self._in_flight(client_id) - MAX_PENDING_PER_CLIENT + 1
        for flow_id in own[: max(0, excess)]:
            del self._pending[flow_id]
        if self._in_flight(client_id) >= MAX_PENDING_PER_CLIENT or self._in_flight() >= MAX_PENDING_TOTAL:
            raise AuthorizeError(
                error="temporarily_unavailable",
                error_description="too many sign-ins are in progress; try again in a few minutes",
            )

    def pending_authorization(self, flow_id: str) -> PendingAuthorization:
        pending = self._pending.get(flow_id)
        if pending is None:
            raise LoginFlowError(f"This sign-in link was already used or has expired. {_START_AGAIN}")
        if pending.expires_at < self._clock():
            del self._pending[flow_id]
            raise LoginFlowError(f"This sign-in link has expired. {_START_AGAIN}")
        return pending

    async def complete_login(self, flow_id: str, *, id_token: str, firebase_refresh_token: str) -> str:
        """Verifies `id_token`, stores a grant for its `firebase_refresh_token`, and returns the
        `redirect_uri?code=...&state=...&iss=...` the login page should send the browser to
        next (`iss` is RFC 9207's authorization-response issuer, see `issuer_identification`)."""

        # Claim the flow now: it is single-use, and once claimed neither admission eviction nor a
        # second callback can remove it while the Firebase calls below are awaited. A failure
        # before the grant exists puts it back so the user can retry the same sign-in link.
        pending = self.pending_authorization(flow_id)
        del self._pending[flow_id]
        self._claimed[flow_id] = pending
        try:
            return await self._complete_claimed_login(
                pending, id_token=id_token, firebase_refresh_token=firebase_refresh_token
            )
        except BaseException:
            # The claimed flow held its slot, so it normally fits again and the user can retry the
            # same link. The check is a backstop: if the limits are somehow full, the flow is
            # dropped (not reinserted over the cap) and the user starts sign-in over.
            del self._claimed[flow_id]
            if (
                pending.expires_at >= self._clock()
                and self._in_flight(pending.client_id) < MAX_PENDING_PER_CLIENT
                and self._in_flight() < MAX_PENDING_TOTAL
            ):
                self._pending[flow_id] = pending
            raise
        finally:
            self._claimed.pop(flow_id, None)

    async def _complete_claimed_login(
        self, pending: PendingAuthorization, *, id_token: str, firebase_refresh_token: str
    ) -> str:
        try:
            claims = await verify_id_token(id_token, project_id=self.firebase_project_id, jwks=self.jwks)
        except FirebaseVerificationError as error:
            logger.warning("login: %s", error)
            raise LoginFlowError(_NOT_VERIFIED) from error
        uid = claims["uid"]

        # The posted `firebase_refresh_token` is never itself authenticated (it did not come
        # signed, unlike `id_token`), so a caller could post someone else's refresh token
        # alongside their own valid id_token. Exchange it once here and require the account it
        # actually belongs to match the verified id_token's uid before it is ever stored.
        try:
            exchanged = await firebase_exchange_refresh_token(
                firebase_refresh_token, api_key=self.firebase_api_key, client=self._firebase_http_client
            )
        except ExchangeRefused as error:
            logger.warning("login: the Firebase refresh token was refused")
            raise LoginFlowError(_NOT_VERIFIED) from error
        except ExchangeUnavailable as error:
            logger.warning("login: Firebase token exchange unavailable: %s", error)
            raise LoginFlowError(_GOOGLE_UNAVAILABLE) from error
        if exchanged.user_id != uid:
            logger.warning("login: the posted refresh token belongs to a different account than the ID token")
            raise LoginFlowError(_NOT_VERIFIED)

        initial_refresh_token = new_token("mrt")
        now = self._clock()
        grant = await self.grant_store.create(
            uid=uid,
            client_id=pending.client_id,
            scopes=tuple(pending.scopes),
            resource=pending.resource,
            # Store what the exchange returned: Google may have rotated it in that same call.
            encrypted_refresh_token=encrypt_refresh_token(exchanged.refresh_token, self.encryption_key),
            refresh_token_hash=hash_refresh_token(initial_refresh_token),
            now=now,
        )

        code = new_token("code")
        await self.issued_token_store.put_code(
            StatsPlusAuthorizationCode(
                code=code,
                scopes=pending.scopes,
                expires_at=int(time.time() + AUTH_CODE_TTL.total_seconds()),
                client_id=pending.client_id,
                code_challenge=pending.code_challenge,
                redirect_uri=pending.redirect_uri,
                redirect_uri_provided_explicitly=pending.redirect_uri_provided_explicitly,
                resource=pending.resource,
                subject=uid,
                grant_id=grant.id,
                encrypted_initial_refresh_token=encrypt_refresh_token(
                    initial_refresh_token, self.encryption_key
                ),
            )
        )

        return construct_redirect_uri(
            str(pending.redirect_uri), code=code, state=pending.state, iss=self.issuer
        )

    # -- /token: authorization_code -------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> StatsPlusAuthorizationCode | None:
        return await self.issued_token_store.get_code(authorization_code, now=time.time())

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: StatsPlusAuthorizationCode
    ) -> OAuthToken:
        # The access token is stored before the code is consumed, so a failed write leaves the
        # code exchangeable on retry; a code that was already taken discards the token again.
        try:
            access_token = await self._mint_access_token(
                client_id=client.client_id,
                uid=authorization_code.subject or "",
                scopes=authorization_code.scopes,
                resource=authorization_code.resource,
                grant_id=authorization_code.grant_id,
            )
        except LookupError as error:
            raise TokenError(error="invalid_grant", error_description="grant no longer exists") from error
        try:
            code = await self.issued_token_store.take_code(authorization_code.code, now=time.time())
        except Exception:
            await self._discard_access_token(access_token)
            raise
        if code is None:
            await self._discard_access_token(access_token)
            raise TokenError(error="invalid_grant", error_description="authorization code already used")
        return OAuthToken(
            access_token=access_token.token,
            token_type="Bearer",
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
            scope=" ".join(access_token.scopes),
            refresh_token=decrypt_refresh_token(code.encrypted_initial_refresh_token, self.encryption_key),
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
        await self._purge_expired()
        grant = await self.grant_store.get(refresh_token.grant_id)
        if grant is None:
            raise TokenError(error="invalid_grant", error_description="grant no longer exists")
        # The hash of the token the caller presented, not the grant's current hash: the
        # compare-and-swap this drives at `rotate_refresh_token` is what makes two concurrent
        # refreshes presenting the same MCP refresh token unable to both succeed. Re-reading the
        # grant's hash here would adopt a rotation a concurrent refresh already committed.
        presented_hash = hash_refresh_token(refresh_token.token)

        # Confirm the underlying Firebase credential is still good, rather than only rolling
        # the MCP-issued refresh token: a viewer who disabled or deleted their Google account
        # (or was signed out everywhere) would otherwise keep getting fresh MCP access tokens
        # forever, each one still able to call `/api` with a stale, unusable Firebase identity.
        #
        # This exchange runs *before* the MCP refresh token is rotated (review round 2, RR1): a
        # transient Firebase failure must leave the client's already-stored MCP refresh token
        # usable for the next retry. Rotating first and exchanging second (the previous order)
        # meant a transient failure here still burned the old MCP refresh token, orphaning the
        # grant - the next retry's `load_refresh_token` would already be refusing it.
        firebase_refresh_token = decrypt_refresh_token(grant.encrypted_refresh_token, self.encryption_key)
        try:
            exchanged = await firebase_exchange_refresh_token(
                firebase_refresh_token, api_key=self.firebase_api_key, client=self._firebase_http_client
            )
        except ExchangeRefused as error:
            await self._delete_grant(grant.id)
            raise TokenError(
                error="invalid_grant", error_description="CourtAI sign-in was revoked; sign in again."
            ) from error
        except ExchangeUnavailable as error:
            # Transient: neither the grant nor its MCP refresh token have been touched, so the
            # client's existing refresh token is still good for a retry. `invalid_request`
            # (rather than `invalid_grant`/`invalid_client`) is the token-endpoint error least
            # likely to make a client treat this as permanent and discard that stored token.
            raise TokenError(
                error="invalid_request",
                error_description=f"CourtAI sign-in could not be refreshed right now: {error}",
            ) from error

        encrypted_refresh_token = grant.encrypted_refresh_token
        if exchanged.refresh_token != firebase_refresh_token:
            encrypted_refresh_token = encrypt_refresh_token(exchanged.refresh_token, self.encryption_key)
            await self.grant_store.update_encrypted_refresh_token(grant.id, encrypted_refresh_token)
        # Synced as soon as the store holds the rotated token, not after the MCP exchange below
        # succeeds: if that then fails, a cached provider would keep the superseded token, and
        # Firebase refusing it would delete this still-valid grant (crf04/statsplus#272).
        if self._on_refresh_exchanged is not None:
            self._on_refresh_exchanged(
                grant.id, encrypted_refresh_token, exchanged.id_token, exchanged.expires_in
            )

        # The access token is stored before the refresh token rotates (crf04/statsplus#272): if
        # that write fails, the presented refresh token still resolves for a retry. Rotating first
        # left the client with neither its old refresh token nor a new one.
        try:
            access_token = await self._mint_access_token(
                client_id=client.client_id,
                uid=grant.uid,
                scopes=scopes,
                resource=grant.resource,
                grant_id=grant.id,
            )
        except LookupError as error:
            raise TokenError(error="invalid_grant", error_description="grant no longer exists") from error

        new_refresh_token = new_token("mrt")
        try:
            grant = await self.grant_store.rotate_refresh_token(
                grant.id,
                old_hash=presented_hash,
                new_hash=hash_refresh_token(new_refresh_token),
                now=self._clock(),
            )
        except Exception as error:
            await self._discard_access_token(access_token)
            if isinstance(error, LookupError):
                # Also the compare-and-swap's loser: a concurrent refresh already rotated this
                # hash out from under this one, so the presented (now-stale) MCP refresh token is
                # refused exactly as a reused or unknown one would be, rather than minting a
                # second live refresh token for the same grant.
                raise TokenError(error="invalid_grant", error_description="grant no longer exists") from error
            raise

        return OAuthToken(
            access_token=access_token.token,
            token_type="Bearer",
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
            scope=" ".join(scopes),
            refresh_token=new_refresh_token,
        )

    # -- resource-server side: verifying an access token -----------------

    async def load_access_token(self, token: str) -> StatsPlusAccessToken | None:
        return await self.issued_token_store.get_access_token(token, now=time.time())

    async def revoke_token(self, token: StatsPlusAccessToken | StatsPlusRefreshToken) -> None:
        if isinstance(token, StatsPlusAccessToken):
            await self.issued_token_store.delete_access_token(token.token)
        else:
            await self._delete_grant(token.grant_id)

    # -- helpers -----------------------------------------------------

    async def _delete_grant(self, grant_id: str) -> None:
        """The one path every grant deletion goes through (review round 2, RR6): deletes the
        grant, and with it its access tokens and codes, and, if the caller supplied one, runs
        `on_grant_revoked` so `remote/app.py` drops the grant's cached `StatsPlusAPI`. Before
        this, `revoke_token`'s own refresh-token-revocation path deleted the grant directly, so a
        refresh token revoked through the SDK's own revocation endpoint left that grant's cached
        API client behind."""

        await self.grant_store.delete(grant_id)
        if self._on_grant_revoked is not None:
            await self._on_grant_revoked(grant_id)

    async def _purge_expired(self) -> None:
        """Drops pending logins, authorization codes and access tokens whose TTL has already
        passed, called on `authorize` and on `exchange_refresh_token` (both steady,
        moderate-traffic entry points) so an abandoned flow's entries do not sit forever:
        nothing here previously purged an entry that was created and then never looked up
        again."""

        now = self._clock()
        for flow_id, pending in list(self._pending.items()):
            if pending.expires_at < now:
                del self._pending[flow_id]
        await self.issued_token_store.purge_expired(now=time.time())

    async def _discard_access_token(self, access_token: StatsPlusAccessToken) -> None:
        """Deletes a token minted for a `/token` request that then failed. It never reached the
        client, so if this delete fails too the row only waits out its hour."""

        try:
            await self.issued_token_store.delete_access_token(access_token.token)
        except Exception:
            logger.warning("token: could not discard an access token minted for a failed request")

    async def _mint_access_token(
        self, *, client_id: str, uid: str, scopes: list[str], resource: str | None, grant_id: str
    ) -> StatsPlusAccessToken:
        access_token = StatsPlusAccessToken(
            token=new_token("mat"),
            client_id=client_id,
            scopes=scopes,
            expires_at=int(time.time() + ACCESS_TOKEN_TTL.total_seconds()),
            # A grant made under a legacy URL still names it; the bearer middleware accepts only
            # `resource_url`, so tokens minted from that grant are issued for `resource_url`.
            resource=self.resource_url
            if resource in self.legacy_resource_urls
            else resource or self.resource_url,
            subject=uid,
            uid=uid,
            claims={"grant_id": grant_id},
        )
        await self.issued_token_store.put_access_token(access_token)
        return access_token
