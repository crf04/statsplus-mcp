"""The owner-token exchange, fully mocked: no test reaches Google."""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest

from statsplus_mcp.auth_local import SECURE_TOKEN_URL, AuthError, FirebaseTokenProvider

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def google(responses: list[httpx.Response]):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[min(len(seen), len(responses)) - 1]

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


def token_response(token: str, refresh: str = "refresh-2", expires: str = "3600") -> httpx.Response:
    return httpx.Response(200, json={"id_token": token, "refresh_token": refresh, "expires_in": expires})


async def test_exchanges_the_refresh_token_form_encoded():
    client, seen = google([token_response("id-1")])
    provider = FirebaseTokenProvider("web-key", "refresh-1", client=client)
    assert await provider.token() == "id-1"
    request = seen[0]
    assert str(request.url).startswith(SECURE_TOKEN_URL)
    assert request.url.params["key"] == "web-key"
    assert request.method == "POST"
    assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["refresh-1"],
    }


async def test_caches_for_about_55_minutes_then_refreshes_with_the_rotated_token():
    clock = Clock()
    client, seen = google([token_response("id-1", refresh="refresh-2"), token_response("id-2")])
    provider = FirebaseTokenProvider("web-key", "refresh-1", client=client, clock=clock)

    assert await provider.token() == "id-1"
    clock.now += 54 * 60
    assert await provider.token() == "id-1"
    assert len(seen) == 1

    clock.now += 2 * 60  # 56 minutes after the exchange
    assert await provider.token() == "id-2"
    assert len(seen) == 2
    assert parse_qs(seen[1].content.decode())["refresh_token"] == ["refresh-2"]


async def test_invalidate_forces_a_new_exchange():
    client, seen = google([token_response("id-1"), token_response("id-2")])
    provider = FirebaseTokenProvider("web-key", "refresh-1", client=client)
    await provider.token()
    provider.invalidate("id-1")
    assert await provider.token() == "id-2"
    assert len(seen) == 2


async def test_invalidating_a_stale_token_keeps_the_newer_one():
    client, seen = google([token_response("id-1"), token_response("id-2")])
    provider = FirebaseTokenProvider("web-key", "refresh-1", client=client)
    await provider.token()
    provider.invalidate("id-1")
    assert await provider.token() == "id-2"
    provider.invalidate("id-1")  # a late 401 for the old token
    assert await provider.token() == "id-2"
    assert len(seen) == 2


async def test_a_non_json_success_is_an_auth_error():
    client, _ = google([httpx.Response(200, text="<html>captive portal</html>")])
    provider = FirebaseTokenProvider("web-key", "refresh-1", client=client)
    with pytest.raises(AuthError, match="not JSON"):
        await provider.token()


async def test_a_refused_exchange_raises_without_leaking_secrets():
    client, _ = google([httpx.Response(400, json={"error": {"message": "INVALID_REFRESH_TOKEN"}})])
    provider = FirebaseTokenProvider("web-key", "super-secret-refresh", client=client)
    with pytest.raises(AuthError) as caught:
        await provider.token()
    assert "INVALID_REFRESH_TOKEN" in str(caught.value)
    assert "super-secret-refresh" not in str(caught.value)
    assert "web-key" not in str(caught.value)


@pytest.mark.parametrize(
    "body", [["super-secret-refresh", "web-key"], "super-secret-refresh web-key", 401, None]
)
async def test_a_refused_exchange_with_a_non_object_body_is_an_auth_error(body):
    client, _ = google([httpx.Response(400, json=body)])
    provider = FirebaseTokenProvider("web-key", "super-secret-refresh", client=client)
    with pytest.raises(AuthError) as caught:
        await provider.token()
    assert str(caught.value) == "Firebase token exchange was refused (400 unreadable error)."
    assert "super-secret-refresh" not in str(caught.value)
    assert "web-key" not in str(caught.value)


def test_missing_configuration_is_reported(monkeypatch):
    monkeypatch.delenv("STATSPLUS_FIREBASE_API_KEY", raising=False)
    monkeypatch.delenv("STATSPLUS_FIREBASE_REFRESH_TOKEN", raising=False)
    with pytest.raises(AuthError, match="STATSPLUS_FIREBASE_REFRESH_TOKEN"):
        FirebaseTokenProvider.from_env()
