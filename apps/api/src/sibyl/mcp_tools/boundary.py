"""Where MCP tool calls enter, and what a caller may read when one fails."""

from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from sibyl.auth.memory_targets import RelatedTargetNotFoundError
from sibyl.locks import LockAcquisitionError
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl_core.errors import (
    EntityNotFoundError,
    InvalidTransitionError,
    RevisionConflictError,
    SourceObservationConflictError,
    ValidationError,
    WriteRefusedError,
)
from sibyl_core.services.source_observations import SourceUnavailableError

# Raised below the tools, each with a message written for the person asking.
_READABLE_REFUSALS = (
    EntityNotFoundError,
    InvalidTransitionError,
    RelatedTargetNotFoundError,
    RevisionConflictError,
    SourceObservationConflictError,
    SourceUnavailableError,
    ValidationError,
    WriteRefusedError,
)


def refusal_reason(error: BaseException | None) -> str | None:
    """What to tell the caller about `error`, or None when it is not theirs to read."""
    if isinstance(error, _READABLE_REFUSALS):
        return str(error)
    if isinstance(error, LockAcquisitionError):
        return "The entry is locked by another writer; retry shortly"
    return None


class SibylMCPServer(MCPServer):
    """An MCP server that explains its refusals."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            reason = refusal_reason(exc.__cause__)
            if reason is None:
                raise
            # `exc` names the tool, as the SDK does for a refusal of its own.
            raise ToolRefusedError(f"{exc}: {reason}") from exc.__cause__
