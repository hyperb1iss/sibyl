"""Shared result contracts for memory service domains."""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sibyl_core.auth.memory_policy import MemoryPolicyDecision
from sibyl_core.memory_pipeline.observations import SourceObservation
from sibyl_core.models.memory_scope import correction_refusal
from sibyl_core.models.reflection import ReflectionCandidate
from sibyl_core.services.graph_entity_store import MAX_ENTITY_CONTENT_CHARS
from sibyl_core.services.surreal_content import MemoryScope, RawMemory
from sibyl_core.tools.responses import AddResponse

if TYPE_CHECKING:
    from sibyl_core.services.memory_source_validation import SourceReadAuthority


@dataclass(frozen=True, slots=True)
class ReflectionWriteResult:
    response: AddResponse
    metadata: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _RelationshipWriteReceipt:
    requested: int = 0
    created: int = 0
    failed: int = 0
    errors: tuple[str, ...] = ()

    @property
    def state(self) -> str:
        return "partial" if self.failed or self.errors else "complete"


@dataclass(frozen=True, slots=True)
class ReflectionPromotionResult:
    success: bool
    candidate_id: str
    promoted_id: str | None
    reason: str
    review_state: str
    memory_scope: MemoryScope | None
    scope_key: str | None
    raw_source_ids: list[str]
    policy_decisions: tuple[MemoryPolicyDecision, ...] = ()
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ReflectionPromotionPreview:
    allowed: bool
    candidate_id: str
    reason: str
    review_state: str
    memory_scope: MemoryScope | None
    scope_key: str | None
    raw_source_ids: list[str]
    policy_decisions: tuple[MemoryPolicyDecision, ...] = ()
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MemorySharePreview:
    allowed: bool
    reason: str
    target_scope: MemoryScope | None
    target_scope_key: str | None
    source_ids: list[str]
    visible_source_ids: list[str]
    denied_source_ids: list[str]
    missing_source_ids: list[str]
    redacted_count: int
    hidden_but_relevant_count: int
    policy_decisions: tuple[MemoryPolicyDecision, ...] = ()
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MemoryShareResult:
    applied: bool
    reason: str
    preview: MemorySharePreview
    promotions: tuple[ReflectionPromotionResult, ...] = ()
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MemoryAccessPreview:
    allowed: bool
    reason: str
    target_principal_type: str
    target_principal_id: str
    memory_space_ids: list[str]
    visible_source_ids: list[str]
    denied_source_ids: list[str]
    missing_source_ids: list[str]
    redacted_count: int
    hidden_but_relevant_count: int
    policy_decisions: tuple[MemoryPolicyDecision, ...] = ()
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MemoryCorrectionPreview:
    allowed: bool
    source_id: str
    action: str
    reason: str
    target_lifecycle_state: str
    target_lifecycle_flags: list[str]
    affected_source_ids: list[str]
    affected_derived_ids: list[str]
    reversible: bool
    recall_impact: dict[str, Any]
    synthesis_impact: dict[str, Any]
    audit_action: str
    policy_decisions: tuple[MemoryPolicyDecision, ...] = ()
    metadata: dict[str, Any] | None = None

    @property
    def refusal(self) -> str | None:
        """The rule that refused it, for the audit log.

        An allowed correction's ``reason`` is what its author wrote about the
        memory. The memory keeps it, for the people who may read the memory.
        """
        return None if self.allowed else self.reason


@dataclass(slots=True)
class LeftBehind:
    """Entries that don't get a revised memory's text, and so stay hidden."""

    entity_ids: list[str] = field(default_factory=list)
    # Whether the memory's own entry is one of them, and whether copies are.
    own_entry: bool = False
    copies: bool = False

    def note(self, memory: RawMemory, *, as_command: bool = False) -> str | None:
        """Why they stay hidden, and how to show people the new text.

        For the memory's own entry this is the whole request, with the scope of
        the memory. Who gets to read another copy is for a person to decide, so
        nothing is filled in there, least of all from the copy.
        """
        if self.entity_ids and len(memory.raw_content.strip()) > MAX_ENTITY_CONTENT_CHARS:
            return (
                f"The new text is longer than the {MAX_ENTITY_CONTENT_CHARS:,} characters that an "
                "entry can have, so the entries of the memory stay as they are and hidden. To show "
                "the text, revise the memory to a shorter one"
            )
        sentences = []
        if self.own_entry:
            sentences += [
                "The entry of the memory has a text or readers of its own, for example after an "
                "edit, so it stays as it is and hidden",
                "To show the new text to the readers of the memory, share the memory with its own "
                f"scope: {_share_with_its_readers(memory, as_command=as_command)}",
            ]
        if self.copies:
            request = (
                f"`sibyl admin memory share {memory.id} --scope <scope> --scope-key <key>`"
                if as_command
                else f"POST /api/memory/share with source_ids=[{memory.id}], and with "
                "target_scope and target_scope_key"
            )
            sentences += [
                "Copies of the memory that were promoted or shared still have the old text, so "
                "they stay hidden",
                "Sharing the memory again publishes the new text to the readers that you name: "
                f"{request}",
            ]
            if as_command:
                sentences.append(
                    "Name the key too, because without one the command takes the project of your "
                    "directory"
                )
        return ". ".join(sentences) or None


