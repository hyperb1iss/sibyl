"""Memory policy decisions for scoped memory operations."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sibyl_core.auth.context import MemoryPolicyContext
from sibyl_core.models.memory_scope import MemoryScope

# The read rule takes a row's audience from these three metadata fields (a
# graph row's scope column folds in through `memory_row_scope_metadata`). A
# private row's owner resolves as principal_id or scope_key, and a project row
# is served to every member named by scope_key, so all three are authorization
# inputs and none may come from a request body.
MEMORY_OWNER_METADATA_KEYS = frozenset(
    {
        "memory_scope",
        "principal_id",
        "scope_key",
        # Migration provenance. A write may not supply these: they tell the
        # scope backfill's reverse pass which rows it owns and what to restore
        # them to, so a payload that forges them can nominate itself for a
        # rollback that strips its scope.
        "scope_backfill_source",
        "scope_backfill_prior",
    }
)

# Capture provenance. These name the raw row a graph row was projected from,
# and the correction write-through resolves its targets by querying them, so a
# payload that can set them can nominate any row it can currently write to be
# retired later by a correction on an unrelated capture. The server stamps
# them from the completed raw write after this strip runs
# (`memory_pipeline/capture.py`). A `raw_memory_id` a client sends is only a
# claim: the entity create route re-attaches provenance after its capture
# claim proves the raw row, and builds it from that row, never from the body.
EVAL_ADMISSION_METADATA_KEY = "eval_admission"
EVAL_CONSOLIDATION_METADATA_KEY = "eval_consolidation"
# When a time-boxed capture retires itself. The server stamps it from the
# validated request field (`services/memory_expiry.py`), because a payload
# that could write it directly could keep a notice live past the cap.
CAPTURE_EXPIRES_AT_METADATA_KEY = "expires_at"

MEMORY_PROVENANCE_METADATA_KEYS = frozenset(
    {
        EVAL_ADMISSION_METADATA_KEY,
        EVAL_CONSOLIDATION_METADATA_KEY,
        CAPTURE_EXPIRES_AT_METADATA_KEY,
        "raw_memory_id",
        "raw_source_id",
        "correction_blockers",
        "correction_history",
        "source_bindings",
        "source_snapshot_sha256",
        "source_validation_pending",
        "source_validation_context",
        "lifecycle_reconciliation_pending",
    }
)

# Lineage. These name the captures and rows a graph row was made from. A
# correction of any of them retires the row, whoever owns it, so a payload
# that could set one could list its writer's own memory on a teammate's row
# and retire that row with it.
MEMORY_LINEAGE_METADATA_KEYS = frozenset(
    {
        "raw_source_ids",
        "review_capture_id",
        "parent_entity_id",
        "source_entity_id",
        "projection_kind",
    }
)

# Results. Answers name what came of a memory under these keys. A correction
# still follows the ones that an older memory holds, and no write adds any.
MEMORY_RESULT_METADATA_KEYS = frozenset({"derived_ids", "promoted_ids", "relationship_ids"})

# Work-item actors and the instant they acted, stamped by the server from the
# authenticated caller. The team activity view credits a completion to
# `completed_by` at `completed_at`, so a payload that could set either, or
# `modified_by`, could hand one member's work to another or move it in time.
# Restores re-attach the stored values through `work_item_actor_metadata`.
WORK_ITEM_ACTOR_METADATA_KEYS = frozenset({"completed_at", "completed_by", "modified_by"})

SERVER_OWNED_METADATA_KEYS = (
    MEMORY_OWNER_METADATA_KEYS
    | MEMORY_PROVENANCE_METADATA_KEYS
    | MEMORY_LINEAGE_METADATA_KEYS
    | MEMORY_RESULT_METADATA_KEYS
    | WORK_ITEM_ACTOR_METADATA_KEYS
)


# Work items are addressed by project membership through project_id, which
# every read path already enforces. Giving them a memory scope as well would
# add a second audience channel that only some writers fill in, splitting the
# population in two and hiding them from lookups that thread project access
# but no reader identity.
PROJECT_ADDRESSED_TYPES = frozenset({"project", "epic", "task"})


class MemoryPolicyAction(StrEnum):
    READ = "read"
    REFLECT = "reflect"
    SHARE = "share"
    WRITE = "write"


@dataclass(frozen=True, slots=True)
class MemoryPolicyDecision:
    action: MemoryPolicyAction
    allowed: bool
    reason: str
    memory_scope: MemoryScope
    scope_key: str | None = None
    policy_context: MemoryPolicyContext | None = None


@dataclass(frozen=True, slots=True)
class _PolicyInputs:
    principal_id: str | None
    memory_scope: MemoryScope | str | None
    scope_key: str | None
    project_id: str | None
    agent_id: str | None
    accessible_projects: Iterable[str] | None
    accessible_teams: Iterable[str] | None
    accessible_delegations: Iterable[str] | None


def _coerce_scope(value: MemoryScope | str) -> MemoryScope | None:
    if isinstance(value, MemoryScope):
        return value
    try:
        return MemoryScope(str(value))
    except ValueError:
        return None


def _string_set(values: Iterable[str] | None) -> set[str] | None:
    if values is None:
        return None
    return {str(value) for value in values}


def memory_scope_policy_key(memory_scope: MemoryScope | str, scope_key: str | None) -> str:
    """Canonical policy key for an API-key memory-space grant.

    Must stay byte-identical to the API's api_key_memory_scope_key so native
    retrieval scope filtering matches the keys minted onto API keys.
    """
    return f"{str(memory_scope).strip()}\x1f{'' if scope_key is None else str(scope_key).strip()}"


def _deny(
    *,
    action: MemoryPolicyAction = MemoryPolicyAction.READ,
    reason: str,
    memory_scope: MemoryScope,
    scope_key: str | None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    return MemoryPolicyDecision(
        action=action,
        allowed=False,
        reason=reason,
        memory_scope=memory_scope,
        scope_key=scope_key,
        policy_context=policy_context,
    )


def _allow(
    *,
    action: MemoryPolicyAction = MemoryPolicyAction.READ,
    reason: str,
    memory_scope: MemoryScope,
    scope_key: str | None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    return MemoryPolicyDecision(
        action=action,
        allowed=True,
        reason=reason,
        memory_scope=memory_scope,
        scope_key=scope_key,
        policy_context=policy_context,
    )


def _resolve_policy_inputs(
    *,
    policy_context: MemoryPolicyContext | None,
    principal_id: str | None,
    memory_scope: MemoryScope | str | None,
    scope_key: str | None,
    project_id: str | None,
    agent_id: str | None,
    accessible_projects: Iterable[str] | None,
    accessible_teams: Iterable[str] | None,
    accessible_delegations: Iterable[str] | None,
) -> _PolicyInputs:
    if policy_context is None:
        return _PolicyInputs(
            principal_id=principal_id,
            memory_scope=memory_scope,
            scope_key=scope_key,
            project_id=project_id,
            agent_id=agent_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
        )

    return _PolicyInputs(
        principal_id=principal_id if principal_id is not None else policy_context.actor_user_id,
        memory_scope=memory_scope if memory_scope is not None else policy_context.memory_space,
        scope_key=scope_key if scope_key is not None else policy_context.scope_key,
        project_id=project_id if project_id is not None else policy_context.project_id,
        agent_id=agent_id if agent_id is not None else policy_context.agent_id,
        accessible_projects=accessible_projects
        if accessible_projects is not None
        else policy_context.accessible_projects,
        accessible_teams=accessible_teams
        if accessible_teams is not None
        else policy_context.accessible_teams,
        accessible_delegations=accessible_delegations
        if accessible_delegations is not None
        else policy_context.accessible_delegations,
    )


def _missing_memory_scope(
    *,
    action: MemoryPolicyAction,
    scope_key: str | None,
    policy_context: MemoryPolicyContext | None,
) -> MemoryPolicyDecision:
    return MemoryPolicyDecision(
        action=action,
        allowed=False,
        reason="missing_memory_scope",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=scope_key,
        policy_context=policy_context,
    )


def authorize_memory_read(
    *,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
    project_id: str | None = None,
    agent_id: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    inputs = _resolve_policy_inputs(
        policy_context=policy_context,
        principal_id=principal_id,
        memory_scope=memory_scope,
        scope_key=scope_key,
        project_id=project_id,
        agent_id=agent_id,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )
    if inputs.memory_scope is None:
        return _missing_memory_scope(
            action=MemoryPolicyAction.READ,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    normalized_scope = _coerce_scope(inputs.memory_scope)
    if normalized_scope is None:
        return MemoryPolicyDecision(
            action=MemoryPolicyAction.READ,
            allowed=False,
            reason="scope_not_enabled",
            memory_scope=MemoryScope.PRIVATE,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if not inputs.principal_id:
        return _deny(
            reason="principal_mismatch",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.PRIVATE:
        if inputs.agent_id:
            return _allow(
                reason="agent_diary_private_read_allowed",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            reason="private_principal_bound",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.PROJECT:
        if not inputs.scope_key:
            return _deny(
                reason="missing_scope_key",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        projects = _string_set(inputs.accessible_projects)
        if projects is None or inputs.scope_key not in projects:
            return _deny(
                reason="unverified_membership",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            reason="project_access_verified",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.DELEGATED:
        if not inputs.scope_key:
            return _deny(
                reason="missing_scope_key",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        delegations = _string_set(inputs.accessible_delegations)
        if delegations is None or inputs.scope_key not in delegations:
            return _deny(
                reason="unverified_membership",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            reason="delegated_access_verified",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.TEAM:
        if not inputs.scope_key:
            return _deny(
                reason="missing_scope_key",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        teams = _string_set(inputs.accessible_teams)
        if teams is None or inputs.scope_key not in teams:
            return _deny(
                reason="unverified_membership",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            reason="team_access_verified",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    return _deny(
        reason="scope_not_enabled",
        memory_scope=normalized_scope,
        scope_key=inputs.scope_key,
        policy_context=policy_context,
    )


def _authorize_mutating_action(
    *,
    action: MemoryPolicyAction,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    inputs = _resolve_policy_inputs(
        policy_context=policy_context,
        principal_id=principal_id,
        memory_scope=memory_scope,
        scope_key=scope_key,
        project_id=None,
        agent_id=None,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )
    if inputs.memory_scope is None:
        return _missing_memory_scope(
            action=action,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    normalized_scope = _coerce_scope(inputs.memory_scope)
    if normalized_scope is None:
        return MemoryPolicyDecision(
            action=action,
            allowed=False,
            reason="scope_not_enabled",
            memory_scope=MemoryScope.PRIVATE,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if not inputs.principal_id:
        return _deny(
            action=action,
            reason="principal_mismatch",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope in {
        MemoryScope.SHARED,
        MemoryScope.ORGANIZATION,
        MemoryScope.PUBLIC,
    }:
        return _deny(
            action=action,
            reason="scope_not_enabled",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.TEAM:
        if not inputs.scope_key:
            return _deny(
                action=action,
                reason="missing_scope_key",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        teams = _string_set(inputs.accessible_teams)
        if teams is None or inputs.scope_key not in teams:
            return _deny(
                action=action,
                reason="unverified_membership",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        if action is MemoryPolicyAction.SHARE:
            return _deny(
                action=action,
                reason="scope_crossing_requires_promotion",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            action=action,
            reason=f"same_scope_{action.value}_allowed",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.PRIVATE:
        if action is MemoryPolicyAction.SHARE:
            return _deny(
                action=action,
                reason="scope_crossing_requires_promotion",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            action=action,
            reason=f"same_scope_{action.value}_allowed",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.PROJECT:
        if not inputs.scope_key:
            return _deny(
                action=action,
                reason="missing_scope_key",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        projects = _string_set(inputs.accessible_projects)
        if projects is None or inputs.scope_key not in projects:
            return _deny(
                action=action,
                reason="unverified_membership",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        if action is MemoryPolicyAction.SHARE:
            return _deny(
                action=action,
                reason="scope_crossing_requires_promotion",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            action=action,
            reason=f"same_scope_{action.value}_allowed",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    if normalized_scope is MemoryScope.DELEGATED:
        if not inputs.scope_key:
            return _deny(
                action=action,
                reason="missing_scope_key",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        delegations = _string_set(inputs.accessible_delegations)
        if delegations is None or inputs.scope_key not in delegations:
            return _deny(
                action=action,
                reason="unverified_membership",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        if action is MemoryPolicyAction.SHARE:
            return _deny(
                action=action,
                reason="scope_crossing_requires_promotion",
                memory_scope=normalized_scope,
                scope_key=inputs.scope_key,
                policy_context=policy_context,
            )
        return _allow(
            action=action,
            reason=f"same_scope_{action.value}_allowed",
            memory_scope=normalized_scope,
            scope_key=inputs.scope_key,
            policy_context=policy_context,
        )

    return _deny(
        action=action,
        reason="scope_not_enabled",
        memory_scope=normalized_scope,
        scope_key=inputs.scope_key,
        policy_context=policy_context,
    )


def authorize_memory_write(
    *,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    return _authorize_mutating_action(
        action=MemoryPolicyAction.WRITE,
        principal_id=principal_id,
        memory_scope=memory_scope,
        scope_key=scope_key,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        policy_context=policy_context,
    )


def authorize_memory_correction(
    *,
    principal_id: str | None,
    author_id: str | None,
    memory_scope: MemoryScope | str | None,
    scope_key: str | None,
    accessible_projects: Iterable[str] | None,
    maintained_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
) -> MemoryPolicyDecision:
    """Whether the caller may correct or re-review a capture.

    Every correction retires, rewrites, or restores the capture, and so does
    a review-state change, so neither is a read-level action. A private
    capture answers only to its author. A project capture needs write access
    to its project (``accessible_projects`` lists the caller's contributor or
    higher projects), and someone else's project capture also takes a
    maintainer grant there, the same bar a graph delete clears.
    ``maintained_projects`` lists the projects where the caller holds project
    maintainer or higher; omitting it grants none.
    """
    scope = _coerce_scope(memory_scope) if memory_scope is not None else None
    if scope is MemoryScope.PRIVATE and author_id != principal_id:
        return _deny(
            action=MemoryPolicyAction.WRITE,
            reason="principal_mismatch",
            memory_scope=scope,
            scope_key=scope_key,
        )
    decision = authorize_memory_write(
        principal_id=principal_id,
        memory_scope=memory_scope,
        scope_key=scope_key,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )
    if (
        decision.allowed
        and scope is MemoryScope.PROJECT
        and author_id != principal_id
        and scope_key not in set(maintained_projects or ())
    ):
        return _deny(
            action=MemoryPolicyAction.WRITE,
            reason="project_maintainer_required",
            memory_scope=scope,
            scope_key=scope_key,
        )
    return decision


def authorize_memory_share(
    *,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    return _authorize_mutating_action(
        action=MemoryPolicyAction.SHARE,
        principal_id=principal_id,
        memory_scope=memory_scope,
        scope_key=scope_key,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        policy_context=policy_context,
    )


def authorize_memory_reflect(
    *,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    policy_context: MemoryPolicyContext | None = None,
) -> MemoryPolicyDecision:
    return _authorize_mutating_action(
        action=MemoryPolicyAction.REFLECT,
        principal_id=principal_id,
        memory_scope=memory_scope,
        scope_key=scope_key,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        policy_context=policy_context,
    )


@dataclass(frozen=True, slots=True)
class DefaultWriteScope:
    """The scope a capture that named none resolves to, and why."""

    memory_scope: MemoryScope
    scope_key: str | None
    reason: str


def resolve_default_write_scope(
    *,
    project_id: str | None,
    project_default: MemoryScope | None,
    writable_projects: Iterable[str] | None,
    project_scope_granted: bool,
    private_scope_granted: bool = True,
) -> DefaultWriteScope:
    """Resolve an unscoped capture against its project's default write scope.

    Private unless the project opted into project scope and this writer could
    have written there explicitly. A writer that could not falls back to
    private rather than failing every remember in a project it can only read.

    A credential narrowed to project memory with no private grant is the one
    case that lands in the project regardless of the default: private would
    refuse every write, and narrowing the key to that project is already the
    owner's explicit choice of audience.

    The reason says which rule applied, so the receipt can tell the caller.
    """
    private = MemoryScope.PRIVATE
    if not project_id:
        return DefaultWriteScope(private, None, "default_scope_no_project")
    writable = _string_set(writable_projects)
    can_write_project = writable is not None and project_id in writable and project_scope_granted
    if project_default is not MemoryScope.PROJECT:
        if not private_scope_granted and can_write_project:
            return DefaultWriteScope(MemoryScope.PROJECT, project_id, "default_scope_credential")
        return DefaultWriteScope(private, None, "default_scope_project_private")
    if writable is None or project_id not in writable:
        return DefaultWriteScope(private, None, "default_scope_requires_contributor")
    if not project_scope_granted:
        return DefaultWriteScope(private, None, "default_scope_api_key_denied")
    return DefaultWriteScope(MemoryScope.PROJECT, project_id, "default_scope_project")


def _optional_str(value: object) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


#: Stands for the project of a row that names one with a value that isn't
#: text. The row was for that project's members, and nothing says who they
#: are, so it is a project that nobody can be in. No ID that Sibyl gives has a
#: space, and `memory_metadata_read_allowed` turns this one down even for
#: somebody who has it.
UNREADABLE_PROJECT_ID = "project_id is not text"


def stated_project_id(metadata: Mapping[str, Any] | None) -> str | None:
    """The project that a row's metadata names. Empty text names none."""
    value = metadata.get("project_id") if isinstance(metadata, Mapping) else None
    if value is None or isinstance(value, str):
        return value or None
    return UNREADABLE_PROJECT_ID


