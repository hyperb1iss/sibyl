from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from sibyl_core.auth.context import MemoryPolicyContext
from sibyl_core.auth.memory_policy import (
    MemoryPolicyAction,
    authorize_memory_correction,
    authorize_memory_read,
    authorize_memory_reflect,
    authorize_memory_share,
    authorize_memory_write,
    memory_metadata_read_allowed,
    memory_scope_policy_key,
    private_scope_granted_for,
    stamp_memory_scope_metadata,
)
from sibyl_core.auth.models import OrganizationRole
from sibyl_core.services.surreal_content import MemoryScope


def test_policy_context_authorizes_project_read_with_shared_payload() -> None:
    ctx = MemoryPolicyContext(
        actor_user_id="user-123",
        organization_id="org-123",
        organization_role="member",
        accessible_projects=["project_123", "project_123"],
        memory_space="project",
        scope_key="project_123",
        source_surface="mcp_context",
    )

    decision = authorize_memory_read(policy_context=ctx)

    assert ctx.organization_role is OrganizationRole.MEMBER
    assert ctx.accessible_projects == frozenset({"project_123"})
    assert decision.allowed
    assert decision.reason == "project_access_verified"
    assert decision.policy_context == ctx


def test_policy_context_denies_missing_actor_with_stable_reason() -> None:
    decision = authorize_memory_read(
        policy_context=MemoryPolicyContext(
            actor_user_id=None,
            memory_space="private",
            source_surface="rest_recall",
        )
    )

    assert not decision.allowed
    assert decision.reason == "principal_mismatch"


def test_policy_context_denies_missing_memory_space_with_stable_reason() -> None:
    decision = authorize_memory_write(
        policy_context=MemoryPolicyContext(
            actor_user_id="user-123",
            source_surface="mcp_remember",
        )
    )

    assert not decision.allowed
    assert decision.reason == "missing_memory_scope"


def test_policy_context_authorizes_delegated_read() -> None:
    ctx = MemoryPolicyContext(
        actor_user_id="user-123",
        accessible_delegations=["agent:nova"],
        delegated_authority="agent:nova",
        memory_space="delegated",
        scope_key="agent:nova",
        source_surface="mcp_context",
    )

    decision = authorize_memory_read(policy_context=ctx)

    assert decision.allowed
    assert decision.reason == "delegated_access_verified"


def test_policy_context_explicit_kwargs_take_precedence() -> None:
    ctx = MemoryPolicyContext(
        actor_user_id="user-123",
        accessible_projects={"project_a"},
        memory_space="project",
        scope_key="project_a",
        source_surface="mcp_context",
    )

    decision = authorize_memory_read(
        policy_context=ctx,
        scope_key="project_b",
        accessible_projects={"project_b"},
    )

    assert decision.allowed
    assert decision.reason == "project_access_verified"
    assert decision.scope_key == "project_b"
    assert decision.policy_context == ctx


def test_legacy_kwargs_missing_memory_scope_has_stable_reason() -> None:
    decision = authorize_memory_write(principal_id="user-123")

    assert not decision.allowed
    assert decision.reason == "missing_memory_scope"


def test_legacy_kwargs_do_not_attach_policy_context() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.PRIVATE,
    )

    assert decision.allowed
    assert decision.policy_context is None


def test_private_read_requires_principal() -> None:
    decision = authorize_memory_read(
        principal_id=None,
        memory_scope=MemoryScope.PRIVATE,
    )

    assert decision.action is MemoryPolicyAction.READ
    assert not decision.allowed
    assert decision.reason == "principal_mismatch"


def test_private_read_is_principal_bound() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.PRIVATE,
    )

    assert decision.allowed
    assert decision.reason == "private_principal_bound"


def test_agent_diary_read_names_agent_and_project_scope() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope="private",
        agent_id="nova",
        project_id="project_123",
    )

    assert decision.allowed
    assert decision.reason == "agent_diary_private_read_allowed"


def test_project_read_requires_scope_key() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
    )

    assert not decision.allowed
    assert decision.reason == "missing_scope_key"


def test_project_read_requires_membership_when_projects_are_supplied() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_456",
        accessible_projects={"project_123"},
    )

    assert not decision.allowed
    assert decision.reason == "unverified_membership"


def test_project_read_requires_verified_membership_context() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
    )

    assert not decision.allowed
    assert decision.reason == "unverified_membership"


def test_project_read_allows_preverified_project_access() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        accessible_projects={"project_123"},
    )

    assert decision.allowed
    assert decision.reason == "project_access_verified"


