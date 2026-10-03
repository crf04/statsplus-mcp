from __future__ import annotations

import pytest

from statsplus_mcp.remote.crypto import (
    ConfigurationError,
    decrypt_refresh_token,
    encrypt_refresh_token,
    hash_refresh_token,
    load_encryption_key,
)


def test_encrypt_then_decrypt_round_trips(monkeypatch: pytest.MonkeyPatch) -> None:
    key = load_encryption_key(_env(monkeypatch))
    blob = encrypt_refresh_token("a-firebase-refresh-token", key)
    assert blob != b"a-firebase-refresh-token"
    assert decrypt_refresh_token(blob, key) == "a-firebase-refresh-token"


def test_load_encryption_key_requires_the_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STATSPLUS_GRANT_ENCRYPTION_KEY", raising=False)
    with pytest.raises(ConfigurationError):
        load_encryption_key()


def test_hash_refresh_token_is_deterministic_and_not_reversible() -> None:
    first = hash_refresh_token("mcp-refresh-token-1")
    second = hash_refresh_token("mcp-refresh-token-1")
    assert first == second
    assert "mcp-refresh-token-1" not in first
    assert hash_refresh_token("mcp-refresh-token-2") != first


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet

    monkeypatch.setenv("STATSPLUS_GRANT_ENCRYPTION_KEY", Fernet.generate_key().decode())