#: Rows from before Sibyl 1.3 hold a second copy of their metadata under this
#: key of it, and readers fill the keys that a row lacks from that copy.
METADATA_COPY_KEY = "metadata"


def require_plain_metadata[Fields: Mapping[str, Any] | None](metadata: Fields) -> Fields:
    """Refuse metadata that readers would take for more than its checks saw.

    Every check of a write looks at the keys that were sent. A copy inside them
    would count for readers without having been checked, so no write brings one.
    A project that isn't text is refused because nobody could open the row.
    """
    if metadata and METADATA_COPY_KEY in metadata:
        raise ValueError(
            "metadata.metadata can't be set: send its keys in metadata itself, not one level down"
        )
    if stated_project_id(metadata) == UNREADABLE_PROJECT_ID:
        raise ValueError("metadata.project_id must be text: the ID of a project")
    return metadata


def memory_row_project_id(
    metadata: Mapping[str, Any] | None,
    *,
    entity_type: str | None = None,
    entity_id: str | None = None,
) -> str | None:
    """The project a row is addressed by, if any.

    A project row is addressed by its own id; everything else carries the id
    in its metadata. Both shapes have to resolve, because an unstamped work
    item's only audience channel is this value.
    """
    if entity_type is not None and str(entity_type).lower() == MemoryScope.PROJECT.value:
        return _optional_str(entity_id)
    return stated_project_id(metadata)


