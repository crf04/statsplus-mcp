"""Firebase on the remote path: verifying a viewer's ID token and refreshing it.

No Firebase Admin service account (crf04/statsplus#81): an ID token is verified
against Google's public certs (JWKS) instead, and a stored refresh token is
exchanged at `securetoken.googleapis.com` exactly as `auth_local.py` does for the
owner, but once per grant rather than once per process.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import jwt
from jwt.algorithms import RSAAlgorithm

SECURE_TOKEN_URL = "https://securetoken.googleapis.com/v1/token"
GOOGLE_JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
DEFAULT_JWKS_CACHE_SECONDS = 60 * 60


class FirebaseVerificationError(RuntimeError):
    """An ID token failed verification. The message never contains the token."""


class FirebaseExchangeError(RuntimeError):
    """A refresh-token exchange failed."""


class FirebaseExchangeRefused(FirebaseExchangeError):
    """Google explicitly rejected the refresh token (disabled/deleted user, revoked grant).

    The caller should treat this as `invalid_grant` and delete the grant.
    """


class FirebaseExchangeUnavailable(FirebaseExchangeError):
    """The exchange could not be completed (network error or an upstream 5xx).

    Transient, unlike `FirebaseExchangeRefused`: the caller should NOT delete the
    grant for this, only fail the current call.
    """


class JWKSSource(Protocol):
    async def keys(self) -> dict[str, dict[str, Any]]:
        """Maps a JWK `kid` to its JWK object."""


class StaticJWKS:
    """A fixed key set, for tests."""

    def __init__(self, keys: dict[str, dict[str, Any]]) -> None:
        self._keys = keys

    async def keys(self) -> dict[str, dict[str, Any]]:
        return self._keys


class GoogleJWKS:
    """Fetches and caches Google's Secure Token service public keys."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Any = time.monotonic,
        cache_seconds: int = DEFAULT_JWKS_CACHE_SECONDS,
    ) -> None:
        self._client = client
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._cached: dict[str, dict[str, Any]] | None = None
        self._cached_at = 0.0

    async def keys(self) -> dict[str, dict[str, Any]]:
        now = self._clock()
        if self._cached is not None and now - self._cached_at < self._cache_seconds:
            return self._cached
        client = self._client or httpx.AsyncClient(timeout=15)
        try:
            response = await client.get(GOOGLE_JWKS_URL)
        finally:
            if self._client is None:
                await client.aclose()
        response.raise_for_status()
        body = response.json()
        self._cached = {key["kid"]: key for key in body["keys"]}
        self._cached_at = now
        return self._cached


async def verify_id_token(
    id_token: str, *, project_id: str, jwks: JWKSSource, leeway_seconds: int = 30
) -> dict[str, Any]:
    """Verifies a Firebase ID token per
    https://firebase.google.com/docs/auth/admin/verify-id-tokens#verify_id_tokens_using_a_third-party_jwt_library,
    without an Admin service account. Returns the token's claims, with `uid` set from `sub`.
    """

    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.InvalidTokenError as error:
        raise FirebaseVerificationError("ID token header could not be read.") from error
    kid = header.get("kid")
    if not kid:
        raise FirebaseVerificationError("ID token has no `kid`.")
    keys = await jwks.keys()
    jwk = keys.get(kid)
    if jwk is None:
        raise FirebaseVerificationError("ID token was signed by a key not in Google's current key set.")
    try:
        public_key = RSAAlgorithm.from_jwk(jwk)
    except (jwt.InvalidKeyError, ValueError) as error:
        raise FirebaseVerificationError("Google's JWK could not be parsed.") from error

    try:
        claims = jwt.decode(
            id_token,
            key=public_key,
            algorithms=["RS256"],
            audience=project_id,
            issuer=f"https://securetoken.google.com/{project_id}",
            leeway=leeway_seconds,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.InvalidTokenError as error:
        raise FirebaseVerificationError(f"ID token failed verification: {type(error).__name__}.") from error

    if not claims.get("sub"):
        raise FirebaseVerificationError("ID token has no `sub`.")
    claims["uid"] = claims["sub"]
    return claims


@dataclass(frozen=True)
class ExchangeResult:
    id_token: str
    refresh_token: str
    expires_in: int


async def exchange_refresh_token(
    refresh_token: str, *, api_key: str, client: httpx.AsyncClient | None = None
) -> ExchangeResult:
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15)
    try:
        try:
            response = await http.post(
                SECURE_TOKEN_URL,
                params={"key": api_key},
                data={"grant_type": "refresh_token", "refresh_token": refresh_token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as error:
            raise FirebaseExchangeUnavailable(
                f"Firebase token exchange failed: {type(error).__name__}."
            ) from error
    finally:
        if owns_client:
            await http.aclose()

    if response.status_code == 400:
        raise FirebaseExchangeRefused(f"Firebase refused the refresh token ({_error_code(response)}).")
    if response.status_code >= 400:
        raise FirebaseExchangeUnavailable(f"Firebase token exchange returned {response.status_code}.")

    try:
        body = response.json()
    except ValueError as error:
        raise FirebaseExchangeUnavailable(
            "Firebase token exchange returned a response that is not JSON."
        ) from error
    if not isinstance(body, dict) or not body.get("id_token") or not body.get("refresh_token"):
        raise FirebaseExchangeUnavailable("Firebase token exchange returned an unexpected response.")
    try:
        expires_in = int(body.get("expires_in", 3600))
    except (TypeError, ValueError):
        expires_in = 3600
    return ExchangeResult(
        id_token=body["id_token"], refresh_token=body["refresh_token"], expires_in=expires_in
    )


def _error_code(response: httpx.Response) -> str:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return "unreadable error"
    if isinstance(error, dict):
        return str(error.get("message", "unknown error"))
    return str(error or "unknown error")
