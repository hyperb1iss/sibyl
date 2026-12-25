"""Developer observability MCP tools."""

from typing import Any

from mcp.server import MCPServer

import sibyl.mcp_tools.context as mcp_context
from sibyl.mcp_tools.contracts import ToolRefusedError


def require_server_admin(ctx: mcp_context.McpContext) -> None:
    """Require the server's administrator, as the REST log routes do.

    The log buffer holds every organization's entries, and every user owns a
    personal organization, so an organization role gates nothing here.
    """
    if ctx.authority is None or ctx.authority.user.is_admin is not True:
        raise ToolRefusedError("Server administrator required for log access")
    mcp_context.refuse_bound_key(ctx, "Reading the server's log")


def register_observability_tools(mcp: MCPServer) -> None:
    """Register observability tools for the server's administrator."""

    @mcp.tool()
    async def logs(
        limit: int = 50,
        service: str | None = None,
        level: str | None = None,
    ) -> list[dict[str, Any]]:
        """Get recent server logs for debugging and development.

        Returns log entries from the server's in-memory ring buffer.
        Useful for debugging issues without needing direct server access.

        Only the server's administrator can call it, and not with an API key that
        is bound to projects or memory spaces.

        Args:
            limit: Maximum entries to return (default 50, max 500)
            service: Filter by service name. A separate worker logs on its own host
            level: Filter by log level (debug, info, warning, error)

        Returns:
            List of log entries with timestamp, service, level, event, context

        Examples:
            logs()                    # Last 50 entries
            logs(limit=100)           # Last 100 entries
            logs(level="error")       # Errors only
        """
        from sibyl_core.logging import LogBuffer

        # Require auth context
        ctx = await mcp_context.require_context()

        require_server_admin(ctx)

        # Clamp limit
        limit = min(max(1, limit), 500)

        # Get logs from buffer
        buffer = LogBuffer.get()
        entries = buffer.tail(n=limit, service=service, level=level)
        return [e.to_dict() for e in entries]
