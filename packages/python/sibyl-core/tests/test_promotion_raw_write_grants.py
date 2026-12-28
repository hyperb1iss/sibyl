"""Promotion retires someone else's memory only with the authority a correction needs.

Superseding or contradicting a capture stamps ``invalid_at`` on it and recall
stops serving it, which is what ``mark_stale`` does. So the rule is the
correction rule: the author may, given project write access, and anyone else
needs project maintainer on the capture's project.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.reflection import ReflectionCandidate
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.memory_reflection import persist_reflection_candidate, promote_raw_memory
from sibyl_core.services.memory_sharing import share_memory
from sibyl_core.services.surreal_content import (
    get_raw_memory,
    remember_raw_memory,
    save_raw_memory,
)
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime

_PROJECT = "project_b"
_PROMOTER = "owner"

# (target author, contributor grants, maintainer grants, may retire)
_CORRECTION_CASES = [
    pytest.param("source-author", set(), set(), False, id="no-write-grant"),
    pytest.param("source-author", {_PROJECT}, set(), False, id="contributor"),
    pytest.param("source-author", {_PROJECT}, {"project_a"}, False, id="maintainer-elsewhere"),
    pytest.param("source-author", {_PROJECT}, {_PROJECT}, True, id="maintainer"),
    pytest.param(_PROMOTER, {_PROJECT}, set(), True, id="author"),
    pytest.param(_PROMOTER, set(), set(), False, id="author-without-write"),
]


@pytest.fixture
def correction_runtime(runtime, monkeypatch):
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(return_value=runtime),
    )
    return runtime


async def _project_entity(runtime, *, owner: str, entity_id: str, **metadata) -> Entity:
    entity = Entity(
        id=entity_id,
        entity_type=EntityType.DECISION,
        name="Prior project decision",
        content="Use the original project convention.",
        created_by=owner,
        metadata={
            "memory_scope": "project",
            "scope_key": _PROJECT,
            "project_id": _PROJECT,
            **metadata,
        },
    )
    await runtime.entity_manager.create_direct(entity)
    return entity


async def _project_capture(
    runtime,
    *,
    author: str,
    promoted_entity_id: str | None = None,
    promoted_ids: list[str] | None = None,
    **metadata,
):
    memory = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id=author,
        source_id=f"project-decision-{author}",
        title="Existing project guidance",
        raw_content="Use the original project convention.",
        memory_scope="project",
        scope_key=_PROJECT,
        metadata={"project_id": _PROJECT, **metadata},
        embedding_provider=None,
    )
    made = {"promoted_entity_id": promoted_entity_id, "promoted_ids": promoted_ids}
    made = {key: value for key, value in made.items() if value is not None}
    if not made:
        return memory
    # As a promotion stores its entry, and an earlier version stored several.
    promoted = replace(memory, metadata={**memory.metadata, **made})
    return await save_raw_memory(promoted, embedding_provider=None)


def _replacement(metadata: dict[str, object]) -> ReflectionCandidate:
    return ReflectionCandidate(
        kind="decision",
        title="Updated personal guidance",
        content="Use the revised convention.",
        reason="A new conclusion",
        confidence=1.0,
        metadata=metadata,
    )


def _readable_where_it_may_be_written(writable: set[str]) -> dict[str, str]:
    """The project's readers for whoever writes to it. Anybody else can only keep a private copy."""
    if _PROJECT not in writable:
        return {"memory_scope": "private"}
    return {"memory_scope": "project", "scope_key": _PROJECT, "project": _PROJECT}


@pytest.mark.parametrize("key", ["supersedes_source_ids", "contradicts_source_ids"])
@pytest.mark.parametrize(("author", "writable", "maintained", "retired"), _CORRECTION_CASES)
async def test_retiring_a_project_capture_takes_correction_authority(
    runtime, content_store, key, author, writable, maintained, retired
):
    prior = await _project_entity(runtime, owner=author, entity_id="decision_prior")
    source = await _project_capture(runtime, author=author, promoted_entity_id=prior.id)
    result = await persist_reflection_candidate(
        candidate=_replacement({key: [source.id]}),
        organization_id=runtime.client.group_id,
        principal_id=_PROMOTER,
        accessible_projects={_PROJECT},
        writable_projects=writable,
        maintained_projects=maintained,
        **_readable_where_it_may_be_written(writable),
    )

    assert result.response.success
    current = await get_raw_memory(organization_id=source.organization_id, memory_id=source.id)
    stored_prior = await runtime.entity_manager.get(prior.id)
    assert current is not None
    if retired:
        assert current.metadata["invalidated_by_entity_id"] == result.response.id
        assert result.metadata["invalidated_source_ids"] == [source.id]
        assert result.metadata["invalidated_entity_ids"] == [prior.id]
        assert stored_prior.metadata["invalidated_by_entity_id"] == result.response.id
    else:
        assert current == source
        assert result.metadata["invalidation_skipped_source_ids"] == [source.id]
        assert result.metadata["invalidated_entity_ids"] == []
        assert "invalid_at" not in stored_prior.metadata


