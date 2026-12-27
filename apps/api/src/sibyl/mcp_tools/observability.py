"""Developer observability MCP tools."""

from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import Field

import sibyl.mcp_tools.context as mcp_context
from sibyl.mcp_tools.contracts import READ_ONLY, ToolRefusedError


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

    @mcp.tool(title="Read the server's log", annotations=READ_ONLY)
    async def logs(
        limit: Annotated[int, Field(description="1 to 500.")] = 50,
        service: Annotated[
            str | None, Field(description="The part that wrote the entry, such as api.")
        ] = None,
        level: Annotated[
            str | None,
            Field(description="debug, info, warning or error. Only this level, not those above."),
        ] = None,
    ) -> list[dict[str, Any]]:
        """Read recent entries of the server's log, newest last.

        Only an administrator of the server can call it, and not with an API key that
        is bound to projects or memory spaces. A separate worker keeps its own log.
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
