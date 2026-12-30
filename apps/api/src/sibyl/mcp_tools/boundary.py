"""Where MCP tool calls enter: what a caller may read, and what is counted."""

import re
import time
from collections.abc import Mapping
from difflib import get_close_matches
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, TextContent, Tool
from pydantic_core import to_json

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
from sibyl_core.models.memory_scope import MemoryScope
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
_STORES_TEXT = frozenset(
    {
        "add",
        "change_task",
        "cite",
        "correct_memory",
        "crawl_docs",
        "reflect",
        "remember",
        "send_message",
        "synthesis_draft",
    }
)

# What an unknown argument is about, by a word in its name, and what to say instead of
# ignoring it. Once the answer could tell, others may have read the text, or what the
# caller only wanted to see is done.
_NO_TRIAL = "This call has no trial run."
_ABOUT_READERS = ("scope", "visibility", "private", "public", "shared", "audience", "reader")
_SAYS_WHO_READS = "The tools for new memories take `memory_scope`, which says who can read them."
# A message has no such choice.
_EVERYBODY_READS = "Every member of the organization can read a message."
_TOLD_TOO_LATE = {
    **dict.fromkeys(_ABOUT_READERS, _SAYS_WHO_READS),
    **dict.fromkeys(("dry_run", "dryrun", "preview", "simulate"), _NO_TRIAL),
}
# `manage`, which these tools replace, took everything in there.
_NOT_IN_DATA = "What was in it is an argument of its own."
# So `learning` is `learnings`, and `reasoning` is not `reason`.
_LOOKS_LIKE = 0.85

# The keys of the metadata that REST takes the readers from.
_SCOPE_KEYS = frozenset({"memory_scope", "scope_key"})
# The values that say who reads.
_READERS = frozenset(
    {
        *MemoryScope,
        *("org", "organisation", "everyone", "everybody", "anyone", "anybody", "me", "nobody"),
    }
)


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


def _saves(name: str, arguments: dict[str, Any]) -> bool:
    switch = {"reflect": "persist", "synthesis_draft": "remember"}.get(name)
    return name in _STORES_TEXT and (switch is None or bool(arguments.get(switch)))


def _too_late(
    tool: str, argument: str, given: Mapping[str, Any], takes: Mapping[str, Any]
) -> str | None:
    """What to say about an unknown argument that has to be refused, not ignored."""
    value = given[argument]
    for word, why in _TOLD_TOO_LATE.items():
        # `dry_run: false` asks for what happens. `public: false` asks for something else.
        if word in argument.lower() and not (why is _NO_TRIAL and value is False):
            return _EVERYBODY_READS if tool == "send_message" and why is _SAYS_WHO_READS else why
    # These two are about what gets lost, and null says nothing.
    if value is None:
        return None
    if argument == "data" and "action" in takes:
        return _NOT_IN_DATA
    meant = get_close_matches(argument, takes, n=1, cutoff=_LOOKS_LIKE)
    # Whoever sent `content` didn't mean it with `context`.
    return f"Did you mean `{meant[0]}`?" if meant and given.get(meant[0]) is None else None


def _says_who_reads(key: str, value: Any) -> bool:
    words = re.findall("[a-z]+", re.sub("(?<=[a-z])(?=[A-Z])", " ", key).lower())
    if not any(word.removesuffix("s") in _ABOUT_READERS for word in words):
        return False
    if isinstance(value, str):
        return value.strip().lower() in _READERS
    return isinstance(value, bool)


def _refuse_readers_in_metadata(name: str, metadata: Any) -> None:
    """REST takes the scope from the metadata, and a tool would only store it there.

    Every other key is the caller's own, and most that sound like readers are
    about something else, such as `public_url` or a `scope` of "frontend". So
    those count only with a value that says who reads.
    """
    for key, value in metadata.items() if isinstance(metadata, dict) else ():
        if key not in _SCOPE_KEYS and not _says_who_reads(key, value):
            continue
        reason = (
            f"Nothing was done, because `{name}` doesn't read `{key}` in `metadata`. "
            f"{_SAYS_WHO_READS}"
        )
        if key not in _SCOPE_KEYS and isinstance(value, bool):
            reason += " If yours means something else, give it another name."
        raise ToolRefusedError(reason)


def _with_ignored_arguments(result: Any, ignored: list[str], *, is_list: bool) -> Any:
    """Name what was ignored in both halves of an answer, as a client may show only one.

    The text of an answer is its JSON, and stays that. A list has a text for each
    entry, and gets one more.
    """
    if not ignored or not isinstance(result, CallToolResult):
        return result
    note = {"ignored_arguments": ignored}
    answer = {**note, **(result.structured_content or {})}
    text = TextContent(type="text", text=to_json(note if is_list else answer).decode())
    content = [text, *result.content] if is_list else [text]
    return result.model_copy(update={"content": content, "structured_content": answer})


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
            if tool is None:
                # A client can hold on to the list of an older server.
                names = ", ".join(sorted(tool.name for tool in self._tool_manager.list_tools()))
                raise ToolRefusedError(f"Unknown tool: {name}. This server has: {names}.")
            takes = tool.parameters.get("properties", {})
            ignored = [given for given in arguments if given not in takes]
            unheard = [
                f"`{one}`. {why}"
                for one in ignored
                if (why := _too_late(name, one, arguments, takes))
            ]
            if unheard and _saves(name, arguments):
                raise ToolRefusedError(
                    f"Nothing was done, because `{name}` has no parameter {unheard[0]}"
                )
            if _saves(name, arguments):
                # Some clients send an object as JSON in a string. The tool gets
                # the object, so that is what is checked.
                sent = tool.fn_metadata.pre_parse_json(arguments)
                _refuse_readers_in_metadata(name, sent.get("metadata"))
            result = await super().call_tool(name, arguments, context)
            outcome = _outcome(result)
            return _with_ignored_arguments(result, ignored, is_list=tool.fn_metadata.wrap_output)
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
