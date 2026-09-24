from __future__ import annotations

import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from statsplus_mcp.remote.firebase import (
    FirebaseExchangeRefused,
    FirebaseExchangeUnavailable,
    FirebaseVerificationError,
    StaticJWKS,
    exchange_refresh_token,
    verify_id_token,
)

PROJECT_ID = "statsplus-test"
ISSUER = f"https://securetoken.google.com/{PROJECT_ID}"


@pytest.fixture
def keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def _jwk(kid: str, public_key) -> dict:
    from jwt.algorithms import RSAAlgorithm

    jwk = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk["kid"] = kid
    jwk["alg"] = "RS256"
    jwk["use"] = "sig"
    return jwk


def _token(
    private_key, kid: str, *, uid: str = "uid-1", aud: str = PROJECT_ID, iss: str = ISSUER, **claims
) -> str:
    now = int(time.time())
    payload = {
        "iss": iss,
        "aud": aud,
        "sub": uid,
        "user_id": uid,
        "iat": now,
        "exp": now + 3600,
        "auth_time": now,
        **claims,
    }
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": kid})


@pytest.mark.anyio
async def test_verify_id_token_accepts_a_genuine_token(keypair) -> None:
    private_key, public_key = keypair
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    token = _token(private_key, "key-1")

    claims = await verify_id_token(token, project_id=PROJECT_ID, jwks=jwks)

    assert claims["uid"] == "uid-1"


@pytest.mark.anyio
async def test_verify_id_token_refuses_wrong_audience(keypair) -> None:
    private_key, public_key = keypair
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    token = _token(private_key, "key-1", aud="someone-elses-project")

    with pytest.raises(FirebaseVerificationError):
        await verify_id_token(token, project_id=PROJECT_ID, jwks=jwks)


@pytest.mark.anyio
async def test_verify_id_token_refuses_wrong_issuer(keypair) -> None:
    private_key, public_key = keypair
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    token = _token(private_key, "key-1", iss="https://evil.example/not-firebase")

    with pytest.raises(FirebaseVerificationError):
        await verify_id_token(token, project_id=PROJECT_ID, jwks=jwks)


@pytest.mark.anyio
async def test_verify_id_token_refuses_expired_token(keypair) -> None:
    private_key, public_key = keypair
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": ISSUER,
            "aud": PROJECT_ID,
            "sub": "uid-1",
            "user_id": "uid-1",
            "iat": now - 7200,
            "exp": now - 3600,
            "auth_time": now - 7200,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "key-1"},
    )

    with pytest.raises(FirebaseVerificationError):
        await verify_id_token(token, project_id=PROJECT_ID, jwks=jwks)


@pytest.mark.anyio
async def test_verify_id_token_refuses_a_key_not_in_the_jwks(keypair) -> None:
    private_key, public_key = keypair
    jwks = StaticJWKS({"a-different-key": _jwk("a-different-key", public_key)})
    token = _token(private_key, "key-1")

    with pytest.raises(FirebaseVerificationError):
        await verify_id_token(token, project_id=PROJECT_ID, jwks=jwks)


@pytest.mark.anyio
async def test_verify_id_token_refuses_a_token_signed_by_a_different_key(keypair) -> None:
    _private_key, public_key = keypair
    other_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwks = StaticJWKS({"key-1": _jwk("key-1", public_key)})
    # Signed with a different private key, but claims the same kid.
    now = int(time.time())
    token = jwt.encode(
        {"iss": ISSUER, "aud": PROJECT_ID, "sub": "uid-1", "user_id": "uid-1", "iat": now, "exp": now + 3600},
        other_private_key,
        algorithm="RS256",
        headers={"kid": "key-1"},
    )

    with pytest.raises(FirebaseVerificationError):
        await verify_id_token(token, project_id=PROJECT_ID, jwks=jwks)


def _transport(handler):
    return httpx.MockTransport(handler)


@pytest.mark.anyio
async def test_exchange_refresh_token_returns_the_new_id_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["key"] == "web-api-key"
        return httpx.Response(
            200,
            json={
                "id_token": "new-id-token",
                "refresh_token": "rotated-refresh-token",
                "expires_in": "3600",
            },
        )

    client = httpx.AsyncClient(transport=_transport(handler))
    result = await exchange_refresh_token("old-refresh-token", api_key="web-api-key", client=client)

    assert result.id_token == "new-id-token"
    assert result.refresh_token == "rotated-refresh-token"
    assert result.expires_in == 3600


@pytest.mark.anyio
async def test_exchange_refresh_token_raises_refused_on_400() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 400, "message": "TOKEN_EXPIRED"}})

    client = httpx.AsyncClient(transport=_transport(handler))
    with pytest.raises(FirebaseExchangeRefused):
        await exchange_refresh_token("old-refresh-token", api_key="web-api-key", client=client)


@pytest.mark.anyio
async def test_exchange_refresh_token_raises_unavailable_on_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = httpx.AsyncClient(transport=_transport(handler))
    with pytest.raises(FirebaseExchangeUnavailable):
        await exchange_refresh_token("old-refresh-token", api_key="web-api-key", client=client)


@pytest.mark.anyio
async def test_exchange_refresh_token_raises_unavailable_on_5xx() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream is down")

    client = httpx.AsyncClient(transport=_transport(handler))
    with pytest.raises(FirebaseExchangeUnavailable):
        await exchange_refresh_token("old-refresh-token", api_key="web-api-key", client=client)
