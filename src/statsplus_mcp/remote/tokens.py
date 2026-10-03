"""Random token generation, shared by the authorization code, access and refresh tokens."""

from __future__ import annotations

import secrets


def new_token(prefix: str) -> str:
    """`prefix` labels the token by kind for easier operator log-reading; it carries no meaning."""

    return f"{prefix}_{secrets.token_urlsafe(32)}"