def memory_row_scope_metadata(
    metadata: Mapping[str, Any] | None,
    row: Mapping[str, Any],
) -> dict[str, Any]:
    """A stored graph row's metadata, with its scope column filling a lost stamp.

    A graph row carries its scope twice: stamped into the attribute bag, and
    promoted to the indexed ``memory_scope`` column. Writers set both from one
    value, but a bag that lost its stamp reads as unscoped, and the read rule
    admits an unscoped row to every reader of its project. Every surface that
    parses a stored row folds the column in here, so search and a direct read
    cannot disagree about who may see it. A stamp the bag carries always wins.
    For the same reason, a project that isn't text gets its one reading here.
    """
    fields = dict(metadata) if isinstance(metadata, Mapping) else {}
    column = row.get("memory_scope")
    if fields.get("memory_scope") is None and column is not None:
        fields["memory_scope"] = column
    if stated_project_id(fields) == UNREADABLE_PROJECT_ID:
        fields["project_id"] = UNREADABLE_PROJECT_ID
    return fields


def private_scope_granted_for(
    allowed_memory_scope_keys: Iterable[str] | None,
    *,
    principal_id: str | None,
) -> bool:
    """Whether this caller's credential still carries a private memory grant.

    An API key narrowed to a project must not read the principal's own private
    rows just because the principal owns them. No narrowing in play means the
    session is the principal and the grant stands.
    """
    if allowed_memory_scope_keys is None:
        return True
    if principal_id is None:
        return False
    granted = {str(key) for key in allowed_memory_scope_keys}
    return memory_scope_policy_key(MemoryScope.PRIVATE, principal_id) in granted


