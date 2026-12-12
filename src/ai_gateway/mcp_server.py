"""MCP server exposing read-only platform tools to AI clients (Claude, Copilot, IDE agents).

Clients connect to /mcp with the same EntraID bearer token as the API (scope
Assistant.Ask). Every tool runs as the calling user, so results are filtered by
the user's roles exactly as in the web UI.
"""

import contextvars
import json
import uuid
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer
from starlette.types import ASGIApp, Receive, Scope, Send

from ai_gateway.assistant import Assistant
from ai_gateway.auth import (
    AuthenticationError,
    AuthorizationError,
    EntraTokenValidator,
    bearer_token,
    require_user_scope,
)
from ai_gateway.logging_config import get_logger
from ai_gateway.metrics import REQUESTS
from ai_gateway.models import User
from ai_gateway.rate_limit import RateLimiter
from ai_gateway.retriever import HybridRetriever
from ai_gateway.usage import UsageStore

logger = get_logger(__name__)

_current_user: contextvars.ContextVar[User] = contextvars.ContextVar("mcp_current_user")
EXCERPT_CHARS = 1200


class McpLimitError(Exception):
    """Raised inside a tool when the caller is over the rate limit or the daily budget."""


def build_mcp_server(
    assistant: Assistant, retriever: HybridRetriever, usage: UsageStore, rate_limiter: RateLimiter
) -> MCPServer:
    """Create the MCP server and its tools.

    Tools apply the same per-user rate limit and daily token budget as the web API.
    """
    server: MCPServer = MCPServer(
        name="data-platform-assistant",
        instructions=(
            "Tools for the data platform documentation. Results only include documents "
            "the signed-in user is allowed to read."
        ),
    )

    @server.tool(description="Search the data platform documentation and return the most relevant excerpts.")
    async def search_platform_docs(query: str) -> list[dict[str, str]]:
        user = _current_user.get()
        if not rate_limiter.allow(user.object_id):
            raise McpLimitError("Too many requests, please wait a minute")
        results = await anyio.to_thread.run_sync(retriever.retrieve, query, user.readable_roles())
        return [
            {
                "title": result.chunk.title,
                "section": result.chunk.heading,
                "url": result.chunk.url,
                "excerpt": result.chunk.content[:EXCERPT_CHARS],
            }
            for result in results
        ]

    @server.tool(description="Ask the data platform assistant a question; returns an answer with cited sources.")
    async def ask_platform_assistant(question: str) -> dict[str, Any]:
        user = _current_user.get()
        if not rate_limiter.allow(user.object_id):
            raise McpLimitError("Too many requests, please wait a minute")
        budget = await anyio.to_thread.run_sync(usage.check_budget, user.object_id)
        if not budget.allowed:
            raise McpLimitError(budget.reason)

        request_id = str(uuid.uuid4())
        outcome = await anyio.to_thread.run_sync(assistant.answer, question, user, request_id)
        await anyio.to_thread.run_sync(usage.record, user.object_id, outcome.input_tokens, outcome.output_tokens)
        REQUESTS.labels(endpoint="mcp_ask", outcome=outcome.outcome).inc()
        return outcome.response.model_dump()

    return server


class McpAuthMiddleware:
    """ASGI middleware that validates the EntraID token before any MCP request is handled."""

    def __init__(self, app: ASGIApp, validator: EntraTokenValidator | None, local_user: User) -> None:
        self._app = app
        self._validator = validator
        self._local_user = local_user

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        try:
            user = self._authenticate(scope)
        except (AuthenticationError, AuthorizationError) as error:
            logger.info("mcp_auth_rejected", reason=str(error))
            status = 403 if isinstance(error, AuthorizationError) else 401
            await self._reject(send, status)
            return

        token = _current_user.set(user)
        try:
            await self._app(scope, receive, send)
        finally:
            _current_user.reset(token)

    def _authenticate(self, scope: Scope) -> User:
        """Return the user for the request's bearer token."""
        if self._validator is None:
            return self._local_user
        headers = {key.decode().lower(): value.decode() for key, value in scope.get("headers", [])}
        user = self._validator.validate(bearer_token(headers.get("authorization")))
        require_user_scope(user, self._validator.required_scope)
        return user

    @staticmethod
    async def _reject(send: Send, status: int) -> None:
        """Send a JSON error response."""
        body = json.dumps({"detail": "Invalid or missing access token"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")],
            }
        )
        await send({"type": "http.response.body", "body": body})
