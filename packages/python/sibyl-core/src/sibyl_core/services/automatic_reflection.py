"""Automatically validate, correct and abstain ordinary reflection candidates."""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter

from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WRITE_WITNESS
from sibyl_core.services.automatic_correction import advance_correction
from sibyl_core.services.content_models import RawMemory
from sibyl_core.services.content_raw_persistence import (
    get_raw_memory,
    remember_reflection_candidate_review,
    save_raw_memory,
)
from sibyl_core.services.memory_source_validation import SourceAuthorityResolver
from sibyl_core.services.ordinary_evidence_origin import made_from
from sibyl_core.services.reflection_supersession import correction_parent_id
from sibyl_core.services.reflection_validation import (
    ORDINARY_SNAPSHOT,
    AuthorizedReflection,
    prepare_stored_reflection,
    validate_reflection_stage,
)
from sibyl_core.services.source_observations import SourceUnavailableError
from sibyl_core.services.validation_candidate import ValidationCandidateWrite
from sibyl_core.services.validation_execution import ValidationExecution, _query
from sibyl_core.services.validation_progress import ProgressContext
from sibyl_core.tasks.memory_validation import PreparedMemoryValidation
from sibyl_core.tasks.procedure_review import ReviewSubmission
from sibyl_core.tasks.reflection_correction import ReflectionCorrectionResult


@dataclass(frozen=True)
class AutomaticReflectionResult:
    candidate: RawMemory | None
    status: str
    executions: tuple[str, ...]
    reason: str | None = None
    candidate_ids: tuple[str, ...] = ()


async def _current(
    original: AuthorizedReflection, resolver: SourceAuthorityResolver
) -> AuthorizedReflection:
    memory = original.memory
    current = await prepare_stored_reflection(
        memory.organization_id, memory.principal_id, memory.id, resolver
    )
    if (
        current.snapshot_sha256 != original.snapshot_sha256
        or current.prepared.input_sha256 != original.prepared.input_sha256
    ):
        raise SourceUnavailableError()
    return current


def _abstained(memory: RawMemory, reason: str, executions: list[str]) -> RawMemory:
    return replace(
        memory,
        review_state="archived",
        metadata={
            **memory.metadata,
            "review_state": "archived",
            "autonomy_outcome": "abstained",
            "autonomy_recommended_action": "abstain",
            "automatic_validation_executions": executions,
            "archive_reason": reason,
        },
    )


def _dream_archived(memory: RawMemory) -> bool:
    """Whether the dream itself ended this draft, rather than a person."""
    return memory.review_state == "archived" and memory.metadata.get("autonomy_outcome") in {
        "abstained",
        "exception",
    }


def taken_up_by_a_person(memory: RawMemory) -> bool:
    """Whether a person returned this draft to review, or wrote it anew.

    Only the review route, a restore and a revision leave these marks. Reviewing
    the draft again may still publish it, but an automatic verdict that archives
    it would undo what the person just did, every night.
    """
    return memory.review_state == "pending" and any(
        memory.metadata.get(mark) for mark in ("reviewed_at", "restored_at", "revise_at")
    )


async def _abstain_chain(
    chain: Iterable[AuthorizedReflection],
    resolver: SourceAuthorityResolver,
    reason: str,
    executions: list[str],
) -> None:
    """Archive every draft of a correction chain, parents first.

    A correction is proven against its pending parent, so the whole chain is
    proven before the first draft of it is archived.
    """
    for current in [await _current(original, resolver) for original in chain]:
        await save_raw_memory(
            _abstained(current.memory, reason, executions),
            expected_revision=current.memory.revision,
            source_observations=[current.memory, *current.sources],
        )


async def _retire_orphan(
    organization_id: str, principal_id: str, candidate_id: str
) -> AutomaticReflectionResult | None:
    """Archive a pending correction whose parent the dream already archived.

    No review can reach it, because its parent is no longer pending. One is left
    behind when the walk down a chain stops halfway. One that a person took up
    looks the same and is theirs to decide.
    """
    memory = await get_raw_memory(organization_id=organization_id, memory_id=candidate_id)
    parent_id = correction_parent_id(memory) if memory is not None else None
    if (
        memory is None
        or parent_id is None
        or memory.principal_id != principal_id
        or memory.review_state != "pending"
        or taken_up_by_a_person(memory)
    ):
        return None
    parent = await get_raw_memory(organization_id=organization_id, memory_id=parent_id)
    if parent is None or parent.principal_id != principal_id or not _dream_archived(parent):
        return None
    reason = str(parent.metadata.get("archive_reason") or "evidence_abstention")
    recorded = parent.metadata.get("automatic_validation_executions")
    executions = [str(item) for item in recorded] if isinstance(recorded, list) else []
    await save_raw_memory(_abstained(memory, reason, executions), expected_revision=memory.revision)
    return AutomaticReflectionResult(None, "abstained", tuple(executions), reason)