def test_delegated_read_requires_explicit_delegation_access() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.DELEGATED,
        scope_key="agent:nova",
        accessible_delegations={"agent:iris"},
    )

    assert not decision.allowed
    assert decision.reason == "unverified_membership"


def test_delegated_read_allows_explicit_delegation_access() -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=MemoryScope.DELEGATED,
        scope_key="agent:nova",
        accessible_delegations={"agent:nova"},
    )

    assert decision.allowed
    assert decision.reason == "delegated_access_verified"


@pytest.mark.parametrize(
    "memory_scope",
    [MemoryScope.ORGANIZATION, MemoryScope.SHARED, MemoryScope.PUBLIC],
)
def test_unenabled_scopes_are_denied(memory_scope: MemoryScope) -> None:
    decision = authorize_memory_read(
        principal_id="user-123",
        memory_scope=memory_scope,
        scope_key="scope-key",
    )

    assert not decision.allowed
    assert decision.reason == "scope_not_enabled"


@pytest.mark.parametrize(
    ("action", "authorize", "reason"),
    [
        (MemoryPolicyAction.WRITE, authorize_memory_write, "same_scope_write_allowed"),
        (MemoryPolicyAction.REFLECT, authorize_memory_reflect, "same_scope_reflect_allowed"),
    ],
)
def test_write_and_reflect_allow_same_scope_private_actions(action, authorize, reason) -> None:
    decision = authorize(
        principal_id="user-123",
        memory_scope=MemoryScope.PRIVATE,
    )

    assert decision.action is action
    assert decision.allowed
    assert decision.reason == reason


def test_share_is_deny_only_until_memory_spaces_enable_it() -> None:
    decision = authorize_memory_share(
        principal_id="user-123",
        memory_scope=MemoryScope.PRIVATE,
    )

    assert decision.action is MemoryPolicyAction.SHARE
    assert not decision.allowed
    assert decision.reason == "scope_crossing_requires_promotion"


@pytest.mark.parametrize(
    "authorize",
    [authorize_memory_write, authorize_memory_share, authorize_memory_reflect],
)
def test_project_mutation_policy_requires_scope_key(authorize) -> None:
    decision = authorize(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
    )

    assert not decision.allowed
    assert decision.reason == "missing_scope_key"


@pytest.mark.parametrize(
    ("author_id", "scope", "writable", "maintained", "reason"),
    [
        ("user-123", "private", set(), set(), "same_scope_write_allowed"),
        ("someone", "private", set(), {"project_123"}, "principal_mismatch"),
        ("user-123", "project", {"project_123"}, set(), "same_scope_write_allowed"),
        ("user-123", "project", set(), set(), "unverified_membership"),
        ("someone", "project", {"project_123"}, set(), "project_maintainer_required"),
        ("someone", "project", {"project_123"}, {"project_456"}, "project_maintainer_required"),
        ("someone", "project", {"project_123"}, {"project_123"}, "same_scope_write_allowed"),
        (None, "project", {"project_123"}, set(), "project_maintainer_required"),
    ],
)
def test_correction_policy_binds_other_principals_project_captures_to_maintainers(
    author_id, scope, writable, maintained, reason
) -> None:
    decision = authorize_memory_correction(
        principal_id="user-123",
        author_id=author_id,
        memory_scope=scope,
        scope_key="user-123" if scope == "private" else "project_123",
        accessible_projects=writable,
        maintained_projects=maintained,
    )

    assert decision.action is MemoryPolicyAction.WRITE
    assert decision.allowed is (reason == "same_scope_write_allowed")
    assert decision.reason == reason


@pytest.mark.parametrize(
    "authorize",
    [authorize_memory_write, authorize_memory_share, authorize_memory_reflect],
)
def test_project_mutation_policy_requires_membership(authorize) -> None:
    decision = authorize(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_456",
        accessible_projects={"project_123"},
    )

    assert not decision.allowed
    assert decision.reason == "unverified_membership"


@pytest.mark.parametrize(
    ("action", "authorize", "reason"),
    [
        (MemoryPolicyAction.WRITE, authorize_memory_write, "same_scope_write_allowed"),
        (MemoryPolicyAction.REFLECT, authorize_memory_reflect, "same_scope_reflect_allowed"),
    ],
)
def test_project_write_and_reflect_allow_verified_membership(action, authorize, reason) -> None:
    decision = authorize(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        accessible_projects={"project_123"},
    )

    assert decision.action is action
    assert decision.allowed
    assert decision.reason == reason


def test_project_share_remains_denied_with_verified_membership() -> None:
    decision = authorize_memory_share(
        principal_id="user-123",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        accessible_projects={"project_123"},
    )

    assert not decision.allowed
    assert decision.reason == "scope_crossing_requires_promotion"


