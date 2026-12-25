"""Stable type contracts shared by MCP tool domains."""

from typing import Annotated, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from sibyl_core.models.relations import DECLARABLE_PREDICATE_HELP


class ToolRefusedError(ToolError, ValueError):
    """A call turned down for a reason its caller can act on.

    The SDK passes on the message of a ToolError and hides every other one
    behind "Error executing tool <name>", because the text of an unexpected
    exception can hold a query, a file path or another person's data.
    """


MemoryKind = Literal[
    "episode",
    "decision",
    "plan",
    "idea",
    "claim",
    "artifact",
    "procedure",
    "domain",
    "session",
    "pattern",
    "rule",
]
SaveScope = Annotated[
    Literal["private", "project"] | None,
    Field(
        description=(
            "Who can read the memory: `private` for this account alone, `project` "
            "for every member of the organization. Without it, the project's setting decides."
        )
    ),
]
SynthesisOutputKind = Literal[
    "documentation",
    "report",
    "briefing",
    "roadmap",
    "release_notes",
    "audit_packet",
    "handbook",
    "custom",
]
SynthesisDepthKind = Literal["brief", "standard", "deep"]
DeclaredRelatedTo = Annotated[list[str] | None, Field(description=DECLARABLE_PREDICATE_HELP)]
SynthesisArtifactKind = Literal["markdown", "json"]