async def _persist_corrected(
    original: AuthorizedReflection,
    resolver: SourceAuthorityResolver,
    outcome: dict[str, Any],
    *,
    review_execution_id: str | None = None,
) -> RawMemory:
    execution_id = str(outcome["execution_id"])
    current = await _current(original, resolver)
    parent = current.memory
    execution = ValidationExecution(execution_id, parent.organization_id, parent.principal_id)
    row = await execution.load()
    if row is None or row["state"] != "returned" or row.get("purged"):
        raise SourceUnavailableError()
    correction = TypeAdapter(ReflectionCorrectionResult).validate_json(row["result_json"])
    if correction.status != "corrected" or not correction.content:
        raise SourceUnavailableError()
    if correction.parent_candidate_sha256 != current.snapshot_sha256:
        raise SourceUnavailableError()
    await execution._check_progress_history(json.loads(row["request_json"]))
    prior_guard = ""
    if review_execution_id is not None:
        from sibyl_core.services.validation_dependencies import (
            dependency_reference,
            resolve_dependencies,
        )

        async def load(identity):
            return await ValidationExecution(
                identity, parent.organization_id, parent.principal_id
            ).load()

        prior = await load(review_execution_id)
        if prior is None:
            raise SourceUnavailableError()
        value = await ValidationExecution(
            review_execution_id, parent.organization_id, parent.principal_id
        ).result()
        if (
            prior["parent_id"] != parent.id
            or ReviewSubmission.model_validate(value["submission"]) != correction.submission
        ):
            raise SourceUnavailableError()
        _, prior_guard = await resolve_dependencies(
            {"execution_dependencies": [dependency_reference(prior).model_dump(mode="json")]},
            execution_id=execution.id,
            org=parent.organization_id,
            principal=parent.principal_id,
            load=load,
        )
    write = ValidationCandidateWrite(
        execution.id,
        row["result_json"],
        prior_guard
        + execution.dispatch_guard
        + ORDINARY_SNAPSHOT
        + "IF $snapshot_digest != $expected { THROW 'Correction source changed'; };"
        + "LET $source_states_to_fence=$snapshot.states;"
        + SOURCE_STATE_WRITE_WITNESS,
        {
            "org": parent.organization_id,
            "principal": parent.principal_id,
            "validated_parent": parent.id,
            "source_ids": current.source_ids,
            "expected": current.snapshot_sha256,
        },
    )
    candidate = replace(
        current.candidate,
        content=correction.content,
        claim_records=[],
        metadata={"automatic_correction": {"parent_id": parent.id, "execution_id": execution.id}},
    )
    suggested_scope = parent.metadata.get("suggested_memory_scope")
    suggested_key = parent.metadata.get("suggested_scope_key")
    if suggested_scope is not None and not isinstance(suggested_scope, str):
        raise SourceUnavailableError()
    if suggested_key is not None and not isinstance(suggested_key, str):
        raise SourceUnavailableError()
    return await remember_reflection_candidate_review(
        organization_id=parent.organization_id,
        principal_id=parent.principal_id,
        candidate=candidate,
        raw_source_ids=[source.id for source in current.sources],
        source_id=current.sources[0].id,
        memory_scope=parent.memory_scope,
        scope_key=parent.scope_key,
        suggested_memory_scope=suggested_scope,
        suggested_scope_key=suggested_key,
        source_memories=current.sources,
        source_observations=current.observations,
        validation_write=write,
        accessible_projects=current.authority.projects,
        accessible_teams=current.authority.teams,
        accessible_delegations=current.authority.delegations,
        allowed_memory_scope_keys=current.authority.scope_keys,
    )


async def _reflection_root(org: str, principal: str, candidate_id: str, resolver) -> str:
    seen = set()
    while True:
        if candidate_id in seen:
            raise SourceUnavailableError()
        seen.add(candidate_id)
        current = await prepare_stored_reflection(
            org, principal, candidate_id, resolver, publication=True
        )
        from sibyl_core.services.memory_derivations import load_raw_derivation
        from sibyl_core.services.validation_origin import load_validation_origin

        origin = await load_validation_origin(await load_raw_derivation(org, candidate_id))
        if origin is not None:
            value = json.loads(origin["result_json"])
            marker = (
                {"parent_id": origin["parent_id"], "execution_id": origin["uuid"]}
                if value.get("version") == "ordinary-reflection-correction-v1"
                else None
            )
        else:
            marker = current.memory.metadata.get("automatic_correction")
        if marker is None:
            return candidate_id
        if not isinstance(marker, dict) or not isinstance(marker.get("execution_id"), str):
            raise SourceUnavailableError()
        stage = ValidationExecution(marker["execution_id"], org, principal)
        await stage.result()
        row = await stage.load()
        if row is None or row["parent_id"] != marker.get("parent_id"):
            raise SourceUnavailableError()
        if candidate_id != str(uuid5(NAMESPACE_URL, "sibyl:validation-correction:" + stage.id)):
            raise SourceUnavailableError()
        correction = TypeAdapter(ReflectionCorrectionResult).validate_json(row["result_json"])
        if correction.status != "corrected" or correction.content != current.memory.raw_content:
            raise SourceUnavailableError()
        parent = await prepare_stored_reflection(org, principal, row["parent_id"], resolver)
        if not await made_from(correction.parent_candidate_sha256, parent):
            raise SourceUnavailableError()
        if current.observations != parent.observations:
            raise SourceUnavailableError()
        candidate_id = row["parent_id"]