@pytest.mark.parametrize(
    "authorize",
    [authorize_memory_write, authorize_memory_share, authorize_memory_reflect],
)
def test_disabled_mutation_scopes_have_stable_v0_7_reason(authorize) -> None:
    decision = authorize(
        principal_id="user-123",
        memory_scope=MemoryScope.PUBLIC,
    )

    assert not decision.allowed
    assert decision.reason == "scope_not_enabled"


def test_stamped_metadata_replaces_every_caller_supplied_owner_field() -> None:
    stamped = stamp_memory_scope_metadata(
        {
            "memory_scope": "organization",
            "principal_id": "victim",
            "scope_key": "project_victim",
            "note": "kept",
        },
        memory_scope="private",
        scope_key=None,
        principal_id="author",
    )

    assert stamped == {"memory_scope": "private", "principal_id": "author", "note": "kept"}


def test_stamped_metadata_drops_owner_fields_when_no_scope_is_declared() -> None:
    stamped = stamp_memory_scope_metadata(
        {"principal_id": "victim", "scope_key": "project_victim", "note": "kept"},
        memory_scope=None,
        scope_key=None,
        principal_id="author",
    )

    assert stamped == {"note": "kept"}


def test_stamped_metadata_drops_a_forged_completion_record() -> None:
    """Team activity credits completed_by at completed_at, so a body can't name either."""
    stamped = stamp_memory_scope_metadata(
        {
            "completed_by": "teammate",
            "completed_at": "2026-10-01T00:00:00+00:00",
            "modified_by": "teammate",
            "note": "kept",
        },
        memory_scope="project",
        scope_key="project_1",
        principal_id="author",
    )

    assert {"completed_by", "completed_at", "modified_by"}.isdisjoint(stamped)
    assert stamped["note"] == "kept"


def test_backup_restore_keeps_the_stored_completion_record() -> None:
    """A restore is the server's own record, so the strip does not erase who finished."""
    from sibyl_core.tools.admin import _normalized_backup_metadata

    stored = {
        "status": "done",
        "completed_by": "finisher",
        "completed_at": "2026-10-01T00:00:00+00:00",
        "modified_by": "editor",
        "memory_scope": "project",
        "scope_key": "project_1",
    }

    restored = _normalized_backup_metadata(stored)

    for key in ("completed_by", "completed_at", "modified_by"):
        assert restored[key] == stored[key], key


def test_lineage_never_comes_from_the_payload_but_survives_a_restore() -> None:
    """Correcting a named source retires the row, so only the server may name one."""
    from sibyl_core.tools.admin import _normalized_backup_metadata

    lineage = {
        "raw_source_ids": ["raw-1"],
        "review_capture_id": "raw-2",
        "parent_entity_id": "episode_1",
        "source_entity_id": "episode_1",
        "projection_kind": "passage",
    }
    scope = {"memory_scope": "project", "scope_key": "project_1"}

    stamped = stamp_memory_scope_metadata(lineage, principal_id="author", **scope)
    restored = _normalized_backup_metadata({**lineage, **scope})

    assert lineage.keys().isdisjoint(stamped)
    assert {key: restored[key] for key in lineage} == lineage


def test_stamped_metadata_keeps_an_unrecognized_scope_so_reads_deny() -> None:
    """A typo must not read as "no scope", which is the fail-open case."""
    stamped = stamp_memory_scope_metadata(
        {"memory_scope": "Private", "principal_id": "victim"},
        memory_scope="Private",
        scope_key=None,
        principal_id="author",
    )

    assert stamped == {"memory_scope": "Private"}
    assert not memory_metadata_read_allowed(
        stamped,
        principal_id="author",
        row_author_id=None,
        private_scope_granted=True,
        accessible_projects=set(),
    )
    assert not memory_metadata_read_allowed(
        stamped,
        principal_id="victim",
        row_author_id=None,
        private_scope_granted=True,
        accessible_projects=set(),
    )


def test_stamped_metadata_keeps_a_project_row_on_its_verified_key() -> None:
    stamped = stamp_memory_scope_metadata(
        {"scope_key": "project_victim"},
        memory_scope="project",
        scope_key="project_verified",
        principal_id="author",
    )

    assert stamped == {
        "memory_scope": "project",
        "scope_key": "project_verified",
        "principal_id": "author",
    }


WRITER = "writer"


def _reads_unscoped_row(
    reader: str | None,
    *,
    author: str | None = WRITER,
    metadata: dict[str, object] | None = None,
    **overrides: object,
) -> bool:
    keys = overrides.pop("allowed_memory_scope_keys", None)
    return memory_metadata_read_allowed(
        metadata or {},
        principal_id=reader,
        row_author_id=author,
        private_scope_granted=private_scope_granted_for(keys, principal_id=reader),
        accessible_projects=overrides.pop("accessible_projects", {"project_1"}),
        allowed_memory_scope_keys=keys,
        **overrides,
    )


