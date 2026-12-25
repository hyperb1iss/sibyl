"""Where MCP tool calls enter: what a caller may read, and what is counted."""

import time
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import Tool

from sibyl.api.stored_text import refuse_unreadable_text
from sibyl.auth.memory_targets import RelatedTargetNotFoundError, ReplacementRefusedError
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
from sibyl_core.observability import elapsed_ms, telemetry_registry
from sibyl_core.services.source_observations import SourceUnavailableError

# Raised below the tools, each with a message written for the person asking.
_READABLE_REFUSALS = (
    EntityNotFoundError,
    InvalidTransitionError,
    RelatedTargetNotFoundError,
    ReplacementRefusedError,
    RevisionConflictError,
    SourceObservationConflictError,
    SourceUnavailableError,
    ValidationError,
    WriteRefusedError,
)

# The tools that save what they are sent. The others may be asked anything.
_STORES_TEXT = frozenset({"add", "manage", "reflect", "remember", "synthesis_draft"})


def refusal_reason(error: BaseException | None) -> str | None:
    """What to tell the caller about `error`, or None when it is not theirs to read."""
    if isinstance(error, _READABLE_REFUSALS):
        return str(error)
    if isinstance(error, LockAcquisitionError):
        return "The entry is locked by another writer; retry shortly"
    return None


def _outcome(result: Any) -> str:
    """Tools that answer `success: false` did not do what was asked."""
    answer = getattr(result, "structured_content", None)
    if not isinstance(answer, dict) or answer.get("success") is not False:
        return "ok"
    return "error" if answer.get("failure") == "unfinished" else "refused"


def _without_generated_titles(schema: Any) -> Any:
    """A tool's schema without the titles that pydantic makes from its names.

    "Entity Ids" says no more than `entity_ids`, and every client pays for it
    in every conversation. A parameter named `title` has a schema for a value,
    not text, so it stays.
    """
    if isinstance(schema, list):
        return [_without_generated_titles(part) for part in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: _without_generated_titles(part)
        for key, part in schema.items()
        if key != "title" or not isinstance(part, str)
    }


class SibylMCPServer(MCPServer):
    """An MCP server that explains its refusals and counts its tool calls."""

    async def list_tools(self) -> list[Tool]:
        return [
            tool.model_copy(
                update={
                    "input_schema": _without_generated_titles(tool.input_schema),
                    "output_schema": _without_generated_titles(tool.output_schema),
                }
            )
            for tool in await super().list_tools()
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        started_at = time.perf_counter()
        outcome = "cancelled"
        tool = self._tool_manager.get_tool(name)
        try:
            if tool is not None and name in _STORES_TEXT:
                # Some clients send an object as JSON in a string. The tool gets
                # the object, so that is what is checked.
                refuse_unreadable_text(tool.fn_metadata.pre_parse_json(arguments))
            result = await super().call_tool(name, arguments, context)
            outcome = _outcome(result)
            return result
        except UnexpectedToolError as exc:
            reason = refusal_reason(exc.__cause__)
            outcome = "error" if reason is None else "refused"
            if reason is None:
                raise
            # `exc` names the tool, as the SDK does for a refusal of its own.
            raise ToolRefusedError(f"{exc}: {reason}") from exc.__cause__
        except WriteRefusedError as exc:
            outcome = "refused"
            raise ToolRefusedError(str(exc)) from exc
        except ToolError:
            outcome = "refused"
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            # The name comes from the caller, so an unknown one is not a label.
            telemetry_registry().record_tool_call(
                tool=name if tool is not None else "unknown",
                status=outcome,
                duration_ms=elapsed_ms(started_at),
            )
