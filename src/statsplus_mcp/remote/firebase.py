"""Firebase on the remote path: verifying a viewer's ID token, plus the JWKS it's
checked against.

No Firebase Admin service account (crf04/statsplus#81): an ID token is verified
against Google's public certs (JWKS) here. The refresh-token exchange itself
(`exchange_refresh_token` and its error types) lives in
`statsplus_mcp.firebase_tokens`, shared with `auth_local.py`'s owner token; this
module re-exports it so existing imports of `statsplus_mcp.remote.firebase` keep
working.
"""

from __future__ import annotations

import time
from typing import Any, Protocol

import httpx
import jwt
from jwt.algorithms import RSAAlgorithm

from statsplus_mcp.firebase_tokens import (
    SECURE_TOKEN_URL,
    ExchangeError,
    ExchangeRefused,
    ExchangeResult,
    ExchangeUnavailable,
    exchange_refresh_token,
)

GOOGLE_JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
DEFAULT_JWKS_CACHE_SECONDS = 60 * 60

# Kept as aliases so the modules and tests that already import these names from
# here (rather than from `statsplus_mcp.firebase_tokens`) keep working.
FirebaseExchangeError = ExchangeError
FirebaseExchangeRefused = ExchangeRefused
FirebaseExchangeUnavailable = ExchangeUnavailable

__all__ = [
    "DEFAULT_JWKS_CACHE_SECONDS",
    "GOOGLE_JWKS_URL",
    "SECURE_TOKEN_URL",
    "ExchangeResult",
    "FirebaseExchangeError",
    "FirebaseExchangeRefused",
    "FirebaseExchangeUnavailable",
    "FirebaseVerificationError",
    "GoogleJWKS",
    "JWKSSource",
    "StaticJWKS",
    "exchange_refresh_token",
    "verify_id_token",
]


class FirebaseVerificationError(RuntimeError):
    """An ID token failed verification. The message never contains the token."""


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