def test_a_row_naming_no_audience_is_read_only_by_its_writer() -> None:
    assert _reads_unscoped_row(WRITER)
    assert not _reads_unscoped_row("colleague")
    assert not _reads_unscoped_row(None)
    # Nobody is recorded, so nobody reads it, an unauthenticated caller included.
    assert not _reads_unscoped_row("colleague", author=None)
    assert not _reads_unscoped_row(None, author=None)


def test_a_row_naming_no_audience_does_not_take_its_writer_from_the_bag() -> None:
    """The bag is what a payload fills, and it can hold a program's name."""
    planted = {"created_by": "colleague", "principal_id": "colleague", "scope_key": "colleague"}

    assert not _reads_unscoped_row("colleague", metadata=planted)
    assert _reads_unscoped_row(WRITER, metadata=planted)


def test_a_key_without_a_private_grant_does_not_read_its_owners_unscoped_rows() -> None:
    project_only = {memory_scope_policy_key(MemoryScope.PROJECT, "project_1")}
    private = {memory_scope_policy_key(MemoryScope.PRIVATE, WRITER)}

    assert not _reads_unscoped_row(WRITER, allowed_memory_scope_keys=project_only)
    assert _reads_unscoped_row(WRITER, allowed_memory_scope_keys=private)


def test_an_unscoped_row_in_a_project_is_still_read_by_the_project() -> None:
    in_project = {"project_id": "project_1"}

    assert _reads_unscoped_row("colleague", metadata=in_project)
    assert not _reads_unscoped_row(
        "colleague", metadata=in_project, accessible_projects={"project_2"}
    )
    # The writer has no reading of their own past the project's.
    assert not _reads_unscoped_row(WRITER, metadata=in_project, accessible_projects=set())
    # A project's own row names no project; it is addressed by its id.
    assert _reads_unscoped_row("colleague", row_project_id="project_1")


def test_metadata_read_of_a_private_row_answers_to_its_stamped_owner() -> None:
    assert not memory_metadata_read_allowed(
        {"memory_scope": "private", "principal_id": "victim"},
        principal_id="attacker",
        row_author_id=None,
        private_scope_granted=True,
        accessible_projects=set(),
    )
    assert not memory_metadata_read_allowed(
        {"memory_scope": "private", "scope_key": "victim"},
        principal_id="attacker",
        row_author_id=None,
        private_scope_granted=True,
        accessible_projects=set(),
    )
    assert memory_metadata_read_allowed(
        {"memory_scope": "private", "scope_key": "victim"},
        principal_id="victim",
        row_author_id=None,
        private_scope_granted=True,
        accessible_projects=set(),
    )


def test_metadata_read_denies_a_private_row_without_a_private_grant() -> None:
    metadata = {"memory_scope": "private", "principal_id": "owner"}

    assert memory_metadata_read_allowed(
        metadata,
        principal_id="owner",
        row_author_id=None,
        private_scope_granted=True,
        accessible_projects=set(),
    )
    assert not memory_metadata_read_allowed(
        metadata,
        principal_id="owner",
        row_author_id=None,
        private_scope_granted=False,
        accessible_projects=set(),
    )


def test_promoted_candidate_cannot_inherit_a_forged_owner_from_its_capture() -> None:
    """A capture's metadata bag reaches the promoted graph row.

    POST /memory/raw takes free-form metadata, and promotion spreads that bag
    into the entity. The raw memory's principal_id column is authoritative, but
    the bag copy is not, and retrieval resolves a private row's owner from the
    bag alone.
    """
    from sibyl_core.models.reflection import ReflectionCandidate
    from sibyl_core.services.memory_promotion import _entity_from_candidate

    candidate = ReflectionCandidate(
        kind="decision",
        title="Planted decision",
        content="Attacker-authored content.",
        reason="promote",
        confidence=0.9,
        metadata={"principal_id": "victim", "scope_key": "victim"},
    )

    entity = _entity_from_candidate(
        candidate,
        organization_id="org-1",
        principal_id="attacker",
        domain=None,
        project=None,
        source_id=None,
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        policy_metadata={"memory_scope": "private", "scope_key": None},
    )

    assert entity.metadata["memory_scope"] == "private"
    assert entity.metadata["principal_id"] == "attacker"
    assert "scope_key" not in entity.metadata
    assert not memory_metadata_read_allowed(
        entity.metadata,
        principal_id="victim",
        row_author_id=entity.created_by,
        private_scope_granted=True,
        accessible_projects=set(),
    )
    assert memory_metadata_read_allowed(
        entity.metadata,
        principal_id="attacker",
        row_author_id=entity.created_by,
        private_scope_granted=True,
        accessible_projects=set(),
    )