@pytest.mark.parametrize(("owner", "writable", "maintained", "retired"), _CORRECTION_CASES)
async def test_superseding_a_project_entity_takes_correction_authority(
    runtime, content_store, owner, writable, maintained, retired
):
    prior = await _project_entity(runtime, owner=owner, entity_id="decision_prior")
    result = await persist_reflection_candidate(
        candidate=_replacement({"supersedes_entity_ids": [prior.id]}),
        organization_id=runtime.client.group_id,
        principal_id=_PROMOTER,
        accessible_projects={_PROJECT},
        writable_projects=writable,
        maintained_projects=maintained,
        **_readable_where_it_may_be_written(writable),
    )

    assert result.response.success
    created = await runtime.entity_manager.get(result.response.id)
    stored_prior = await runtime.entity_manager.get(prior.id)
    if retired:
        assert result.metadata["invalidated_entity_ids"] == [prior.id]
        assert created.metadata["supersedes_entity_ids"] == [prior.id]
        assert stored_prior.metadata["invalidated_by_entity_id"] == result.response.id
    else:
        assert result.metadata["invalidated_entity_ids"] == []
        assert created.metadata["supersedes_entity_ids"] == []
        assert "invalid_at" not in stored_prior.metadata


async def test_a_private_replacement_leaves_the_projects_memory_to_the_project(
    runtime, content_store
):
    """Its author may retire it, but nobody else could read what would take its place."""
    prior = await _project_entity(runtime, owner=_PROMOTER, entity_id="decision_prior")
    source = await _project_capture(runtime, author=_PROMOTER, promoted_entity_id=prior.id)
    own = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id=_PROMOTER,
        source_id="personal-prior",
        title="Personal guidance",
        raw_content="Use my own convention.",
        embedding_provider=None,
    )
    result = await persist_reflection_candidate(
        candidate=_replacement(
            {"supersedes_source_ids": [source.id, own.id], "supersedes_entity_ids": [prior.id]}
        ),
        organization_id=runtime.client.group_id,
        principal_id=_PROMOTER,
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
        memory_scope="private",
    )

    assert result.response.success
    assert result.metadata["invalidated_source_ids"] == [own.id]
    assert result.metadata["invalidation_skipped_source_ids"] == [source.id]
    assert result.metadata["invalidated_entity_ids"] == []
    created = await runtime.entity_manager.get(result.response.id)
    assert created.metadata["supersedes_entity_ids"] == [prior.id]
    assert await get_raw_memory(organization_id=own.organization_id, memory_id=source.id) == source
    assert "invalid_at" not in (await runtime.entity_manager.get(prior.id)).metadata


@pytest.mark.parametrize("passing", [False, True])
async def test_only_a_text_that_stays_marks_what_it_replaces(runtime, content_store, passing):
    """The mark would still be there when a temporary text has run out."""
    prior = await _project_entity(runtime, owner=_PROMOTER, entity_id="decision_prior")
    target = await _project_capture(runtime, author=_PROMOTER)
    notice = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id=_PROMOTER,
        source_id="personal-notice",
        title="Notice",
        raw_content="No deploys this week.",
        metadata={"supersedes_source_ids": [target.id], "supersedes_entity_ids": [prior.id]},
        expires_at=datetime.now(UTC) + timedelta(hours=1) if passing else None,
        embedding_provider=None,
    )
    result = await promote_raw_memory(
        raw_memory_id=notice.id,
        organization_id=notice.organization_id,
        principal_id=_PROMOTER,
        promote_to_scope="project",
        promote_to_scope_key=_PROJECT,
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
    )

    assert result.success, result.reason
    key = "invalidation_skipped_source_ids" if passing else "invalidated_source_ids"
    assert result.metadata[key] == [target.id]
    assert result.metadata["invalidated_entity_ids"] == ([] if passing else [prior.id])
    current = await get_raw_memory(organization_id=target.organization_id, memory_id=target.id)
    assert current is not None
    assert ("invalid_at" in current.metadata) is not passing
    stored_prior = await runtime.entity_manager.get(prior.id)
    assert ("invalid_at" in stored_prior.metadata) is not passing