def memory_row_names_audience(
    metadata: Mapping[str, Any] | None,
    *,
    row_project_id: str | None = None,
) -> bool:
    """Whether a row says who may read it, by a scope or by its project.

    A row that says neither falls back to the people it can be traced to: its
    writer for an entity, and the readers of both its ends for a relationship,
    which records no writer.
    """
    fields = metadata if isinstance(metadata, Mapping) else {}
    return (
        fields.get("memory_scope") is not None
        or (row_project_id or stated_project_id(fields)) is not None
    )


def memory_row_only_reader(
    metadata: Mapping[str, Any] | None,
    *,
    row_author_id: str | None,
    row_project_id: str | None = None,
) -> str | None:
    """The one person a row is readable by, or None when it has another audience.

    A private row names its owner. A row with neither a scope nor a project is
    its writer's: a stored row's `created_by` column, or `Entity.created_by`.
    The attribute bag is no substitute, because a program's name there can sit
    beside the person in the column. None also stands for such a row that names
    nobody, which no one may read.
    """
    fields = metadata if isinstance(metadata, Mapping) else {}
    if not memory_row_names_audience(fields, row_project_id=row_project_id):
        return _optional_str(row_author_id)
    if _coerce_scope(fields.get("memory_scope")) is not MemoryScope.PRIVATE:
        return None
    return _optional_str(fields.get("principal_id")) or _optional_str(fields.get("scope_key"))


