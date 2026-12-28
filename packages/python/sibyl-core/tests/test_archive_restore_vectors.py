"""A backup can be restored after the size of the vectors changed.

A column takes vectors of one size and refuses the whole row over another, so
such a vector stays out and the embedding sweep makes a new one.
"""

from unittest.mock import AsyncMock

import pytest

from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import (
    EMBEDDING_DIM,
    EMBEDDING_VECTOR_FIELDS,
    bootstrap_schema,
)
from sibyl_core.embeddings.provenance import (
    UNVERIFIED_ORIGIN_ARCHIVE,
    leave_out_misfit_vector,
    unverified_embedding_metadata,
)
from sibyl_core.embeddings.providers import DeterministicEmbeddingProvider, EmbeddingMetadata
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.embedding_sweep import SWEEP_COMPLETED
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_embedding_sweep import sweep_graph_embeddings
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.tools.admin import create_backup, restore_backup
from tests.test_archive_restore_batching import record_requests
from tests.test_archive_restore_values import CLEAN, MERGE, written
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime

OLD_SIZE = 8
OLD_STAMP = {"provider": "openai", "model": "before", "dimensions": OLD_SIZE}
UNVERIFIED = unverified_embedding_metadata(UNVERIFIED_ORIGIN_ARCHIVE)
PROVIDER = DeterministicEmbeddingProvider(
    EmbeddingMetadata(
        provider="deterministic",
        model="after",
        dimensions=EMBEDDING_DIM,
        cache_namespace="graph",
        tokenizer_estimate_method="utf8-byte-length",
    )
)


@pytest.fixture(params=["embedded", "live"])
def target(request, monkeypatch):
    """The graph that is restored into, with vectors of the size that is configured."""
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    # The sweep asks the content store whether a row is still served.
    request.getfixturevalue("content_store")
    return request.getfixturevalue("runtime")


@pytest.fixture
async def archive(target, store_connection, monkeypatch):
    """A backup of the same organization from when its vectors were smaller."""
    connection = dict(store_connection.graph)
    if "namespace_prefix" in connection:
        connection["namespace_prefix"] += "before_"
    client = SurrealGraphClient(group_id=target.client.group_id, **connection)
    try:
        await bootstrap_schema(client)
        source = GraphRuntime(
            client=client,
            entity_manager=EntityManager(client, group_id=client.group_id),
            relationship_manager=RelationshipManager(client, group_id=client.group_id),
        )
        await seed(source)
        for vectors in EMBEDDING_VECTOR_FIELDS:
            await client.execute_query(
                f"REMOVE INDEX {vectors.index} ON {vectors.table};"
                f"{vectors.field_redefinition(OLD_SIZE)}"
                f"UPDATE {vectors.table} SET {vectors.field} = $vector WHERE uuid != 'bare';"
                f"UPDATE {vectors.table} SET attributes.embedding_metadata = $stamp "
                "WHERE string::ends_with(uuid, 'stamped');",
                vector=[1.0] * OLD_SIZE,
                stamp=OLD_STAMP,
            )
        monkeypatch.setattr(
            "sibyl_core.tools.admin.get_graph_runtime", AsyncMock(return_value=source)
        )
        backup = await create_backup(organization_id=client.group_id)
        assert backup.success, backup.message
        monkeypatch.setattr(
            "sibyl_core.tools.admin.get_graph_runtime", AsyncMock(return_value=target)
        )
        return backup.backup_data
    finally:
        await client.close()


async def seed(graph) -> None:
    await graph.entity_manager.create_direct_bulk(
        [
            Entity(id=name, entity_type=EntityType.TOPIC, name=name, content=f"The words of {name}")
            for name in ("stamped", "unknown", "bare")
        ],
    )
    await graph.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id=name,
                source_id="stamped",
                target_id=other,
                relationship_type=RelationshipType.RELATED_TO,
                metadata={"fact": f"What {name} says"},
            )
            for name, other in (("link-stamped", "unknown"), ("link-unknown", "bare"))
        ]
    )


