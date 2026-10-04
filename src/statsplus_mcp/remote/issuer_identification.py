"""RFC 9207 authorization-response issuer identification for the SDK's own routes.

ChatGPT sends the stable `https://chatgpt.com/connector_platform_oauth_redirect` only to
an authorization server that advertises `authorization_response_iss_parameter_supported`
and returns `iss` in every authorization response
(https://developers.openai.com/plugins/build/auth). The SDK's discovery document and
`/authorize` error redirects do neither and offer no hook, so this ASGI middleware adds
the flag to discovery and `iss` to every `/authorize` redirect that goes back to a
client's callback. The success response comes from our own `/login/callback`
(`StatsPlusAuthProvider.complete_login`), which adds `iss` itself.
"""

from __future__ import annotations

import json

from mcp.server.auth.provider import construct_redirect_uri
from starlette.types import ASGIApp, Message, Receive, Scope, Send

METADATA_PATH = "/.well-known/oauth-authorization-server"
AUTHORIZE_PATH = "/authorize"


class IssuerIdentification:
    """`issuer` is the discovery document's `issuer`, byte for byte. `login_prefix` is the
    start of our own `/login?flow=...` URL: a redirect there is the hand-off to sign-in, not
    an authorization response, so it gets no `iss`."""

    def __init__(self, app: ASGIApp, *, issuer: str, login_prefix: str) -> None:
        self.app = app
        self.issuer = issuer
        self.login_prefix = login_prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == METADATA_PATH and scope["method"] == "GET":
            await self.app(scope, receive, self._metadata_sender(send))
        elif scope["type"] == "http" and scope["path"] == AUTHORIZE_PATH:
            await self.app(scope, receive, self._authorize_sender(send))
        else:
            await self.app(scope, receive, send)

    def _metadata_sender(self, send: Send) -> Send:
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
                metadata["authorization_response_iss_parameter_supported"] = True
                body = json.dumps(metadata).encode()
            headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        return sender

    def _authorize_sender(self, send: Send) -> Send:
        async def sender(message: Message) -> None:
            if message["type"] == "http.response.start" and 300 <= message["status"] < 400:
                headers = []
                for key, value in message["headers"]:
                    if key.lower() == b"location":
                        location = value.decode("latin-1")
                        if not location.startswith(self.login_prefix):
                            value = construct_redirect_uri(location, iss=self.issuer).encode("latin-1")
                    headers.append((key, value))
                message = {**message, "headers": headers}
            await send(message)

        return sender