def memory_metadata_read_allowed(
    metadata: Mapping[str, Any] | None,
    *,
    principal_id: str | None,
    row_author_id: str | None,
    private_scope_granted: bool,
    accessible_projects: Iterable[str] | None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    row_project_id: str | None = None,
    project_id: str | None = None,
    agent_id: str | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
) -> bool:
    """Decide whether a reader may see a graph row carrying this metadata.

    Every surface that hands graph rows back to a caller runs this, so a
    private memory stays reachable only by its owner no matter which tool
    walked to it.

    A row with neither a scope nor a project is its writer's own, read on the
    same terms as a private one. `memory_row_only_reader` says who that is.

    `organization` marks what the server took in for everyone, such as a page of
    documentation. No caller can write it, and `authorize_memory_read` refuses it, so it
    is decided here, for graph rows alone.

    `private_scope_granted`, `accessible_projects` and `row_author_id` are
    required rather than defaulted, because a caller that forgot one got an
    answer that looked converged. An API key with no private memory grant must
    pass False; a caller that cannot resolve memberships or a writer must pass
    None, which denies rather than admits.
    """
    fields = metadata if isinstance(metadata, Mapping) else {}
    raw_scope = fields.get("memory_scope")
    effective_project = row_project_id or stated_project_id(fields)
    # A check on one row passes the row's own project as an accessible one.
    in_project = effective_project != UNREADABLE_PROJECT_ID and effective_project in (
        _string_set(accessible_projects) or ()
    )
    if raw_scope is None and effective_project is not None:
        # Work items are deliberately unstamped, so an absent scope is not the
        # same as an absent audience: the project is the channel, and skipping
        # it here is what let callers read other projects' tasks by name.
        return in_project
    memory_scope = MemoryScope.PRIVATE if raw_scope is None else _coerce_scope(raw_scope)
    if memory_scope is None:
        return False

    scope_key = _optional_str(fields.get("scope_key"))
    reader = _optional_str(principal_id)
    if memory_scope is MemoryScope.ORGANIZATION:
        # Document search serves the same page to every member and every API
        # key, whatever memory the key was granted, so grants do not count here.
        return reader is not None and (effective_project is None or in_project)
    if memory_scope is MemoryScope.PRIVATE:
        only_reader = memory_row_only_reader(
            fields, row_author_id=row_author_id, row_project_id=row_project_id
        )
        allowed = private_scope_granted and reader is not None and only_reader == reader
    else:
        allowed = authorize_memory_read(
            principal_id=reader,
            memory_scope=memory_scope,
            scope_key=scope_key,
            project_id=project_id,
            agent_id=agent_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
        ).allowed
    if not allowed:
        return False
    if allowed_memory_scope_keys is None:
        return True

    effective_scope_key = reader if memory_scope is MemoryScope.PRIVATE else scope_key
    return memory_scope_policy_key(memory_scope, effective_scope_key) in {
        str(granted) for granted in allowed_memory_scope_keys
    }