async def vectors(graph) -> dict[str, tuple[int, object]]:
    """The size of each archived row's vector, and its stamp."""
    found = {}
    for table, field in (("entity", "name_embedding"), ("relates_to", "fact_embedding")):
        rows = normalize_records(
            await graph.client.execute_query(
                f"SELECT uuid, array::len({field} ?? []) AS size, "
                f"attributes.embedding_metadata AS stamp FROM {table} "
                "WHERE uuid NOT IN ['project_a', 'project_b'];"
            )
        )
        found |= {str(row["uuid"]): (row["size"], row.get("stamp")) for row in rows}
    return found


LEFT_OUT = {
    "stamped": (0, OLD_STAMP),
    "unknown": (0, UNVERIFIED),
    "bare": (0, None),
    "link-stamped": (0, OLD_STAMP),
    "link-unknown": (0, UNVERIFIED),
}


@pytest.mark.parametrize("mode", [CLEAN, MERGE], ids=["clean", "merge"])
async def test_rows_come_back_and_the_sweep_gives_them_new_vectors(target, archive, mode):
    result = await restore_backup(archive, organization_id=target.client.group_id, **mode)

    assert result.success, result.errors
    assert (result.entities_restored, result.relationships_restored) == (3, 2)
    assert await vectors(target) == LEFT_OUT

    swept = await sweep_graph_embeddings(target, embedding_provider=PROVIDER)

    assert swept.status == SWEEP_COMPLETED
    now = (EMBEDDING_DIM, PROVIDER.metadata.to_dict())
    assert await vectors(target) == {
        "stamped": now,
        "unknown": now,
        "bare": (0, None),
        "link-stamped": now,
        "link-unknown": now,
    }


async def test_a_clean_restore_over_newer_entries_ends_with_the_backup(
    target, archive, monkeypatch
):
    first = await restore_backup(archive, organization_id=target.client.group_id, **CLEAN)
    assert first.success, first.errors
    await target.entity_manager.update("stamped", {"metadata": {"tags": ["after"]}})
    await target.entity_manager.create_direct(
        Entity(id="newer", entity_type=EntityType.TOPIC, name="newer")
    )

    result = await restore_backup(archive, organization_id=target.client.group_id, **CLEAN)

    assert result.success, result.errors
    assert result.entities_restored == 1
    assert await vectors(target) == LEFT_OUT
    restored = await target.entity_manager.get("stamped")
    assert not restored.metadata.get("tags")

    # The sweep's new vectors are no reason to write a row once more.
    await sweep_graph_embeddings(target, embedding_provider=PROVIDER)
    sent = record_requests(monkeypatch, target.client)
    again = await restore_backup(archive, organization_id=target.client.group_id, **CLEAN)
    assert again.success, again.errors
    assert written(sent) == []


async def test_a_vector_that_fits_comes_back_as_it_was(target, archive):
    fitting = [0.5] * EMBEDDING_DIM
    [link] = [row for row in archive.relationships if row["id"] == "link-stamped"]
    link["metadata"] = {**link["metadata"], "fact_embedding": fitting}

    result = await restore_backup(archive, organization_id=target.client.group_id, **CLEAN)

    assert result.success, result.errors
    assert await vectors(target) == {**LEFT_OUT, "link-stamped": (EMBEDDING_DIM, OLD_STAMP)}


@pytest.mark.parametrize(
    ("vector", "size", "kept"),
    [
        ([1.0, 2.0], 2, True),
        ([1.0], 2, False),
        ([], 2, False),
        ([1.0], None, True),
        (None, 2, False),
    ],
)
def test_only_a_vector_of_the_column_size_is_kept(vector, size, kept):
    row = {"embedding": vector, "name": "a"}

    leave_out_misfit_vector(row, "embedding", size)

    assert row == {"embedding": vector if kept else None, "name": "a"}
