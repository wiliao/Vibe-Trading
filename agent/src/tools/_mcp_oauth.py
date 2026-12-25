"""FastMCP OAuth providers for MCP server connections.

Lives in its own underscore-prefixed module so tool discovery (which skips
``_``-prefixed modules) and a bare ``import src.tools.mcp`` never pay for the
FastMCP/MCP SDK import. :mod:`src.tools.mcp` imports this module lazily from
:pyattr:`MCPServerAdapter._build_client`, the only place the providers are
constructed.
"""

from __future__ import annotations

import webbrowser
from collections.abc import AsyncGenerator
from typing import Any

import httpx
from fastmcp.client.auth import OAuth
from fastmcp.client.auth.oauth import ClientNotFoundError
from mcp.shared.auth import OAuthMetadata


class _GuardedOAuth(OAuth):
    """FastMCP OAuth that can refuse to start a browser-based authorization flow.

    Non-interactive callers (background pollers, API request handlers, scheduled
    jobs) must never have a browser window opened on the host on their behalf.
    Constructing this provider with ``allow_interactive=False`` turns the
    browser step into a loud ``RuntimeError`` so the caller can tell the user to
    run the explicit connect/reconnect step instead. With
    ``allow_interactive=True`` the provider behaves exactly like
    :class:`fastmcp.client.auth.OAuth`.
    """

    def __init__(self, *args: Any, allow_interactive: bool = True, **kwargs: Any) -> None:
        """Initialize the OAuth provider.

        Args:
            *args: Positional arguments forwarded to ``fastmcp``'s ``OAuth``.
            allow_interactive: When False, ``redirect_handler`` raises instead of
                opening a browser for user consent.
            **kwargs: Keyword arguments forwarded to ``fastmcp``'s ``OAuth``.
        """
        self._allow_interactive = allow_interactive
        super().__init__(*args, **kwargs)

    async def redirect_handler(self, authorization_url: str) -> None:
        """Hand the authorization URL to the user's browser, or refuse to.

        Args:
            authorization_url: Authorization endpoint URL built by the OAuth
                client for user consent.

        Returns:
            None.

        Raises:
            RuntimeError: If this provider was built with
                ``allow_interactive=False``.
        """
        if not self._allow_interactive:
            raise RuntimeError(
                "OAuth authorization required; run the interactive connect/reconnect step"
            )
        await super().redirect_handler(authorization_url)


class _IBKROAuth(_GuardedOAuth):
    """Add the browser headers required by IBKR's OAuth WAF."""

    async def _refresh_token(self) -> httpx.Request:
        if self.context.oauth_metadata is None:
            self.context.oauth_metadata = OAuthMetadata(
                issuer="https://api.ibkr.com",
                authorization_endpoint="https://api.ibkr.com/oauth2/authorize",
                token_endpoint="https://api.ibkr.com/oauth2/api/v1/token",
                registration_endpoint="https://api.ibkr.com/oauth2/register",
            )
        return await super()._refresh_token()

    async def _initialize(self) -> None:
        await super()._initialize()
        client_info = self.context.client_info
        registered_redirects = {
            str(uri) for uri in (getattr(client_info, "redirect_uris", None) or [])
        }
        current_redirect = str(self.context.client_metadata.redirect_uris[0])
        if (
            client_info is not None
            and self._static_client_info is None
            and registered_redirects
            and current_redirect not in registered_redirects
        ):
            await self.token_storage_adapter.clear()
            self.context.client_info = None
            self.context.current_tokens = None
            self.context.token_expiry_time = None

    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        flow = super().async_auth_flow(request)
        response = None
        try:
            while True:
                try:
                    oauth_request = await flow.asend(response)
                except StopAsyncIteration:
                    break
                if oauth_request.url.host == "api.ibkr.com":
                    oauth_request.headers["User-Agent"] = "Mozilla/5.0"
                    if not oauth_request.url.path.startswith("/v1/api/mcp"):
                        oauth_request.headers["Accept"] = "application/json"
                    if oauth_request.url.path == "/oauth2/register":
                        oauth_request.headers["Origin"] = "https://api.ibkr.com"
                response = yield oauth_request
        finally:
            await flow.aclose()

    async def redirect_handler(self, authorization_url: str) -> None:
        if not self._allow_interactive:
            await super().redirect_handler(authorization_url)
            return
        async with self.httpx_client_factory() as client:
            response = await client.get(
                authorization_url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "application/json",
                },
                follow_redirects=False,
            )
        if response.status_code == 400:
            raise ClientNotFoundError(
                "OAuth client not found - cached credentials may be stale"
            )
        if response.status_code not in (200, 301, 302, 303, 307, 308):
            raise RuntimeError(
                f"Unexpected authorization response: {response.status_code}"
            )
        webbrowser.open(authorization_url)