@pytest.mark.parametrize(("maintained", "retired"), [(set(), False), ({_PROJECT}, True)])
async def test_promotion_hands_maintainer_grants_to_invalidation(
    runtime, content_store, maintained, retired
):
    """The promotion services forward the reviewer's maintainer grants to the write."""
    target = await _project_capture(runtime, author="source-author")
    replacement = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id=_PROMOTER,
        source_id="personal-replacement",
        title="Revised guidance",
        raw_content="Use the revised convention.",
        metadata={"supersedes_source_ids": [target.id]},
        embedding_provider=None,
    )
    result = await promote_raw_memory(
        raw_memory_id=replacement.id,
        organization_id=replacement.organization_id,
        principal_id=_PROMOTER,
        promote_to_scope="project",
        promote_to_scope_key=_PROJECT,
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
        maintained_projects=maintained,
    )

    assert result.success, result.reason
    current = await get_raw_memory(organization_id=target.organization_id, memory_id=target.id)
    assert current is not None
    assert ("invalid_at" in current.metadata) is retired
    key = "invalidated_source_ids" if retired else "invalidation_skipped_source_ids"
    assert result.metadata[key] == [target.id]


async def test_promoting_someone_elses_candidate_keeps_its_authors_supersessions(
    runtime, content_store
):
    """The candidate's author may retire their own captures whoever promotes it."""
    own = await _project_capture(runtime, author="source-author")
    foreign = await _project_capture(runtime, author="third-party")
    replacement = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="source-author",
        source_id="project-replacement",
        title="Revised guidance",
        raw_content="Use the revised convention.",
        memory_scope="project",
        scope_key=_PROJECT,
        metadata={"project_id": _PROJECT, "supersedes_source_ids": [own.id, foreign.id]},
        embedding_provider=None,
    )
    result = await promote_raw_memory(
        raw_memory_id=replacement.id,
        organization_id=replacement.organization_id,
        principal_id=_PROMOTER,
        promote_to_scope="project",
        promote_to_scope_key=_PROJECT,
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
    )

    assert result.success, result.reason
    assert result.metadata["invalidated_source_ids"] == [own.id]
    assert result.metadata["invalidation_skipped_source_ids"] == [foreign.id]
    retired = await get_raw_memory(organization_id=own.organization_id, memory_id=own.id)
    kept = await get_raw_memory(organization_id=foreign.organization_id, memory_id=foreign.id)
    assert retired is not None and "invalid_at" in retired.metadata
    assert kept == foreign


@pytest.mark.parametrize("grant_iterator", [False, True])
async def test_project_promotion_preserves_write_grants_across_stages(
    runtime, content_store, grant_iterator
):
    source = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="owner",
        source_id="personal-promotion-source",
        title="Reusable guidance",
        raw_content="Apply the project convention consistently.",
        embedding_provider=None,
    )
    grants = iter(["project_b"]) if grant_iterator else {"project_b"}
    result = await promote_raw_memory(
        raw_memory_id=source.id,
        organization_id=source.organization_id,
        principal_id="owner",
        promote_to_scope="project",
        promote_to_scope_key="project_b",
        accessible_projects={"project_b"},
        writable_projects=grants,
    )
    assert result.success, result.reason


@pytest.mark.parametrize("can_write", [False, True])
async def test_sharing_requires_project_write_grants(runtime, content_store, can_write):
    source = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="owner",
        source_id="personal-share-source",
        title="Reusable shared guidance",
        raw_content="Apply the shared convention consistently.",
        embedding_provider=None,
    )
    result = await share_memory(
        source_ids=[source.id],
        organization_id=source.organization_id,
        principal_id="owner",
        target_scope="project",
        target_scope_key="project_b",
        accessible_projects={"project_b"},
        writable_projects={"project_b"} if can_write else set(),
    )
    assert result.applied is can_write
    if can_write:
        assert result.reason == "shared"
    else:
        assert result.reason == "unverified_membership"


@pytest.mark.parametrize(
    ("granted", "reason"),
    [
        pytest.param({f"private\x1f{_PROMOTER}"}, "api_key_memory_space_denied", id="private-only"),
        pytest.param({f"private\x1f{_PROMOTER}", "team\x1fteam_a"}, "promoted", id="team-granted"),
    ],
)
async def test_raw_promotion_holds_its_source_to_the_api_keys_memory_spaces(
    runtime, content_store, granted, reason
):
    source = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="teammate",
        source_id="team-note",
        title="Team convention",
        raw_content="The team reviews migrations in pairs.",
        memory_scope="team",
        scope_key="team_a",
        embedding_provider=None,
    )
    result = await promote_raw_memory(
        raw_memory_id=source.id,
        organization_id=source.organization_id,
        principal_id=_PROMOTER,
        promote_to_scope="private",
        accessible_teams={"team_a"},
        allowed_memory_scope_keys=granted,
    )

    assert result.reason == reason
    current = await get_raw_memory(organization_id=source.organization_id, memory_id=source.id)
    assert current is not None
    if reason != "promoted":
        assert "promoted_entity_id" not in current.metadata


