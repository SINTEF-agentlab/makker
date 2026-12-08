"""An MCP server behind OAuth, on a local port, for the sign-in tests.

The authorization server is in-memory and agrees at once: its sign-in page sends
the browser straight back with a code, so a test can stand in for the browser.
Access lasts ``AgreeingProvider.lasts`` seconds; a renewal hands out a new refresh
token and retires the old one, as many servers do.
"""

from __future__ import annotations

import secrets
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


class AgreeingProvider:
    """Registers any client and signs anyone in."""

    lasts = 3600

    def __init__(self) -> None:
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.tokens: dict[str, AccessToken] = {}
        self.refresh: dict[str, RefreshToken] = {}

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        token, renew = secrets.token_hex(16), secrets.token_hex(16)
        self.tokens[token] = AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            # Whole seconds, rounded up: access never ends here before the client expects.
            expires_at=int(time.time()) + self.lasts + 1,
            resource=resource,
        )
        self.refresh[renew] = RefreshToken(token=renew, client_id=client_id, scopes=scopes)
        return OAuthToken(
            access_token=token, token_type="Bearer", expires_in=self.lasts, refresh_token=renew
        )

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.clients[str(client_info.client_id)] = client_info

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        code = secrets.token_hex(8)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [],
            expires_at=time.time() + 300,
            client_id=str(client.client_id),
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, code: str) -> AuthorizationCode | None:
        return self.codes.get(code)

    async def exchange_authorization_code(self, client, code: AuthorizationCode) -> OAuthToken:
        del self.codes[code.code]
        return self._issue(code.client_id, code.scopes, code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes) -> OAuthToken:
        del self.refresh[refresh_token.token]
        return self._issue(refresh_token.client_id, scopes or refresh_token.scopes, None)

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = self.tokens.get(token)
        return access if access and (access.expires_at or 0) > time.time() else None

    async def revoke_token(self, token) -> None:
        self.tokens.pop(getattr(token, "token", ""), None)


@contextmanager
def serve() -> Iterator[tuple[str, AgreeingProvider]]:
    """Run the server; its MCP URL, and its authorization server to inspect."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    provider = AgreeingProvider()
    server = MCPServer(
        "guarded",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=base,
            resource_server_url=f"{base}/mcp",
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(enabled=True),
        ),
    )

    @server.tool()
    def secret() -> str:
        """Only for those signed in."""
        return "signed in"

    app = server.streamable_http_app()
    runner = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    while not runner.started:
        time.sleep(0.02)
    try:
        yield f"{base}/mcp", provider
    finally:
        runner.should_exit = True
        thread.join(5)
