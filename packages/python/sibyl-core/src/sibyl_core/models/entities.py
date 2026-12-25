"""Entity and relationship models for the knowledge graph."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class EntityType(StrEnum):
    """Types of entities in the knowledge graph."""

    PATTERN = "pattern"
    RULE = "rule"
    TEMPLATE = "template"
    GUIDE = "guide"
    TOOL = "tool"
    LANGUAGE = "language"
    TOPIC = "topic"
    EPISODE = "episode"
    KNOWLEDGE_SOURCE = "knowledge_source"
    CONFIG_FILE = "config_file"
    SLASH_COMMAND = "slash_command"

    # Task management types
    PROJECT = "project"
    EPIC = "epic"  # Feature initiative grouping tasks
    TASK = "task"
    TEAM = "team"
    ERROR_PATTERN = "error_pattern"
    MILESTONE = "milestone"

    # Documentation crawling types
    SOURCE = "source"  # A crawlable documentation source (URL, repo, local)
    DOCUMENT = "document"  # A crawled document/page from a source

    # Procedural memory
    PROCEDURE = "procedure"  # Step-by-step workflow or process

    # Graph-RAG types
    COMMUNITY = "community"  # Cluster of connected entities; the server writes none

    # Collaboration types
    NOTE = "note"  # Timestamped note on a task

    # Domain-general context memory
    DOMAIN = "domain"  # Any modeled problem space, software or otherwise
    ARTIFACT = "artifact"  # File, object, document, asset, system, venue, or other work product
    DECISION = "decision"  # Chosen direction with rationale and rejected alternatives
    PLAN = "plan"  # Intentional sequence of work, milestones, or strategy
    IDEA = "idea"  # Brainstormed concept, possibility, or unresolved option
    CLAIM = "claim"  # Atomic fact or assertion with provenance/confidence
    PREFERENCE = "preference"  # Like, dislike, habit, limit, or stable personal constraint
    PERSON = "person"  # Named person or relationship anchor
    PLACE = "place"  # Location, venue, home, workplace, or travel destination
    EVENT = "event"  # Dated activity, milestone, purchase, or other temporal occurrence
    SESSION = "session"  # Work session or conversation checkpoint

    # Retrieval substrate
    # Design docs call these "slices"; the enum avoids that word because the
    # benchmarks already use it for dataset subsets.
    PASSAGE = "passage"  # Independently indexed span cut from a larger source

    @classmethod
    def _missing_(cls, value: object) -> "EntityType | None":
        if isinstance(value, str) and value.lower() == "guide":
            return cls.GUIDE
        return None


class RelationshipType(StrEnum):
    """Types of relationships between entities."""

    # Existing knowledge relationships
    APPLIES_TO = "APPLIES_TO"
    REQUIRES = "REQUIRES"
    CONFLICTS_WITH = "CONFLICTS_WITH"
    SUPERSEDES = "SUPERSEDES"
    DOCUMENTED_IN = "DOCUMENTED_IN"
    ENABLES = "ENABLES"
    BREAKS = "BREAKS"
    PART_OF = "PART_OF"
    RELATED_TO = "RELATED_TO"
    DERIVED_FROM = "DERIVED_FROM"

    # Task management relationships
    BELONGS_TO = "BELONGS_TO"  # Task -> Project, Epic -> Project
    CONTAINS = "CONTAINS"  # Project -> Epic, Epic -> Task
    DEPENDS_ON = "DEPENDS_ON"  # Task -> Task (blocking)
    BLOCKS = "BLOCKS"  # Task -> Task (inverse of DEPENDS_ON)
    ASSIGNED_TO = "ASSIGNED_TO"  # Task -> Person
    MEMBER_OF = "MEMBER_OF"  # Person -> Team
    OWNS = "OWNS"  # Team -> Project
    INVOLVES = "INVOLVES"  # Project -> Topic/Domain
    REFERENCES = "REFERENCES"  # Task -> Pattern/Rule/Template
    ENCOUNTERED = "ENCOUNTERED"  # Task -> ErrorPattern
    IMPLEMENTED = "IMPLEMENTED"  # Task -> Pattern/Feature
    VALIDATED_BY = "VALIDATED_BY"  # Task -> Rule (verified compliance)
    USES_PROCEDURE = "USES_PROCEDURE"  # Task -> Procedure (workflow used)

    # Documentation crawling relationships
    CRAWLED_FROM = "CRAWLED_FROM"  # Document -> Source
    CHILD_OF = "CHILD_OF"  # Document -> Document (page hierarchy)
    MENTIONS = "MENTIONS"  # Document -> Entity (extracted reference)
    REPLIES_TO = "REPLIES_TO"  # Transcript turn -> parent turn
    FORKED_FROM = "FORKED_FROM"  # Transcript branch -> fork source
    SPAWNED_SUBAGENT = "SPAWNED_SUBAGENT"  # Parent agent turn -> subagent turn

    # Domain-general context relationships
    ABOUT = "ABOUT"  # Memory -> Domain/Topic
    PRODUCES = "PRODUCES"  # Task/Session/Procedure -> Artifact
    TOUCHES = "TOUCHES"  # Work item -> Artifact/System/Domain object
    DECIDES = "DECIDES"  # Decision -> Plan/Task/Domain
    SUPPORTS = "SUPPORTS"  # Claim/Evidence -> Decision/Plan
    CONTRADICTS = "CONTRADICTS"  # Claim/Decision -> Claim/Decision
    CAPTURED_IN = "CAPTURED_IN"  # Memory -> Session/Source


class Entity(BaseModel):
    """Base entity model for all knowledge graph nodes."""

    id: str = Field(description="Unique identifier for the entity")
    entity_type: EntityType = Field(description="Type of the entity")
    name: str = Field(description="Human-readable name")
    description: str = Field(default="", description="Detailed description")
    content: str = Field(default="", description="Full content/body")
    organization_id: str | None = Field(
        default=None,
        description="Organization/tenant id for scoping (UUID as string)",
    )
    created_by: str | None = Field(
        default=None,
        description="Creator identity (user id/email) when known",
    )
    modified_by: str | None = Field(
        default=None,
        description="Last modifier identity (user id/email) when known",
    )
    revision: int = Field(default=1, ge=1, description="Monotonic mutation revision")
    derivation_required: bool = Field(default=False, exclude=True)
    observed_revision: int | None = Field(
        default=None,
        exclude=True,
        repr=False,
        description="Revision read from the stored row, absent for synthetic or legacy defaults",
    )
    observed_record: Any = Field(
        default=None,
        exclude=True,
        repr=False,
        description="Database record of the stored row, absent for a row that wasn't read",
    )
    unnamed: frozenset[str] = Field(
        default=frozenset(),
        exclude=True,
        repr=False,
        description="What its writer didn't name. A new row gets it, a stored one keeps its own",
    )
    left_out: dict[str, Any] = Field(
        default_factory=dict,
        exclude=True,
        repr=False,
        description="What the row held for its author alone, and lost when a save shared it",
    )
    metadata: dict[str, Any] = Field(default_factory=dict, description="Additional metadata")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source_file: str | None = Field(default=None, description="Source file path")
    embedding: list[float] | None = Field(default=None, description="Vector embedding")

    @property
    def stored_state(self) -> tuple[Any, int] | None:
        """What tells one stored state of a row from every other state of it.

        The revision alone doesn't: a row that was deleted and saved again counts
        from one. None for an entity that was never read from a row.
        """
        if self.observed_revision is None:
            return None
        return self.observed_record, self.observed_revision


class Pattern(Entity):
    """A reusable development pattern or practice."""

    entity_type: EntityType = EntityType.PATTERN
    category: str = Field(default="", description="Pattern category (e.g., 'error-handling')")
    languages: list[str] = Field(default_factory=list, description="Applicable languages")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Confidence score")


class Rule(Entity):
    """A sacred rule or invariant that must be followed."""

    entity_type: EntityType = EntityType.RULE
    severity: str = Field(default="error", description="Violation severity: error, warning, info")
    enforcement: str = Field(default="manual", description="How the rule is enforced")
    exceptions: list[str] = Field(default_factory=list, description="Known exceptions")


class Template(Entity):
    """A code or configuration template."""

    entity_type: EntityType = EntityType.TEMPLATE
    template_type: str = Field(default="code", description="Type: code, config, project, etc.")
    file_extension: str = Field(default="", description="Expected file extension")
    variables: list[str] = Field(default_factory=list, description="Template variables")


class Tool(Entity):
    """A development tool or utility."""

    entity_type: EntityType = EntityType.TOOL
    tool_type: str = Field(default="cli", description="Type: cli, library, service, etc.")
    installation: str = Field(default="", description="Installation instructions")
    version: str = Field(default="", description="Recommended version")


class Language(Entity):
    """A programming language with its ecosystem metadata."""

    entity_type: EntityType = EntityType.LANGUAGE
    ecosystem: str = Field(default="", description="Package ecosystem (npm, pip, cargo, etc.)")
    style_guide: str = Field(default="", description="Reference to style guide")


class Topic(Entity):
    """A high-level topic or concept."""

    entity_type: EntityType = EntityType.TOPIC
    parent_topic: str | None = Field(default=None, description="Parent topic for hierarchy")


class Episode(Entity):
    """A temporal knowledge episode."""

    entity_type: EntityType = EntityType.EPISODE
    episode_type: str = Field(default="wisdom", description="Type of episode")
    source_url: str | None = Field(default=None, description="Original source URL")
    valid_from: datetime | None = Field(
        default=None, description="When this knowledge became valid"
    )
    valid_to: datetime | None = Field(
        default=None, description="When this knowledge was superseded"
    )


class ProcedureStep(BaseModel):
    """A single step in a procedure."""

    order: int = Field(description="Step sequence number (1-based)")
    title: str = Field(description="Brief step title")
    description: str = Field(default="", description="Detailed instructions")
    success_criteria: str | None = Field(default=None, description="How to verify this step")


class Procedure(Entity):
    """A reusable workflow or process with ordered steps.

    Procedural memory captures *how to do things* — deployment flows,
    debugging runbooks, incident response playbooks. Extracted from
    task completions with learnings or created directly.
    """

    entity_type: EntityType = EntityType.PROCEDURE
    steps: list[ProcedureStep] = Field(default_factory=list, description="Ordered steps")
    required_tools: list[str] = Field(default_factory=list, description="Tools needed")
    category: str = Field(default="", description="Category (deployment, debugging, etc.)")
    estimated_minutes: int | None = Field(default=None, description="Estimated duration")
    automation_level: str = Field(
        default="manual", description="manual, semi-automated, or automated"
    )


class KnowledgeSource(Entity):
    """A source document that contains knowledge."""

    entity_type: EntityType = EntityType.KNOWLEDGE_SOURCE
    source_type: str = Field(default="markdown", description="Type: markdown, yaml, json, etc.")
    file_path: str = Field(default="", description="Path to the source file")
    word_count: int = Field(default=0, description="Word count of the source")
    last_ingested: datetime | None = Field(default=None, description="Last ingestion timestamp")


class ConfigFile(Entity):
    """A configuration file template or example."""

    entity_type: EntityType = EntityType.CONFIG_FILE
    config_type: str = Field(default="", description="Type: pyproject, tsconfig, docker, etc.")
    file_name: str = Field(default="", description="Expected filename")
    required_fields: list[str] = Field(
        default_factory=list, description="Required configuration fields"
    )


class SlashCommand(Entity):
    """A Claude Code slash command definition."""

    entity_type: EntityType = EntityType.SLASH_COMMAND
    command_name: str = Field(default="", description="Command name without slash")
    trigger: str = Field(default="", description="Full trigger pattern")
    agent_type: str | None = Field(default=None, description="Associated agent type if any")


class Relationship(BaseModel):
    """A relationship between two entities."""

    operational_derivation_required: bool = Field(default=False, exclude=True)
    operational_source_binding: dict[str, Any] | None = Field(default=None, exclude=True)

    id: str = Field(description="Unique identifier for the relationship")
    relationship_type: RelationshipType = Field(description="Type of relationship")
    source_id: str = Field(description="Source entity ID")
    target_id: str = Field(description="Target entity ID")
    weight: float = Field(default=1.0, ge=0.0, description="Relationship strength")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Additional metadata")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
