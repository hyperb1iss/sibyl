"""Retained operational evidence controls actual graph publication and recall."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from sibyl_core.embeddings.providers import entity_embedding_text
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.models.experience import OperationalExperience
from sibyl_core.services.content_raw_persistence import remember_raw_memory
from sibyl_core.services.graph_derivations import (
    graph_target_digest,
    unavailable_graph_derivation_ids,
)
from sibyl_core.services.graph_records import entity_from_surreal_row
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.operational_capture import OperationalSourceWrite, canonical_experience
from sibyl_core.services.operational_projection import load_operational_projection_source
from sibyl_core.services.source_observations import SourceUnavailableError
from tests.bookkeeping_writes import ENTITY_BOOKKEEPING_WRITES, entity_vector, recall_entity
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime


@pytest.fixture
def authority(monkeypatch):
    value = SourceReadAuthority("user_a", projects=frozenset({"project_a"}))
    monkeypatch.setattr(
        "sibyl_core.services.operational_projection.get_source_authority_resolver",
        lambda: AsyncMock(return_value=value),
    )
    monkeypatch.setattr(
        "sibyl_core.services.graph_derivations.get_source_authority_resolver",
        lambda: AsyncMock(return_value=value),
    )
    return value


async def capture(
    runtime, authority, *, outcome="failed", revision=None, metadata=None, observations=1
):
    org = runtime.client.group_id
    payload = OperationalExperience.model_validate(
        {
            "source_id": "operation",
            "project_id": "project_a",
            "goal": "inspect",
            "outcome": outcome,
            "metadata": metadata or {},
            "observations": [
                {
                    "id": f"state{index or ''}",
                    "ordinal": index,
                    "evidence": [{"id": "text", "content": "The displayed page is unchanged."}],
                }
                for index in range(observations)
            ],
        }
    )
    memory = await remember_raw_memory(
        organization_id=org,
        principal_id="user_a",
        source_id="operation",
        raw_content=canonical_experience(payload),
        memory_scope="project",
        scope_key="project_a",
        metadata={"project_id": "project_a"},
        capture_surface="operational_experience",
        embedding_provider=None,
        operational_write=OperationalSourceWrite(org, "operation", "user_a", "project_a", revision),
    )
    source = await load_operational_projection_source(
        SourceIdentity(org, SourceKind.RAW_CAPTURE, memory.id), authority
    )
    return memory, source


async def test_operational_projection_replay_retains_exact_graph_state(
    runtime, content_store, authority
):
    _, source = await capture(runtime, authority)
    projection = await runtime.entity_manager.publish_operational_entities(source)
    ids = list(projection.manifest.entity_ids)
    before = await runtime.client.execute_query("SELECT * FROM entity WHERE uuid IN $ids;", ids=ids)
    assert len(before) == len(ids)
    assert all(row["derivation_required"] for row in before)
    assert not await unavailable_graph_derivation_ids(runtime.client.group_id, ids)
    associations = await runtime.client.execute_query("SELECT * FROM memory_derivations;")
    assert {row["target_id"] for row in associations} == set(ids), associations
    for row in before:
        association = next(a for a in associations if a["target_id"] == row["uuid"])
        assert row["group_id"] == runtime.client.group_id
        assert association["active"] is True
        assert association["organization_id"] == runtime.client.group_id
        assert association["target_kind"] == "graph_entity"
        assert association["body_sha256"] == graph_target_digest(entity_from_surreal_row(row))
        assert len(association["observations"]) == 1
    await runtime.entity_manager.publish_operational_entities(source)
    assert before == await runtime.client.execute_query(
        "SELECT * FROM entity WHERE uuid IN $ids;", ids=ids
    )


async def test_operational_projection_old_source_cannot_overwrite_new(
    runtime, content_store, authority
):
    first, old = await capture(runtime, authority)
    projection = await runtime.entity_manager.publish_operational_entities(old)
    _, new = await capture(runtime, authority, outcome="unknown", revision=first.revision)
    ids = list(projection.manifest.entity_ids)
    assert await unavailable_graph_derivation_ids(runtime.client.group_id, ids) == set(ids)
    changed = await runtime.entity_manager.publish_operational_entities(new)
    assert not await unavailable_graph_derivation_ids(
        runtime.client.group_id, list(changed.manifest.entity_ids)
    )
    removed = set(ids) - set(changed.manifest.entity_ids)
    assert await unavailable_graph_derivation_ids(runtime.client.group_id, list(removed)) == removed
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(old)


async def test_operational_projection_rejects_forged_scope(runtime, content_store, authority):
    _, source = await capture(runtime, authority)
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(
            replace(source, project_id="project_b")
        )


async def test_operational_projection_missing_association_denies_recall_and_replay(
    runtime, content_store, authority
):
    _, source = await capture(runtime, authority)
    projection = await runtime.entity_manager.publish_operational_entities(source)
    identifier = projection.manifest.entity_ids[0]
    await runtime.client.execute_query(
        "DELETE memory_derivations WHERE target_id=$id;", id=identifier
    )
    assert await unavailable_graph_derivation_ids(runtime.client.group_id, [identifier]) == {
        identifier
    }
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(source)


async def test_operational_projection_final_target_change_rolls_back(
    runtime, content_store, authority, monkeypatch
):
    _, source = await capture(runtime, authority)
    projection = await runtime.entity_manager.publish_operational_entities(source)
    identifier = projection.manifest.entity_ids[0]
    execute = runtime.client.execute_query
    changed = False

    async def race(query, **kwargs):
        nonlocal changed
        if "FOR $entry IN $entries" in query and not changed:
            changed = True
            await execute(
                "UPDATE entity SET content='concurrent replacement' WHERE uuid=$id;", id=identifier
            )
        return await execute(query, **kwargs)

    monkeypatch.setattr(runtime.client, "execute_query", race)
    with pytest.raises(Exception, match="operational graph target changed"):
        await runtime.entity_manager.publish_operational_entities(source)
    assert changed
    row = await runtime.entity_manager.get(identifier)
    assert row.content == "concurrent replacement"


async def test_operational_projection_retirement_after_graph_commit_is_unrecallable(
    runtime, content_store, authority, monkeypatch
):
    from sibyl_core.services import content_client

    memory, source = await capture(runtime, authority)
    execute = runtime.client.execute_query
    retired = False

    async def race(query, **kwargs):
        nonlocal retired
        result = await execute(query, **kwargs)
        if "FOR $entry IN $entries" in query and not retired:
            retired = True
            async with content_client.surreal_content_client() as client:
                await client.execute_query("DELETE raw_captures WHERE uuid=$id;", id=memory.id)
        return result

    monkeypatch.setattr(runtime.client, "execute_query", race)
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(source)
    rows = await execute("SELECT uuid FROM entity WHERE derivation_required=true;")
    ids = [row["uuid"] for row in rows]
    assert retired and ids
    assert await unavailable_graph_derivation_ids(runtime.client.group_id, ids) == set(ids)


async def test_operational_projection_changed_parent_advances_unchanged_child_generation(
    runtime, content_store, authority
):
    first, source = await capture(runtime, authority, outcome="failed")
    old = await runtime.entity_manager.publish_operational_entities(source)
    before = await runtime.client.execute_query(
        "SELECT * FROM source_states WHERE source_kind='graph_entity';"
    )
    old_states = {row["source_id"]: row for row in before}
    _, changed = await capture(
        runtime, authority, revision=first.revision, metadata={"encoding_revision": 2}
    )
    new = await runtime.entity_manager.publish_operational_entities(changed)
    equal = {
        entity.id
        for entity in new.entities
        if any(
            previous.id == entity.id
            and graph_target_digest(previous) == graph_target_digest(entity)
            for previous in old.entities
        )
    }
    assert equal
    after = await runtime.client.execute_query(
        "SELECT * FROM source_states WHERE source_kind='graph_entity';"
    )
    for state in after:
        if state["source_id"] in equal:
            assert state["generation"] > old_states[state["source_id"]]["generation"]


async def test_operational_projection_revoked_read_membership_denies_publish_and_recall(
    runtime, content_store, authority, monkeypatch
):
    _, source = await capture(runtime, authority)
    projection = await runtime.entity_manager.publish_operational_entities(source)
    denied = SourceReadAuthority("user_a")
    for module in ("operational_projection", "graph_derivations"):
        monkeypatch.setattr(
            f"sibyl_core.services.{module}.get_source_authority_resolver",
            lambda: AsyncMock(return_value=denied),
        )
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(source)
    ids = list(projection.manifest.entity_ids)
    assert await unavailable_graph_derivation_ids(runtime.client.group_id, ids) == set(ids)


async def test_operational_projection_unbound_target_collision_writes_nothing(
    runtime, content_store, authority
):
    _, source = await capture(runtime, authority)
    projection = await source.projection()
    collision = projection.entities[0].model_copy(update={"content": "unrelated original"})
    await runtime.entity_manager.create_direct(collision)
    before = await runtime.client.execute_query("SELECT * FROM entity ORDER BY uuid;")
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(source)
    assert before == await runtime.client.execute_query("SELECT * FROM entity ORDER BY uuid;")
    assert not await runtime.client.execute_query("SELECT * FROM memory_derivations;")


async def test_operational_projection_cannot_adopt_changed_creator(
    runtime, content_store, authority
):
    _, source = await capture(runtime, authority)
    projection = await runtime.entity_manager.publish_operational_entities(source)
    identifier = projection.manifest.entity_ids[0]
    await runtime.client.execute_query(
        "UPDATE entity SET created_by='other' WHERE uuid=$id;", id=identifier
    )
    with pytest.raises(SourceUnavailableError):
        await runtime.entity_manager.publish_operational_entities(source)


async def _publish_after(runtime, monkeypatch, source, write):
    """Publish `source`, with `write` landing between the snapshot and the commit."""
    execute = runtime.client.execute_query
    landed = []

    async def race(query, **params):
        if "FOR $entry IN $entries" in query and not landed:
            landed.append(True)
            await write()
        return await execute(query, **params)

    with monkeypatch.context() as patch:
        patch.setattr(runtime.client, "execute_query", race)
        try:
            return await runtime.entity_manager.publish_operational_entities(source)
        finally:
            assert landed


@pytest.mark.parametrize("write", ENTITY_BOOKKEEPING_WRITES)
async def test_operational_entities_are_published_beside_a_write_that_edits_nothing(
    runtime, content_store, authority, monkeypatch, write
):
    first, source = await capture(runtime, authority)
    before = await runtime.entity_manager.publish_operational_entities(source)
    _, changed = await capture(runtime, authority, outcome="unknown", revision=first.revision)
    after = await changed.projection()
    target = next(
        entity.id for entity in after.entities if entity.id in set(before.manifest.entity_ids)
    )
    revision = (await runtime.entity_manager.get(target)).revision
    await _publish_after(runtime, monkeypatch, changed, lambda: write(runtime.client, target))
    [row] = await runtime.client.execute_query("SELECT * FROM entity WHERE uuid=$id;", id=target)
    assert row["revision"] > revision
    if write is recall_entity:
        assert row["retrieval_count"] == row["attributes"]["retrieval_count"] == 3


@pytest.mark.parametrize(
    ("change", "keeps_it"),
    [({"metadata": {"encoding_revision": 2}}, True), ({"outcome": "unknown"}, False)],
    ids=["same text", "new text"],
)
async def test_a_publication_keeps_a_vector_that_lands_while_its_text_stands(
    runtime, content_store, authority, monkeypatch, change, keeps_it
):
    first, source = await capture(runtime, authority)
    before = {
        entity.id: entity_embedding_text(entity)
        for entity in (await runtime.entity_manager.publish_operational_entities(source)).entities
    }
    _, changed = await capture(runtime, authority, revision=first.revision, **change)
    targets = [
        entity.id
        for entity in (await changed.projection()).entities
        if entity.id in before and (before[entity.id] == entity_embedding_text(entity)) is keeps_it
    ]
    assert targets

    async def vectors():
        for target in targets:
            await entity_vector(runtime.client, target)

    await _publish_after(runtime, monkeypatch, changed, vectors)
    rows = await runtime.client.execute_query(
        "SELECT * FROM entity WHERE uuid IN $ids;", ids=targets
    )
    assert {row["revision"] for row in rows} == {2}
    kept = {(row.get("name_embedding") or [None])[0] for row in rows}
    assert kept == {0.5 if keeps_it else None}
    # Without a vector the stamp is what the embedding backfill looks for.
    assert all(row["attributes"]["embedding_metadata"] == {"model": "arrived"} for row in rows)


async def test_operational_publication_never_overwrites_an_edit(
    runtime, content_store, authority, monkeypatch
):
    first, source = await capture(runtime, authority)
    before = await runtime.entity_manager.publish_operational_entities(source)
    _, changed = await capture(runtime, authority, outcome="unknown", revision=first.revision)
    after = await changed.projection()
    target = next(
        entity.id for entity in after.entities if entity.id in set(before.manifest.entity_ids)
    )

    async def edit():
        await runtime.client.execute_query(
            "UPDATE entity SET content='someone else edited this' WHERE uuid=$id;", id=target
        )

    with pytest.raises(Exception, match="operational graph target changed"):
        await _publish_after(runtime, monkeypatch, changed, edit)
    [row] = await runtime.client.execute_query("SELECT * FROM entity WHERE uuid=$id;", id=target)
    assert row["content"] == "someone else edited this"


async def _graph_rows(runtime):
    return [
        await runtime.client.execute_query(f"SELECT * FROM {table} ORDER BY id;")
        for table in ("entity", "source_states", "memory_derivations")
    ]


async def _give_to_another_group(runtime, uuid):
    """Leave `uuid` to a row of another group; uuid is unique across the table."""
    await runtime.client.execute_query("DELETE entity WHERE uuid=$uuid;", uuid=uuid)
    now = datetime.now(UTC)
    await runtime.client.execute_query(
        "CREATE entity CONTENT $row;",
        row={
            "uuid": uuid,
            "group_id": "another-group",
            "name": "theirs",
            "entity_type": "note",
            "content": "theirs",
            "created_at": now,
            "updated_at": now,
        },
    )


@pytest.mark.parametrize("role", ["published", "retired"])
@pytest.mark.parametrize("moment", ["before the snapshot", "after the snapshot", "past the fence"])
async def test_operational_publication_never_writes_another_groups_row(
    runtime, content_store, authority, monkeypatch, role, moment
):
    """Rows are written by record id, so the group has to be checked beside the id."""
    first, source = await capture(runtime, authority, observations=3)
    before = await runtime.entity_manager.publish_operational_entities(source)
    _, source = await capture(
        runtime, authority, revision=first.revision, metadata={"encoding_revision": 2}
    )
    after = await source.projection()
    kept = {entity.id for entity in after.entities}
    dropped = sorted({entity.id for entity in before.entities} - kept)
    contested = dropped[0] if role == "retired" else after.entities[0].id
    assert dropped
    execute = runtime.client.execute_query
    rows = None

    async def race(query, **params):
        nonlocal rows
        if "FOR $entry IN $entries" in query and rows is None:
            await _give_to_another_group(runtime, contested)
            rows = await _graph_rows(runtime)
            if moment == "past the fence":
                snapshot = query.split("IF $target_fingerprint", 1)[0]
                params["fingerprint"] = await execute(
                    snapshot + "RETURN $target_fingerprint; };", **params
                )
        return await execute(query, **params)

    if moment == "before the snapshot":
        await _give_to_another_group(runtime, contested)
        rows = await _graph_rows(runtime)
    else:
        monkeypatch.setattr(runtime.client, "execute_query", race)

    async def publish():
        await runtime.entity_manager.publish_operational_entities(
            source, retired_ids=tuple(dropped)
        )

    if moment == "past the fence" and role == "retired":
        await publish()
        theirs = "SELECT * FROM entity WHERE group_id='another-group';"
        assert await execute(theirs) == [row for row in rows[0] if row["uuid"] == contested]
        return
    refusal = {
        "before the snapshot": SourceUnavailableError,
        "after the snapshot": Exception,
        "past the fence": Exception,
    }[moment]
    message = {
        "before the snapshot": None,
        "after the snapshot": "operational graph target changed",
        "past the fence": "source identity is immutable",
    }[moment]
    with pytest.raises(refusal, match=message):
        await publish()
    monkeypatch.setattr(runtime.client, "execute_query", execute)
    assert await _graph_rows(runtime) == rows