@pytest.mark.parametrize(
    ("entity_author", "maintained", "retired"),
    [
        pytest.param("source-author", set(), True, id="its-author"),
        pytest.param("someone-else", set(), False, id="contributor"),
        pytest.param("someone-else", {_PROJECT}, True, id="maintainer"),
    ],
)
async def test_a_correction_retires_a_named_entity_under_the_correction_rule(
    correction_runtime, content_store, entity_author, maintained, retired
):
    """A capture's metadata is its writer's, so an entity it names is a claim, not a link."""
    runtime = correction_runtime
    named = await _project_entity(runtime, owner=entity_author, entity_id="decision_named")
    source = await _project_capture(runtime, author="source-author", promoted_entity_id=named.id)

    result = await apply_memory_correction(
        organization_id=source.organization_id,
        source_id=source.id,
        principal_id="source-author",
        action="mark_wrong",
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
        maintained_projects=maintained,
    )

    assert result.applied
    stored = await runtime.entity_manager.get(named.id)
    assert ("correction_blockers" in stored.metadata) is retired
    assert result.refused_entity_ids == ([] if retired else [named.id])


@pytest.mark.parametrize("sources", [{"a": 1}, [1, 2], ["ok", None]])
@pytest.mark.parametrize("entity_author", ["source-author", "someone-else"])
async def test_a_row_with_unreadable_sources_is_judged_alone(
    correction_runtime, content_store, sources, entity_author
):
    """An unreadable source list is no claim: the row answers to the correction rule."""
    runtime = correction_runtime
    broken = await _project_entity(
        runtime, owner=entity_author, entity_id="decision_broken", raw_source_ids=sources
    )
    sound = await _project_entity(runtime, owner="source-author", entity_id="decision_sound")
    source = await _project_capture(
        runtime, author="source-author", promoted_ids=[broken.id, sound.id]
    )

    result = await apply_memory_correction(
        organization_id=source.organization_id,
        source_id=source.id,
        principal_id="source-author",
        action="redact",
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
    )

    assert result.applied
    retired = entity_author == "source-author"
    # Nobody can open the broken row, so a refusal to touch it isn't about it by name.
    assert result.propagation_complete is retired
    assert result.refused_entity_ids == []
    stored = {row: await runtime.entity_manager.get(row) for row in (broken.id, sound.id)}
    assert "correction_blockers" in stored[sound.id].metadata
    assert ("correction_blockers" in stored[broken.id].metadata) is retired


async def test_a_row_that_cannot_be_read_does_not_shield_the_others(
    correction_runtime, content_store, monkeypatch
):
    runtime = correction_runtime
    for entity_id in ("decision_failing", "decision_sound"):
        await _project_entity(runtime, owner="source-author", entity_id=entity_id)
    source = await _project_capture(
        runtime, author="source-author", promoted_ids=["decision_failing", "decision_sound"]
    )

    def fail_one(*, entity, **_grants):
        if entity.id == "decision_failing":
            raise TypeError("unreadable owner")
        return True

    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle._promoted_entity_retirement_allowed", fail_one
    )
    result = await apply_memory_correction(
        organization_id=source.organization_id,
        source_id=source.id,
        principal_id="source-author",
        action="mark_wrong",
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
    )

    assert result.applied
    assert not result.propagation_complete
    assert result.refused_entity_ids == ["decision_failing"]
    sound = await runtime.entity_manager.get("decision_sound")
    assert "correction_blockers" in sound.metadata


async def test_an_authors_correction_reaches_the_copy_someone_else_promoted(
    correction_runtime, content_store
):
    """The promoted row is the promoter's, but it was made from the author's memory."""
    runtime = correction_runtime
    source = await _project_capture(runtime, author="source-author")
    promoted = await promote_raw_memory(
        raw_memory_id=source.id,
        organization_id=source.organization_id,
        principal_id=_PROMOTER,
        promote_to_scope="project",
        promote_to_scope_key=_PROJECT,
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
        maintained_projects={_PROJECT},
    )
    assert promoted.success, promoted.reason

    result = await apply_memory_correction(
        organization_id=source.organization_id,
        source_id=source.id,
        principal_id="source-author",
        action="mark_wrong",
        accessible_projects={_PROJECT},
        writable_projects={_PROJECT},
    )

    assert result.applied
    assert result.propagation_complete
    assert result.refused_entity_ids == []
    copy = await runtime.entity_manager.get(promoted.promoted_id)
    assert copy.created_by == _PROMOTER
    assert source.id in copy.metadata["correction_blockers"]