def server_provenance_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Lift the server-stamped provenance out of a bag before it is stripped.

    Provenance and lineage name the captures and rows a graph row was made
    from, which is how a correction finds that row and how the projection
    boundary reads the capture's current verdict. They are server-owned
    precisely because a caller that could set them could nominate any row it
    can write to be retired by a correction on an unrelated capture, so
    `stamp_memory_scope_metadata` drops them from every incoming bag.

    The capture pipeline is not an incoming bag. It stamps these keys itself
    from the completed raw write, and the strip runs again downstream, so
    without a channel that survives it the authoritative ids never reach the
    row. This is that channel: read the keys here, pass them separately, and
    re-attach them after the strip.
    """

    fields = metadata if isinstance(metadata, Mapping) else {}
    return {
        key: fields[key]
        for key in MEMORY_PROVENANCE_METADATA_KEYS | MEMORY_LINEAGE_METADATA_KEYS
        if fields.get(key) not in (None, "")
    }


def work_item_actor_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Lift the stored work-item actors out of a bag before it is stripped.

    The strip keeps a caller from naming who completed or edited a row. A
    backup restore or an archive import is not a caller naming anyone: it
    carries the server's own record of writes it already performed, so it
    re-attaches these after the strip, the way provenance is re-attached.
    """

    fields = metadata if isinstance(metadata, Mapping) else {}
    return {
        key: fields[key]
        for key in WORK_ITEM_ACTOR_METADATA_KEYS
        if fields.get(key) not in (None, "")
    }


