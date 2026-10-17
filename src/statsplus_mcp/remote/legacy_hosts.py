"""Discovery for a connector added from one of this server's earlier URLs.

A client checks that the protected-resource metadata names the URL it connected to
(RFC 9728 §3.3; the MCP SDK's own client refuses to continue otherwise). The SDK serves
one `resource` and points `WWW-Authenticate` at that one metadata URL, so on a request
whose Host is a legacy URL's, this ASGI middleware names the legacy resource in the
metadata and points `WWW-Authenticate` at the legacy host's metadata. The authorization
server stays the current issuer; `StatsPlusAuthProvider` maps the legacy resource the
client then sends to the current one.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"


class LegacyHosts:
    """`issuer_url` is this server's current public URL; `legacy_issuer_urls` its earlier ones."""

    def __init__(self, app: ASGIApp, *, issuer_url: str, legacy_issuer_urls: tuple[str, ...]) -> None:
        self.app = app
        self.current = issuer_url.rstrip("/")
        self.legacy = {urlsplit(url).netloc.lower(): url.rstrip("/") for url in legacy_issuer_urls}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        legacy = self._legacy_url(scope) if scope["type"] == "http" else None
        if legacy is None:
            await self.app(scope, receive, send)
        elif scope["path"] == METADATA_PATH and scope["method"] == "GET":
            await self.app(scope, receive, self._metadata_sender(send, legacy))
        else:
            await self.app(scope, receive, self._challenge_sender(send, legacy))

    def _legacy_url(self, scope: Scope) -> str | None:
        for key, value in scope["headers"]:
            if key == b"host":
                return self.legacy.get(value.decode("latin-1").lower())
        return None

    def _metadata_sender(self, send: Send, legacy: str) -> Send:
        start: Message | None = None
        body = b""

        async def sender(message: Message) -> None:
            nonlocal start, body
            if message["type"] == "http.response.start":
                start = message
                return
            body += message.get("body", b"")
            if message.get("more_body", False):
                return
            assert start is not None
            if start["status"] == 200:
                metadata = json.loads(body)
                metadata["resource"] = f"{legacy}/mcp"
                body = json.dumps(metadata).encode()
            headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        return sender

    def _challenge_sender(self, send: Send, legacy: str) -> Send:
        current_metadata = f"{self.current}{METADATA_PATH}".encode()
        legacy_metadata = f"{legacy}{METADATA_PATH}".encode()

        async def sender(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": [
                        (
                            k,
                            v.replace(current_metadata, legacy_metadata)
                            if k.lower() == b"www-authenticate"
                            else v,
                        )
                        for k, v in message["headers"]
                    ],
                }
            await send(message)

        return sender