def _share_with_its_readers(memory: RawMemory, *, as_command: bool) -> str:
    """The request that shares a memory with its own scope, the same in every directory."""
    scope = memory.memory_scope.value
    key = None if memory.memory_scope is MemoryScope.PRIVATE else memory.scope_key
    if as_command:
        named = ["--scope", scope, *(["--scope-key", key] if key else [])]
        return (
            f"`{shlex.join(['sibyl', 'admin', 'memory', 'share', memory.id, *named, '--apply'])}`"
        )
    keyed = f", target_scope_key={key}" if key else ""
    return f"POST /api/memory/share with source_ids=[{memory.id}], target_scope={scope}{keyed}"


@dataclass(frozen=True, slots=True)
class MemoryCorrectionResult:
    applied: bool
    preview: MemoryCorrectionPreview
    updated_memory: RawMemory | None = None
    # The graph rows the correction actually reached. Empty is a real answer:
    # a capture with no projection has nothing on the retrieval lane to gate.
    affected_entity_ids: list[str] = field(default_factory=list)
    # Rows the capture named that this principal may not write. A correction
    # with a non-empty list here applied to the capture but not to everything
    # the capture claimed, and saying so is the difference between a partial
    # write and a silent no-op.
    refused_entity_ids: list[str] = field(default_factory=list)
    # The lineage walk stopped at its page ceiling, so rows projected from this
    # capture may still be servable. Reported rather than logged alone, because
    # a caller told "applied" has no other way to learn the write was partial.
    projection_walk_truncated: bool = False
    affected_raw_memory_ids: list[str] = field(default_factory=list)
    propagation_complete: bool = True
    # Entries that somebody promoted or shared, or that more people can open
    # than the memory. A revise doesn't put its words in front of those people.
    # And entries that have a text of their own, which a revise doesn't replace.
    left_behind: LeftBehind = field(default_factory=LeftBehind)

    @property
    def outdated_entity_ids(self) -> list[str]:
        """The entries that the caller may read and that stay hidden."""
        return self.left_behind.entity_ids

    @property
    def note(self) -> str | None:
        """What is left to do for the caller after a correction that was applied."""
        return self._note(as_command=False)

    @property
    def command_note(self) -> str | None:
        """The same for somebody at a terminal."""
        return self._note(as_command=True)

    def _note(self, *, as_command: bool) -> str | None:
        if not self.outdated_entity_ids or self.updated_memory is None:
            return None
        return self.left_behind.note(self.updated_memory, as_command=as_command)

    @property
    def partially_applied(self) -> bool:
        """The memory changed, but a row made from it may still be readable."""
        return self.applied and (
            not self.propagation_complete
            or bool(self.refused_entity_ids)
            or self.projection_walk_truncated
        )

    @property
    def outcome(self) -> str:
        """What became of the correction, without what is left to do."""
        if not self.applied:
            return f"Memory correction denied: {correction_refusal(self.preview.reason)}"
        if self.partially_applied:
            left = "hidden" if self.preview.action == "restore" else "readable"
            return (
                f"Memory correction only partly applied: {self.preview.action}. The memory "
                f"changed, but entries made from it may still be {left}"
            )
        return f"Memory correction applied: {self.preview.action}"

    @property
    def summary(self) -> str:
        """The outcome in one line, for a caller that reads a message."""
        return f"{self.outcome}. {self.note}." if self.note else self.outcome


@dataclass(frozen=True, slots=True)
class _ReflectionPromotionPlan:
    candidate_memory: RawMemory
    promotion_candidate: ReflectionCandidate
    target_scope: MemoryScope
    target_scope_key: str | None
    target_project: str | None
    raw_source_ids: list[str]
    input_memories: list[RawMemory]
    source_observations: tuple[SourceObservation, ...] = ()
    source_authority: SourceReadAuthority | None = None