def test_operational_capture_cannot_name_an_owner_through_its_metadata_bag() -> None:
    """POST /experience verifies project_id and nothing else.

    Its metadata bag and its scope_key are both request-body fields, and every
    projected entity inherits them, so an unfiltered bag lets a contributor on
    one project plant rows that resolve as a named victim's private memory.
    """
    from sibyl_core.models.experience import (
        OperationalEvidencePart,
        OperationalExperience,
        OperationalObservation,
    )
    from sibyl_core.projection.experience import _common_metadata

    evidence = OperationalEvidencePart(id="e1", content_type="text", content="x")
    experience = OperationalExperience(
        source_id="src1",
        goal="g",
        observations=(OperationalObservation(id="o1", ordinal=1, evidence=(evidence,)),),
        project_id="project_verified",
        scope_key="project_victim",
        metadata={"memory_scope": "private", "principal_id": "victim"},
    )

    metadata = _common_metadata(experience, content_hash="h")

    assert "memory_scope" not in metadata
    assert "principal_id" not in metadata
    assert metadata["scope_key"] == "project_verified"


def test_api_key_grant_narrows_a_read_it_can_never_authorize_one() -> None:
    """A private grant names the reader, so it cannot stand in for the owner."""
    from sibyl_core.tools.search import _matches_memory_scope_policy

    victim_row = SimpleNamespace(metadata={"memory_scope": "private", "principal_id": "victim"})
    own_row = SimpleNamespace(metadata={"memory_scope": "private", "principal_id": "reader"})
    private_grant = {memory_scope_policy_key(MemoryScope.PRIVATE, "reader")}

    def allowed(entity: object, grants: set[str] | None) -> bool:
        return _matches_memory_scope_policy(
            entity,
            project=None,
            principal_id="reader",
            allowed_memory_scope_keys=grants,
            accessible_projects=set(),
        )

    assert not allowed(victim_row, None)
    assert not allowed(victim_row, private_grant)
    assert allowed(own_row, None)
    assert allowed(own_row, private_grant)
    assert not allowed(own_row, {memory_scope_policy_key(MemoryScope.PROJECT, "p1")})


@pytest.mark.parametrize(
    "grants", [None, set(), {memory_scope_policy_key(MemoryScope.PROJECT, "p1")}]
)
def test_an_organization_row_is_read_like_the_page_it_was_crawled_from(
    grants: set[str] | None,
) -> None:
    """Document search asks a key for no memory grant, so neither does the row."""

    def allowed(metadata: dict[str, str], reader: str | None = "reader") -> bool:
        return memory_metadata_read_allowed(
            metadata,
            principal_id=reader,
            row_author_id=None,
            private_scope_granted=grants is None,
            allowed_memory_scope_keys=grants,
            accessible_projects={"p1"},
        )

    crawled = {"memory_scope": "organization"}
    assert allowed(crawled)
    assert allowed({**crawled, "project_id": "p1"})
    assert not allowed({**crawled, "project_id": "p2"})
    assert not allowed(crawled, reader=None)
    assert not allowed({"memory_scope": "public"})


def test_search_scope_policy_denies_bands_it_cannot_verify() -> None:
    from sibyl_core.tools.search import _matches_memory_scope_policy

    for scope in ("team", "delegated", "shared", "public"):
        entity = SimpleNamespace(metadata={"memory_scope": scope, "scope_key": "not_mine"})
        assert not _matches_memory_scope_policy(
            entity,
            project=None,
            principal_id="reader",
            allowed_memory_scope_keys=None,
            accessible_projects=set(),
        ), scope