@dataclass
class _ReflectionAdapter:
    organization_id: str
    principal_id: str
    resolver: SourceAuthorityResolver
    visited: dict[str, AuthorizedReflection] = field(default_factory=dict)

    async def resolve(self, candidate_id: str) -> AuthorizedReflection:
        current = await prepare_stored_reflection(
            self.organization_id, self.principal_id, candidate_id, self.resolver, publication=True
        )
        self.visited[candidate_id] = current
        return current

    def prepared(self, candidate: AuthorizedReflection) -> PreparedMemoryValidation:
        return candidate.prepared

    async def critique(
        self, candidate: AuthorizedReflection, context: ProgressContext | None
    ) -> dict[str, Any]:
        if candidate.memory.review_state == "promoted":
            from sibyl_core.services.ordinary_publication import ordinary_promotion_binding
            from sibyl_core.services.validation_promotion import ValidationBinding

            rows = await _query(
                "SELECT * FROM memory_derivations WHERE organization_id=$org "
                "AND target_id=$candidate_id AND validation_binding_json!=NONE;",
                org=self.organization_id,
                candidate_id=candidate.memory.id,
            )
            if len(rows) != 1:
                raise SourceUnavailableError()
            binding = ValidationBinding.model_validate_json(rows[0]["validation_binding_json"])

            async def authorize():
                await prepare_stored_reflection(
                    self.organization_id,
                    self.principal_id,
                    candidate.memory.id,
                    self.resolver,
                    publication=True,
                )

            await ordinary_promotion_binding(
                self.organization_id,
                self.principal_id,
                candidate.memory.id,
                binding.execution_id,
                self.resolver,
                authorize,
            )
            return await ValidationExecution(
                binding.execution_id, self.organization_id, self.principal_id
            ).result()
        return await validate_reflection_stage(candidate, self.resolver, progress_context=context)

    async def correct(
        self, candidate: AuthorizedReflection, critique: dict[str, Any]
    ) -> tuple[str | None, str, str | None]:
        review = ReviewSubmission.model_validate(critique["submission"])
        outcome = await validate_reflection_stage(
            candidate, self.resolver, review, review_execution_id=str(critique["execution_id"])
        )
        execution_id = str(outcome["execution_id"])
        if outcome["status"] == "abstain":
            return None, execution_id, str(outcome["reason"])
        child_id = str(uuid5(NAMESPACE_URL, "sibyl:validation-correction:" + execution_id))
        existing = await get_raw_memory(organization_id=self.organization_id, memory_id=child_id)
        if existing is not None and existing.review_state == "promoted":
            child_root = await _reflection_root(
                self.organization_id, self.principal_id, child_id, self.resolver
            )
            parent_root = await _reflection_root(
                self.organization_id, self.principal_id, candidate.memory.id, self.resolver
            )
            if child_root != parent_root:
                raise SourceUnavailableError()
            published = await prepare_stored_reflection(
                self.organization_id, self.principal_id, child_id, self.resolver, publication=True
            )
            await self.critique(published, None)
            return child_id, execution_id, None
        if existing is not None and _dream_archived(existing):
            # The correction already came to nothing, so its parents end with it.
            reason = existing.metadata.get("archive_reason")
            return None, execution_id, str(reason or "evidence_abstention")
        child = await _persist_corrected(
            candidate, self.resolver, outcome, review_execution_id=str(critique["execution_id"])
        )
        return child.id, execution_id, None

    async def current(self, candidate: AuthorizedReflection) -> None:
        if candidate.memory.review_state == "promoted":
            await self.critique(candidate, None)
        else:
            await _current(candidate, self.resolver)


async def automatically_review_reflection(
    organization_id: str, principal_id: str, candidate_id: str, resolver: SourceAuthorityResolver
) -> AutomaticReflectionResult:
    """Advance verified children; unresolved progress remains pending without redispatch."""
    retired = await _retire_orphan(organization_id, principal_id, candidate_id)
    if retired is not None:
        return retired
    root = await _reflection_root(organization_id, principal_id, candidate_id, resolver)
    adapter = _ReflectionAdapter(organization_id, principal_id, resolver)
    frontier = await advance_correction(adapter, root)
    if frontier.status == "abstained":
        if any(taken_up_by_a_person(draft.memory) for draft in adapter.visited.values()):
            return AutomaticReflectionResult(
                None, "pending", frontier.executions, "taken_up_by_a_person"
            )
        await _abstain_chain(
            adapter.visited.values(),
            resolver,
            frontier.reason or "evidence_abstention",
            list(frontier.executions),
        )
        return AutomaticReflectionResult(None, "abstained", frontier.executions, frontier.reason)
    if frontier.status == "pending":
        return AutomaticReflectionResult(None, "pending", frontier.executions, frontier.reason)
    assert frontier.candidate is not None
    memory = frontier.candidate.memory
    return AutomaticReflectionResult(
        memory,
        "validated" if memory.id == root else "corrected",
        frontier.executions,
        candidate_ids=tuple(adapter.visited),
    )
