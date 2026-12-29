"""Calling a tool of the MCP server the way an agent's program does."""

from typing import Any

from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, Implementation

from sibyl.server import create_mcp_server

PROGRAM = Implementation(name="claude-code", version="1")


async def ask_tool(tool: str, asked: dict[str, Any]) -> CallToolResult:
    """The answer of a tool. A refusal raises, with the words that the agent reads."""
    async with Client(create_mcp_server(), client_info=PROGRAM) as client:
        answer = await client.call_tool(tool, asked)
    if answer.is_error:
        raise ToolError(answer.content[0].text)
    return answer