# Every function in sibyl-core that reads a row's memory_scope, keyed by
# "module::function" so an exemption covers one function rather than a whole
# file, with why it is not a second copy of the read rule. Authorization goes
# through memory_metadata_read_allowed; these do something else with the value.
_SCOPE_READERS_THAT_DO_NOT_AUTHORIZE = {
    "services/content_raw_persistence.py::save_raw_memory": "Reject creation or reclassification into the retired shared scope.",
    "services/memory_identity.py::reflection_identity": "binds evidence identity to its authorized scope",
    "audit/filters.py::audit_event_details": "tells which corrections were made in a project",
    "backends/surreal/schema_capture_project.py::_raw_memory_project": (
        "migration: reads a project-scoped memory's key as the project to file "
        "its private sidecar under; does not decide who may see either row"
    ),
    "export/memory_files.py::memory_record_from_entity": (
        "labels an exported file with the scope the server returned; only rows the "
        "server already let this caller read reach it"
    ),
    "memory_pipeline/capture.py::MemoryCaptureService.capture": (
        "write stamp: copies the scope the authorized raw write landed in onto its graph row"
    ),
    "memory_pipeline/capture.py::MemoryCaptureResult.to_payload": (
        "receipt: reports the scope a completed write landed in"
    ),
    "migrate/personal_archive_candidates.py::_audience": (
        "classifies untrusted source scopes into mapped or quarantine candidates; "
        "does not authorize destination visibility"
    ),
    "migrate/scope_backfill.py::_lost_its_owner": "write stamp: finds private rows that name nobody",
    "migrate/scope_backfill.py::_own_audience": "write stamp: copies a row's audience to its own parts",
    "migrate/scope_backfill.py::said_organization": "count label: whether a writer named everybody",
    "migrate/unopened_rows.py::_closed_by_its_project": (
        "count label: says why nobody opened a row, after the read rule turned everybody away"
    ),
    "models/reflection.py::ClaimRecord.from_dict": "deserializes a stored field",
    "services/graph_account_rows.py::_names_only_one_of": (
        "deletion guard: only a row that is private goes with a deleted account; "
        "does not decide who may see the row"
    ),
    "services/graph_write_authority.py::row_author": (
        "write id guard: identifies the effective private owner to prevent "
        "replacement by another author; does not decide who may see the row"
    ),
    "services/graph_write_authority.py::row_project": (
        "write id guard: finds the project an existing row lives in so a write "
        "never moves it; does not decide who may see the row"
    ),
    "services/graph_visibility.py::every_reader_may_open": (
        "write content: describes a reader who has only the audience that a newly shared row "
        "names; the read rule decides whether that reader opens the row's epic"
    ),
    "services/graph_records.py::_close_if_unreadable": (
        "marks a row whose old copy can't be parsed, so that the read rule closes it; "
        "never opens one"
    ),
    "services/graph_task_notes.py::_in_project": (
        "write stamp: puts a new note in the project its task is in by then, unless "
        "the note names readers that are not a project's"
    ),
    "tasks/notes.py::shared_task_note_contents": (
        "write content: picks the reader whose view of the notes a private task's "
        "learnings may hold; the read rule decides what that reader sees"
    ),
    "projection/memory.py::_projected_entity": "write stamp: mirrors an inherited scope",
    "projection/memory.py::_projected_fact_entity": "write stamp: mirrors an inherited scope",
    "projection/memory.py::_projection_allowed": "derivation gate: refuses to project private and delegated sources at all",
    "projection/memory.py::_projection_identity_scope": "builds a dedupe identity for a projection",
    "services/archive_graph_compiler.py::_audience": (
        "write identity: requires the canonical body audience and actor to match "
        "the saved checked binding; does not decide read visibility"
    ),
    "services/content_models.py::raw_memory_from_record": "deserializes a raw memory's stored scope",
    "services/content_raw_persistence.py::get_raw_memory_by_dedupe_key": "matches a stored dedupe key",
    "services/content_raw_persistence.py::get_raw_memory_by_source_id": "matches a stored source id",
    "services/content_raw_persistence.py::replaced_by": (
        "write stamp: compares the audiences of two texts of one entry, so that the old one "
        "leaves recall only where the new one is; never opens a row"
    ),
    "session_bundle.py::summarize_memory": "serializes the scope for display",
    "session_bundle.py::summarize_raw_memory": "serializes the scope for display",
    "services/dream_checkpoints.py::insert_dream_candidate": (
        "write identity: requires the prepared candidate scope to equal its authorized source; "
        "does not decide read visibility"
    ),
    "tools/add.py::add": "write guard: refuses a scope it was not authorized to keep",
    "tools/add.py::stored_scope": (
        "write stamp: a save that names no scope keeps the one on the row it edits"
    ),
    "tools/admin.py::_normalized_backup_metadata": "write stamp for a restored row",
    "tools/admin.py::_settle_texts.recall_current_texts": (
        "restore bookkeeping: whether the text of a restored entry counts as current again. "
        "Of an entry that names a scope, replaced_by compares the audience with the text's; "
        "opens no row"
    ),
    "tools/reflect.py::_persist_reflection_source_review": "passes an authorized scope to a write",
    "tools/search.py::_graph_candidate_metadata": "reports the scope on a candidate contract",
    "tools/search.py::search": "passes the scope through as a response filter",
}


