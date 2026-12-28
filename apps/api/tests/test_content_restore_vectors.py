"""Chunks and captures come back after the size of the vectors changed.

Their columns are sized once and refuse a whole row over a vector of another
size. Such a vector stays out, and the embedding jobs make a new one.
"""

from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.backends.surreal.content_schema import EMBEDDING_DIM
from sibyl_core.embeddings.provenance import (
    UNVERIFIED_ORIGIN_ARCHIVE,
    document_chunk_embedding_metadata,
    unverified_embedding_metadata,
)
from sibyl_core.embeddings.providers import DeterministicEmbeddingProvider, EmbeddingMetadata
from sibyl_core.services.content_models import raw_memory_embedding_metadata
from sibyl_core.services.content_raw_embedding_repair import repair_raw_capture_embeddings
from sibyl_core.services.document_embedding_sweep import sweep_document_chunk_embeddings
from sibyl_core.services.embedding_sweep import SWEEP_COMPLETED
from sibyl_core.services.surreal_content import remember_raw_memory
from tests.test_archive_source_revocation import (
    open_store as open_store,  # noqa: PLC0414
    url as url,  # noqa: PLC0414
)

OLD_SIZE = 8
OLD_VECTOR = [1.0] * OLD_SIZE
OLD_STAMP = {"provider": "openai", "model": "before", "dimensions": OLD_SIZE}
UNVERIFIED = unverified_embedding_metadata(UNVERIFIED_ORIGIN_ARCHIVE)
CHUNK_STAMP = document_chunk_embedding_metadata(
    provider="deterministic", model="after", dimensions=EMBEDDING_DIM
)
PROVIDER = DeterministicEmbeddingProvider(
    EmbeddingMetadata(
        provider="deterministic",
        model="after",
        dimensions=EMBEDDING_DIM,
        cache_namespace="raw-memory",
        tokenizer_estimate_method="utf8-byte-length",
    )
)


async def smaller_vectors(client, org):
    """Two captures and three chunks, in columns that take the old size."""
    for table, index in (
        ("raw_captures", "idx_raw_captures_embedding"),
        ("document_chunks", "idx_document_chunks_embedding"),
    ):
        await client.execute_query(
            f"REMOVE INDEX {index} ON {table}; DEFINE FIELD OVERWRITE embedding ON {table} "
            f"TYPE option<array<float, {OLD_SIZE}>>;"
        )
    captures = {}
    for name in ("stamped", "unknown"):
        memory = await remember_raw_memory(
            organization_id=org,
            principal_id="owner",
            source_id=name,
            title=name,
            raw_content=f"The words of {name}",
        )
        captures[name] = memory.id
    await client.execute_query(
        "UPDATE raw_captures SET embedding = $vector, metadata.embedding_metadata = NONE;"
        "UPDATE raw_captures SET metadata.embedding_metadata = $stamp WHERE uuid = $stamped;"
        "CREATE crawl_sources CONTENT { uuid: 'guide', organization_id: $org, name: 'Guide', "
        "url: 'https://docs.example.com' };"
        "CREATE crawled_documents CONTENT { uuid: 'page', organization_id: $org, "
        "source_id: 'guide', url: 'https://docs.example.com/page' };",
        vector=OLD_VECTOR,
        stamp=OLD_STAMP,
        stamped=captures["stamped"],
        org=org,
    )
    for index, (name, extra) in enumerate(
        {
            "stamped": {"embedding": OLD_VECTOR, "embedding_metadata": OLD_STAMP},
            "unknown": {"embedding": OLD_VECTOR},
            "bare": {},
        }.items()
    ):
        await client.execute_query(
            "CREATE document_chunks CONTENT $record;",
            record={
                "uuid": name,
                "organization_id": org,
                "source_id": "guide",
                "document_id": "page",
                "chunk_index": index,
                "content": f"The words of {name}",
                **extra,
            },
        )
    return captures


async def vectors(client, table, stamp):
    rows = await client.execute_query(
        f"SELECT uuid, array::len(embedding ?? []) AS size, {stamp} AS stamp FROM {table};"  # noqa: S608
    )
    return {row["uuid"]: (row["size"], row.get("stamp")) for row in rows}


@pytest.mark.parametrize("clean", [True, False], ids=["clean", "merge"])
async def test_rows_come_back_and_get_new_vectors(open_store, monkeypatch, clean):
    org = str(uuid4())
    captures = await smaller_vectors(await open_store(), org)
    archive = await content_archive.export_content_archive_payload(org)
    target = await open_store()

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    assert await vectors(target, "document_chunks", "embedding_metadata") == {
        "stamped": (0, OLD_STAMP),
        "unknown": (0, UNVERIFIED),
        "bare": (0, None),
    }
    stored = await vectors(target, "raw_captures", "metadata.embedding_metadata")
    assert stored == {captures["stamped"]: (0, OLD_STAMP), captures["unknown"]: (0, None)}

    async def embed(rows):
        return [[1.0] * EMBEDDING_DIM for _ in rows], dict(CHUNK_STAMP)

    swept = await sweep_document_chunk_embeddings(
        org, stamp=CHUNK_STAMP, embed_chunks=embed, client=target
    )
    assert swept.status == SWEEP_COMPLETED, swept
    now = (EMBEDDING_DIM, CHUNK_STAMP)
    assert await vectors(target, "document_chunks", "embedding_metadata") == {
        "stamped": now,
        "unknown": now,
        "bare": (0, None),
    }
    repaired = await repair_raw_capture_embeddings(org, client=target, embedding_provider=PROVIDER)
    assert repaired.recovered == 2, repaired
    now = (EMBEDDING_DIM, raw_memory_embedding_metadata(PROVIDER.metadata))
    stored = await vectors(target, "raw_captures", "metadata.embedding_metadata")
    assert stored == dict.fromkeys(captures.values(), now)

    # The new vectors are no reason to write a capture once more.
    before = await target.execute_query("SELECT uuid, revision FROM raw_captures ORDER BY uuid;")
    again = await content_archive.restore_content_archive_payload(archive, clean=clean)
    assert again.success, again.errors
    after = await target.execute_query("SELECT uuid, revision FROM raw_captures ORDER BY uuid;")
    assert after == before
