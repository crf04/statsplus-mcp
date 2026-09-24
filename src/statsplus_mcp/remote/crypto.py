"""Encrypting the stored Firebase refresh token and hashing MCP refresh tokens at rest.

A grant's Firebase refresh token is a long-lived credential for the viewer's
StatsPlus account, so it is never stored in the clear (crf04/statsplus-mcp#3). The
MCP's own rotating refresh token is hashed instead of encrypted: the MCP never
needs to read it back, only to compare what a client presents.
"""

from __future__ import annotations

import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken

# Re-exported: `statsplus_mcp.api.ConfigurationError` is the one `ConfigurationError`
# the server catches (see server.py's dispatch); this module used to define its own,
# which that catch never matched.
from statsplus_mcp.api import ConfigurationError

ENV_VAR = "STATSPLUS_GRANT_ENCRYPTION_KEY"

__all__ = [
    "ENV_VAR",
    "ConfigurationError",
    "DecryptionError",
    "decrypt_refresh_token",
    "encrypt_refresh_token",
    "hash_refresh_token",
    "load_encryption_key",
]


class DecryptionError(RuntimeError):
    """The stored blob could not be decrypted with the configured key."""


def load_encryption_key(value: str | None = None) -> bytes:
    """`value` defaults to the `STATSPLUS_GRANT_ENCRYPTION_KEY` env var: a Fernet key
    (32 url-safe base64-encoded bytes, e.g. `Fernet.generate_key()`)."""

    key = value if value is not None else os.environ.get(ENV_VAR, "")
    if not key.strip():
        raise ConfigurationError(f"Set {ENV_VAR} to a Fernet key (Fernet.generate_key()).")
    return key.strip().encode()


def encrypt_refresh_token(refresh_token: str, key: bytes) -> bytes:
    return Fernet(key).encrypt(refresh_token.encode())


def decrypt_refresh_token(blob: bytes, key: bytes) -> str:
    try:
        return Fernet(key).decrypt(blob).decode()
    except InvalidToken as error:
        raise DecryptionError("Stored refresh token could not be decrypted with this key.") from error


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