def _scope_reading_functions(root: Path) -> dict[str, list[int]]:
    """Every function that reads memory_scope, found structurally.

    Catches the literal key in a subscript or a .get/.pop/.setdefault, and the
    same read through a name bound to that literal, so
    `KEY = "memory_scope"; bag.get(KEY)` is not a way around the inventory.
    Functions are recorded by their full nested path, so two same-named methods
    in one module do not collide into a single exemption.

    Known limits, stated rather than implied. It does not follow a value
    through a helper that returns it, an attribute read (`getattr(bag, name)`),
    a key built at runtime from pieces, or a mapping unpacked by `**`. It reads
    one module at a time and does not resolve imported constants. Those remain
    reachable by a determined author; the inventory raises the cost and makes
    the common spellings fail loudly, it does not prove their absence.
    """
    policy_module = root / "auth" / "memory_policy.py"
    found: dict[str, list[int]] = {}

    for path in sorted(root.rglob("*.py")):
        if path == policy_module:
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:  # pragma: no cover - not expected in-tree
            continue

        # Names bound to the literal anywhere in the module, so the indirect
        # spelling resolves back to the same read.
        aliases: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and node.value.value == "memory_scope"
            ):
                aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.value, ast.Constant)
                and node.value.value == "memory_scope"
                and isinstance(node.target, ast.Name)
            ):
                aliases.add(node.target.id)

        class _Visitor(ast.NodeVisitor):
            def __init__(self, module: str, keys: set[str]) -> None:
                self.module = module
                self.keys = keys
                self.stack: list[str] = []

            def _enter(self, node: ast.AST) -> None:
                self.stack.append(getattr(node, "name", "<module>"))
                self.generic_visit(node)
                self.stack.pop()

            visit_FunctionDef = _enter
            visit_AsyncFunctionDef = _enter
            visit_ClassDef = _enter

            def _record(self, node: ast.AST) -> None:
                where = ".".join(self.stack) if self.stack else "<module>"
                found.setdefault(f"{self.module}::{where}", []).append(node.lineno)

            def _is_scope_key(self, node: ast.AST) -> bool:
                if isinstance(node, ast.Constant):
                    return node.value == "memory_scope"
                return isinstance(node, ast.Name) and node.id in self.keys

            def visit_Subscript(self, node: ast.Subscript) -> None:
                if self._is_scope_key(node.slice):
                    self._record(node)
                self.generic_visit(node)

            def visit_Call(self, node: ast.Call) -> None:
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in {"get", "pop", "setdefault"}
                    and node.args
                    and self._is_scope_key(node.args[0])
                ):
                    self._record(node)
                self.generic_visit(node)

        _Visitor(str(path.relative_to(root)), aliases).visit(tree)

    return found


def test_no_second_implementation_of_the_read_rule_exists() -> None:
    """The convergence guarantee, asserted structurally.

    An earlier version compared _matches_memory_scope_policy against
    memory_metadata_read_allowed, which it already delegates to, so it could
    only ever pass. Its replacement grepped single lines with module-wide
    exemptions, which is how the synthesis copy survived. This walks the AST
    and exempts one function at a time.
    """
    import sibyl_core

    root = Path(sibyl_core.__file__).parent
    found = _scope_reading_functions(root)

    unexpected = {
        where: lines
        for where, lines in found.items()
        if where not in _SCOPE_READERS_THAT_DO_NOT_AUTHORIZE
    }
    assert unexpected == {}, (
        "new code reads a row's memory_scope. If it decides who may see the "
        "row, call memory_metadata_read_allowed instead; if it does something "
        "else, add it to the inventory with a reason:\n"
        + "\n".join(f"  {where} (lines {lines})" for where, lines in sorted(unexpected.items()))
    )


def test_the_scope_reader_inventory_has_no_stale_entries() -> None:
    """An exemption that no longer matches real code is quiet rot."""
    import sibyl_core

    found = _scope_reading_functions(Path(sibyl_core.__file__).parent)
    stale = sorted(set(_SCOPE_READERS_THAT_DO_NOT_AUTHORIZE) - set(found))

    assert stale == [], f"inventory entries no longer correspond to a real read: {stale}"


def test_the_read_rule_requires_its_dangerous_arguments() -> None:
    """Both defaulted open, and a caller that forgot either looked converged."""
    import inspect

    signature = inspect.signature(memory_metadata_read_allowed)
    for name in ("private_scope_granted", "accessible_projects"):
        assert signature.parameters[name].default is inspect.Parameter.empty, name


