"""Memory correction preview and application services."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sibyl_core.auth.memory_policy import MemoryPolicyDecision, authorize_memory_correction
from sibyl_core.errors import RevisionConflictError
from sibyl_core.memory_pipeline.lifecycle import (
    RECALL_EXCLUDED_METADATA_KEYS,
)
from sibyl_core.models.entities import Entity
from sibyl_core.models.memory_scope import FEWER_READERS, RUNS_OUT
from sibyl_core.models.reflection import (
    MemoryLifecycle,
    MemoryLifecycleFlag,
    MemoryLifecycleState,
    ReflectionFinding,
    correction_finding_kind,
    memory_lifecycle_from_metadata,
    with_memory_lifecycle_metadata,
    with_reflection_finding_metadata,
)
from sibyl_core.services import memory_lifecycle
from sibyl_core.services.graph_cache_invalidation import invalidate_graph_caches
from sibyl_core.services.graph_read_availability import named_entries
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.services.memory_contract import (
    MemoryCorrectionPreview,
    MemoryCorrectionResult,
)
from sibyl_core.services.memory_expiry import captures_run_out
from sibyl_core.services.memory_lifecycle import _project_correction_to_graph
from sibyl_core.services.memory_lineage import discover_source_correction_descendants
from sibyl_core.services.memory_policy import (
    _authorize_share_source_read,
    _correction_derived_ids,
    _metadata_dict_values,
    _metadata_str,
    _metadata_str_values,
    _replacement_keeps_readers,
)
from sibyl_core.services.revised_entries import entries_left_behind, had_words_of
from sibyl_core.services.surreal_content import (
    RawMemory,
    get_raw_memory,
    get_raw_memory_by_source_id,
    raw_memory_recallable,
    save_raw_memory,
)
from sibyl_core.services.unfinished_corrections import settle_mark

_CORRECTION_TARGET_STATES: dict[str, MemoryLifecycleState] = {
    "delete": MemoryLifecycleState.DELETED,
    "mark_duplicate": MemoryLifecycleState.CONTESTED,
    "mark_stale": MemoryLifecycleState.CONTESTED,
    "mark_wrong": MemoryLifecycleState.CONTESTED,
    "restore": MemoryLifecycleState.ACTIVE,
    "supersede": MemoryLifecycleState.SUPERSEDED,
}


_CORRECTION_TARGET_FLAGS: dict[str, MemoryLifecycleFlag] = {
    "hide": MemoryLifecycleFlag.HIDDEN,
    "mark_sensitive": MemoryLifecycleFlag.SENSITIVE,
    "redact": MemoryLifecycleFlag.REDACTED,
}


# The store has not given the row a revision, so no write to it can be fenced.
SOURCE_REVISION_UNAVAILABLE_REASON = "memory_source_revision_unavailable"
# No correction hides the memory or anything made from it.
NOTHING_TO_RESTORE_REASON = "nothing_to_restore"


CORRECTION_ACTIONS = frozenset({*_CORRECTION_TARGET_STATES, *_CORRECTION_TARGET_FLAGS, "revise"})


_CORRECTION_ACTION_ALIASES = {
    "duplicate": "mark_duplicate",
    "stale": "mark_stale",
    "superseded": "supersede",
    "wrong": "mark_wrong",
}


_CORRECTION_RECALL_EXCLUDED_STATES = frozenset(
    state.value
    for state in (
        MemoryLifecycleState.ARCHIVED,
        MemoryLifecycleState.CONTESTED,
        MemoryLifecycleState.DELETED,
        MemoryLifecycleState.SUPERSEDED,
    )
)


_CORRECTION_RECALL_EXCLUDED_FLAGS = frozenset(flag.value for flag in MemoryLifecycleFlag)


# What a retirement writes into a memory's metadata, and restoring it takes out.
_RETIREMENT_METADATA_KEYS = (
    *RECALL_EXCLUDED_METADATA_KEYS,
    "archived_at",
    "deleted_at",
    "duplicate_at",
    "expired_at",
    "hidden_at",
    "lifecycle_action",
    "lifecycle_reason",
    "lifecycle_state",
    "lifecycle_flags",
    "prior_review_state",
    "redacted_at",
    "sensitive_at",
    "stale_at",
    "superseded_at",
    "wrong_at",
)
# The review states recall returns. Older rows can name a correction as their
# review state, and the store no longer accepts one of those.
_RECALLED_REVIEW_STATES = frozenset({"pending", "deferred", "promoted"})


async def _load_correction_memory(
    *,
    organization_id: str,
    source_id: str,
) -> RawMemory | None:
    memory = await get_raw_memory(organization_id=organization_id, memory_id=source_id)
    if memory is not None:
        return memory
    return await get_raw_memory_by_source_id(organization_id=organization_id, source_id=source_id)


def _correction_audit_action(action: str) -> str:
    return f"memory.correction.{action}"


def _correction_preview_denied(
    *,
    source_id: str,
    action: str,
    reason: str,
    target_lifecycle_state: str = "",
    target_lifecycle_flags: Sequence[str] = (),
    policy_decisions: Sequence[MemoryPolicyDecision] = (),
    metadata: dict[str, Any] | None = None,
) -> MemoryCorrectionPreview:
    return MemoryCorrectionPreview(
        allowed=False,
        source_id=source_id,
        action=action,
        reason=reason,
        target_lifecycle_state=target_lifecycle_state,
        target_lifecycle_flags=list(target_lifecycle_flags),
        affected_source_ids=[],
        affected_derived_ids=[],
        reversible=False,
        recall_impact={"excluded_from_recall": False, "reason": reason},
        synthesis_impact={"excluded_from_synthesis": False, "reason": reason},
        audit_action=_correction_audit_action(action or "unknown"),
        policy_decisions=tuple(policy_decisions),
        metadata=metadata or {"policy_allowed": False, "policy_reasons": [reason]},
    )


def _correction_requirement_reason(
    *,
    action: str,
    replacement_source_id: str | None,
    duplicate_of_source_id: str | None,
    revised_content: str | None,
    current_content: str | None,
) -> str | None:
    if action == "supersede" and not replacement_source_id:
        return "missing_replacement_source"
    if action == "mark_duplicate" and not duplicate_of_source_id:
        return "missing_duplicate_source"
    if action == "revise":
        if revised_content is None or not revised_content.strip():
            return "missing_revised_content"
        if revised_content == current_content:
            return "unchanged_revised_content"
    return None


async def _validate_correction_reference(
    *,
    organization_id: str,
    memory: RawMemory,
    reference_source_id: str,
    reference_kind: str,
    principal_id: str | None,
    accessible_projects: Iterable[str] | None,
    accessible_teams: Iterable[str] | None,
    accessible_delegations: Iterable[str] | None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
) -> tuple[RawMemory | None, str | None]:
    reference = await _load_correction_memory(
        organization_id=organization_id,
        source_id=reference_source_id,
    )
    if reference is None:
        return None, f"{reference_kind}_source_not_found"
    if reference.id == memory.id:
        return None, f"{reference_kind}_source_self_reference"
    read_decision = _authorize_share_source_read(
        memory=reference,
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
    )
    if not read_decision.allowed:
        return None, f"{reference_kind}_source_not_found"
    if not raw_memory_recallable(reference):
        return None, f"{reference_kind}_source_not_recallable"
    if not _replacement_keeps_readers(reference, memory, principal_id=principal_id):
        return None, f"{reference_kind}_source{FEWER_READERS}"
    if await captures_run_out(organization_id, [reference.id]):
        return None, f"{reference_kind}_source{RUNS_OUT}"
    return reference, None


def _correction_impact(
    target_lifecycle_state: str,
    target_lifecycle_flags: Sequence[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    excluded = target_lifecycle_state in _CORRECTION_RECALL_EXCLUDED_STATES or bool(
        _CORRECTION_RECALL_EXCLUDED_FLAGS.intersection(target_lifecycle_flags)
    )
    recall = {
        "excluded_from_recall": excluded,
        "target_lifecycle_state": target_lifecycle_state,
        "target_lifecycle_flags": list(target_lifecycle_flags),
    }
    synthesis = {
        "excluded_from_synthesis": excluded,
        "preserve_source_truth": True,
        "target_lifecycle_state": target_lifecycle_state,
        "target_lifecycle_flags": list(target_lifecycle_flags),
    }
    return recall, synthesis


async def _named_rows_to_disclose(
    organization_id: str, entity_ids: Sequence[str], reader: ReaderScope
) -> list[str]:
    """The rows a correction refused to touch that its caller could open.

    The caller chose these IDs, so one that they couldn't open is left out like
    one that names nothing.
    """
    if not entity_ids:
        return []
    try:
        runtime = await memory_lifecycle.get_surreal_graph_runtime(organization_id)
        opened = await named_entries(
            organization_id, entity_ids, reader, entity_manager=runtime.entity_manager
        )
    except Exception:
        return []
    return list(opened)


async def preview_memory_correction(
    *,
    organization_id: str,
    source_id: str,
    principal_id: str | None,
    action: str,
    reason: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    writable_projects: Iterable[str] | None = None,
    maintained_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
    replacement_source_id: str | None = None,
    duplicate_of_source_id: str | None = None,
    revised_content: str | None = None,
) -> MemoryCorrectionPreview:
    memory = await _load_correction_memory(organization_id=organization_id, source_id=source_id)
    preview = await _preview_loaded_memory_correction(
        memory=memory,
        organization_id=organization_id,
        source_id=source_id,
        principal_id=principal_id,
        action=action,
        reason=reason,
        accessible_projects=accessible_projects,
        writable_projects=writable_projects,
        maintained_projects=maintained_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        replacement_source_id=replacement_source_id,
        duplicate_of_source_id=duplicate_of_source_id,
        revised_content=revised_content,
    )
    if memory is None or not preview.allowed:
        return preview
    # Which entries would stay hidden, in the words of the answer to the correction.
    try:
        corrected = _corrected_memory(
            memory=memory,
            preview=preview,
            reason=reason,
            revised_content=revised_content,
            principal_id=principal_id,
        )
        left = await entries_left_behind(
            await memory_lifecycle.get_surreal_graph_runtime(organization_id),
            memory=replace(corrected, revision=memory.revision + 1),
            entity_ids=preview.affected_derived_ids,
            reviser=principal_id,
        )
    except Exception as exc:
        memory_lifecycle.log.warning(
            "memory_correction_preview_lookup_failed",
            source_id=memory.id,
            error_type=type(exc).__name__,
        )
        return replace(
            preview, metadata={**(preview.metadata or {}), "derived_lookup_complete": False}
        )
    if not left.entity_ids:
        return preview
    impact = {
        **preview.recall_impact,
        "outdated_entity_ids": left.entity_ids,
        "note": left.note(corrected),
        "command_note": left.note(corrected, as_command=True),
    }
    return replace(preview, recall_impact=impact)


async def _preview_loaded_memory_correction(
    *,
    memory: RawMemory | None,
    organization_id: str,
    source_id: str,
    principal_id: str | None,
    action: str,
    reason: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    writable_projects: Iterable[str] | None = None,
    maintained_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
    replacement_source_id: str | None = None,
    duplicate_of_source_id: str | None = None,
    revised_content: str | None = None,
    entry_edit: tuple[Entity, Entity] | None = None,
) -> MemoryCorrectionPreview:
    accessible_projects = None if accessible_projects is None else tuple(accessible_projects)
    writable_projects = None if writable_projects is None else tuple(writable_projects)
    maintained_projects = None if maintained_projects is None else tuple(maintained_projects)
    accessible_teams = None if accessible_teams is None else tuple(accessible_teams)
    accessible_delegations = (
        None if accessible_delegations is None else tuple(accessible_delegations)
    )
    allowed_memory_scope_keys = (
        None if allowed_memory_scope_keys is None else frozenset(allowed_memory_scope_keys)
    )
    requested_action = action.strip().lower()
    normalized_action = _CORRECTION_ACTION_ALIASES.get(requested_action, requested_action)
    if normalized_action not in CORRECTION_ACTIONS:
        return _correction_preview_denied(
            source_id=source_id,
            action=normalized_action,
            reason="invalid_correction_action",
        )

    if memory is None:
        return _correction_preview_denied(
            source_id=source_id,
            action=normalized_action,
            reason="memory_source_not_found",
        )
    lifecycle = memory_lifecycle_from_metadata(
        memory.metadata,
        source_id=memory.id,
        review_state=memory.review_state,
    )
    target_state = _CORRECTION_TARGET_STATES.get(normalized_action)
    if target_state is None:
        target_state = MemoryLifecycleState(str(lifecycle.state))
    target_lifecycle_state = target_state.value
    target_lifecycle_flags = [] if normalized_action == "restore" else list(lifecycle.flags)
    if target_flag := _CORRECTION_TARGET_FLAGS.get(normalized_action):
        target_lifecycle_flags = list(dict.fromkeys([*target_lifecycle_flags, target_flag.value]))

    write_decision = authorize_memory_correction(
        principal_id=principal_id,
        author_id=memory.principal_id,
        memory_scope=memory.memory_scope,
        scope_key=memory.scope_key,
        accessible_projects=(
            accessible_projects if writable_projects is None else writable_projects
        ),
        maintained_projects=maintained_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )
    if not write_decision.allowed:
        return _correction_preview_denied(
            source_id=memory.id,
            action=normalized_action,
            reason=write_decision.reason,
            target_lifecycle_state=target_lifecycle_state,
            target_lifecycle_flags=target_lifecycle_flags,
            policy_decisions=(write_decision,),
            metadata={
                "policy_allowed": False,
                "policy_reasons": [write_decision.reason],
                "requested_source_id": source_id,
            },
        )

    if allowed_memory_scope_keys is not None:
        read_decision = _authorize_share_source_read(
            memory=memory,
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )
        if not read_decision.allowed:
            return _correction_preview_denied(
                source_id=memory.id,
                action=normalized_action,
                reason=read_decision.reason,
                target_lifecycle_state=target_lifecycle_state,
                target_lifecycle_flags=target_lifecycle_flags,
                policy_decisions=(write_decision, read_decision),
            )

    requirement_reason = _correction_requirement_reason(
        action=normalized_action,
        replacement_source_id=replacement_source_id,
        duplicate_of_source_id=duplicate_of_source_id,
        revised_content=revised_content,
        # The text can be the same when somebody edits the title.
        current_content=None if entry_edit else memory.raw_content,
    )
    if requirement_reason:
        return _correction_preview_denied(
            source_id=memory.id,
            action=normalized_action,
            reason=requirement_reason,
            target_lifecycle_state=target_lifecycle_state,
            target_lifecycle_flags=target_lifecycle_flags,
            policy_decisions=(write_decision,),
            metadata={
                "policy_allowed": False,
                "policy_reasons": [requirement_reason],
                "requested_source_id": source_id,
            },
        )

    nothing_to_restore = _correction_preview_denied(
        source_id=memory.id,
        action=normalized_action,
        reason=NOTHING_TO_RESTORE_REASON,
        target_lifecycle_state=target_lifecycle_state,
        target_lifecycle_flags=target_lifecycle_flags,
        policy_decisions=(write_decision,),
    )
    visible = normalized_action == "restore" and raw_memory_recallable(memory)
    if visible and not memory.metadata.get("restored_at"):
        return nothing_to_restore

    canonical_replacement_source_id = replacement_source_id
    canonical_duplicate_of_source_id = duplicate_of_source_id
    if replacement_source_id:
        reference, reference_reason = await _validate_correction_reference(
            organization_id=organization_id,
            memory=memory,
            reference_source_id=replacement_source_id,
            reference_kind="replacement",
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )
        if reference_reason:
            return _correction_preview_denied(
                source_id=memory.id,
                action=normalized_action,
                reason=reference_reason,
                target_lifecycle_state=target_lifecycle_state,
                target_lifecycle_flags=target_lifecycle_flags,
                policy_decisions=(write_decision,),
                metadata={
                    "policy_allowed": False,
                    "policy_reasons": [reference_reason],
                    "requested_source_id": source_id,
                    "replacement_source_id": replacement_source_id,
                },
            )
        canonical_replacement_source_id = reference.id if reference else replacement_source_id
    if duplicate_of_source_id:
        reference, reference_reason = await _validate_correction_reference(
            organization_id=organization_id,
            memory=memory,
            reference_source_id=duplicate_of_source_id,
            reference_kind="duplicate",
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )
        if reference_reason:
            return _correction_preview_denied(
                source_id=memory.id,
                action=normalized_action,
                reason=reference_reason,
                target_lifecycle_state=target_lifecycle_state,
                target_lifecycle_flags=target_lifecycle_flags,
                policy_decisions=(write_decision,),
                metadata={
                    "duplicate_of_source_id": duplicate_of_source_id,
                    "policy_allowed": False,
                    "policy_reasons": [reference_reason],
                    "requested_source_id": source_id,
                },
            )
        canonical_duplicate_of_source_id = reference.id if reference else duplicate_of_source_id

    recall_impact, synthesis_impact = _correction_impact(
        target_lifecycle_state,
        target_lifecycle_flags,
    )
    affected_source_ids = [memory.id]
    affected_derived_ids: list[str] = []
    derived_lookup_complete = False
    try:
        runtime = await memory_lifecycle.get_surreal_graph_runtime(organization_id)
        declared_ids = _correction_derived_ids(memory)
        reader = ReaderScope.granted(
            principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )
        affected_derived_ids = list(
            await named_entries(
                organization_id, declared_ids, reader, entity_manager=runtime.entity_manager
            )
        )
        targets = await memory_lifecycle._correction_graph_entity_ids(
            runtime,
            organization_id=organization_id,
            memory=memory,
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            writable_projects=writable_projects,
            maintained_projects=maintained_projects,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )
        # The caller may have written these IDs. One that the correction can't
        # touch and the caller couldn't open counts as one that isn't there.
        known_ids = {*affected_derived_ids, *targets.authorized}
        lookup_failures = (set(declared_ids) - known_ids) | targets.lookup_failures
        descendants = await discover_source_correction_descendants(
            runtime,
            organization_id=organization_id,
            source_id=memory.id,
            entity_ids=[*targets.authorized, *targets.projections],
        )
        if (
            visible
            and descendants.complete
            and not targets.truncated
            and not targets.lookup_failures
            and not await memory_lifecycle.restore_left_something_hidden(
                runtime,
                memory=memory,
                entity_ids=descendants.entity_ids,
                raw_memory_ids=descendants.raw_memory_ids,
            )
        ):
            return nothing_to_restore
        affected_derived_ids = await memory_lifecycle._readable_correction_targets(
            runtime,
            source_id=memory.id,
            entity_ids=[
                *descendants.entity_ids,
                *(entity_id for entity_id in declared_ids if entity_id in known_ids),
            ],
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            log_event="memory_correction_preview_descendant_unreadable",
            lookup_failures=lookup_failures,
        )
        for memory_id in descendants.raw_memory_ids:
            row = await get_raw_memory(organization_id=organization_id, memory_id=memory_id)
            if row is None:
                lookup_failures.add(memory_id)
                continue
            if _authorize_share_source_read(
                memory=row,
                principal_id=principal_id,
                accessible_projects=accessible_projects,
                accessible_teams=accessible_teams,
                accessible_delegations=accessible_delegations,
                allowed_memory_scope_keys=allowed_memory_scope_keys,
            ).allowed:
                affected_source_ids.append(memory_id)
        derived_lookup_complete = (
            descendants.complete and not targets.truncated and not lookup_failures
        )
    except Exception as exc:
        memory_lifecycle.log.warning(
            "memory_correction_preview_lookup_failed",
            source_id=memory.id,
            error_type=type(exc).__name__,
        )
    metadata = {
        "duplicate_of_source_id": canonical_duplicate_of_source_id,
        # The revision this plan was drawn against, so an apply can pin itself
        # to it and refuse if the memory changed after the preview was shown.
        "observed_revision": memory.observed_revision,
        "policy_allowed": True,
        "policy_reasons": [write_decision.reason],
        "replacement_source_id": canonical_replacement_source_id,
        "requested_source_id": source_id,
        "revises_content": normalized_action == "revise",
        "derived_lookup_complete": derived_lookup_complete,
    }
    return MemoryCorrectionPreview(
        allowed=True,
        source_id=memory.id,
        action=normalized_action,
        reason=reason or f"{normalized_action}_preview_allowed",
        target_lifecycle_state=target_lifecycle_state,
        target_lifecycle_flags=target_lifecycle_flags,
        affected_source_ids=affected_source_ids,
        affected_derived_ids=affected_derived_ids,
        reversible=True,
        recall_impact=recall_impact,
        synthesis_impact=synthesis_impact,
        audit_action=_correction_audit_action(normalized_action),
        policy_decisions=(write_decision,),
        metadata=metadata,
    )


def _correction_metadata(
    *,
    memory: RawMemory,
    preview: MemoryCorrectionPreview,
    reason: str | None,
    replacement_source_id: str | None,
    duplicate_of_source_id: str | None,
    revised_content: str | None,
    principal_id: str | None,
    entry_edit: tuple[Entity, Entity] | None = None,
) -> dict[str, object]:
    metadata = dict(memory.metadata)
    history = list(_metadata_dict_values(metadata, "correction_history"))
    now = datetime.now(UTC).isoformat()
    prior_lifecycle = memory_lifecycle_from_metadata(
        metadata,
        source_id=memory.id,
        review_state=memory.review_state,
    )
    prior_state = str(prior_lifecycle.state)
    if preview.action == "revise" and revised_content is not None:
        replaced, title = [(memory.title, memory.raw_content)], memory.title
        if entry_edit is not None:
            before, after = entry_edit
            title = after.name
            if not had_words_of(memory, before):
                replaced.append((before.name, before.content))
        metadata["content_revisions"] = [
            *_metadata_dict_values(metadata, "content_revisions"),
            *(
                {
                    "revision": memory.revision,
                    "title": old_title,
                    "content": old_content,
                    "reason": reason or preview.reason,
                    "created_at": now,
                    "created_by_user_id": principal_id,
                }
                for old_title, old_content in replaced
                if (old_title, old_content) != (title, revised_content)
            ),
        ]
    if preview.action == "restore":
        for key in _RETIREMENT_METADATA_KEYS:
            metadata.pop(key, None)
        metadata["restored_at"] = now
        lifecycle = MemoryLifecycle(
            state=preview.target_lifecycle_state,
            source_id=memory.id,
            action=preview.action,
            reason=reason or preview.reason,
            prior_state=prior_state,
            reversible=True,
        )
    else:
        metadata["lifecycle_action"] = preview.action
        metadata["lifecycle_state"] = preview.target_lifecycle_state
        metadata["lifecycle_flags"] = preview.target_lifecycle_flags
        metadata["lifecycle_reason"] = reason or preview.reason
        metadata[f"{preview.action.removeprefix('mark_')}_at"] = now
        if replacement_source_id:
            metadata["superseded_by_source_id"] = replacement_source_id
        if duplicate_of_source_id:
            metadata["duplicate_of_source_id"] = duplicate_of_source_id
        lifecycle = MemoryLifecycle(
            state=preview.target_lifecycle_state,
            source_id=memory.id,
            action=preview.action,
            reason=reason or preview.reason,
            prior_state=prior_state,
            replacement_source_id=replacement_source_id,
            duplicate_of_source_id=duplicate_of_source_id,
            derived_ids=preview.affected_derived_ids,
            flags=preview.target_lifecycle_flags,
            reversible=preview.reversible,
        )
    history.append(
        {
            "action": preview.action,
            "audit_action": preview.audit_action,
            "reason": reason or preview.reason,
            "target_lifecycle_state": preview.target_lifecycle_state,
            "target_lifecycle_flags": preview.target_lifecycle_flags,
            "created_at": now,
            "replacement_source_id": replacement_source_id,
            "duplicate_of_source_id": duplicate_of_source_id,
            "prior_revision": memory.revision,
            "created_by_user_id": principal_id,
        }
    )
    metadata["correction_history"] = history
    metadata = with_memory_lifecycle_metadata(metadata, lifecycle)
    return with_reflection_finding_metadata(
        metadata,
        ReflectionFinding(
            kind=correction_finding_kind(preview.action),
            target_source_id=memory.id,
            reason=reason or preview.reason,
            action=preview.action,
            lifecycle_state=lifecycle.state,
            source_ids=[memory.id],
            related_source_ids=[
                item for item in (replacement_source_id, duplicate_of_source_id) if item is not None
            ],
            policy_reasons=_metadata_str_values(preview.metadata or {}, "policy_reasons"),
            reversible=preview.reversible,
            metadata={
                "audit_action": preview.audit_action,
                "target_lifecycle_state": preview.target_lifecycle_state,
                "target_lifecycle_flags": preview.target_lifecycle_flags,
            },
        ),
    )


def _corrected_memory(
    *,
    memory: RawMemory,
    preview: MemoryCorrectionPreview,
    reason: str | None,
    revised_content: str | None,
    principal_id: str | None,
    replacement_source_id: str | None = None,
    duplicate_of_source_id: str | None = None,
    stamps: Mapping[str, object] | None = None,
    entry_edit: tuple[Entity, Entity] | None = None,
) -> RawMemory:
    """The memory as a correction stores it."""
    review_state = memory.review_state
    if preview.action == "restore" and review_state not in _RECALLED_REVIEW_STATES:
        prior = _metadata_str(memory.metadata, "prior_review_state")
        review_state = prior if prior in _RECALLED_REVIEW_STATES else "pending"
    metadata = _correction_metadata(
        memory=memory,
        preview=preview,
        reason=reason,
        replacement_source_id=replacement_source_id,
        duplicate_of_source_id=duplicate_of_source_id,
        revised_content=revised_content,
        principal_id=principal_id,
        entry_edit=entry_edit,
    )
    if preview.action == "restore" and "review_state" in metadata:
        # A review keeps a copy of its verdict here, and graph rows read it.
        metadata["review_state"] = review_state
    metadata |= stamps or {}
    content = revised_content if preview.action == "revise" else None
    return replace(
        memory,
        title=memory.title if entry_edit is None else entry_edit[1].name,
        raw_content=memory.raw_content if content is None else content,
        review_state=review_state,
        metadata=metadata,
    )


async def apply_memory_correction(
    *,
    organization_id: str,
    source_id: str,
    principal_id: str | None,
    action: str,
    reason: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    writable_projects: Iterable[str] | None = None,
    maintained_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
    replacement_source_id: str | None = None,
    duplicate_of_source_id: str | None = None,
    revised_content: str | None = None,
    expected_revision: int | None = None,
    stamps: Mapping[str, object] | None = None,
    entry_edit: tuple[Entity, Entity] | None = None,
) -> MemoryCorrectionResult:
    """Correct a memory and what was made from it.

    ``stamps`` is metadata that the server writes in the same save.
    ``entry_edit`` is the memory's entry before and after an edit that revises
    the memory. It gives the memory its title too, and words that only the
    entry had go into the memory's history.
    """
    accessible_projects = None if accessible_projects is None else tuple(accessible_projects)
    writable_projects = None if writable_projects is None else tuple(writable_projects)
    maintained_projects = None if maintained_projects is None else tuple(maintained_projects)
    accessible_teams = None if accessible_teams is None else tuple(accessible_teams)
    accessible_delegations = (
        None if accessible_delegations is None else tuple(accessible_delegations)
    )
    allowed_memory_scope_keys = (
        None if allowed_memory_scope_keys is None else frozenset(allowed_memory_scope_keys)
    )
    memory = await _load_correction_memory(organization_id=organization_id, source_id=source_id)
    preview = await _preview_loaded_memory_correction(
        memory=memory,
        organization_id=organization_id,
        source_id=source_id,
        principal_id=principal_id,
        action=action,
        reason=reason,
        accessible_projects=accessible_projects,
        writable_projects=writable_projects,
        maintained_projects=maintained_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        replacement_source_id=replacement_source_id,
        duplicate_of_source_id=duplicate_of_source_id,
        revised_content=revised_content,
        entry_edit=entry_edit,
    )
    if not preview.allowed:
        return MemoryCorrectionResult(applied=False, preview=preview)

    if memory is None:
        denied = _correction_preview_denied(
            source_id=source_id,
            action=preview.action,
            reason="memory_source_not_found",
            target_lifecycle_state=preview.target_lifecycle_state,
            target_lifecycle_flags=preview.target_lifecycle_flags,
        )
        return MemoryCorrectionResult(applied=False, preview=denied)
    if memory.observed_revision is None:
        denied = _correction_preview_denied(
            source_id=memory.id,
            action=preview.action,
            reason=SOURCE_REVISION_UNAVAILABLE_REASON,
            target_lifecycle_state=preview.target_lifecycle_state,
            target_lifecycle_flags=preview.target_lifecycle_flags,
        )
        return MemoryCorrectionResult(applied=False, preview=denied)
    if expected_revision is not None and expected_revision != memory.observed_revision:
        raise RevisionConflictError(memory.id, expected_revision, memory.observed_revision)
    preview_metadata = preview.metadata or {}
    canonical_replacement_source_id = (
        _metadata_str(preview_metadata, "replacement_source_id") or replacement_source_id
    )
    canonical_duplicate_of_source_id = (
        _metadata_str(preview_metadata, "duplicate_of_source_id") or duplicate_of_source_id
    )
    updated = _corrected_memory(
        memory=memory,
        preview=preview,
        reason=reason,
        revised_content=revised_content,
        principal_id=principal_id,
        replacement_source_id=canonical_replacement_source_id,
        duplicate_of_source_id=canonical_duplicate_of_source_id,
        stamps=stamps,
        entry_edit=entry_edit,
    )
    due_at = datetime.now(UTC)
    save_kwargs: dict[str, Any] = {
        "expected_revision": memory.observed_revision,
        "correction_due_at": due_at,
    }
    if preview.action == "supersede" and canonical_replacement_source_id is not None:
        save_kwargs["superseded_by_memory_id"] = canonical_replacement_source_id
    if preview.action == "restore":
        save_kwargs["cleared_metadata_keys"] = _RETIREMENT_METADATA_KEYS
    saved = await save_raw_memory(updated, **save_kwargs)
    (
        affected_entity_ids,
        refused_entity_ids,
        projection_walk_truncated,
        propagation,
    ) = await _project_correction_to_graph(
        organization_id=organization_id,
        memory=saved,
        preview=preview,
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        writable_projects=writable_projects,
        maintained_projects=maintained_projects,
        replacement_source_id=canonical_replacement_source_id,
        duplicate_of_source_id=canonical_duplicate_of_source_id,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
    )
    if propagation.complete:
        await settle_mark(organization_id, saved.id, due_at)
    # A correction can retire graph descendants through content-side state
    # alone, which the graph client's write seam never sees.
    invalidate_graph_caches(organization_id)
    return MemoryCorrectionResult(
        applied=True,
        preview=preview,
        updated_memory=saved,
        affected_entity_ids=affected_entity_ids,
        refused_entity_ids=await _named_rows_to_disclose(
            organization_id,
            refused_entity_ids,
            ReaderScope.granted(
                principal_id,
                accessible_projects=accessible_projects,
                accessible_teams=accessible_teams,
                accessible_delegations=accessible_delegations,
                allowed_memory_scope_keys=allowed_memory_scope_keys,
            ),
        ),
        projection_walk_truncated=projection_walk_truncated,
        affected_raw_memory_ids=propagation.raw_memory_ids,
        propagation_complete=propagation.complete and not refused_entity_ids,
        left_behind=propagation.left_behind,
    )
