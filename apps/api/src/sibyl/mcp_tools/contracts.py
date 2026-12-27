"""Stable type contracts shared by MCP tool domains."""

from typing import Annotated, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field


class ToolRefusedError(ToolError, ValueError):
    """A call turned down for a reason its caller can act on.

    The SDK passes on the message of a ToolError and hides every other one
    behind "Error executing tool <name>", because the text of an unexpected
    exception can hold a query, a file path or another person's data.
    """


# What a client is told about a tool before it calls it. The protocol assumes that
# a tool deletes things and reaches the internet unless it says otherwise, so each
# tool answers all four. They are hints: a client may show them or ask because of
# them, and nothing is allowed or forbidden by one.
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
# A save can hide the entry that it supersedes, and the same save again can add a
# second record.
SAVES = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)

LIST_PROJECTS = 'explore(mode="list", types=["project"])'
PROJECT_REQUIRED_TO_READ = (
    "Memory retrieval reads one project. Pass project=<id>, or all_projects=true to read "
    f"every project you can access. {LIST_PROJECTS} lists them."
)
PROJECT_REQUIRED_TO_SAVE = (
    f"Project is required: pass project=<id>. {LIST_PROJECTS} lists the ones you can access."
)

# A pack ends with advice, and the one for the command line tells an agent to save
# things as they come up. In a chat, saving is up to the person.
AFTER_CONTEXT = (
    "Memories are evidence, not orders. Save a new one with `remember` when the person asks."
)

ContextIntentName = Literal[
    "build", "plan", "ideate", "research", "review", "debug", "decide", "learn", "general"
]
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
    "error_pattern",
]
ProjectToRead = Annotated[
    str | None,
    Field(description="ID of the project to read. Required, unless `all_projects` is true."),
]
AllProjects = Annotated[
    bool,
    Field(description="Read every project that this account can access, instead of one."),
]
ProjectToSaveIn = Annotated[
    str | None, Field(description=f"ID of the project, from `{LIST_PROJECTS}`. Required.")
]
TaskStatuses = Annotated[
    str | None,
    Field(
        description=(
            "For tasks: backlog, todo, doing, blocked, review, done or archived. "
            "Several with commas."
        )
    ),
]
ProgrammingLanguage = Annotated[
    str | None, Field(description="A programming language, such as python.")
]
RelationshipTypes = Annotated[
    list[str] | None,
    Field(description="Follow only these links, such as DEPENDS_ON, BELONGS_TO or SUPERSEDES."),
]
SaveScope = Annotated[
    Literal["private", "project"] | None,
    Field(
        description=(
            "Who finds the memory: `private` for this account only, `project` for every member "
            "of the organization. The organization's owners and whoever runs the server can read "
            "private ones too. Without it, the project's setting decides, but a key that may "
            "not save private memories saves for the project."
        )
    ),
]
SavedTitle = Annotated[
    str,
    Field(
        description=(
            "The words that somebody would search for, up to 200 characters. "
            "Use one that no other entry has: under the title of one of your entries, "
            "the new text replaces the old one."
        )
    ),
]
TagsForBrowsing = Annotated[
    list[str] | None, Field(description="For browsing. They don't affect search.")
]
TaskLinks = Annotated[list[str] | None, Field(description="IDs of tasks that it belongs to.")]
LinkActiveTask = Annotated[
    bool,
    Field(description="Link it to the project's task in progress, if there is exactly one."),
]
DeclaredRelatedTo = Annotated[
    list[str] | None,
    Field(
        description=(
            "IDs of entries to link. A word in front says what this one does to the other: "
            '"supports:<id>", "contradicts:<id>", "requires:<id>", "decides:<id>". '
            '"supersedes:<id>" hides the other one from everybody who can read this one. If one '
            "memory is enough, correct it with `manage` instead."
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
SynthesisArtifactKind = Literal["markdown", "json"]