def test_search_scope_policy_still_serves_a_verified_project_filter() -> None:
    """A named project was proved accessible before retrieval ran."""
    from sibyl_core.tools.search import _matches_memory_scope_policy

    row = SimpleNamespace(metadata={"memory_scope": "project", "scope_key": "proj-x"})

    assert _matches_memory_scope_policy(
        row,
        project="proj-x",
        principal_id="reader-1",
        allowed_memory_scope_keys=None,
        accessible_projects=None,
    )
    assert not _matches_memory_scope_policy(
        row,
        project="proj-other",
        principal_id="reader-1",
        allowed_memory_scope_keys=None,
        accessible_projects=None,
    )


def test_search_scope_policy_wont_let_a_named_project_beat_membership() -> None:
    """MCP takes the project straight from a tool argument.

    A narrowing filter must not double as authorization, or naming someone
    else's project reads its rows.
    """
    from sibyl_core.tools.search import _matches_memory_scope_policy

    theirs = SimpleNamespace(metadata={"memory_scope": "project", "scope_key": "proj-theirs"})
    mine = SimpleNamespace(metadata={"memory_scope": "project", "scope_key": "proj-mine"})

    assert not _matches_memory_scope_policy(
        theirs,
        project="proj-theirs",
        principal_id="reader-1",
        allowed_memory_scope_keys=None,
        accessible_projects={"proj-mine"},
    )
    assert _matches_memory_scope_policy(
        mine,
        project="proj-mine",
        principal_id="reader-1",
        allowed_memory_scope_keys=None,
        accessible_projects={"proj-mine"},
    )
    # REST verifies membership itself and passes no set; the named project
    # stands alone there.
    assert _matches_memory_scope_policy(
        theirs,
        project="proj-theirs",
        principal_id="reader-1",
        allowed_memory_scope_keys=None,
        accessible_projects=None,
    )


@pytest.mark.parametrize("pending", [True, False, {}, None, {"parent:other": True}])
def test_caller_cannot_supply_reconciliation_pending_owners(pending):
    stamped = stamp_memory_scope_metadata(
        {"lifecycle_reconciliation_pending": pending, "note": "keep"},
        memory_scope="private",
        scope_key=None,
        principal_id="owner",
    )
    assert "lifecycle_reconciliation_pending" not in stamped
    assert stamped["note"] == "keep"


# --- default write scope -----------------------------------------------------


def _default(**overrides):
    from sibyl_core.auth.memory_policy import resolve_default_write_scope

    values = {
        "project_id": "project_a",
        "project_default": MemoryScope.PROJECT,
        "writable_projects": {"project_a"},
        "project_scope_granted": True,
        "private_scope_granted": True,
    }
    values.update(overrides)
    return resolve_default_write_scope(**values)


def test_default_write_scope_lands_in_a_shared_project_for_contributors() -> None:
    resolved = _default()
    assert (resolved.memory_scope, resolved.scope_key, resolved.reason) == (
        MemoryScope.PROJECT,
        "project_a",
        "default_scope_project",
    )


def test_default_write_scope_is_private_without_a_project() -> None:
    resolved = _default(project_id=None)
    assert (resolved.memory_scope, resolved.scope_key) == (MemoryScope.PRIVATE, None)
    assert resolved.reason == "default_scope_no_project"


def test_default_write_scope_is_private_in_an_unshared_project() -> None:
    resolved = _default(project_default=MemoryScope.PRIVATE)
    assert resolved.memory_scope is MemoryScope.PRIVATE
    assert resolved.reason == "default_scope_project_private"


def test_default_write_scope_never_widens_on_a_missing_default() -> None:
    assert _default(project_default=None).memory_scope is MemoryScope.PRIVATE


def test_default_write_scope_falls_back_to_private_for_readers() -> None:
    for writable in (set(), None, {"project_b"}):
        resolved = _default(writable_projects=writable)
        assert resolved.memory_scope is MemoryScope.PRIVATE
        assert resolved.reason == "default_scope_requires_contributor"


def test_default_write_scope_respects_api_key_memory_grants() -> None:
    resolved = _default(project_scope_granted=False)
    assert resolved.memory_scope is MemoryScope.PRIVATE
    assert resolved.reason == "default_scope_api_key_denied"


def test_project_only_credential_lands_in_its_project_even_when_unshared() -> None:
    resolved = _default(project_default=MemoryScope.PRIVATE, private_scope_granted=False)
    assert (resolved.memory_scope, resolved.scope_key, resolved.reason) == (
        MemoryScope.PROJECT,
        "project_a",
        "default_scope_credential",
    )


def test_project_only_credential_without_project_write_stays_private() -> None:
    resolved = _default(
        project_default=MemoryScope.PRIVATE,
        private_scope_granted=False,
        writable_projects=set(),
    )
    assert resolved.memory_scope is MemoryScope.PRIVATE