def stamp_memory_scope_metadata(
    metadata: Mapping[str, Any] | None,
    *,
    memory_scope: MemoryScope | str | None,
    scope_key: str | None,
    principal_id: str | None,
) -> dict[str, Any]:
    """Rebuild a write's scope metadata from authorized values.

    Caller-supplied owner fields are dropped unconditionally, so a payload can
    never name the principal or project a row reads as. A declared scope with
    no authorized owner keeps the scope and loses the owner, which fails the
    read check closed rather than falling back to the payload.

    Capture provenance and lineage go the same way, because the correction
    write-through resolves the rows it retires by querying those keys.
    """
    stamped = {
        key: value
        for key, value in (metadata or {}).items()
        if key not in SERVER_OWNED_METADATA_KEYS
    }
    scope = _coerce_scope(memory_scope) if memory_scope is not None else None
    if scope is None:
        # An unrecognized scope is kept rather than dropped: the read check
        # denies it, while an absent one opens the row to its project.
        if memory_scope is not None:
            stamped["memory_scope"] = memory_scope
        return stamped

    stamped["memory_scope"] = scope.value
    if author := _optional_str(principal_id):
        stamped["principal_id"] = author
    # A private row resolves its owner as principal_id or scope_key, so it
    # carries no scope key at all; on every other scope the key names the
    # audience and principal_id is only authorship.
    if scope is not MemoryScope.PRIVATE and (key := _optional_str(scope_key)):
        stamped["scope_key"] = key
    return stamped


__all__ = [
    "CAPTURE_EXPIRES_AT_METADATA_KEY",
    "MEMORY_LINEAGE_METADATA_KEYS",
    "MEMORY_OWNER_METADATA_KEYS",
    "MEMORY_PROVENANCE_METADATA_KEYS",
    "MEMORY_RESULT_METADATA_KEYS",
    "METADATA_COPY_KEY",
    "PROJECT_ADDRESSED_TYPES",
    "SERVER_OWNED_METADATA_KEYS",
    "UNREADABLE_PROJECT_ID",
    "WORK_ITEM_ACTOR_METADATA_KEYS",
    "DefaultWriteScope",
    "MemoryPolicyAction",
    "MemoryPolicyDecision",
    "authorize_memory_read",
    "authorize_memory_reflect",
    "authorize_memory_share",
    "authorize_memory_write",
    "memory_metadata_read_allowed",
    "memory_row_names_audience",
    "memory_row_project_id",
    "memory_row_scope_metadata",
    "memory_scope_policy_key",
    "private_scope_granted_for",
    "require_plain_metadata",
    "resolve_default_write_scope",
    "server_provenance_metadata",
    "stamp_memory_scope_metadata",
    "stated_project_id",
    "work_item_actor_metadata",
]
