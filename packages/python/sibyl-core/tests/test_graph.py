from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock

import pytest

import sibyl_core.services.graph as graph_module
import sibyl_core.services.graph_client as graph_client_module
import sibyl_core.services.graph_entities as graph_entities_module
import sibyl_core.services.graph_entity_search as graph_entity_search_module
import sibyl_core.services.graph_entity_store as graph_entity_store_module
import sibyl_core.services.graph_runtime as graph_runtime_module
from sibyl_core.backends.surreal.connection import SurrealQueryError
from sibyl_core.backends.surreal.records import coerce_datetime
from sibyl_core.backends.surreal.schema import (
    ANALYZER_DEFINITIONS,
    EDGE_DEFINITIONS,
    EMBEDDING_DIM,
    NODE_DEFINITIONS,
    bootstrap_schema,
    render_fulltext_compatible_sql,
)
from sibyl_core.backends.surreal.schema_version import (
    GRAPH_SCHEMA_CURRENT_VERSION,
    GRAPH_SCHEMA_NAME,
    ensure_schema_version_table,
    get_schema_version,
    record_schema_version,
)
from sibyl_core.backends.surreal.schema_work_item_columns import (
    canonicalize_entity_work_item_columns,
)
from sibyl_core.embeddings.providers import (
    DeterministicEmbeddingProvider,
    EmbeddingInputKind,
    EmbeddingMetadata,
)
from sibyl_core.errors import RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType, Procedure, Relationship, RelationshipType
from sibyl_core.models.tasks import EpicStatus, TaskPriority
from sibyl_core.services.eval_publication_guards import available_graph_entity_rows
from sibyl_core.services.graph import (
    CLEAR_MEMORY_SCOPE,
    SurrealGraphClient,
    entity_from_surreal_row,
    get_surreal_graph_runtime,
    normalize_records,
    prepare_graph_schema,
    relationship_from_surreal_row,
)
from sibyl_core.services.graph_client import (
    validate_native_embedding_dimensions as _validate_native_embedding_dimensions,
)
from sibyl_core.services.graph_common import (
    execute_graph_transaction as _execute_graph_transaction,
)
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.graph_search import bounded_similarity_score
from sibyl_core.services.usage import (
    MemoryUsageItemKind,
    MemoryUsageStamp,
    _stamp_graph_entity,
)


class _EmbeddingWriteClient:
    _url = "memory://"
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "SELECT id AS record_id FROM entity" in query:
            return [{"record_id": f"entity:{params['uuid']}"}]
        if "INSERT INTO entity $rows ON DUPLICATE KEY UPDATE" in query:
            rows = cast("list[dict[str, object]]", params["rows"])
            return [{"uuid": row["uuid"], "name_embedding": row["name_embedding"]} for row in rows]
        if "WHERE group_id = $group_id AND uuid IN $uuids" in query:
            rows = cast("dict[str, dict[str, object]]", params["rows_by_uuid"]).values()
            return [{"uuid": row["uuid"]} for row in rows]
        if "RELATE $src->$rel->$tgt" in query:
            return [{"uuid": params["uuid"], "fact_embedding": params["fact_embedding"]}]
        if query.startswith("RETURN ") and "group_id, attributes FROM entity" in query:
            return [
                {"uuid": uuid, "group_id": self.group_id}
                for uuids in params.values()
                for uuid in cast("list[str]", uuids)
            ]
        return []


def test_graph_client_exports_delegate_to_canonical_module() -> None:
    assert graph_module.SurrealGraphClient is graph_client_module.SurrealGraphClient
    assert graph_module.get_surreal_graph_client is graph_client_module.get_surreal_graph_client
    assert graph_module.close_graph_clients is graph_client_module.close_graph_clients
    assert graph_module.prepare_graph_schema is graph_client_module.prepare_graph_schema
    assert graph_module.mark_graph_schema_dirty is graph_client_module.mark_graph_schema_dirty


class _BatchEntityReadClient:
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        rows: list[dict[str, object]] = [
            {
                "uuid": entity_id,
                "name": entity_id,
                "entity_type": "session",
                "description": f"Description for {entity_id}",
                "content": f"Content for {entity_id}",
                "group_id": self.group_id,
                "attributes": {},
            }
            for entity_id in ("first", "second")
        ]
        # The per-uuid lookup is unscoped (uuid is unique table-wide), so the
        # manager must drop a row whose group does not match its own.
        rows.append(
            {
                "uuid": "foreign",
                "name": "foreign",
                "entity_type": "session",
                "description": "Row from another org",
                "content": "Row from another org",
                "group_id": "other-org",
                "attributes": {},
            }
        )
        return rows


class _EntityUpdatePatchClient:
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "UPDATE entity MERGE $patch" not in query:
            raise AssertionError("update should happen in one server-side write")
        patch = cast("dict[str, object]", params["patch"])
        attributes_patch = cast("dict[str, object]", patch["attributes"])
        return [
            {
                "uuid": params["uuid"],
                "name": patch.get("name", "Original"),
                "entity_type": "task",
                "description": patch.get("description", "Original description"),
                "content": patch.get("content", "Original content"),
                "group_id": params["group_id"],
                "created_by": patch.get("created_by"),
                "modified_by": patch.get("modified_by"),
                "attributes": {
                    "existing": "preserved",
                    "metadata": json.dumps({"legacy": "preserved"}),
                    **attributes_patch,
                },
                "created_at": datetime(2026, 1, 1, tzinfo=UTC),
                "updated_at": patch["updated_at"],
                "status": patch.get("status"),
            }
        ]


class _TransactionDeleteClient:
    group_id = "org-native"

    def __init__(self, *, retire_relationship: bool = False) -> None:
        self.retire_relationship = retire_relationship
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> object:
        msg = "transactional deletes should use execute_query_raw when available"
        raise AssertionError(msg)

    async def execute_query_raw(self, query: str, **params: object) -> object:
        self.calls.append((query, params))
        if "uuids_0" in params:
            deleted = [{"uuid": identity} for identity in cast(list[str], params["uuids_0"])]
            return {
                "result": [
                    {"status": "OK", "result": None},
                    {"status": "OK", "result": None},
                    {"status": "OK", "result": deleted if self.retire_relationship else []},
                    {"status": "OK", "result": [] if self.retire_relationship else deleted},
                    {"status": "OK", "result": None},
                    {"status": "OK", "result": []},
                    {"status": "OK", "result": None},
                ]
            }
        deleted = [{"uuid": params["uuid"]}]
        return {
            "result": [
                {"status": "OK", "result": None},
                {"status": "OK", "result": deleted},
                {"status": "OK", "result": []},
                {"status": "OK", "result": deleted},
                {"status": "OK", "result": None},
            ]
        }


class _RelatedBatchClient:
    _url = "memory://"
    pool_size = 1
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query_batch(self, query: str, **params: object) -> object:
        return await self.execute_query(query, **params)

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "seed_0" in params:
            rows = []
            for key, seed in params.items():
                if not key.startswith("seed_"):
                    continue
                seed_params = {k: v for k, v in params.items() if not k.startswith("seed_")}
                seed_params["entity_id"] = seed
                rows.extend(
                    await self.execute_query(query.replace(f"${key}", "$entity_id"), **seed_params)
                )
                self.calls.pop()
            return rows
        now = datetime.now(UTC)
        if "FROM relates_to" in query and "source_id = $entity_id" in query:
            if params["entity_id"] != "seed-a":
                return []
            return [
                _related_edge_row(
                    uuid="rel_seed_a_target_a",
                    source_id="seed-a",
                    target_id="target-a",
                    related_id="target-a",
                    group_id=self.group_id,
                    created_at=now,
                ),
                _related_edge_row(
                    uuid="rel_seed_a_seed_b",
                    source_id="seed-a",
                    target_id="seed-b",
                    related_id="seed-b",
                    group_id=self.group_id,
                    created_at=now,
                ),
            ]
        if "FROM relates_to" in query and "target_id = $entity_id" in query:
            if params["entity_id"] == "seed-a":
                return [
                    _related_edge_row(
                        uuid="rel_source_a_seed_a",
                        source_id="source-a",
                        target_id="seed-a",
                        related_id="source-a",
                        group_id=self.group_id,
                        created_at=now,
                    )
                ]
            if params["entity_id"] != "seed-b":
                return []
            return [
                _related_edge_row(
                    uuid="rel_seed_a_seed_b",
                    source_id="seed-a",
                    target_id="seed-b",
                    related_id="seed-a",
                    group_id=self.group_id,
                    created_at=now,
                ),
            ]
        if "FROM entity" in query:
            entity_ids = cast("list[str]", params["entity_ids"])
            return [
                {
                    "record_id": f"entity:{entity_id}",
                    "uuid": entity_id,
                    "name": entity_id.title(),
                    "entity_type": "topic",
                    "summary": "",
                    "group_id": self.group_id,
                    "attributes": {},
                    "created_at": now,
                    "updated_at": now,
                }
                for entity_id in entity_ids
            ]
        return []


def _related_edge_row(
    *,
    uuid: str,
    source_id: str,
    target_id: str,
    related_id: str | None = None,
    group_id: str,
    created_at: datetime,
) -> dict[str, object]:
    return {
        "record_id": f"relates_to:{uuid}",
        "uuid": uuid,
        "name": "RELATED_TO",
        "fact": f"{source_id} points at {target_id}",
        "group_id": group_id,
        "episodes": [],
        "attributes": {},
        "created_at": created_at,
        "expired_at": None,
        "valid_at": created_at,
        "invalid_at": None,
        "source_uuid": source_id,
        "target_uuid": target_id,
    } | _related_entity_row(related_id or target_id, group_id=group_id, created_at=created_at)


def _related_entity_row(
    entity_id: str,
    *,
    group_id: str,
    created_at: datetime,
) -> dict[str, object]:
    return {
        "related_record_id": f"entity:{entity_id}",
        "related_uuid": entity_id,
        "related_name": entity_id.title(),
        "related_entity_type": "topic",
        "related_summary": "",
        "related_description": "",
        "related_labels": [],
        "related_attributes": {},
        "related_group_id": group_id,
        "related_created_at": created_at,
        "related_updated_at": created_at,
    }


class _CappedRelatedBatchClient:
    _url = "memory://"
    pool_size = 1
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query_batch(self, query: str, **params: object) -> object:
        return await self.execute_query(query, **params)

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "seed_0" in params:
            rows = []
            for key, seed in params.items():
                if not key.startswith("seed_"):
                    continue
                seed_params = {k: v for k, v in params.items() if not k.startswith("seed_")}
                seed_params["entity_id"] = seed
                rows.extend(
                    await self.execute_query(query.replace(f"${key}", "$entity_id"), **seed_params)
                )
                self.calls.pop()
            return rows
        now = datetime.now(UTC)
        if "FROM relates_to" in query and "source_id = $entity_id" in query:
            if params["entity_id"] == "seed-b":
                return [
                    _related_edge_row(
                        uuid="rel_seed_b_target_b",
                        source_id="seed-b",
                        target_id="target-b",
                        group_id=self.group_id,
                        created_at=now,
                    )
                ]
            if params["entity_id"] != "seed-a":
                return []
            return [
                _related_edge_row(
                    uuid=f"rel_seed_a_target_{index}",
                    source_id="seed-a",
                    target_id=f"target-{index}",
                    group_id=self.group_id,
                    created_at=now,
                )
                for index in range(cast("int", params["limit"]))
            ]
        if "FROM relates_to" in query and "target_id = $entity_id" in query:
            return []
        if "FROM entity" in query:
            entity_ids = cast("list[str]", params["entity_ids"])
            return [
                {
                    "record_id": f"entity:{entity_id}",
                    "uuid": entity_id,
                    "name": entity_id.title(),
                    "entity_type": "topic",
                    "summary": "",
                    "group_id": self.group_id,
                    "attributes": {},
                    "created_at": now,
                    "updated_at": now,
                }
                for entity_id in entity_ids
            ]
        return []


def _deterministic_provider() -> DeterministicEmbeddingProvider:
    return DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="native-graph-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )


class _FailingEmbeddingProvider:
    metadata = EmbeddingMetadata(
        provider="deterministic",
        model="failing-unit-test",
        dimensions=4,
        cache_namespace="native-graph-test",
        tokenizer_estimate_method="unit-test",
    )

    async def embed_texts(
        self,
        texts: list[str],
        *,
        input_kind: str = "document",
    ) -> list[list[float]]:
        del texts, input_kind
        raise TimeoutError("embedding provider stalled")


class _SlowEmbeddingProvider:
    metadata = EmbeddingMetadata(
        provider="deterministic",
        model="slow-unit-test",
        dimensions=4,
        cache_namespace="native-graph-test",
        tokenizer_estimate_method="unit-test",
    )

    async def embed_texts(
        self,
        texts: list[str],
        *,
        input_kind: str = "document",
    ) -> list[list[float]]:
        del texts, input_kind
        await asyncio.sleep(10)
        return [[0.1, 0.2, 0.3, 0.4]]


class _CoordinatedSearchEmbeddingProvider:
    metadata = EmbeddingMetadata(
        provider="deterministic",
        model="coordinated-unit-test",
        dimensions=4,
        cache_namespace="native-graph-test",
        tokenizer_estimate_method="unit-test",
    )

    def __init__(
        self, *, fulltext_started: asyncio.Event, embedding_started: asyncio.Event
    ) -> None:
        self._fulltext_started = fulltext_started
        self._embedding_started = embedding_started

    async def embed_texts(
        self,
        texts: list[str],
        *,
        input_kind: str = "document",
    ) -> list[list[float]]:
        del texts, input_kind
        self._embedding_started.set()
        await self._fulltext_started.wait()
        return [[0.1, 0.2, 0.3, 0.4]]


class _CoordinatedSearchClient:
    group_id = "org-native"

    def __init__(
        self, *, fulltext_started: asyncio.Event, embedding_started: asyncio.Event
    ) -> None:
        self._fulltext_started = fulltext_started
        self._embedding_started = embedding_started
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if params.get("_query_label") == "entity.search.fulltext":
            self._fulltext_started.set()
            await self._embedding_started.wait()
            return [
                {
                    "record_id": "entity:parallel_search",
                    "uuid": "parallel_search",
                    "name": "Parallel Search",
                    "entity_type": "topic",
                    "summary": "parallel search",
                    "group_id": self.group_id,
                    "attributes": {},
                    "created_at": datetime.now(UTC),
                    "updated_at": datetime.now(UTC),
                    "score": 1.0,
                }
            ]
        if params.get("_query_label") == "entity.search.vector":
            return []
        return []


class _ExplicitAnchorSearchClient:
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        search_query = params.get("search_query")
        if search_query == "report related links":
            return [
                self._row(
                    "partial-anchor",
                    "The Report form is open, but the requested section is elsewhere.",
                ),
                self._row(
                    "distant-anchor",
                    "Report " + ("unrelated " * 100) + "Related Links.",
                ),
                self._row(
                    "exact-anchor",
                    "On the Report record, Related Links contains Create Order.",
                ),
            ]
        if params.get("_query_label") == "entity.search.fulltext":
            return [
                self._row("primary-one", "Primary result one.", day=3),
                self._row("primary-two", "Primary result two.", day=2),
                self._row("primary-three", "Primary result three.", day=1),
            ]
        return []

    def _row(self, entity_id: str, content: str, *, day: int = 1) -> dict[str, object]:
        now = datetime(2026, 8, day, tzinfo=UTC)
        return {
            "record_id": f"entity:{entity_id}",
            "uuid": entity_id,
            "name": entity_id,
            "entity_type": "session",
            "summary": content,
            "description": content,
            "content": content,
            "group_id": self.group_id,
            "attributes": {},
            "created_at": now,
            "updated_at": now,
            "score": 1.0,
        }


@pytest.mark.asyncio
async def test_graph_client_cache_evicts_oldest_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await graph_module.close_graph_clients()
    closed: list[str] = []

    class FakeNativeGraphClient:
        _url = "memory://"
        idle_seconds = 1e9

        def __init__(self, *, group_id: str, **_: object) -> None:
            self.group_id = group_id

        async def close(self) -> None:
            closed.append(self.group_id)

    monkeypatch.setattr(graph_client_module, "SurrealGraphClient", FakeNativeGraphClient)
    monkeypatch.setattr(graph_client_module.settings, "surreal_graph_client_cache_size", 2)

    await graph_module.get_surreal_graph_client("org-a")
    await graph_module.get_surreal_graph_client("org-b")
    graph_client_module._prepared_groups.update({"org-a", "org-b"})
    await graph_module.get_surreal_graph_client("org-c")

    # Eviction retires the client; the health sweep closes it once idle.
    assert closed == []
    assert [client.group_id for client, _ in graph_client_module._retired] == ["org-a"]
    assert list(graph_client_module._clients) == ["org-b", "org-c"]
    assert "org-a" not in graph_client_module._prepared_groups

    assert await graph_client_module.reap_retired_graph_clients(idle_seconds=0.0) == 1
    assert closed == ["org-a"]
    assert graph_client_module._retired == []

    await graph_module.close_graph_clients()


@pytest.mark.asyncio
async def test_graph_client_eviction_never_waits_on_the_victim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The victim's close drains behind its in-flight queries; the org that
    # caused the eviction must not pay for that.
    await graph_module.close_graph_clients()
    release_victim = asyncio.Event()
    closed: list[str] = []

    class FakeNativeGraphClient:
        _url = "memory://"

        def __init__(self, *, group_id: str, **_: object) -> None:
            self.group_id = group_id
            self.idle_seconds = 0.0

        async def close(self) -> None:
            await release_victim.wait()
            closed.append(self.group_id)

    monkeypatch.setattr(graph_client_module, "SurrealGraphClient", FakeNativeGraphClient)
    monkeypatch.setattr(graph_client_module.settings, "surreal_graph_client_cache_size", 1)

    victim = await graph_module.get_surreal_graph_client("org-busy")
    newcomer = await asyncio.wait_for(graph_module.get_surreal_graph_client("org-new"), timeout=1.0)
    assert newcomer.group_id == "org-new"

    # Still in use: a sweep leaves it alone until it has been idle long enough.
    assert await graph_client_module.reap_retired_graph_clients(idle_seconds=30.0) == 0
    victim.idle_seconds = 31.0
    retired_at = graph_client_module._retired[0][1]
    graph_client_module._retired[0] = (victim, retired_at - 31.0)
    release_victim.set()
    assert await graph_client_module.reap_retired_graph_clients(idle_seconds=30.0) == 1
    assert closed == ["org-busy"]

    await graph_module.close_graph_clients()


@pytest.mark.asyncio
async def test_close_graph_clients_closes_retired_clients_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await graph_module.close_graph_clients()
    closed: list[str] = []

    class FakeNativeGraphClient:
        _url = "memory://"
        idle_seconds = 0.0

        def __init__(self, *, group_id: str, **_: object) -> None:
            self.group_id = group_id

        async def close(self) -> None:
            closed.append(self.group_id)

    monkeypatch.setattr(graph_client_module, "SurrealGraphClient", FakeNativeGraphClient)
    monkeypatch.setattr(graph_client_module.settings, "surreal_graph_client_cache_size", 1)

    await graph_module.get_surreal_graph_client("org-a")
    await graph_module.get_surreal_graph_client("org-b")
    await graph_module.close_graph_clients()

    assert sorted(closed) == ["org-a", "org-b"]
    assert graph_client_module._retired == []


@pytest.mark.asyncio
async def test_graph_client_uses_configured_pool_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await graph_module.close_graph_clients()
    captured: dict[str, object] = {}

    class FakeNativeGraphClient:
        _url = "memory://"

        def __init__(self, *, group_id: str, **kwargs: object) -> None:
            captured.update(kwargs)
            self.group_id = group_id

        async def close(self) -> None:
            return None

    monkeypatch.setattr(graph_client_module, "SurrealGraphClient", FakeNativeGraphClient)
    monkeypatch.setattr(graph_client_module.settings, "surreal_pool_size", 8)
    monkeypatch.setattr(graph_client_module.settings, "surreal_graph_pool_size", 34)

    try:
        await graph_module.get_surreal_graph_client("org-pool")
    finally:
        await graph_module.close_graph_clients()

    assert captured["pool_size"] == 34


@pytest.mark.asyncio
async def test_replace_entity_retries_transient_surreal_query_id_keyerror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _TransientEntityWriteClient()
    bootstrap_schema = AsyncMock()
    monkeypatch.setattr(graph_client_module, "bootstrap_schema", bootstrap_schema)
    graph_client_module._prepared_groups.add(client.group_id)

    try:
        row = await graph_entity_store_module._replace_entity(
            cast("Any", client),
            Entity(id="entity-retry", entity_type=EntityType.SESSION, name="Retry Session"),
            group_id=client.group_id,
        )
    finally:
        graph_client_module._prepared_groups.discard(client.group_id)

    assert row["uuid"] == "entity-retry"
    assert client.calls == 2
    bootstrap_schema.assert_awaited_once_with(client)


@pytest.mark.asyncio
async def test_replace_entities_retries_legacy_updated_at_string_schema() -> None:
    client = _LegacyUpdatedAtEntityWriteClient()
    explicit_updated_at = datetime(2026, 5, 31, 2, 52, tzinfo=UTC)

    rows = await graph_entity_store_module._replace_entities_bulk(
        cast("Any", client),
        [
            Entity(id="entity-legacy-one", entity_type=EntityType.SESSION, name="Legacy One"),
            Entity(
                id="entity-legacy-two",
                entity_type=EntityType.SESSION,
                name="Legacy Two",
                updated_at=explicit_updated_at,
            ),
        ],
        group_id=client.group_id,
    )

    assert [row["uuid"] for row in rows] == ["entity-legacy-one", "entity-legacy-two"]
    assert len(client.calls) == 2
    first_rows = cast("list[dict[str, object]]", client.calls[0][1]["rows"])
    retry_rows = cast("list[dict[str, object]]", client.calls[1][1]["rows"])
    assert all(isinstance(row["updated_at"], datetime) for row in first_rows)
    assert all(isinstance(row["updated_at"], str) for row in retry_rows)
    assert retry_rows[1]["updated_at"] == explicit_updated_at.isoformat()
    retry_attributes = cast(dict[str, object], retry_rows[1]["attributes"])
    assert retry_attributes["updated_at"] == explicit_updated_at.isoformat()


@pytest.mark.asyncio
async def test_graph_runtime_can_skip_schema_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _EmbeddingWriteClient()
    bootstrap_schema = AsyncMock()
    monkeypatch.setattr(graph_client_module, "bootstrap_schema", bootstrap_schema)
    monkeypatch.setattr(
        graph_runtime_module,
        "get_surreal_graph_client",
        AsyncMock(return_value=client),
    )

    runtime = await get_surreal_graph_runtime(client.group_id, ensure_schema=False)

    assert runtime.client is client
    bootstrap_schema.assert_not_awaited()


class _TransientEntityWriteClient:
    _url = "memory://"
    group_id = "org-retry"

    def __init__(self) -> None:
        self.calls = 0

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls += 1
        if self.calls == 1:
            raise KeyError("c4ae8fd2-a34d-4f8f-8225-1fd0f7a91cf6")
        rows = cast("list[dict[str, object]]", params["rows"])
        return [{"uuid": rows[0]["uuid"], "name": rows[0]["name"]}]


class _LegacyUpdatedAtEntityWriteClient:
    _url = "memory://"
    group_id = "org-legacy-updated-at"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        rows = cast("list[dict[str, object]]", params["rows"])
        if len(self.calls) == 1:
            msg = (
                "Couldn't coerce value for field `updated_at` of `entity:abc`: "
                "Expected `none | string` but found `d'2026-05-31T02:52:00Z'`"
            )
            raise RuntimeError(msg)
        return [{"uuid": row["uuid"], "updated_at": row["updated_at"]} for row in rows]


def test_native_embedding_dimension_validation_requires_schema_match() -> None:
    _validate_native_embedding_dimensions(
        DeterministicEmbeddingProvider(
            EmbeddingMetadata(
                provider="deterministic",
                model="unit-test",
                dimensions=EMBEDDING_DIM,
                cache_namespace="native-graph-test",
                tokenizer_estimate_method="utf8-byte-length",
            )
        )
    )
    with pytest.raises(ValueError, match="must match Surreal graph schema"):
        _validate_native_embedding_dimensions(
            DeterministicEmbeddingProvider(
                EmbeddingMetadata(
                    provider="deterministic",
                    model="unit-test",
                    dimensions=EMBEDDING_DIM + 1,
                    cache_namespace="native-graph-test",
                    tokenizer_estimate_method="utf8-byte-length",
                )
            )
        )


def test_entity_from_surreal_row_preserves_native_policy_metadata() -> None:
    entity = entity_from_surreal_row(
        {
            "id": "entity:procedure_native",
            "uuid": "procedure_native",
            "name": "Native Procedure",
            "entity_type": "procedure",
            "description": "Top-level description",
            "content": "Top-level content",
            "group_id": "org-native",
            "created_by": "alice",
            "modified_by": "nova",
            "project_id": "project_native",
            "source_id": "raw_1",
            "source_ids": ["raw_1", "raw_2"],
            "confidence": 0.94,
            "valid_at": "2026-05-13T12:00:00+00:00",
            "valid_from": "2026-05-13T12:00:00+00:00",
            "invalid_at": "2026-05-14T12:00:00+00:00",
            "tags": ["native", "procedure"],
            "attributes": {
                "metadata": json.dumps(
                    {
                        "category": None,
                        "required_tools": ["moon"],
                        "steps": [
                            {
                                "order": 1,
                                "title": "Verify",
                                "success_criteria": "Targeted tests pass",
                            }
                        ],
                    }
                ),
                "source_file": "docs/native.md",
            },
            "created_at": "2026-05-13T12:00:00+00:00",
            "updated_at": "2026-05-13T12:30:00+00:00",
            "name_embedding": [0.5] * EMBEDDING_DIM,
        }
    )

    assert isinstance(entity, Procedure)
    assert entity.id == "procedure_native"
    assert entity.category == ""
    assert entity.required_tools == ["moon"]
    assert entity.steps[0].title == "Verify"
    assert entity.created_by == "alice"
    assert entity.modified_by == "nova"
    assert entity.source_file == "docs/native.md"
    assert entity.embedding == [0.5] * EMBEDDING_DIM
    assert entity.metadata["project_id"] == "project_native"
    assert entity.metadata["source_id"] == "raw_1"
    assert entity.metadata["source_ids"] == ["raw_1", "raw_2"]
    assert entity.metadata["confidence"] == 0.94
    assert entity.metadata["valid_at"] == "2026-05-13T12:00:00+00:00"
    assert entity.metadata["valid_from"] == "2026-05-13T12:00:00+00:00"
    assert entity.metadata["invalid_at"] == "2026-05-14T12:00:00+00:00"
    assert entity.metadata["record_id"] == "entity:procedure_native"
    assert "category" not in entity.metadata


def test_entity_from_surreal_row_reads_a_column_only_scope() -> None:
    """A row whose scope lives only in the column must not parse as unscoped.

    The read path checks metadata, so dropping the column here handed a
    column-only private row to the fail-open and served it org-wide.
    """
    entity = entity_from_surreal_row(
        {
            "id": "entity:decision_column_scope",
            "uuid": "decision_column_scope",
            "name": "Column-scoped decision",
            "entity_type": "decision",
            "group_id": "org-native",
            "memory_scope": "private",
            "attributes": {},
        }
    )

    assert entity.metadata["memory_scope"] == "private"


def test_entity_from_surreal_row_keeps_the_attribute_scope_over_the_column() -> None:
    entity = entity_from_surreal_row(
        {
            "id": "entity:decision_both_scopes",
            "uuid": "decision_both_scopes",
            "name": "Doubly scoped decision",
            "entity_type": "decision",
            "group_id": "org-native",
            "memory_scope": "project",
            "attributes": {"memory_scope": "private"},
        }
    )

    assert entity.metadata["memory_scope"] == "private"


def test_entity_from_surreal_row_preserves_content_whitespace() -> None:
    entity = entity_from_surreal_row(
        {
            "id": "entity:session_native",
            "uuid": "session_native",
            "name": "Native Session",
            "entity_type": "session",
            "content": "  verbatim body\n",
        }
    )

    assert entity.content == "  verbatim body\n"


@pytest.mark.asyncio
async def test_native_entity_manager_generates_embeddings_with_native_provider() -> None:
    client = _EmbeddingWriteClient()
    provider = _deterministic_provider()
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=provider,
    )

    created_id = await manager.create_direct(
        Entity(
            id="entity_embed",
            entity_type=EntityType.PATTERN,
            name="Native Embedding Pattern",
            description="Generated without Graphiti.",
            organization_id=client.group_id,
            created_by="alice",
            modified_by="nova",
        ),
        generate_embedding=True,
    )

    assert created_id == "entity_embed"
    write_query, write_params = client.calls[0]
    assert "INSERT INTO entity $rows ON DUPLICATE KEY UPDATE" in write_query
    assert "created_by = created_by ?? $input.created_by" in write_query
    assert "modified_by = $input.modified_by ?? modified_by" in write_query
    rows = cast("list[dict[str, object]]", write_params["rows"])
    assert len(cast(list[float], rows[0]["name_embedding"])) == 4
    assert isinstance(rows[0]["updated_at"], datetime)
    attributes = cast(dict[str, object], rows[0]["attributes"])
    assert isinstance(attributes["updated_at"], datetime)
    assert attributes["embedding_metadata"] == provider.metadata.to_dict()
    assert rows[0]["created_by"] == "alice"
    assert rows[0]["modified_by"] == "nova"


@pytest.mark.asyncio
async def test_native_entity_manager_get_many_preserves_requested_order_and_scope() -> None:
    client = _BatchEntityReadClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    entities = await manager.get_many(["second", "first", "second", "missing"])

    assert [entity.id for entity in entities] == ["second", "first"]
    query, params = client.calls[0]
    # Clumps of 32, each a client param, keep `uuid IN` on the unique index;
    # one IN over the whole list would scan the table. Scope enforcement
    # happens app-side.
    assert query.startswith("RETURN array::flatten([")
    assert "WHERE uuid IN $uuids_0" in query
    assert "|$" not in query
    assert "$org" not in query
    assert params == {
        "uuids_0": ["second", "first", "missing"],
    }


@pytest.mark.asyncio
async def test_native_entity_manager_update_uses_server_side_merge() -> None:
    client = _EntityUpdatePatchClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    updated = await manager.update(
        "task-native",
        {
            "metadata": {"project_id": "project-native"},
            "modified_by": "nova",
            "status": "done",
            "title": "Updated task",
        },
    )

    assert updated is not None
    assert updated.name == "Updated task"
    assert updated.metadata["existing"] == "preserved"
    assert updated.metadata["legacy"] == "preserved"
    assert updated.metadata["project_id"] == "project-native"
    assert updated.metadata["status"] == "done"
    assert updated.modified_by == "nova"
    query, params = client.calls[0]
    assert "BEGIN TRANSACTION" in query
    assert "UPDATE entity MERGE $patch" in query
    # Without an expected revision the write carries no revision guard: an
    # `$expected_revision = NONE OR ...` disjunct makes 3.2.4 scan the table.
    assert "$expected_revision" not in query
    assert "revision += 1" in query
    assert len(client.calls) == 1
    assert params["expected_revision"] is None
    patch = cast("dict[str, object]", params["patch"])
    attributes = cast("dict[str, object]", patch["attributes"])
    assert patch["modified_by"] == "nova"
    assert patch["status"] == "done"
    assert attributes["status"] == "done"


@pytest.mark.asyncio
async def test_object_from_entries_resolves_a_duplicate_key_to_the_last_one() -> None:
    """The upsert's attributes merge rests on this, and the docs do not state it.

    SurrealQL has no object merge: no spread, no object addition, no
    object::extend, and no object::remove. Closures cannot stand in either,
    because a closure body here silently sees nothing but its own argument, so a
    filter that reads an outer binding drops nothing and returns its input
    unchanged. That leaves concatenating both entry lists and letting the later
    entry win, which the object function reference documents as a conversion
    without saying how duplicates resolve.

    So it is pinned rather than assumed. If an engine ever resolves duplicates
    to the first entry, this fails loudly here instead of silently inverting
    every entity write into stale-value-wins.
    """
    client = SurrealGraphClient(group_id="org-from-entries", url="memory://")
    try:
        await prepare_graph_schema(client)

        merged = await client.execute_query(
            """
            RETURN object::from_entries(array::concat(
                object::entries({ kept: "old", shared: "old" }),
                object::entries({ shared: "new", added: "new" })
            ));
            """
        )

        assert merged == {"kept": "old", "shared": "new", "added": "new"}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_later_write_does_not_erase_an_earlier_writers_keys() -> None:
    """A write must not discard the keys it never knew about.

    Reprojection and restore both rebuild an Entity from partial knowledge and
    upsert it. While that assigned the attributes bag wholesale, whichever of
    them wrote last erased the other's fields along with anything the original
    write had carried.

    This pins the merge semantics, not concurrency. Embedded URLs are clamped to
    a single connection, so writes here serialize no matter how they are
    dispatched, and the writers are sequential to say so honestly. The semantics
    are what make the concurrent case safe on a pooled server, because the merge
    happens inside the statement and leaves no window between a read and its
    write, but nothing in this file exercises that.
    """
    client = SurrealGraphClient(group_id="org-disjoint-writers", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        def _writer(field: str, value: str | None) -> Entity:
            return Entity(
                id="decision_disjoint",
                entity_type=EntityType.DECISION,
                name="Contended decision",
                organization_id=client.group_id,
                metadata={field: value},
            )

        await manager.create_direct(
            Entity(
                id="decision_disjoint",
                entity_type=EntityType.DECISION,
                name="Contended decision",
                organization_id=client.group_id,
                metadata={"original_key": "written once", "alpha": "before", "beta": "before"},
            )
        )
        await manager.create_direct(_writer("alpha", "from writer a"))
        await manager.create_direct(_writer("beta", "from writer b"))

        entity = await manager.get("decision_disjoint")

        assert entity.metadata["alpha"] == "from writer a"
        assert entity.metadata["beta"] == "from writer b"
        assert entity.metadata["original_key"] == "written once"

        # Preserving absent keys is only safe while removal has a way to be
        # said: a key written as None is cleared and does not come back.
        await manager.create_direct(_writer("original_key", None))
        cleared = await manager.get("decision_disjoint")

        assert "original_key" not in cleared.metadata
        assert cleared.metadata["beta"] == "from writer b"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_removing_retrieval_keys_reaches_the_promoted_columns() -> None:
    """A promoted key must obey the same removal rule as the rest of the bag.

    Exact-match retrieval reads the column, not the metadata, so a removal that
    stops at the bag leaves the retired key still matching queries. Absence
    still means "this write does not speak to the keys", which is what lets a
    reprojection rebuild an entity without stripping the writer's declaration.
    """
    client = SurrealGraphClient(group_id="org-retrieval-key-clear", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        def _note(metadata: dict[str, Any]) -> Entity:
            return Entity(
                id="note_retrieval_keys",
                entity_type=EntityType.NOTE,
                name="Note with an exact-match key",
                organization_id=client.group_id,
                metadata=metadata,
            )

        await manager.create_direct(_note({"retrieval_keys": ["ALPHA-1"]}))

        # Absence does not speak to the keys, so they survive a partial rebuild.
        await manager.create_direct(_note({"unrelated": "value"}))
        assert (await manager.get("note_retrieval_keys")).metadata["retrieval_keys"] == ["ALPHA-1"]

        await manager.create_direct(_note({"retrieval_keys": None}))
        cleared = await manager.get("note_retrieval_keys")

        assert "retrieval_keys" not in cleared.metadata
        rows = normalize_records(
            await client.execute_query(
                """
                SELECT retrieval_keys, retrieval_keys_normalized
                FROM entity
                WHERE group_id = $group_id AND uuid = "note_retrieval_keys"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert not rows[0]["retrieval_keys"]
        assert not rows[0]["retrieval_keys_normalized"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_removing_a_metadata_key_keeps_it_gone_on_every_read_path() -> None:
    """A key an update removes must not come back from a copy of the old state.

    Surreal drops a field written as NONE, so the removal empties the flattened
    slot. While a JSON snapshot of the same bag sat beside it, untouched by the
    merge, every read filled the empty slot back in from the pre-update picture
    and the removal was invisible to callers.
    """
    client = SurrealGraphClient(group_id="org-metadata-removal", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="note_metadata_removal",
                entity_type=EntityType.NOTE,
                name="Note with a withdrawn key",
                organization_id=client.group_id,
                metadata={"kept_key": "still here", "withdrawn_key": "must not come back"},
            )
        )
        await manager.update("note_metadata_removal", {"metadata": {"withdrawn_key": None}})

        fetched = await manager.get("note_metadata_removal")
        (many,) = await manager.get_many(["note_metadata_removal"])
        listed = [
            entity
            for entity in await manager.list_by_type(EntityType.NOTE)
            if entity.id == "note_metadata_removal"
        ]
        all_listed = [
            entity for entity in await manager.list_all() if entity.id == "note_metadata_removal"
        ]

        for entity in (fetched, many, *listed, *all_listed):
            assert entity.metadata.get("kept_key") == "still here"
            assert "withdrawn_key" not in entity.metadata

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT attributes
                FROM entity
                WHERE group_id = $group_id AND uuid = "note_metadata_removal"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        attributes = cast("dict[str, object]", rows[0]["attributes"])
        assert attributes["kept_key"] == "still here"
        assert "withdrawn_key" not in attributes
        assert "metadata" not in attributes
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_write_heals_a_legacy_snapshot_instead_of_reading_around_it() -> None:
    """A pre-flattening row must honor a removal, without losing snapshot-only keys.

    Rows written before the flattened bag existed carry metadata only as the
    JSON snapshot, and the read merges it. That merge is also how a removal gets
    undone, because Surreal drops a field written as NONE and the snapshot then
    answers for the empty slot. The write folds the snapshot down into the
    flattened bag and clears it, so the removal sticks and nothing that lived
    only in the snapshot goes with it.
    """
    client = SurrealGraphClient(group_id="org-legacy-snapshot", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="note_legacy_snapshot",
                entity_type=EntityType.NOTE,
                name="Pre-flattening note",
                organization_id=client.group_id,
                metadata={"doomed_key": "resurrects", "moved_on": "new value"},
            )
        )
        # Forge the pre-flattening shape: a snapshot holding a key that exists
        # nowhere else, plus an older value for a key the flattened bag has.
        await client.execute_query(
            """
            UPDATE entity SET
                attributes.metadata = $snapshot,
                attributes.doomed_key = NONE,
                attributes.snapshot_only = NONE
            WHERE group_id = $group_id AND uuid = "note_legacy_snapshot";
            """,
            group_id=client.group_id,
            snapshot=json.dumps(
                {
                    "doomed_key": "resurrects",
                    "snapshot_only": "lives nowhere else",
                    "moved_on": "stale value",
                }
            ),
        )

        resurrected = await manager.get("note_legacy_snapshot")
        assert resurrected.metadata["doomed_key"] == "resurrects"

        await manager.create_direct(
            Entity(
                id="note_legacy_snapshot",
                entity_type=EntityType.NOTE,
                name="Pre-flattening note",
                organization_id=client.group_id,
                metadata={"doomed_key": None},
            )
        )

        healed = await manager.get("note_legacy_snapshot")

        assert "doomed_key" not in healed.metadata
        assert healed.metadata["snapshot_only"] == "lives nowhere else"
        assert healed.metadata["moved_on"] == "new value"

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT attributes
                FROM entity
                WHERE group_id = $group_id AND uuid = "note_legacy_snapshot"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        attributes = cast("dict[str, object]", rows[0]["attributes"])
        assert "metadata" not in attributes
        assert attributes["snapshot_only"] == "lives nowhere else"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_patch_honors_a_removal_on_a_legacy_snapshot_row() -> None:
    """The patch path removes keys too, so it needs the same fold as the upsert.

    A patch clears a key by writing it as NONE, which Surreal drops, so on a
    pre-flattening row the snapshot answers for the empty slot and the removal
    silently does nothing.
    """
    client = SurrealGraphClient(group_id="org-legacy-patch", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="note_legacy_patch",
                entity_type=EntityType.NOTE,
                name="Pre-flattening note",
                organization_id=client.group_id,
                metadata={"doomed_key": "resurrects"},
            )
        )
        await client.execute_query(
            """
            UPDATE entity SET
                attributes.metadata = $snapshot,
                attributes.doomed_key = NONE,
                attributes.snapshot_only = NONE
            WHERE group_id = $group_id AND uuid = "note_legacy_patch";
            """,
            group_id=client.group_id,
            snapshot=json.dumps(
                {"doomed_key": "resurrects", "snapshot_only": "lives nowhere else"}
            ),
        )

        await manager.update("note_legacy_patch", {"metadata": {"doomed_key": None}})
        healed = await manager.get("note_legacy_patch")

        assert "doomed_key" not in healed.metadata
        assert healed.metadata["snapshot_only"] == "lives nowhere else"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_sentinel_clear_is_recognized_as_a_removal_by_the_snapshot_fold() -> None:
    """A promoted column clears with a sentinel, and that still has to count.

    Surreal reads an absent key and a null one as the same NONE, so a column
    under preserve-on-absence cannot spell its removal with None; it sends a
    sentinel the statement converts instead. A fold that only recognized None
    saw an ordinary string, skipped the row, and the scope came back out of the
    snapshot on the very next read.
    """
    client = SurrealGraphClient(group_id="org-sentinel-clear", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="note_sentinel_clear",
                entity_type=EntityType.NOTE,
                name="Scoped pre-flattening note",
                organization_id=client.group_id,
                metadata={"memory_scope": "private", "principal_id": "owner-1"},
            )
        )
        await client.execute_query(
            """
            UPDATE entity SET
                attributes.metadata = $snapshot,
                attributes.memory_scope = NONE,
                attributes.principal_id = NONE,
                memory_scope = NONE
            WHERE group_id = $group_id AND uuid = "note_sentinel_clear";
            """,
            group_id=client.group_id,
            snapshot=json.dumps({"memory_scope": "private", "principal_id": "owner-1"}),
        )

        await manager.create_direct(
            Entity(
                id="note_sentinel_clear",
                entity_type=EntityType.NOTE,
                name="Scoped pre-flattening note",
                organization_id=client.group_id,
                metadata={"memory_scope": CLEAR_MEMORY_SCOPE},
            )
        )
        cleared = await manager.get("note_sentinel_clear")

        assert cleared.metadata.get("memory_scope") is None
        # Only the cleared key goes; the rest of the snapshot is folded down.
        assert cleared.metadata["principal_id"] == "owner-1"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_writer_landing_mid_heal_is_not_overwritten_by_the_snapshot() -> None:
    """The fold writes stale values, so it must refuse to land on a newer row.

    Read, fold, write is not atomic, and everything the fold writes comes off a
    picture of the row's past. A writer slipping between the read and the write
    had its newer value replaced by that older one. The fence makes the write
    refuse unless the row is still the one that was read, and the retry then
    finds the newer value in the flattened bag and leaves it alone.
    """
    client = SurrealGraphClient(group_id="org-heal-race", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="note_heal_race",
                entity_type=EntityType.NOTE,
                name="Contended pre-flattening note",
                organization_id=client.group_id,
                metadata={"contended": "old snapshot value", "doomed_key": "removed"},
            )
        )
        await client.execute_query(
            """
            UPDATE entity SET
                attributes.metadata = $snapshot,
                attributes.contended = NONE,
                attributes.doomed_key = NONE
            WHERE group_id = $group_id AND uuid = "note_heal_race";
            """,
            group_id=client.group_id,
            snapshot=json.dumps({"contended": "old snapshot value", "doomed_key": "removed"}),
        )

        original_execute = client.execute_query
        landed: list[str] = []

        async def _execute_with_interleaved_writer(query: str, **params: Any) -> Any:
            # Fire once, after the fold has read the row and while it is about
            # to write: exactly the window the fence exists to cover.
            if "seen_revision" in query and not landed:
                landed.append("yes")
                await manager.create_direct(
                    Entity(
                        id="note_heal_race",
                        entity_type=EntityType.NOTE,
                        name="Contended pre-flattening note",
                        organization_id=client.group_id,
                        metadata={"contended": "new concurrent value"},
                    )
                )
            return await original_execute(query, **params)

        client.execute_query = _execute_with_interleaved_writer  # type: ignore[method-assign]
        try:
            await manager.update("note_heal_race", {"metadata": {"doomed_key": None}})
        finally:
            client.execute_query = original_execute  # type: ignore[method-assign]

        healed = await manager.get("note_heal_race")

        assert landed, "the interleaved writer never ran, so the race was not exercised"
        assert healed.metadata["contended"] == "new concurrent value"
        assert "doomed_key" not in healed.metadata
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_usage_stamp_landing_mid_heal_survives_the_snapshot_fold() -> None:
    """A recall stamped mid-fold must not be rolled back to the snapshot's counts.

    The usage stamp leaves revision alone (it is telemetry, not an edit), so
    the revision fence cannot see it land. The fold therefore only fills slots
    that are still empty when its write runs: a pre-flattening row whose
    recall stamps lived only in the JSON snapshot keeps the fresh recall the
    stamp wrote into the bag, and the stale snapshot copy is dropped with the
    snapshot.
    """
    client = SurrealGraphClient(group_id="org-heal-usage-race", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        stale_recall = "2026-01-09T08:00:00+00:00"
        fresh_recall = datetime(2026, 8, 13, 12, 0, tzinfo=UTC).replace(tzinfo=None)

        await manager.create_direct(
            Entity(
                id="note_usage_race",
                entity_type=EntityType.NOTE,
                name="Recalled pre-flattening note",
                organization_id=client.group_id,
                metadata={
                    "last_used_at": stale_recall,
                    "retrieval_count": 1,
                    "doomed_key": "removed",
                },
            )
        )
        # Forge the pre-flattening shape: the recall stamps exist only in the
        # snapshot, so the fold is the thing that puts them in the bag.
        await client.execute_query(
            """
            UPDATE entity SET
                attributes.metadata = $snapshot,
                attributes.last_used_at = NONE,
                attributes.retrieval_count = NONE,
                attributes.doomed_key = NONE
            WHERE group_id = $group_id AND uuid = "note_usage_race";
            """,
            group_id=client.group_id,
            snapshot=json.dumps(
                {
                    "last_used_at": stale_recall,
                    "retrieval_count": 1,
                    "doomed_key": "removed",
                }
            ),
        )

        original_execute = client.execute_query
        landed: list[str] = []

        async def _execute_with_interleaved_stamp(query: str, **params: Any) -> Any:
            # Fire once, after the fold has read the row and while it is about
            # to write: exactly the window the fence exists to cover.
            if "seen_revision" in query and not landed:
                landed.append("yes")
                await _stamp_graph_entity(
                    client,
                    organization_id=client.group_id,
                    stamp=MemoryUsageStamp(
                        item_kind=MemoryUsageItemKind.GRAPH_ENTITY,
                        item_id="note_usage_race",
                        retrieval_count=7,
                        citation_count=1,
                        last_recalled_at=fresh_recall,
                        last_used_at=fresh_recall,
                    ),
                )
            return await original_execute(query, **params)

        client.execute_query = _execute_with_interleaved_stamp  # type: ignore[method-assign]
        try:
            await manager.update("note_usage_race", {"metadata": {"doomed_key": None}})
        finally:
            client.execute_query = original_execute  # type: ignore[method-assign]

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT last_used_at, retrieval_count, attributes
                FROM entity
                WHERE group_id = $group_id AND uuid = "note_usage_race"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        attributes = cast("dict[str, object]", rows[0]["attributes"])

        assert landed, "the interleaved stamp never ran, so the race was not exercised"
        assert rows[0]["retrieval_count"] == 7
        assert coerce_datetime(rows[0]["last_used_at"]) == fresh_recall
        assert attributes["retrieval_count"] == 7
        assert coerce_datetime(attributes["last_used_at"]) == fresh_recall
        assert "doomed_key" not in attributes
        assert "metadata" not in attributes

        healed = await manager.get("note_usage_race")
        assert healed.metadata["retrieval_count"] == 7
        assert coerce_datetime(healed.metadata["last_used_at"]) == fresh_recall
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_entity_upsert_preserves_creator_and_updates_modifier() -> None:
    client = SurrealGraphClient(group_id="org-native-actor-upsert", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="actor_upsert",
                entity_type=EntityType.TASK,
                name="Original actor task",
                organization_id=client.group_id,
                created_by="creator-a",
                modified_by="modifier-a",
            )
        )
        await manager.create_direct(
            Entity(
                id="actor_upsert",
                entity_type=EntityType.TASK,
                name="Rewritten actor task",
                organization_id=client.group_id,
                created_by="creator-b",
                modified_by="modifier-b",
            )
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT name, created_by, modified_by
                FROM entity
                WHERE group_id = $group_id AND uuid = "actor_upsert"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )

        assert rows[0]["name"] == "Rewritten actor task"
        assert rows[0]["created_by"] == "creator-a"
        assert rows[0]["modified_by"] == "modifier-b"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_update_mirrors_description_into_content_for_work_items() -> None:
    client = SurrealGraphClient(group_id="org-content-mirror", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="mirror_task",
                entity_type=EntityType.TASK,
                name="Ship the mirror",
                content="original description",
                description="original description",
                organization_id=client.group_id,
            )
        )

        await manager.update("mirror_task", {"description": "rewritten description"})

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT content, description
                FROM entity
                WHERE group_id = $group_id AND uuid = "mirror_task"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["description"] == "rewritten description"
        assert rows[0]["content"] == "rewritten description"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_update_leaves_content_alone_for_non_work_item_types() -> None:
    client = SurrealGraphClient(group_id="org-content-no-mirror", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="mirror_decision",
                entity_type=EntityType.DECISION,
                name="A decision",
                content="the full authored decision body",
                description="a derived blurb",
                organization_id=client.group_id,
            )
        )

        await manager.update("mirror_decision", {"description": "a newer blurb"})

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT content, description
                FROM entity
                WHERE group_id = $group_id AND uuid = "mirror_decision"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["description"] == "a newer blurb"
        assert rows[0]["content"] == "the full authored decision body"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_update_prefers_explicit_content_over_the_mirror() -> None:
    client = SurrealGraphClient(group_id="org-content-explicit", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="mirror_explicit",
                entity_type=EntityType.TASK,
                name="Explicit wins",
                content="original",
                description="original",
                organization_id=client.group_id,
            )
        )

        await manager.update(
            "mirror_explicit",
            {"description": "new description", "content": "deliberate content"},
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT content, description
                FROM entity
                WHERE group_id = $group_id AND uuid = "mirror_explicit"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["description"] == "new description"
        assert rows[0]["content"] == "deliberate content"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_entity_manager_bulk_generates_embeddings_in_batches() -> None:
    client = _EmbeddingWriteClient()
    provider = _deterministic_provider()
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=provider,
    )

    created_ids = await manager.create_direct_bulk(
        [
            Entity(
                id="entity_embed_one",
                entity_type=EntityType.SESSION,
                name="First session",
                description="Generated in a batch.",
                organization_id=client.group_id,
            ),
            Entity(
                id="entity_embed_two",
                entity_type=EntityType.SESSION,
                name="Second session",
                description="Generated in a batch.",
                organization_id=client.group_id,
            ),
        ],
        generate_embeddings=True,
        embedding_batch_size=2,
    )

    assert created_ids == ["entity_embed_one", "entity_embed_two"]
    write_calls = [
        params
        for query, params in client.calls
        if "INSERT INTO entity $rows ON DUPLICATE KEY UPDATE" in query
    ]
    assert len(write_calls) == 1
    rows = cast("list[dict[str, object]]", write_calls[0]["rows"])
    assert [row["uuid"] for row in rows] == ["entity_embed_one", "entity_embed_two"]
    assert all(len(cast("list[float]", row["name_embedding"])) == 4 for row in rows)


@pytest.mark.asyncio
async def test_native_entity_manager_bulk_writes_without_embedding_on_provider_failure() -> None:
    client = _EmbeddingWriteClient()
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=_FailingEmbeddingProvider(),
    )

    created_ids = await manager.create_direct_bulk(
        [
            Entity(
                id="entity_embed_failure",
                entity_type=EntityType.SESSION,
                name="Bulk session without embedding",
                description="The durable write should still land.",
                organization_id=client.group_id,
            ),
        ],
        generate_embeddings=True,
    )

    assert created_ids == ["entity_embed_failure"]
    write_calls = [
        params
        for query, params in client.calls
        if "INSERT INTO entity $rows ON DUPLICATE KEY UPDATE" in query
    ]
    rows = cast("list[dict[str, object]]", write_calls[0]["rows"])
    assert rows[0]["uuid"] == "entity_embed_failure"
    assert rows[0]["name_embedding"] is None
    attributes = cast(dict[str, object], rows[0]["attributes"])
    # The stamp without a vector is how the embedding sweep finds the row again.
    stamp = cast("dict[str, object]", attributes["embedding_metadata"])
    assert stamp["model"] == "failing-unit-test"


@pytest.mark.asyncio
async def test_native_entity_delete_runs_raw_transaction() -> None:
    client = _TransactionDeleteClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    deleted = await manager.delete("entity_delete")

    assert deleted is True
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "BEGIN TRANSACTION;" in query
    assert "DELETE FROM relates_to" in query
    assert "DELETE FROM mentions" in query
    assert "DELETE FROM entity" in query
    assert "COMMIT TRANSACTION;" in query
    assert params == {"group_id": client.group_id, "uuid": "entity_delete"}


@pytest.mark.asyncio
async def test_native_entity_manager_search_uses_short_query_embedding_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _EmbeddingWriteClient()
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=_SlowEmbeddingProvider(),
    )
    monkeypatch.setattr(
        graph_entity_search_module.settings,
        "graph_search_embedding_timeout_seconds",
        0.01,
    )

    started = time.perf_counter()
    results = await manager.search(query="slow vector query", limit=5)

    assert results == []
    assert (time.perf_counter() - started) < 1


@pytest.mark.asyncio
async def test_native_entity_manager_search_uses_configured_knn_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _EmbeddingWriteClient()
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="native-graph-test",
            tokenizer_estimate_method="unit-test",
        )
    )
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=provider,
    )
    monkeypatch.setattr(graph_entity_search_module.settings, "graph_knn_ef", 88)

    await manager.search(query="configured vector effort", limit=5)

    assert any("name_embedding <|32, 88|> $query_embedding" in query for query, _ in client.calls)


@pytest.mark.asyncio
async def test_native_entity_manager_search_raises_knn_effort_to_the_candidate_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The vector lane overfetches 4x the request, so limit 50 asks for a 200-row
    # pool; an HNSW read returns at most `ef` rows, so the effort has to follow.
    client = _EmbeddingWriteClient()
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="native-graph-test",
            tokenizer_estimate_method="unit-test",
        )
    )
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=provider,
    )
    monkeypatch.setattr(graph_entity_search_module.settings, "graph_knn_ef", 40)

    await manager.search(query="deep vector pool", limit=50)

    assert any("name_embedding <|200, 200|> $query_embedding" in query for query, _ in client.calls)


@pytest.mark.asyncio
async def test_native_entity_manager_search_projections_omit_embeddings() -> None:
    client = _EmbeddingWriteClient()
    manager = EntityManager(cast(SurrealGraphClient, client), group_id=client.group_id)

    await manager.search(query="projection check", limit=1)

    fulltext_query = next(
        query
        for query, params in client.calls
        if params.get("_query_label") == "entity.search.fulltext"
    )
    fallback_query = client.calls[-1][0]
    assert "SELECT *" not in fulltext_query
    assert "SELECT *" not in fallback_query
    assert "id AS record_id" in fulltext_query
    assert "id AS record_id" in fallback_query
    assert "name_embedding" not in fulltext_query
    assert "name_embedding" not in fallback_query


def _search_calls(
    calls: list[tuple[str, dict[str, object]]],
) -> list[tuple[str, dict[str, object]]]:
    """The search's own reads, without the vector lane's cached readiness check."""
    return [
        (query, params)
        for query, params in calls
        if not str(params.get("key", "")).startswith("embedding_states:")
    ]


@pytest.mark.asyncio
async def test_native_entity_manager_search_overlaps_fulltext_and_vector_branches() -> None:
    fulltext_started = asyncio.Event()
    embedding_started = asyncio.Event()
    client = _CoordinatedSearchClient(
        fulltext_started=fulltext_started,
        embedding_started=embedding_started,
    )
    provider = _CoordinatedSearchEmbeddingProvider(
        fulltext_started=fulltext_started,
        embedding_started=embedding_started,
    )
    manager = EntityManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=provider,
    )

    results = await asyncio.wait_for(manager.search(query="parallel search", limit=5), timeout=1)

    assert [entity.id for entity, _score in results] == ["parallel_search"]
    assert fulltext_started.is_set()
    assert embedding_started.is_set()
    assert {params.get("_query_label") for _query, params in _search_calls(client.calls)} == {
        "entity.search.fulltext",
        "entity.search.vector",
        "entity.search.vector.exact",
        "entity.search.vector.type_total",
    }
    vector_query = next(
        query
        for query, params in client.calls
        if params.get("_query_label") == "entity.search.vector"
    )
    assert "SELECT *, (1 - vector::distance::knn()) AS score" not in vector_query
    assert "id AS record_id" in vector_query
    assert "name_embedding," not in vector_query


@pytest.mark.asyncio
async def test_native_entity_manager_rescues_full_explicit_anchor_candidate() -> None:
    client = _ExplicitAnchorSearchClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)
    query = 'On a `Report` record, what is the only entry under "Related Links"?'

    results = await manager.search(query=query, limit=3)

    assert [entity.id for entity, _score in results] == [
        "primary-one",
        "primary-two",
        "exact-anchor",
    ]
    anchor_query, anchor_call = next(
        (statement, params)
        for statement, params in client.calls
        if params.get("_query_label") == "entity.search.fulltext_explicit_anchors"
    )
    assert anchor_call["search_query"] == "report related links"
    assert "AND content @AND@ $search_query" in anchor_query


@pytest.mark.asyncio
async def test_native_entity_manager_skips_anchor_probe_for_single_anchor() -> None:
    client = _ExplicitAnchorSearchClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    results = await manager.search(query='What is under "Related Links"?', limit=3)

    assert [entity.id for entity, _score in results] == [
        "primary-one",
        "primary-two",
        "primary-three",
    ]
    assert all(
        params.get("_query_label") != "entity.search.fulltext_explicit_anchors"
        for _query, params in client.calls
    )


class _PerFieldFulltextClient:
    """Answers each single-field statement with that field's own top-k rows.

    The scores are chosen so every merge property is observable: `shared`
    scores low on name but highest on content, `summary-only` and `name-only`
    tie on score and split on created_at, `tie-a` and `tie-b` tie on both and
    split on uuid, and `content-only` sits inside content's top-k but outside
    the global top-3.
    """

    group_id = "org-native"
    rows_by_field: ClassVar[dict[str, list[tuple[str, float, int]]]] = {
        "name": [("shared", 0.8, 1), ("name-only", 0.9, 2)],
        "summary": [("summary-only", 0.9, 3)],
        "description": [("tie-b", 0.7, 5), ("tie-a", 0.7, 5)],
        "content": [("shared", 0.95, 1), ("content-only", 0.85, 4)],
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if params.get("_query_label") == "entity.search.type_presence":
            return [{"uuid": "shared"}]
        if params.get("_query_label") != "entity.search.fulltext":
            return []
        field = next(
            field
            for field in graph_entity_search_module._FULLTEXT_FIELDS
            if f"{field} @0@" in query
        )
        ranked = sorted(
            self.rows_by_field[field],
            key=lambda row: (row[1], row[2], row[0]),
            reverse=True,
        )
        limit = cast("int", params["limit"])
        return [self._row(uuid, score=score, day=day) for uuid, score, day in ranked[:limit]]

    @classmethod
    def single_statement_ranking(cls, limit: int) -> list[str]:
        # The pre-split statement scored every row with math::max across the
        # four field sums, then ORDER BY score DESC, created_at DESC, uuid DESC
        # LIMIT $limit over the whole match set.
        best: dict[str, tuple[float, int]] = {}
        for rows in cls.rows_by_field.values():
            for uuid, score, day in rows:
                if uuid not in best or score > best[uuid][0]:
                    best[uuid] = (score, day)
        ordered = sorted(best, key=lambda uuid: (*best[uuid], uuid), reverse=True)
        return ordered[:limit]

    def _row(self, uuid: str, *, score: float, day: int) -> dict[str, object]:
        return {
            "record_id": f"entity:{uuid}",
            "uuid": uuid,
            "name": uuid,
            "entity_type": "topic",
            "summary": f"{uuid} surreal replay",
            "content": f"{uuid} surreal replay verification",
            "group_id": self.group_id,
            "attributes": {},
            "created_at": datetime(2026, 8, day, tzinfo=UTC),
            "updated_at": datetime(2026, 8, day, tzinfo=UTC),
            "score": score,
        }


@pytest.mark.asyncio
async def test_native_entity_manager_fulltext_issues_one_bounded_statement_per_field() -> None:
    client = _PerFieldFulltextClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    await manager.search(
        query="surreal replay verification",
        entity_types=[EntityType.TOPIC],
        limit=3,
    )

    fulltext_calls = [
        (query, params)
        for query, params in client.calls
        if params.get("_query_label") == "entity.search.fulltext"
    ]
    fields = graph_entity_search_module._FULLTEXT_FIELDS
    assert len(fulltext_calls) == len(fields) == 4
    for field in fields:
        [(query, params)] = [call for call in fulltext_calls if f"{field} @0@ $ft_term0" in call[0]]
        assert f"{field} @1@ $ft_term1" in query
        assert f"{field} @2@ $ft_term2" in query
        assert all(other == field or f"{other} @" not in query for other in fields)
        assert "math::max" not in query
        assert "WHERE group_id = $group_id" in query
        assert "AND entity_type IN $entity_types" in query
        assert "ORDER BY score DESC, created_at DESC, uuid DESC" in query
        assert "LIMIT $limit;" in query
        assert "id AS record_id" in query
        assert params["group_id"] == "org-native"
        assert params["entity_types"] == ["topic"]
        assert params["limit"] == 3
        assert params["ft_term0"] == "surreal"
        assert params["ft_term1"] == "replay"
        assert params["ft_term2"] == "verification"


@pytest.mark.asyncio
async def test_native_entity_manager_fulltext_merge_matches_single_statement_ranking() -> None:
    client = _PerFieldFulltextClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)
    query = "surreal replay verification"

    for limit in (1, 2, 3, 10):
        results = await manager._fulltext_search(
            query=query,
            search_query=query,
            entity_types=None,
            limit=limit,
        )
        assert [entity.id for entity, _score in results] == client.single_statement_ranking(limit)
        # BM25 only picks the candidates; the returned score is the bounded
        # similarity re-score, exactly as before the split.
        assert [score for _entity, score in results] == [
            bounded_similarity_score(query, entity) for entity, _score in results
        ]

    results = await manager._fulltext_search(
        query=query,
        search_query=query,
        entity_types=None,
        limit=3,
    )
    # `shared` ranks first on its content score even though name ranked it
    # below `name-only`: the merge keeps the max across fields.
    assert [entity.id for entity, _score in results] == ["shared", "summary-only", "name-only"]


@pytest.mark.asyncio
async def test_native_entity_manager_fulltext_ties_break_on_created_at_then_uuid() -> None:
    client = _PerFieldFulltextClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)
    query = "surreal replay verification"

    results = await manager._fulltext_search(
        query=query,
        search_query=query,
        entity_types=None,
        limit=10,
    )

    assert [entity.id for entity, _score in results] == [
        "shared",
        "summary-only",
        "name-only",
        "content-only",
        "tie-b",
        "tie-a",
    ]


@pytest.mark.asyncio
async def test_native_entity_manager_fulltext_truncates_after_merging() -> None:
    client = _PerFieldFulltextClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    results = await manager.search(query="surreal replay verification", limit=3)

    assert len(results) == 3
    assert "content-only" not in {entity.id for entity, _score in results}
    content_call = next(
        params for query, params in client.calls if "content @0@ $ft_term0" in query
    )
    assert content_call["limit"] == 3
    assert all(
        params.get("_query_label") != "entity.search.fulltext_explicit_anchors"
        for _query, params in client.calls
    )


@pytest.mark.asyncio
async def test_native_entity_manager_fulltext_skips_query_without_terms() -> None:
    client = _PerFieldFulltextClient()
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    results = await manager._fulltext_search(
        query="the of and",
        search_query="the of and",
        entity_types=None,
        limit=3,
    )

    assert results == []
    assert client.calls == []


@pytest.mark.asyncio
async def test_native_entity_manager_bulk_writes_entities_in_one_surreal_batch() -> None:
    client = SurrealGraphClient(group_id="org-native-bulk-write", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        created_ids = await manager.create_direct_bulk(
            [
                Entity(
                    id="session_bulk_one",
                    entity_type=EntityType.SESSION,
                    name="Bulk Session One",
                    content="First live bulk record.",
                    organization_id=client.group_id,
                    metadata={"valid_at": "2026/01/01 10:00"},
                ),
                Entity(
                    id="session_bulk_two",
                    entity_type=EntityType.SESSION,
                    name="Bulk Session Two",
                    content="Second live bulk record.",
                    organization_id=client.group_id,
                    metadata={"valid_at": "2026/01/02 10:00"},
                ),
            ]
        )
        updated_ids = await manager.create_direct_bulk(
            [
                Entity(
                    id="session_bulk_two",
                    entity_type=EntityType.SESSION,
                    name="Bulk Session Two Updated",
                    content="Second live bulk record updated.",
                    organization_id=client.group_id,
                    metadata={"valid_at": "2026/01/03 10:00"},
                ),
            ]
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid, name, entity_type, group_id, content, attributes
                FROM entity
                WHERE uuid IN ["session_bulk_one", "session_bulk_two"]
                ORDER BY uuid ASC;
                """
            )
        )
    finally:
        await client.close()

    assert created_ids == ["session_bulk_one", "session_bulk_two"]
    assert updated_ids == ["session_bulk_two"]
    assert [row["uuid"] for row in rows] == ["session_bulk_one", "session_bulk_two"]
    assert all(row["group_id"] == client.group_id for row in rows)
    assert rows[0]["attributes"]["valid_at"] == "2026/01/01 10:00"
    assert rows[1]["name"] == "Bulk Session Two Updated"
    assert rows[1]["content"] == "Second live bulk record updated."
    assert rows[1]["attributes"]["valid_at"] == "2026/01/03 10:00"


@pytest.mark.asyncio
async def test_native_embedding_backfill_cannot_overwrite_or_resurrect_stale_entity() -> None:
    client = SurrealGraphClient(group_id="org-native-fenced-embedding", url="memory://")
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=1024,
            cache_namespace="native-fenced-embedding-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(
            client,
            group_id=client.group_id,
            embedding_provider=provider,
        )
        stale = Entity(
            id="session_fenced",
            entity_type=EntityType.SESSION,
            name="Captured state",
            content="  version one\n",
            organization_id=client.group_id,
        )
        current = stale.model_copy(update={"content": "  version two\n"})
        await manager.create_direct_bulk((stale,))
        await manager.create_direct_bulk((current,))

        stale_ids = await manager.backfill_embeddings_if_current((stale,))
        prepared = await manager.prepare_entities_for_write(
            (await manager.get(current.id),),
            generate_embeddings=True,
        )
        current_ids = await manager.backfill_embeddings_if_current((current,))
        stored = await manager.get(current.id)
        await manager.delete(current.id)
        deleted_ids = await manager.backfill_embeddings_if_current((stale,))
    finally:
        await client.close()

    assert stale_ids == []
    assert prepared[0].embedding
    assert current_ids == [current.id]
    assert stored.content == "  version two\n"
    assert stored.embedding
    assert deleted_ids == []


@pytest.mark.asyncio
async def test_native_embedding_backfill_batches_indexed_updates() -> None:
    client = _EmbeddingWriteClient()
    entities = [
        Entity(
            id=f"session_batched_{index}",
            entity_type=EntityType.SESSION,
            name=f"Batched session {index}",
            content=f"Evidence {index}",
            embedding=[float(index)] * 1024,
            organization_id=client.group_id,
        )
        for index in range(2)
    ]

    updated_ids = await graph_entity_store_module._update_entity_embeddings_if_current(
        cast("Any", client),
        entities,
        group_id=client.group_id,
    )

    assert updated_ids == {entity.id for entity in entities}
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "WHERE group_id = $group_id AND uuid IN $uuids" in query
    assert f"<array<float, {EMBEDDING_DIM}>>" in query
    assert cast("list[str]", params["uuids_0"]) == [entity.id for entity in entities]
    assert len(cast("dict[str, object]", params["rows_by_uuid"])) == len(entities)


@pytest.mark.asyncio
async def test_native_embedding_backfill_bounds_each_write_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = SurrealGraphClient(group_id="org-native-bounded-embedding", url="memory://")
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=1024,
            cache_namespace="native-bounded-embedding-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    entities = tuple(
        Entity(
            id=f"session_bounded_{index}",
            entity_type=EntityType.SESSION,
            name=f"Bounded session {index}",
            content=f"Evidence {index}",
            organization_id=client.group_id,
        )
        for index in range(3)
    )
    update_batch = AsyncMock(
        side_effect=lambda _client, batch, **_kwargs: {entity.id for entity in batch}
    )
    monkeypatch.setattr(
        graph_entities_module,
        "_update_entity_embeddings_if_current",
        update_batch,
    )
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(
            client,
            group_id=client.group_id,
            embedding_provider=provider,
        )
        await manager.create_direct_bulk(entities)

        ready_ids = await manager.backfill_embeddings_if_current(
            entities,
            embedding_batch_size=2,
        )
    finally:
        await client.close()

    assert ready_ids == [entity.id for entity in entities]
    assert update_batch.await_count == 2
    assert [len(call.args[1]) for call in update_batch.await_args_list] == [2, 1]


@pytest.mark.asyncio
async def test_native_embedding_backfill_accepts_hydrated_storage_defaults() -> None:
    client = SurrealGraphClient(group_id="org-native-hydrated-embedding", url="memory://")
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=1024,
            cache_namespace="native-hydrated-embedding-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(
            client,
            group_id=client.group_id,
            embedding_provider=provider,
        )
        embed_texts = AsyncMock(wraps=provider.embed_texts)
        provider.embed_texts = embed_texts  # type: ignore[method-assign]
        raw = Entity(
            id="session_hydrated",
            entity_type=EntityType.SESSION,
            name="  Captured state\n",
            content="  exact evidence bytes\n",
            organization_id=client.group_id,
        )
        await manager.create_direct(raw)
        hydrated = await manager.get(raw.id)

        hydrated_ids = await manager.backfill_embeddings_if_current((hydrated,))
        first_call_count = embed_texts.await_count
        stored = await manager.get(raw.id)
        repeated_ids = await manager.backfill_embeddings_if_current((hydrated,))
    finally:
        await client.close()

    assert hydrated.name == "Captured state"
    assert hydrated.description == "Captured state"
    assert hydrated.content == "  exact evidence bytes\n"
    assert hydrated_ids == [raw.id]
    assert repeated_ids == [raw.id]
    assert stored.embedding
    assert first_call_count == 1
    assert embed_texts.await_count == first_call_count


@pytest.mark.asyncio
async def test_native_embedding_backfill_accepts_metadata_content_fallback() -> None:
    client = SurrealGraphClient(group_id="org-native-meta-content", url="memory://")
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=1024,
            cache_namespace="native-meta-content-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(
            client,
            group_id=client.group_id,
            embedding_provider=provider,
        )
        # Hydration reads content through metadata when the column is empty
        # (_first_content), so the original payload must still count as
        # current: refusing it strands the row unembedded forever, because
        # no later job carries a matching payload.
        raw = Entity(
            id="session_meta_content",
            entity_type=EntityType.SESSION,
            name="Session capture",
            content="",
            organization_id=client.group_id,
            metadata={"content": "stashed body in metadata"},
        )
        await manager.create_direct_bulk((raw,), generate_embeddings=False)

        original_ids = await manager.backfill_embeddings_if_current((raw,))
        hydrated = await manager.get(raw.id)
        hydrated_ids = await manager.backfill_embeddings_if_current((hydrated,))
        stored = await manager.get(raw.id)
    finally:
        await client.close()

    assert original_ids == [raw.id]
    assert hydrated_ids == [raw.id]
    assert stored.embedding


@pytest.mark.asyncio
async def test_a_row_stored_without_a_change_time_is_served() -> None:
    client = SurrealGraphClient(group_id="org-native-no-change-time", url="memory://")
    try:
        await prepare_graph_schema(client)
        await client.execute_query(
            "CREATE entity CONTENT $row RETURN NONE;",
            row={
                "uuid": "topic_undated",
                "group_id": client.group_id,
                "name": "Lantern",
                "entity_type": "topic",
            },
        )
        read = await EntityManager(client, group_id=client.group_id).get("topic_undated")
        served = await available_graph_entity_rows(
            client.group_id, {read.id: read}, graph_client=client
        )
    finally:
        await client.close()

    assert list(served) == ["topic_undated"]


@pytest.mark.asyncio
async def test_writing_a_relationship_again_replaces_it() -> None:
    client = SurrealGraphClient(group_id="org-native-rel-again", url="memory://")
    try:
        await prepare_graph_schema(client)
        await EntityManager(client, group_id=client.group_id).create_direct_bulk(
            [
                Entity(
                    id=entity_id,
                    entity_type=EntityType.TASK,
                    name=entity_id,
                    organization_id=client.group_id,
                )
                for entity_id in ("task_src", "task_tgt")
            ]
        )
        manager = RelationshipManager(client, group_id=client.group_id)
        edge = Relationship(
            id="rel_depends",
            source_id="task_src",
            target_id="task_tgt",
            relationship_type=RelationshipType.DEPENDS_ON,
        )
        await manager.create(edge)
        await manager.create(edge.model_copy(update={"metadata": {"fact": "Source needs target."}}))
        stored = await manager.get("rel_depends")
        outgoing = await manager.get_for_entity("task_src", direction="outgoing")
    finally:
        await client.close()

    assert stored.metadata["fact"] == "Source needs target."
    assert [relationship.id for relationship in outgoing] == ["rel_depends"]


@pytest.mark.asyncio
async def test_native_relationship_bulk_persists_edges_readable_after_write() -> None:
    # Regression guard for the bulk relates_to upsert path: it must execute and
    # persist edges that are then readable (the prior unit test used a fake client
    # that never ran the SurrealQL). Note: the original bug here was a `type::thing`
    # call that the 2.x embedded engine accepts but the 3.x server rejects, so this
    # memory:// test alone does not catch a 3.x-only parse error; the live E2E does.
    client = SurrealGraphClient(group_id="org-native-rel-bulk", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        # Use the graph embedding dimension so fact_embedding matches the
        # relates_to.fact_embedding field; a mismatched dim would fail the write.
        provider = DeterministicEmbeddingProvider(
            EmbeddingMetadata(
                provider="deterministic",
                model="unit-test",
                dimensions=1024,
                cache_namespace="native-graph-test",
                tokenizer_estimate_method="utf8-byte-length",
            )
        )
        relationship_manager = RelationshipManager(
            client, group_id=client.group_id, embedding_provider=provider
        )

        await entity_manager.create_direct_bulk(
            [
                Entity(
                    id="task_src",
                    entity_type=EntityType.TASK,
                    name="Source task",
                    organization_id=client.group_id,
                ),
                Entity(
                    id="task_tgt",
                    entity_type=EntityType.TASK,
                    name="Target task",
                    organization_id=client.group_id,
                ),
            ]
        )

        # Mirror the add() / worker path: create_bulk(generate_embeddings=True),
        # which writes fact_embedding. create_bulk swallows write failures into a
        # (0, N) count, so a constraint violation silently drops every edge.
        created_count, failed_count = await relationship_manager.create_bulk(
            [
                Relationship(
                    id="rel_depends",
                    source_id="task_src",
                    target_id="task_tgt",
                    relationship_type=RelationshipType.DEPENDS_ON,
                )
            ]
        )
        created_ids = ["rel_depends"] if created_count else []

        outgoing = await relationship_manager.get_for_entity("task_src", direction="outgoing")
        incoming = await relationship_manager.get_for_entity("task_tgt", direction="incoming")
        fetched = await relationship_manager.get("rel_depends")
        # get_related_entities is the graph-traversal read the REST entity route
        # uses; it must surface the bulk-written edge (the entity GET `related`).
        related_src = await relationship_manager.get_related_entities("task_src")
        related_tgt = await relationship_manager.get_related_entities("task_tgt")
    finally:
        await client.close()

    assert (created_count, failed_count) == (1, 0)
    assert created_ids == ["rel_depends"]
    assert [rel.id for rel in outgoing] == ["rel_depends"]
    assert [rel.id for rel in incoming] == ["rel_depends"]
    assert fetched.source_id == "task_src"
    assert fetched.target_id == "task_tgt"
    assert fetched.relationship_type == RelationshipType.DEPENDS_ON
    assert {rel.id for _entity, rel in related_src} == {"rel_depends"}
    assert {rel.id for _entity, rel in related_tgt} == {"rel_depends"}


@pytest.mark.asyncio
async def test_graph_delete_transaction_rolls_back_after_mid_transaction_error() -> None:
    client = SurrealGraphClient(group_id="org-native-delete-rollback", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        await entity_manager.create_direct_bulk(
            [
                Entity(
                    id="rollback_src",
                    entity_type=EntityType.TOPIC,
                    name="Rollback Source",
                    organization_id=client.group_id,
                ),
                Entity(
                    id="rollback_tgt",
                    entity_type=EntityType.TOPIC,
                    name="Rollback Target",
                    organization_id=client.group_id,
                ),
            ]
        )
        await relationship_manager.create_direct_bulk(
            [
                Relationship(
                    id="rel_rollback",
                    source_id="rollback_src",
                    target_id="rollback_tgt",
                    relationship_type=RelationshipType.RELATED_TO,
                )
            ]
        )

        before = normalize_records(
            await client.execute_query(
                "SELECT uuid FROM relates_to WHERE uuid = $uuid;",
                uuid="rel_rollback",
            )
        )

        with pytest.raises(SurrealQueryError):
            await _execute_graph_transaction(
                client,
                """
                BEGIN TRANSACTION;
                DELETE FROM relates_to
                WHERE group_id = $group_id AND uuid = $relationship_id
                RETURN BEFORE;
                CREATE entity SET
                    uuid = $source_id,
                    name = 'Duplicate Source',
                    entity_type = 'topic',
                    group_id = $group_id;
                COMMIT TRANSACTION;
                """,
                group_id=client.group_id,
                relationship_id="rel_rollback",
                source_id="rollback_src",
            )

        after = normalize_records(
            await client.execute_query(
                "SELECT uuid FROM relates_to WHERE uuid = $uuid;",
                uuid="rel_rollback",
            )
        )
    finally:
        await client.close()

    assert [row["uuid"] for row in before] == ["rel_rollback"]
    assert [row["uuid"] for row in after] == ["rel_rollback"]


@pytest.mark.asyncio
async def test_native_project_summary_sorts_critical_tasks_by_priority() -> None:
    class _SummaryClient:
        async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
            assert "GROUP BY status" in query
            return [
                {
                    "status_counts": [{"status": "todo", "n": 2}],
                    "high": [
                        {
                            "uuid": "task-high",
                            "name": "High task",
                            "status": "todo",
                            "priority": "high",
                        }
                    ],
                    "critical": [
                        {
                            "uuid": "task-critical",
                            "name": "Critical task",
                            "status": "todo",
                            "priority": "critical",
                        }
                    ],
                }
            ]

    entity_manager = EntityManager(cast(Any, _SummaryClient()), group_id="org-native-graph")
    entity_manager.list_epics_for_project = AsyncMock(return_value=[])  # type: ignore[method-assign]

    summary = await entity_manager.get_project_summary("project_native")

    assert [task["id"] for task in summary["critical_tasks"]] == [
        "task-critical",
        "task-high",
    ]
    assert summary["total_tasks"] == 2


@pytest.mark.asyncio
async def test_native_relationship_manager_generates_fact_embeddings() -> None:
    client = _EmbeddingWriteClient()
    provider = _deterministic_provider()
    manager = RelationshipManager(
        cast(SurrealGraphClient, client),
        group_id=client.group_id,
        embedding_provider=provider,
    )

    created_id = await manager.create(
        Relationship(
            id="rel_embed",
            source_id="source_entity",
            target_id="target_entity",
            relationship_type=RelationshipType.RELATED_TO,
            metadata={
                "fact": "Source relates to target through native embeddings.",
                "fact_embedding": [],
            },
        )
    )

    assert created_id == "rel_embed"
    write_params = client.calls[-1][1]
    assert len(cast(list[float], write_params["fact_embedding"])) == 4
    attributes = cast(dict[str, object], write_params["attributes"])
    assert attributes["embedding_metadata"] == provider.metadata.to_dict()
    assert "fact_embedding" not in attributes


@pytest.mark.asyncio
@pytest.mark.parametrize("retire_relationship", [False, True])
async def test_native_relationship_delete_runs_raw_transaction(retire_relationship: bool) -> None:
    client = _TransactionDeleteClient(retire_relationship=retire_relationship)
    manager = RelationshipManager(
        cast("SurrealGraphClient", client),
        group_id=client.group_id,
    )

    deleted = await manager.delete("rel_delete")

    assert deleted is True
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "BEGIN TRANSACTION;" in query
    assert "FROM relates_to WHERE uuid IN $uuids_0" in query
    assert "FROM mentions WHERE uuid IN $uuids_0" in query
    assert "UPDATE $edge_targets" in query
    assert "SET invalid_at = time::now(), expired_at = time::now()" in query
    assert "operational_derivation_required = true OR operational_source_binding != NONE" in query
    assert "AND invalid_at = NONE AND expired_at = NONE" in query
    assert "DELETE $edge_targets" in query
    assert "operational_derivation_required != true AND operational_source_binding = NONE" in query
    assert "DELETE $mention_targets" in query
    assert "WHERE group_id = $group_id RETURN BEFORE;" in query
    assert "DELETE FROM entity" not in query
    assert "COMMIT TRANSACTION;" in query
    assert params == {"group_id": client.group_id, "uuids_0": ["rel_delete"]}


def test_entity_from_surreal_row_hydrates_legacy_shaped_rows() -> None:
    entity = entity_from_surreal_row(
        {
            "id": "legacy_procedure",
            "name": "Legacy Procedure",
            "labels": ["Entity", "Procedure"],
            "summary": "Legacy summary",
            "attributes": {
                "metadata": {
                    "category": None,
                    "project_id": "project_legacy",
                    "source_ids": ["graphiti:episode_1"],
                },
                "created_by": "legacy-agent",
            },
            "created_at": "2026-05-13T12:00:00+00:00",
        }
    )

    assert isinstance(entity, Procedure)
    assert entity.id == "legacy_procedure"
    assert entity.entity_type == EntityType.PROCEDURE
    assert entity.description == "Legacy summary"
    assert entity.content == "Legacy summary"
    assert entity.category == ""
    assert entity.created_by == "legacy-agent"
    assert entity.metadata["project_id"] == "project_legacy"
    assert entity.metadata["source_ids"] == ["graphiti:episode_1"]


def test_normalize_records_preserves_surreal_record_id_without_leaking_id() -> None:
    records = normalize_records(
        {
            "id": "entity:procedure_native",
            "uuid": "procedure_native",
            "name": "Native Procedure",
        }
    )

    assert records == [
        {
            "record_id": "entity:procedure_native",
            "uuid": "procedure_native",
            "name": "Native Procedure",
        }
    ]


def test_relationship_from_surreal_row_preserves_temporal_provenance() -> None:
    relationship = relationship_from_surreal_row(
        {
            "id": "relates_to:rel_native",
            "uuid": "rel_native",
            "name": "SUPPORTS",
            "fact": "Task supports the plan",
            "group_id": "org-native",
            "source_uuid": "task_native",
            "target_uuid": "plan_native",
            "fact_embedding": [0.25] * EMBEDDING_DIM,
            "project_id": "project_native",
            "source_ids": ["raw_1", "raw_2"],
            "confidence": 0.87,
            "valid_at": "2026-05-13T12:00:00+00:00",
            "invalid_at": "2026-05-14T12:00:00+00:00",
            "expired_at": "2026-05-15T12:00:00+00:00",
            "created_by": "alice",
            "modified_by": "nova",
            "direction": "outgoing",
            "episodes": ["episode_1"],
            "attributes": {
                "metadata": json.dumps({"weight": 0.42, "project_id": "nested_project"}),
            },
            "created_at": "2026-05-13T12:30:00+00:00",
        }
    )

    assert relationship.id == "rel_native"
    assert relationship.relationship_type is RelationshipType.SUPPORTS
    assert relationship.source_id == "task_native"
    assert relationship.target_id == "plan_native"
    assert relationship.weight == 0.42
    assert relationship.metadata["fact"] == "Task supports the plan"
    assert relationship.metadata["fact_embedding"] == [0.25] * EMBEDDING_DIM
    assert relationship.metadata["project_id"] == "nested_project"
    assert relationship.metadata["source_ids"] == ["raw_1", "raw_2"]
    assert relationship.metadata["confidence"] == 0.87
    assert relationship.metadata["valid_at"] == "2026-05-13T12:00:00+00:00"
    assert relationship.metadata["invalid_at"] == "2026-05-14T12:00:00+00:00"
    assert relationship.metadata["expired_at"] == "2026-05-15T12:00:00+00:00"
    assert relationship.metadata["created_by"] == "alice"
    assert relationship.metadata["modified_by"] == "nova"
    assert relationship.metadata["direction"] == "outgoing"
    assert relationship.metadata["episodes"] == ["episode_1"]
    assert relationship.metadata["record_id"] == "relates_to:rel_native"


@pytest.mark.asyncio
async def test_native_entity_lists_order_by_updated_at_before_created_at() -> None:
    client = SurrealGraphClient(group_id="org-native-ordering", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="task_created_newer",
                entity_type=EntityType.TASK,
                name="Created newer",
                organization_id=client.group_id,
                created_at=datetime(2026, 5, 14, tzinfo=UTC),
                metadata={
                    "status": "todo",
                    "updated_at": "2026-05-13T12:00:00+00:00",
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_updated_newer",
                entity_type=EntityType.TASK,
                name="Updated newer",
                organization_id=client.group_id,
                created_at=datetime(2026, 5, 13, tzinfo=UTC),
                metadata={
                    "status": "todo",
                    "updated_at": "2026-05-15T12:00:00+00:00",
                },
            )
        )

        typed = await entity_manager.list_by_type(
            EntityType.TASK,
            include_archived=True,
            limit=2,
        )
        all_entities = await entity_manager.list_all(include_archived=True, limit=2)

        assert [entity.id for entity in typed] == [
            "task_updated_newer",
            "task_created_newer",
        ]
        assert [entity.id for entity in all_entities] == [
            "task_updated_newer",
            "task_created_newer",
        ]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_graph_migration_normalizes_legacy_updated_at_values() -> None:
    client = SurrealGraphClient(group_id="org-native-updated-at-migration", url="memory://")
    try:
        legacy_definitions = NODE_DEFINITIONS.replace(
            "DEFINE FIELD IF NOT EXISTS updated_at ON entity TYPE option<datetime>;",
            "DEFINE FIELD IF NOT EXISTS updated_at ON entity TYPE option<string>;",
        ).replace(
            "DEFINE FIELD IF NOT EXISTS created_by ON entity TYPE option<string>;\n"
            "DEFINE FIELD IF NOT EXISTS modified_by ON entity TYPE option<string>;\n",
            "",
        )
        await client.execute_query(
            render_fulltext_compatible_sql(
                ANALYZER_DEFINITIONS + "\n" + legacy_definitions,
                url="memory://",
            )
        )
        await client.execute_query(
            """
            CREATE entity:legacy_string SET
                uuid = 'legacy_string',
                name = 'Legacy String',
                entity_type = 'task',
                labels = [],
                attributes = {
                    status: 'todo',
                    created_by: 'legacy-user',
                    modified_by: 'legacy-agent',
                },
                group_id = $group_id,
                created_at = d'2026-05-10T12:00:00Z',
                updated_at = '2026-05-15T12:00:00+00:00';
            CREATE entity:malformed_string SET
                uuid = 'malformed_string',
                name = 'Malformed String',
                entity_type = 'task',
                labels = [],
                attributes = {
                    status: 'todo',
                    created_by: 42,
                    modified_by: { agent: 'legacy-agent' },
                },
                group_id = $group_id,
                created_at = d'2026-05-14T12:00:00Z',
                updated_at = 'not-a-date';
            CREATE entity:missing_updated SET
                uuid = 'missing_updated',
                name = 'Missing Updated',
                entity_type = 'task',
                labels = [],
                attributes = { status: 'todo' },
                group_id = $group_id,
                created_at = d'2026-05-13T12:00:00Z',
                updated_at = NONE;
            """,
            group_id=client.group_id,
        )
        await ensure_schema_version_table(client.execute_query, group_id=client.group_id)
        await record_schema_version(
            client.execute_query,
            version=4,
            migrations=(),
            name=GRAPH_SCHEMA_NAME,
        )

        await bootstrap_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        await entity_manager.create_direct(
            Entity(
                id="native_datetime",
                entity_type=EntityType.TASK,
                name="Native Datetime",
                organization_id=client.group_id,
                created_at=datetime(2026, 5, 11, tzinfo=UTC),
                updated_at=datetime(2026, 5, 16, 12, tzinfo=UTC),
                metadata={"status": "todo"},
            )
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid, updated_at, created_by, modified_by
                FROM entity
                WHERE group_id = $group_id;
                """,
                group_id=client.group_id,
            )
        )
        by_uuid = {str(row["uuid"]): row.get("updated_at") for row in rows}
        assert by_uuid["legacy_string"] == datetime(2026, 5, 15, 12, tzinfo=UTC)
        assert by_uuid["malformed_string"] is None
        assert by_uuid["missing_updated"] is None
        legacy_row = next(row for row in rows if row.get("uuid") == "legacy_string")
        malformed_row = next(row for row in rows if row.get("uuid") == "malformed_string")
        assert legacy_row["created_by"] == "legacy-user"
        assert legacy_row["modified_by"] == "legacy-agent"
        assert malformed_row.get("created_by") is None
        assert malformed_row.get("modified_by") is None

        listed = await entity_manager.list_by_type(
            EntityType.TASK,
            include_archived=True,
            limit=4,
        )

        assert [entity.id for entity in listed] == [
            "native_datetime",
            "legacy_string",
            "malformed_string",
            "missing_updated",
        ]
        assert await get_schema_version(client.execute_query) == GRAPH_SCHEMA_CURRENT_VERSION
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_graph_migration_backfills_missing_relation_cursors() -> None:
    client = SurrealGraphClient(group_id="org-relation-cursor-migration", url="memory://")
    try:
        legacy_edges = EDGE_DEFINITIONS.replace(
            "DEFINE FIELD IF NOT EXISTS created_at ON relates_to "
            "TYPE datetime DEFAULT time::now();",
            "DEFINE FIELD IF NOT EXISTS created_at ON relates_to TYPE option<datetime>;",
        )
        await client.execute_query(
            render_fulltext_compatible_sql(
                ANALYZER_DEFINITIONS + "\n" + NODE_DEFINITIONS + "\n" + legacy_edges,
                url="memory://",
            )
        )
        manager = EntityManager(client, group_id=client.group_id)
        for entity_id in ("legacy-survivor", "legacy-retired"):
            await manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=EntityType.DECISION,
                    name=entity_id,
                    organization_id=client.group_id,
                    metadata={},
                )
            )
        relationships = RelationshipManager(client, group_id=client.group_id)
        await relationships.create(
            Relationship(
                id="legacy-supersession",
                source_id="legacy-survivor",
                target_id="legacy-retired",
                relationship_type=RelationshipType.SUPERSEDES,
                organization_id=client.group_id,
                metadata={"fact": "legacy survivor supersedes legacy retired"},
            )
        )
        await client.execute_query(
            """
            UPDATE relates_to SET created_at = NONE
            WHERE uuid = 'legacy-supersession';
            """
        )
        await ensure_schema_version_table(client.execute_query, group_id=client.group_id)
        await record_schema_version(
            client.execute_query,
            version=19,
            migrations=(),
            name=GRAPH_SCHEMA_NAME,
        )

        await bootstrap_schema(client)

        rows = normalize_records(
            await client.execute_query(
                "SELECT uuid, created_at FROM relates_to WHERE uuid = 'legacy-supersession';"
            )
        )
        assert len(rows) == 1
        assert isinstance(rows[0]["created_at"], datetime)
        assert await get_schema_version(client.execute_query) == GRAPH_SCHEMA_CURRENT_VERSION
    finally:
        await client.close()


@pytest.mark.parametrize("schema_version", [9, 13])
@pytest.mark.asyncio
async def test_graph_migration_repairs_partial_required_fields(schema_version: int) -> None:
    client = SurrealGraphClient(
        group_id=f"org-required-field-repair-{schema_version}",
        url="memory://",
    )
    try:
        await bootstrap_schema(client)
        await client.execute_query(
            """
            CREATE entity:legacy_required_fields SET
                uuid = 'legacy_required_fields',
                name = 'Legacy Required Fields',
                entity_type = 'pattern',
                labels = [],
                attributes = {
                    retrieval_count: 7,
                    citation_count: 5,
                    misled_count: 3,
                },
                group_id = $group_id,
                created_at = time::now();
            DEFINE FIELD OVERWRITE revision ON entity TYPE option<int> DEFAULT 1;
            DEFINE FIELD OVERWRITE retrieval_count ON entity TYPE option<int> DEFAULT 0;
            DEFINE FIELD OVERWRITE citation_count ON entity TYPE option<int> DEFAULT 0;
            DEFINE FIELD OVERWRITE misled_count ON entity TYPE option<int> DEFAULT 0;
            UPDATE entity:legacy_required_fields SET
                revision = NONE,
                retrieval_count = NONE,
                citation_count = NONE,
                misled_count = NONE;
            DEFINE FIELD OVERWRITE revision ON entity TYPE int DEFAULT 1 ASSERT $value >= 1;
            DEFINE FIELD OVERWRITE retrieval_count ON entity TYPE int DEFAULT 0;
            DEFINE FIELD OVERWRITE citation_count ON entity TYPE int DEFAULT 0;
            DEFINE FIELD OVERWRITE misled_count ON entity TYPE int DEFAULT 0;
            """,
            group_id=client.group_id,
        )
        await record_schema_version(
            client.execute_query,
            version=schema_version,
            migrations=(),
            name=GRAPH_SCHEMA_NAME,
        )

        await bootstrap_schema(client)

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT revision, retrieval_count, citation_count, misled_count
                FROM entity:legacy_required_fields;
                """
            )
        )
        assert rows == [
            {
                "revision": 1,
                "retrieval_count": 7,
                "citation_count": 5,
                "misled_count": 3,
            }
        ]
        assert await get_schema_version(client.execute_query) == GRAPH_SCHEMA_CURRENT_VERSION
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_graph_bootstrap_backfills_unversioned_legacy_required_fields() -> None:
    client = SurrealGraphClient(group_id="org-unversioned-required-fields", url="memory://")
    try:
        await client.execute_query(
            """
            DEFINE TABLE entity SCHEMALESS;
            CREATE entity:unversioned_required_fields SET
                uuid = 'unversioned_required_fields',
                name = 'Unversioned Required Fields',
                entity_type = 'pattern',
                labels = [],
                attributes = {
                    retrieval_count: 11,
                    citation_count: 7,
                    misled_count: 2,
                },
                group_id = $group_id,
                created_at = time::now();
            """,
            group_id=client.group_id,
        )

        await bootstrap_schema(client)

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT revision, retrieval_count, citation_count, misled_count
                FROM entity:unversioned_required_fields;
                """
            )
        )
        assert rows == [
            {
                "revision": 1,
                "retrieval_count": 11,
                "citation_count": 7,
                "misled_count": 2,
            }
        ]
        assert await get_schema_version(client.execute_query) == GRAPH_SCHEMA_CURRENT_VERSION
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_graph_migration_rejects_invalid_entity_type_values() -> None:
    client = SurrealGraphClient(group_id="org-native-entity-type-migration", url="memory://")
    try:
        await client.execute_query(
            render_fulltext_compatible_sql(
                ANALYZER_DEFINITIONS + "\n" + NODE_DEFINITIONS,
                url="memory://",
            )
        )
        await client.execute_query(
            """
            CREATE entity:bad_type SET
                uuid = 'bad_type',
                name = 'Bad Type',
                entity_type = 'spell',
                labels = [],
                attributes = {},
                group_id = $group_id,
                created_at = time::now();
            """,
            group_id=client.group_id,
        )
        await ensure_schema_version_table(client.execute_query, group_id=client.group_id)
        await record_schema_version(
            client.execute_query,
            version=7,
            migrations=(),
            name=GRAPH_SCHEMA_NAME,
        )

        with pytest.raises(RuntimeError, match=r"entity\.entity_type enum assertion"):
            await bootstrap_schema(client)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_graph_migration_normalizes_memory_quality_metadata() -> None:
    client = SurrealGraphClient(group_id="org-quality-migration", url="memory://")
    try:
        await bootstrap_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)
        await entity_manager.create_direct(
            Entity(
                id="quality_source",
                entity_type=EntityType.EPISODE,
                name="Quality source",
                organization_id=client.group_id,
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="quality_target",
                entity_type=EntityType.TOPIC,
                name="Quality target",
                organization_id=client.group_id,
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="quality_legacy",
                entity_type=EntityType.TOPIC,
                name="Legacy-only quality",
                organization_id=client.group_id,
            )
        )
        await relationship_manager.create(
            Relationship(
                id="quality_relation",
                source_id="quality_source",
                target_id="quality_target",
                relationship_type=RelationshipType.RELATED_TO,
            )
        )
        await relationship_manager.create(
            Relationship(
                id="quality_string_relation",
                source_id="quality_target",
                target_id="quality_source",
                relationship_type=RelationshipType.RELATED_TO,
            )
        )
        await client.execute_query(
            """
            UPDATE entity SET
                attributes.retention_importance = 'bogus',
                attributes.importance = 0.2,
                attributes.promotion_confidence = false,
                attributes.reflection_confidence = 0.7,
                attributes.confidence = 0.1
            WHERE uuid = 'quality_source';
            UPDATE relates_to SET
                attributes.projection_confidence = 0.6,
                attributes.confidence = 0.1
            WHERE uuid = 'quality_relation';
            UPDATE entity SET
                attributes.importance = 'bogus',
                attributes.memory_importance = '0.8',
                attributes.confidence = 'bogus',
                attributes.share_confidence = '0.45'
            WHERE uuid = 'quality_target';
            UPDATE relates_to SET
                attributes.importance = 'bogus',
                attributes.memory_importance = '0.65',
                attributes.confidence = 'bogus',
                attributes.share_confidence = '0.35'
            WHERE uuid = 'quality_string_relation';
            UPDATE entity SET
                attributes.retention_importance = 0.8,
                attributes.promotion_confidence = 0.9
            WHERE uuid = 'quality_legacy';
            """
        )
        await record_schema_version(
            client.execute_query,
            version=10,
            migrations=(),
            name=GRAPH_SCHEMA_NAME,
        )

        await bootstrap_schema(client)

        entity_rows = normalize_records(
            await client.execute_query(
                "SELECT attributes FROM entity WHERE uuid = 'quality_source' LIMIT 1;"
            )
        )
        relation_rows = normalize_records(
            await client.execute_query(
                "SELECT attributes FROM relates_to WHERE uuid = 'quality_relation' LIMIT 1;"
            )
        )
        string_entity_rows = normalize_records(
            await client.execute_query(
                "SELECT attributes FROM entity WHERE uuid = 'quality_target' LIMIT 1;"
            )
        )
        string_relation_rows = normalize_records(
            await client.execute_query(
                "SELECT attributes FROM relates_to WHERE uuid = 'quality_string_relation' LIMIT 1;"
            )
        )
        legacy_rows = normalize_records(
            await client.execute_query(
                "SELECT attributes FROM entity WHERE uuid = 'quality_legacy' LIMIT 1;"
            )
        )
        entity_metadata = entity_rows[0]["attributes"]
        relation_metadata = relation_rows[0]["attributes"]
        string_entity_metadata = string_entity_rows[0]["attributes"]
        string_relation_metadata = string_relation_rows[0]["attributes"]
        legacy_metadata = legacy_rows[0]["attributes"]
        assert entity_metadata["importance"] == 0.2
        assert entity_metadata["confidence"] == 0.1
        assert relation_metadata["confidence"] == 0.1
        assert entity_metadata["retention_importance"] == 0.2
        assert entity_metadata["reflection_confidence"] == 0.1
        assert relation_metadata["projection_confidence"] == 0.1
        assert string_entity_metadata["importance"] == "bogus"
        assert string_entity_metadata["memory_importance"] == "0.8"
        assert string_entity_metadata["confidence"] == "bogus"
        assert string_entity_metadata["share_confidence"] == "0.45"
        assert string_relation_metadata["importance"] == "bogus"
        assert string_relation_metadata["memory_importance"] == "0.65"
        assert string_relation_metadata["confidence"] == "bogus"
        assert string_relation_metadata["share_confidence"] == "0.35"
        assert legacy_metadata["importance"] == 0.8
        assert legacy_metadata["confidence"] == 0.9

        loaded_entity = await entity_manager.get("quality_source")
        loaded_string_entity = await entity_manager.get("quality_target")
        loaded_legacy_entity = await entity_manager.get("quality_legacy")
        loaded_relationships = await relationship_manager.get_for_entity(
            "quality_source",
            direction="outgoing",
        )
        loaded_string_relationships = await relationship_manager.get_for_entity(
            "quality_target",
            direction="outgoing",
        )
        assert loaded_entity is not None
        assert loaded_string_entity is not None
        assert loaded_legacy_entity is not None
        assert loaded_entity.metadata["importance"] == 0.2
        assert loaded_entity.metadata["confidence"] == 0.1
        assert loaded_relationships[0].metadata["confidence"] == 0.1
        assert loaded_string_entity.metadata["importance"] == "bogus"
        assert loaded_string_entity.metadata["confidence"] == "bogus"
        assert loaded_string_relationships[0].metadata["importance"] == "bogus"
        assert loaded_string_relationships[0].metadata["confidence"] == "bogus"
        assert loaded_legacy_entity.metadata["importance"] == 0.8
        assert loaded_legacy_entity.metadata["confidence"] == 0.9
        for legacy_key in (
            "retention_importance",
            "memory_importance",
            "promotion_confidence",
            "reflection_confidence",
            "projection_confidence",
            "share_confidence",
        ):
            assert legacy_key not in loaded_entity.metadata
            assert legacy_key not in loaded_relationships[0].metadata
            assert legacy_key not in loaded_string_entity.metadata
            assert legacy_key not in loaded_string_relationships[0].metadata
            assert legacy_key not in loaded_legacy_entity.metadata
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_entity_lists_can_omit_heavy_content_fields() -> None:
    client = SurrealGraphClient(group_id="org-native-light-list", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="task_heavy",
                entity_type=EntityType.TASK,
                name="Heavy task",
                description="Small preview",
                content="x" * 10000,
                organization_id=client.group_id,
                embedding=[0.2] * EMBEDDING_DIM,
                created_at=datetime(2026, 5, 14, tzinfo=UTC),
            )
        )

        entities = await entity_manager.list_by_type(
            EntityType.TASK,
            include_archived=True,
            include_content=False,
            limit=1,
        )

        assert entities[0].content == "Small preview"
        assert entities[0].embedding is None
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_entity_manager_counts_by_type_without_listing_entities() -> None:
    client = SurrealGraphClient(group_id="org-native-counts", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="pattern_count",
                entity_type=EntityType.PATTERN,
                name="Pattern count",
                organization_id=client.group_id,
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_count",
                entity_type=EntityType.TASK,
                name="Task count",
                organization_id=client.group_id,
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_count_archived",
                entity_type=EntityType.TASK,
                name="Archived task count",
                organization_id=client.group_id,
                metadata={"status": "archived"},
            )
        )

        active_counts = await entity_manager.count_by_type()
        all_counts = await entity_manager.count_by_type(include_archived=True)

        assert active_counts["pattern"] == 1
        assert active_counts["task"] == 1
        assert all_counts["task"] == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_hierarchical_graph_uses_managers() -> None:
    import sibyl_core.services.graph_communities as communities

    client = SurrealGraphClient(group_id="org-native-hierarchy", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="task_hierarchy",
                entity_type=EntityType.TASK,
                name="Hierarchy task",
                description="Task node",
                content="x" * 10000,
                organization_id=client.group_id,
                created_at=datetime(2026, 5, 14, tzinfo=UTC),
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="topic_hierarchy",
                entity_type=EntityType.TOPIC,
                name="Hierarchy topic",
                description="Topic node",
                organization_id=client.group_id,
                created_at=datetime(2026, 5, 14, tzinfo=UTC),
            )
        )
        await relationship_manager.create(
            Relationship(
                id="rel_hierarchy",
                source_id="task_hierarchy",
                target_id="topic_hierarchy",
                relationship_type=RelationshipType.RELATED_TO,
            )
        )

        communities.GRAPH_SNAPSHOT_CACHE.clear()
        communities.HIERARCHICAL_CACHE.clear()
        communities.GRAPH_LOD_CACHE.clear()

        data = await communities.get_hierarchical_graph(
            client,
            client.group_id,
            max_nodes=10,
            max_edges=10,
        )

        assert {node["id"] for node in data.nodes} == {
            "task_hierarchy",
            "topic_hierarchy",
        }
        assert data.displayed_edges == 1
        assert data.total_nodes == 2
        assert data.total_edges == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_graph_filters_recheck_metadata_only_denormalized_fields() -> None:
    client = SurrealGraphClient(group_id="org-native-legacy-filters", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="task_legacy_metadata_only",
                entity_type=EntityType.TASK,
                name="Legacy metadata-only task",
                organization_id=client.group_id,
                metadata={
                    "project_id": "project_legacy",
                    "status": "doing",
                    "priority": "high",
                    "complexity": "simple",
                    "feature": "legacy",
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_legacy_archived_metadata_only",
                entity_type=EntityType.TASK,
                name="Legacy archived metadata-only task",
                organization_id=client.group_id,
                metadata={
                    "project_id": "project_legacy",
                    "status": "archived",
                    "priority": "high",
                    "complexity": "simple",
                    "feature": "legacy",
                },
            )
        )

        for entity_id in (
            "task_legacy_metadata_only",
            "task_legacy_archived_metadata_only",
        ):
            # The shape of a row written before the flattened bag existed: no
            # denormalized columns, no flattened keys, everything in the JSON
            # snapshot. Stamped here rather than left over from create_direct,
            # which no longer writes a snapshot for anything it stores.
            await client.execute_query(
                """
                UPDATE entity SET
                    project_id = NONE,
                    status = NONE,
                    priority = NONE,
                    complexity = NONE,
                    feature = NONE,
                    attributes.project_id = NONE,
                    attributes.status = NONE,
                    attributes.priority = NONE,
                    attributes.complexity = NONE,
                    attributes.feature = NONE,
                    attributes.metadata = $snapshot
                WHERE uuid = $uuid;
                """,
                uuid=entity_id,
                snapshot=json.dumps(
                    {
                        "project_id": "project_legacy",
                        "status": (
                            "archived" if entity_id.endswith("archived_metadata_only") else "doing"
                        ),
                        "priority": "high",
                        "complexity": "simple",
                        "feature": "legacy",
                    }
                ),
            )

        # Listing predicates are exact column matches; rows in this shape are
        # promoted once by the canonicalization migration rather than admitted
        # by an "or missing" branch and rechecked in Python on every read.
        await canonicalize_entity_work_item_columns(client.execute_query)

        filtered = await entity_manager.list_by_type(
            EntityType.TASK,
            project_id="project_legacy",
            status="doing",
            priority="high",
            complexity="simple",
            feature="legacy",
        )
        visible_ids = {
            entity.id for entity in await entity_manager.list_all(include_archived=False)
        }

        assert [entity.id for entity in filtered] == ["task_legacy_metadata_only"]
        assert "task_legacy_archived_metadata_only" not in visible_ids
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_relationship_manager_batches_related_entity_lookup() -> None:
    client = SurrealGraphClient(group_id="org-native-batch-related", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        for entity_id, entity_type in (
            ("task_seed_a", EntityType.TASK),
            ("task_seed_b", EntityType.TASK),
            ("topic_target", EntityType.TOPIC),
            ("pattern_target", EntityType.PATTERN),
        ):
            await entity_manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=entity_type,
                    name=entity_id.replace("_", " ").title(),
                    organization_id=client.group_id,
                    metadata={"status": "todo"},
                )
            )

        created, failed = await relationship_manager.create_bulk(
            [
                Relationship(
                    id="rel_seed_a_topic",
                    source_id="task_seed_a",
                    target_id="topic_target",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
                Relationship(
                    id="rel_pattern_seed_a",
                    source_id="pattern_target",
                    target_id="task_seed_a",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
                Relationship(
                    id="rel_seed_b_topic",
                    source_id="task_seed_b",
                    target_id="topic_target",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
            ]
        )

        assert (created, failed) == (3, 0)

        related = await relationship_manager.get_related_entities_batch(
            ["task_seed_a", "task_seed_b"],
            limit_per_entity=10,
        )

        seed_a = related["task_seed_a"]
        seed_b = related["task_seed_b"]
        assert {entity.id for entity, _ in seed_a} == {"topic_target", "pattern_target"}
        assert {entity.id for entity, _ in seed_b} == {"topic_target"}
        directions_by_id = {
            relationship.id: relationship.metadata["direction"] for _, relationship in seed_a
        }
        assert directions_by_id == {
            "rel_seed_a_topic": "outgoing",
            "rel_pattern_seed_a": "incoming",
        }
    finally:
        await client.close()


class _RelationshipBulkWriteClient:
    group_id = "org-native"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "AS record_id" in query and "FROM entity" in query:
            uuids = cast("list[str]", params["uuids_0"])
            return [
                {"uuid": uuid, "group_id": self.group_id, "record_id": f"entity:{uuid}"}
                for uuid in uuids
            ]
        return []


@pytest.mark.asyncio
async def test_native_relationship_bulk_writes_in_one_surreal_query() -> None:
    client = _RelationshipBulkWriteClient()
    provider = _deterministic_provider()
    manager = RelationshipManager(
        cast("SurrealGraphClient", client),
        group_id=client.group_id,
        embedding_provider=provider,
    )

    relationships = [
        Relationship(
            id=f"rel_bulk_{index}",
            source_id=f"source_{index}",
            target_id=f"target_{index}",
            relationship_type=RelationshipType.RELATED_TO,
        )
        for index in range(5)
    ]

    created_ids = await manager.create_direct_bulk(relationships, generate_embeddings=True)

    assert created_ids == [relationship.id for relationship in relationships]

    write_calls = [
        call for call in client.calls if "INSERT RELATION INTO relates_to $inserts" in call[0]
    ]
    endpoint_lookups = [
        call for call in client.calls if "AS record_id" in call[0] and "FROM entity" in call[0]
    ]
    assert len(write_calls) == 1
    assert len(endpoint_lookups) == 1

    lookup_query, lookup_params = endpoint_lookups[0]
    # Endpoints resolve through client-parameter IN lists too.
    assert "FROM entity WHERE uuid IN $uuids_0" in lookup_query
    assert ".map(" not in lookup_query
    assert set(lookup_params) == {"uuids_0"}

    write_query, write_params = write_calls[0]
    # Stored edges are read through client-parameter IN lists, which SurrealDB
    # 4.0 serves from the uuid index in every statement shape. A lookup inside
    # a closure scanned relates_to once per edge.
    assert "FROM relates_to WHERE uuid IN $edge_uuids_0" in write_query
    assert write_params["edge_uuids_0"] == [relationship.id for relationship in relationships]
    assert "$edges.map" not in write_query
    assert "uuid=$edge.uuid" not in write_query
    # The protected-edge guard reads the rows the lookup already holds.
    assert "$entry.stored.source_bound = true" in write_query
    assert "relationship_ids" not in write_params
    # The endpoint-move cleanup addresses stored rows by record id instead of
    # scanning the table with an IN-list DELETE.
    assert (
        "$entry.stored.in = $entry.edge.src AND $entry.stored.out = $entry.edge.tgt" in write_query
    )
    assert "DELETE FROM relates_to" not in write_query
    rows = cast("list[dict[str, object]]", write_params["rows"])
    assert len(rows) == len(relationships)
    assert all(row["group_id"] == client.group_id for row in rows)
    assert all("in" in row and "out" in row for row in rows)
    assert {str(row["uuid"]) for row in rows} == {relationship.id for relationship in relationships}
    for row in rows:
        assert len(cast("list[float]", row["fact_embedding"])) == 4
        attributes = cast("dict[str, object]", row["attributes"])
        assert attributes["embedding_metadata"] == provider.metadata.to_dict()
        assert "fact_embedding" not in attributes


@pytest.mark.asyncio
async def test_native_relationship_bulk_skips_edges_with_missing_endpoints() -> None:
    client = SurrealGraphClient(group_id="org-native-bulk-rel", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        for entity_id in ("alpha", "beta", "gamma"):
            await entity_manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=EntityType.TOPIC,
                    name=entity_id.title(),
                    organization_id=client.group_id,
                )
            )

        created_ids = await relationship_manager.create_direct_bulk(
            [
                Relationship(
                    id="rel_alpha_beta",
                    source_id="alpha",
                    target_id="beta",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
                Relationship(
                    id="rel_alpha_gamma",
                    source_id="alpha",
                    target_id="gamma",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
                Relationship(
                    id="rel_dangling",
                    source_id="alpha",
                    target_id="missing_entity",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
            ]
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid, source_id, target_id, in.uuid AS in_uuid, out.uuid AS out_uuid
                FROM relates_to
                WHERE group_id = $group_id
                ORDER BY uuid ASC;
                """,
                group_id=client.group_id,
            )
        )
    finally:
        await client.close()

    assert created_ids == ["rel_alpha_beta", "rel_alpha_gamma"]
    assert [row["uuid"] for row in rows] == ["rel_alpha_beta", "rel_alpha_gamma"]
    assert all(row["source_id"] == "alpha" for row in rows)
    assert {row["target_id"] for row in rows} == {"beta", "gamma"}
    assert all(row["in_uuid"] == "alpha" for row in rows)
    assert {row["out_uuid"] for row in rows} == {"beta", "gamma"}


@pytest.mark.asyncio
async def test_native_relationship_bulk_replaces_changed_endpoints() -> None:
    client = SurrealGraphClient(group_id="org-native-bulk-rel-rewire", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        for entity_id in ("alpha", "beta", "gamma"):
            await entity_manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=EntityType.TOPIC,
                    name=entity_id.title(),
                    organization_id=client.group_id,
                )
            )

        await relationship_manager.create_direct_bulk(
            [
                Relationship(
                    id="rel_rewired",
                    source_id="alpha",
                    target_id="beta",
                    relationship_type=RelationshipType.RELATED_TO,
                )
            ]
        )
        await relationship_manager.create_direct_bulk(
            [
                Relationship(
                    id="rel_rewired",
                    source_id="gamma",
                    target_id="beta",
                    relationship_type=RelationshipType.BLOCKS,
                )
            ]
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid, name, source_id, target_id, in.uuid AS in_uuid, out.uuid AS out_uuid
                FROM relates_to
                WHERE uuid = 'rel_rewired';
                """
            )
        )
    finally:
        await client.close()

    assert rows == [
        {
            "uuid": "rel_rewired",
            "name": "BLOCKS",
            "source_id": "gamma",
            "target_id": "beta",
            "in_uuid": "gamma",
            "out_uuid": "beta",
        }
    ]


@pytest.mark.asyncio
async def test_native_relationship_bulk_upserts_past_one_lookup_clump() -> None:
    """A batch past 32 edges reads its stored rows in two clumps and still upserts by uuid."""
    client = SurrealGraphClient(group_id="org-native-bulk-rel-clumps", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)
        entity_ids = ("alpha", "beta", "gamma")
        for entity_id in entity_ids:
            await entity_manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=EntityType.TOPIC,
                    name=entity_id.title(),
                    organization_id=client.group_id,
                )
            )

        def batch(target_shift: int, relationship_type: RelationshipType) -> list[Relationship]:
            return [
                Relationship(
                    id=f"rel_clump_{index:02d}",
                    source_id=entity_ids[index % 3],
                    target_id=entity_ids[(index + target_shift) % 3],
                    relationship_type=relationship_type,
                )
                for index in range(40)
            ]

        first = await relationship_manager.create_direct_bulk(batch(1, RelationshipType.RELATED_TO))
        # The same uuids again: every edge is found, and its endpoint moves.
        second = await relationship_manager.create_direct_bulk(batch(2, RelationshipType.BLOCKS))
        rows = normalize_records(
            await client.execute_query(
                "SELECT uuid, name, target_id, out.uuid AS out_uuid FROM relates_to ORDER BY uuid;"
            )
        )

        await client.execute_query(
            "UPDATE relates_to SET operational_derivation_required = true"
            " WHERE uuid = 'rel_clump_35';"
        )
        with pytest.raises(Exception, match="protected operational relationship"):
            await relationship_manager.create_direct_bulk(batch(1, RelationshipType.RELATED_TO))
        after_refusal = normalize_records(
            await client.execute_query("SELECT uuid, name FROM relates_to ORDER BY uuid;")
        )
    finally:
        await client.close()

    assert first == second == [f"rel_clump_{index:02d}" for index in range(40)]
    assert [row["uuid"] for row in rows] == first
    assert {row["name"] for row in rows} == {"BLOCKS"}
    assert all(row["out_uuid"] == row["target_id"] for row in rows)
    assert [row["target_id"] for row in rows[:3]] == ["gamma", "alpha", "beta"]
    # The refused batch wrote nothing.
    assert [row["name"] for row in after_refusal] == ["BLOCKS"] * 40


@pytest.mark.asyncio
async def test_native_relationship_delete_bulk_removes_edges() -> None:
    client = SurrealGraphClient(group_id="org-native-bulk-rel-delete", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        for entity_id in ("alpha", "beta", "gamma"):
            await entity_manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=EntityType.TOPIC,
                    name=entity_id.title(),
                    organization_id=client.group_id,
                )
            )
        await relationship_manager.create_direct_bulk(
            [
                Relationship(
                    id="rel_alpha_beta",
                    source_id="alpha",
                    target_id="beta",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
                Relationship(
                    id="rel_alpha_gamma",
                    source_id="alpha",
                    target_id="gamma",
                    relationship_type=RelationshipType.RELATED_TO,
                ),
            ]
        )

        deleted = await relationship_manager.delete_bulk(
            ["rel_alpha_beta", "rel_alpha_gamma", "missing_rel"]
        )
        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid
                FROM relates_to
                WHERE group_id = $group_id
                ORDER BY uuid ASC;
                """,
                group_id=client.group_id,
            )
        )
    finally:
        await client.close()

    assert deleted == 2
    assert rows == []


@pytest.mark.asyncio
async def test_graph_migration_backfills_relationship_endpoint_mirrors() -> None:
    client = SurrealGraphClient(group_id="org-native-endpoint-migration", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)
        for entity_id in ("alpha", "beta"):
            await entity_manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=EntityType.TOPIC,
                    name=entity_id.title(),
                    organization_id=client.group_id,
                )
            )
        await relationship_manager.create_direct_bulk(
            [
                Relationship(
                    id="rel_alpha_beta",
                    source_id="alpha",
                    target_id="beta",
                    relationship_type=RelationshipType.RELATED_TO,
                )
            ]
        )
        await client.execute_query(
            """
            UPDATE relates_to SET source_id = 'stale-alpha', target_id = 'stale-beta'
            WHERE uuid = 'rel_alpha_beta';
            """,
        )
        await record_schema_version(
            client.execute_query,
            version=5,
            migrations=(),
            name=GRAPH_SCHEMA_NAME,
        )

        await bootstrap_schema(client)

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid, source_id, target_id
                FROM relates_to
                WHERE uuid = 'rel_alpha_beta';
                """,
            )
        )
        related = await relationship_manager.get_for_entity("alpha", direction="outgoing")

        assert rows == [{"uuid": "rel_alpha_beta", "source_id": "alpha", "target_id": "beta"}]
        assert [relationship.target_id for relationship in related] == ["beta"]
        assert await get_schema_version(client.execute_query) == GRAPH_SCHEMA_CURRENT_VERSION
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_relationship_batch_uses_native_traversal_projection() -> None:
    client = _RelatedBatchClient()
    relationship_manager = RelationshipManager(
        cast("SurrealGraphClient", client),
        group_id=client.group_id,
    )

    related = await relationship_manager.get_related_entities_batch(
        ["seed-a", "seed-b"],
        limit_per_entity=3,
    )

    relates_queries = [
        call for call in client.calls if "FROM relates_to" in call[0] and "AS record_id" in call[0]
    ]
    carriers = [call for call in client.calls if "GROUP BY metadata" in call[0]]
    assert len(carriers) == 2
    assert all("SELECT attributes.metadata AS metadata" in query for query, _ in carriers)
    assert all(params["seed_ids"] == ["seed-a", "seed-b"] for _, params in carriers)
    assert all("LIMIT" not in query and "fact," not in query for query, _ in carriers)
    entity_queries = [call for call in client.calls if "FROM entity" in call[0]]
    assert len(relates_queries) == 2
    assert entity_queries == []
    assert all("= $seed_0" in query for query, _ in relates_queries)
    assert all(
        params["seed_0"] == "seed-a" and params["seed_1"] == "seed-b"
        for _, params in relates_queries
    )
    assert all(params["limit"] == 3 for _, params in relates_queries)
    assert any("out.uuid AS related_uuid" in query for query, _ in relates_queries)
    assert any("in.uuid AS related_uuid" in query for query, _ in relates_queries)

    assert [entity.id for entity, _ in related["seed-a"]] == [
        "target-a",
        "seed-b",
        "source-a",
    ]
    assert [entity.id for entity, _ in related["seed-b"]] == ["seed-a"]
    assert [relationship.id for _, relationship in related["seed-b"]] == ["rel_seed_a_seed_b"]


@pytest.mark.asyncio
async def test_native_relationship_batch_reads_directions_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _RelatedBatchClient()
    relationship_manager = RelationshipManager(
        cast("SurrealGraphClient", client),
        group_id=client.group_id,
    )
    started: set[str] = set()
    both_started = asyncio.Event()

    async def coordinated_direction_rows(*_: object, **kwargs: object) -> list[dict[str, object]]:
        started.add(cast("str", kwargs["endpoint_field"]))
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=0.5)
        return []

    monkeypatch.setattr(
        relationship_manager,
        "_get_native_related_entity_direction_rows",
        coordinated_direction_rows,
    )

    related = await relationship_manager.get_related_entities_batch(["seed-a"])

    assert started == {"source_id", "target_id"}
    assert related == {"seed-a": []}


@pytest.mark.asyncio
async def test_native_relationship_batch_applies_limit_per_seed_with_indexed_queries() -> None:
    client = _CappedRelatedBatchClient()
    relationship_manager = RelationshipManager(
        cast("SurrealGraphClient", client),
        group_id=client.group_id,
    )

    related = await relationship_manager.get_related_entities_batch(
        ["seed-a", "seed-b"],
        limit_per_entity=2,
    )

    relates_queries = [
        call for call in client.calls if "FROM relates_to" in call[0] and "AS record_id" in call[0]
    ]
    carriers = [call for call in client.calls if "GROUP BY metadata" in call[0]]
    assert len(carriers) == 2
    assert all("SELECT attributes.metadata AS metadata" in query for query, _ in carriers)
    assert all(params["seed_ids"] == ["seed-a", "seed-b"] for _, params in carriers)
    assert all("LIMIT" not in query and "fact," not in query for query, _ in carriers)
    entity_queries = [call for call in client.calls if "FROM entity" in call[0]]
    assert len(relates_queries) == 2
    assert entity_queries == []
    assert all("= $seed_0" in query for query, _ in relates_queries)
    assert all(params["limit"] == 2 for _, params in relates_queries)
    assert [entity.id for entity, _ in related["seed-a"]] == ["target-0", "target-1"]
    assert [entity.id for entity, _ in related["seed-b"]] == ["target-b"]


@pytest.mark.asyncio
async def test_graph_writes_entities_and_relationships() -> None:
    client = SurrealGraphClient(group_id="org-native-graph", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        relationship_manager = RelationshipManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="project_native",
                entity_type=EntityType.PROJECT,
                name="Native Project",
                description="Project anchor",
                organization_id="org-native-graph",
                metadata={"project_id": "project_native", "tags": ["native"]},
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="decision_native",
                entity_type=EntityType.DECISION,
                name="Native Decision",
                description="Graphiti-free decision",
                content="Native graph writes should not import Graphiti.",
                organization_id="org-native-graph",
                source_file="raw_123",
                metadata={
                    "project_id": "project_native",
                    "source_ids": ["raw_123"],
                    "status": "doing",
                },
            )
        )
        created, failed = await relationship_manager.create_bulk(
            [
                Relationship(
                    id="rel_decision_project",
                    source_id="decision_native",
                    target_id="project_native",
                    relationship_type=RelationshipType.BELONGS_TO,
                    metadata={
                        "native_write_path": "test",
                        "source_ids": ["raw_123"],
                        "confidence": 0.82,
                        "valid_at": "2026-05-13T12:00:00+00:00",
                        "invalid_at": "2026-05-14T12:00:00+00:00",
                    },
                )
            ]
        )

        assert (created, failed) == (1, 0)
        rows = normalize_records(
            await client.execute_query(
                """
                SELECT uuid, name, entity_type, project_id, attributes
                FROM entity
                WHERE uuid = "decision_native";
                """
            )
        )
        assert rows[0]["project_id"] == "project_native"
        attributes = cast("dict[str, object]", rows[0]["attributes"])
        assert attributes["source_file"] == "raw_123"
        # The flattened bag is the only copy: a JSON snapshot beside it could
        # only ever go stale, since an update reaches the flattened keys and
        # never the string.
        assert attributes["project_id"] == "project_native"
        assert "metadata" not in attributes

        relationships = normalize_records(
            await client.execute_query(
                """
                SELECT uuid,
                       name,
                       in.uuid AS source_uuid,
                       out.uuid AS target_uuid,
                       attributes,
                       valid_at,
                       invalid_at
                FROM relates_to
                WHERE uuid = "rel_decision_project";
                """
            )
        )
        assert len(relationships) == 1
        relationship_row = relationships[0]
        assert relationship_row["uuid"] == "rel_decision_project"
        assert relationship_row["name"] == "BELONGS_TO"
        assert relationship_row["source_uuid"] == "decision_native"
        assert relationship_row["target_uuid"] == "project_native"
        assert relationship_row["attributes"] == {
            "native_write_path": "test",
            "source_ids": ["raw_123"],
            "confidence": 0.82,
            "promotion_confidence": 0.82,
            "reflection_confidence": 0.82,
            "projection_confidence": 0.82,
            "share_confidence": 0.82,
            "valid_at": "2026-05-13T12:00:00+00:00",
            "invalid_at": "2026-05-14T12:00:00+00:00",
        }
        assert relationship_row["valid_at"] == datetime(2026, 5, 13, 12, tzinfo=UTC)
        assert relationship_row["invalid_at"] == datetime(2026, 5, 14, 12, tzinfo=UTC)

        updated = await entity_manager.update(
            "decision_native",
            {"status": "done", "title": "Updated Native Decision"},
        )
        assert updated is not None
        assert updated.name == "Updated Native Decision"
        assert updated.metadata["status"] == "done"
        assert updated.metadata["source_ids"] == ["raw_123"]

        fetched_relationships = await relationship_manager.get_for_entity(
            "decision_native",
            relationship_types=[RelationshipType.BELONGS_TO],
            direction="outgoing",
        )
        assert [rel.target_id for rel in fetched_relationships] == ["project_native"]
        assert fetched_relationships[0].metadata["source_ids"] == ["raw_123"]
        assert fetched_relationships[0].metadata["confidence"] == 0.82
        assert fetched_relationships[0].metadata["direction"] == "outgoing"
        assert fetched_relationships[0].metadata["valid_at"]
        assert fetched_relationships[0].metadata["invalid_at"]
        matched_relationships = await relationship_manager.find_between(
            "decision_native",
            "project_native",
            relationship_type=RelationshipType.BELONGS_TO,
        )
        assert [rel.id for rel in matched_relationships] == ["rel_decision_project"]
        assert matched_relationships[0].metadata["source_ids"] == ["raw_123"]

        deleted = await relationship_manager.delete_between(
            "decision_native",
            "project_native",
            RelationshipType.BELONGS_TO,
        )
        assert deleted == 1

        search_results = await entity_manager.search(
            query="Updated Native Decision",
            entity_types=[EntityType.DECISION],
        )
        assert search_results
        assert all(0.0 <= score <= 1.0 for _, score in search_results)

        await entity_manager.create_direct(
            Entity(
                id="epic_native",
                entity_type=EntityType.EPIC,
                name="Native epic",
                description="Epic with task progress",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "status": "planning",
                    "total_tasks": 0,
                    "completed_tasks": 0,
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="epic_native_two",
                entity_type=EntityType.EPIC,
                name="Native blocked epic",
                description="Epic with non-terminal task progress",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "status": "blocked",
                    "total_tasks": 0,
                    "completed_tasks": 0,
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="epic_native_empty",
                entity_type=EntityType.EPIC,
                name="Native empty epic",
                description="Epic with no tasks",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "status": "completed",
                    "total_tasks": 9,
                    "completed_tasks": 9,
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_one",
                entity_type=EntityType.TASK,
                name="Native filtered task",
                description="Task with every native list filter",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "epic_id": "epic_native",
                    "status": "todo",
                    "priority": "high",
                    "complexity": "complex",
                    "feature": "surreal",
                    "tags": ["native", "graph"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_done",
                entity_type=EntityType.TASK,
                name="Native completed task",
                description="Done task attached to an epic",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "epic_id": "epic_native",
                    "status": "done",
                    "priority": "medium",
                    "complexity": "simple",
                    "feature": "surreal",
                    "tags": ["native"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_doing",
                entity_type=EntityType.TASK,
                name="Native active task",
                description="Doing task attached to an epic",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "epic_id": "epic_native",
                    "status": "doing",
                    "priority": "medium",
                    "complexity": "simple",
                    "feature": "surreal",
                    "tags": ["native"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_review",
                entity_type=EntityType.TASK,
                name="Native review task",
                description="Review task attached to another epic",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "epic_id": "epic_native_two",
                    "status": "review",
                    "priority": "medium",
                    "complexity": "simple",
                    "feature": "surreal",
                    "tags": ["native"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_blocked",
                entity_type=EntityType.TASK,
                name="Native blocked task",
                description="Blocked task attached to another epic",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "epic_id": "epic_native_two",
                    "status": "blocked",
                    "priority": "medium",
                    "complexity": "simple",
                    "feature": "surreal",
                    "tags": ["native"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_archived_epic",
                entity_type=EntityType.TASK,
                name="Native archived epic task",
                description="Archived task attached to another epic",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "epic_id": "epic_native_two",
                    "status": "archived",
                    "priority": "medium",
                    "complexity": "simple",
                    "feature": "surreal",
                    "tags": ["native"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_two",
                entity_type=EntityType.TASK,
                name="Native unepic task",
                description="Task without an epic",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "status": "doing",
                    "priority": "medium",
                    "complexity": "simple",
                    "feature": "surreal",
                    "tags": ["native"],
                },
            )
        )
        await entity_manager.create_direct(
            Entity(
                id="task_native_archived",
                entity_type=EntityType.TASK,
                name="Native archived task",
                description="Archived task hidden by default",
                organization_id="org-native-graph",
                metadata={
                    "project_id": "project_native",
                    "status": "archived",
                    "tags": ["native"],
                },
            )
        )

        fetched_task = await entity_manager.get("task_native_one")
        assert "metadata" not in fetched_task.metadata
        assert fetched_task.metadata["status"] == "todo"
        assert fetched_task.metadata["project_id"] == "project_native"

        filtered = await entity_manager.list_by_type(
            EntityType.TASK,
            project_id="project_native",
            epic_id="epic_native",
            status="todo,done",
            priority="high",
            complexity="complex",
            feature="surreal",
            tags=["graph"],
            include_archived=False,
        )
        assert [entity.id for entity in filtered] == ["task_native_one"]

        no_epic = await entity_manager.list_by_type(
            EntityType.TASK,
            project_id="project_native",
            no_epic=True,
        )
        assert [entity.id for entity in no_epic] == ["task_native_two"]

        archived = await entity_manager.list_by_type(
            EntityType.TASK,
            project_id="project_native",
            include_archived=True,
        )
        assert {entity.id for entity in archived} == {
            "task_native_one",
            "task_native_done",
            "task_native_doing",
            "task_native_review",
            "task_native_blocked",
            "task_native_archived_epic",
            "task_native_two",
            "task_native_archived",
        }

        progress = await entity_manager.get_epic_progress("epic_native")
        assert progress["total_tasks"] == 3
        assert progress["completed_tasks"] == 1
        assert progress["in_progress_tasks"] == 1
        assert progress["completion_pct"] == 33.3

        epics = await entity_manager.list_by_type(
            EntityType.EPIC,
            project_id="project_native",
            enrich_epic_progress=True,
        )
        epics_by_id = {epic.id: epic for epic in epics}
        assert epics_by_id["epic_native"].metadata["total_tasks"] == 3
        assert epics_by_id["epic_native"].metadata["completed_tasks"] == 1
        assert epics_by_id["epic_native"].metadata["in_progress_tasks"] == 1
        assert epics_by_id["epic_native"].metadata["completion_pct"] == 33.3
        assert epics_by_id["epic_native_two"].metadata["total_tasks"] == 3
        assert epics_by_id["epic_native_two"].metadata["completed_tasks"] == 0
        assert epics_by_id["epic_native_two"].metadata["blocked_tasks"] == 1
        assert epics_by_id["epic_native_two"].metadata["in_review_tasks"] == 1
        assert epics_by_id["epic_native_two"].metadata["completion_pct"] == 0.0
        assert epics_by_id["epic_native_empty"].metadata["total_tasks"] == 0
        assert epics_by_id["epic_native_empty"].metadata["completed_tasks"] == 0
        assert epics_by_id["epic_native_empty"].metadata["completion_pct"] == 0

        planning_epics = await entity_manager.list_by_type(
            EntityType.EPIC,
            project_id="project_native",
            status="planning",
            enrich_epic_progress=True,
        )
        assert [epic.id for epic in planning_epics] == ["epic_native"]

        summary = await entity_manager.get_project_summary("project_native", epic_limit=10)
        summary_epics = {epic["id"]: epic for epic in summary["epics"]}
        assert summary_epics["epic_native"]["total_tasks"] == 3
        assert summary_epics["epic_native"]["progress_pct"] == 33.3
        assert summary_epics["epic_native_two"]["total_tasks"] == 3
        assert summary_epics["epic_native_empty"]["total_tasks"] == 0

        visible_ids = {
            entity.id for entity in await entity_manager.list_all(include_archived=False)
        }
        assert "decision_native" in visible_ids
        assert "task_native_archived" not in visible_ids
        assert "task_native_archived_epic" not in visible_ids
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_entity_update_recomputes_summary_after_server_side_merge() -> None:
    client = SurrealGraphClient(group_id="org-native-summary-update", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="summary_native",
                entity_type=EntityType.TOPIC,
                name="Original Summary Name",
                description="",
                organization_id=client.group_id,
            )
        )
        created = await entity_manager.get("summary_native")
        assert created.revision == 1

        renamed = await entity_manager.update(
            "summary_native",
            {"title": "Renamed Summary Name", "modified_by": "nova"},
            expected_revision=1,
        )

        assert renamed is not None
        assert renamed.revision == 2
        assert renamed.name == "Renamed Summary Name"
        assert renamed.description == "Renamed Summary Name"
        assert renamed.modified_by == "nova"

        with pytest.raises(RevisionConflictError) as stale_update:
            await entity_manager.update(
                "summary_native",
                {"description": "Stale overwrite"},
                expected_revision=1,
            )
        assert stale_update.value.details == {
            "identifier": "summary_native",
            "expected_revision": 1,
            "actual_revision": 2,
        }

        long_description = "Detailed summary source " * 30
        described = await entity_manager.update(
            "summary_native",
            {"description": long_description},
            expected_revision=2,
        )

        assert described is not None
        assert described.revision == 3
        assert described.description == long_description.strip()

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT summary
                FROM entity
                WHERE group_id = $group_id AND uuid = "summary_native"
                LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["summary"] == long_description[:500]

        cleared = await entity_manager.update(
            "summary_native",
            {"description": ""},
        )

        assert cleared is not None
        assert cleared.revision == 4
        assert cleared.description == "Renamed Summary Name"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_parent_task_id_round_trips_and_lists_subtasks() -> None:
    client = SurrealGraphClient(group_id="org-native-subtasks", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="parent_task",
                entity_type=EntityType.TASK,
                name="Parent work item",
                description="A task that acts as an epic",
                organization_id="org-native-subtasks",
                metadata={"project_id": "project_native", "status": "doing"},
            )
        )
        for child_id, status in (("child_one", "todo"), ("child_two", "done")):
            await entity_manager.create_direct(
                Entity(
                    id=child_id,
                    entity_type=EntityType.TASK,
                    name=f"Subtask {child_id}",
                    description="Child of parent_task",
                    organization_id="org-native-subtasks",
                    metadata={
                        "project_id": "project_native",
                        "parent_task_id": "parent_task",
                        "epic_id": "epic_legacy",
                        "status": status,
                    },
                )
            )
        await entity_manager.create_direct(
            Entity(
                id="orphan_task",
                entity_type=EntityType.TASK,
                name="Unrelated task",
                description="Has no parent task",
                organization_id="org-native-subtasks",
                metadata={"project_id": "project_native", "status": "todo"},
            )
        )

        # parent_task_id survives the promoted-column round trip.
        fetched_child = await entity_manager.get("child_one")
        assert fetched_child.metadata["parent_task_id"] == "parent_task"
        assert fetched_child.metadata["epic_id"] == "epic_legacy"

        subtasks = await entity_manager.list_subtasks("parent_task")
        assert {entity.id for entity in subtasks} == {"child_one", "child_two"}

        # Status filter still composes; orphan is excluded from child listings.
        todo_children = await entity_manager.list_subtasks("parent_task", status="todo")
        assert [entity.id for entity in todo_children] == ["child_one"]

        # epic_id filtering is unchanged: both children remain reachable by their epic.
        epic_tasks = await entity_manager.list_by_type(
            EntityType.TASK,
            epic_id="epic_legacy",
            include_archived=True,
        )
        assert {entity.id for entity in epic_tasks} == {"child_one", "child_two"}

        # The parent itself (no parent_task_id) is not its own child.
        assert "parent_task" not in {entity.id for entity in subtasks}
        assert "orphan_task" not in {entity.id for entity in subtasks}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_derive_epic_from_task_projects_children() -> None:
    client = SurrealGraphClient(group_id="org-native-derive-epic", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)

        await entity_manager.create_direct(
            Entity(
                id="parent_epic",
                entity_type=EntityType.TASK,
                name="Parent work item",
                description="A task that acts as an epic",
                organization_id="org-native-derive-epic",
                metadata={
                    "title": "Parent work item",
                    "project_id": "project_native",
                    "status": "todo",
                    "priority": "high",
                    "assignees": ["alice"],
                    "tags": ["backend"],
                },
            )
        )
        for child_id, status in (
            ("child_done", "done"),
            ("child_doing", "doing"),
            ("child_todo", "todo"),
        ):
            await entity_manager.create_direct(
                Entity(
                    id=child_id,
                    entity_type=EntityType.TASK,
                    name=f"Subtask {child_id}",
                    description="Child of parent_epic",
                    organization_id="org-native-derive-epic",
                    metadata={
                        "project_id": "project_native",
                        "parent_task_id": "parent_epic",
                        "status": status,
                    },
                )
            )

        epic = await entity_manager.derive_epic_from_task("parent_epic")
        assert epic is not None
        assert epic.id == "parent_epic"
        assert epic.title == "Parent work item"
        assert epic.project_id == "project_native"
        assert epic.priority == TaskPriority.HIGH
        assert epic.assignees == ["alice"]
        assert epic.tags == ["backend"]
        # A DOING child makes the derived container IN_PROGRESS; one of three done.
        assert epic.status == EpicStatus.IN_PROGRESS
        assert epic.total_tasks == 3
        assert epic.completed_tasks == 1

        # A childless task still projects (planning, no progress yet).
        await entity_manager.create_direct(
            Entity(
                id="leaf_task",
                entity_type=EntityType.TASK,
                name="Leaf task",
                organization_id="org-native-derive-epic",
                metadata={"project_id": "project_native", "status": "todo"},
            )
        )
        leaf_epic = await entity_manager.derive_epic_from_task("leaf_task")
        assert leaf_epic is not None
        assert leaf_epic.status == EpicStatus.PLANNING
        assert leaf_epic.total_tasks == 0

        # Missing parent -> None, no raise.
        assert await entity_manager.derive_epic_from_task("does_not_exist") is None
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_oversized_body_is_refused_rather_than_stored() -> None:
    """The 50,000-char cap was declared in three places and enforced in two.

    Anything constructing an Entity directly reached the table without passing
    EntityCreate or the add tool, which is how a 520KB pasted terminal
    transcript came to live in the graph.
    """
    client = SurrealGraphClient(group_id="org-content-cap", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        with pytest.raises(ValueError, match="exceeds the 50,000 character limit"):
            await manager.create_direct(
                Entity(
                    id="oversized",
                    entity_type=EntityType.NOTE,
                    name="A pasted terminal transcript",
                    content="x" * (graph_module.MAX_ENTITY_CONTENT_CHARS + 1),
                    organization_id=client.group_id,
                )
            )

        rows = normalize_records(
            await client.execute_query(
                'SELECT uuid FROM entity WHERE group_id = $group_id AND uuid = "oversized";',
                group_id=client.group_id,
            )
        )
        assert rows == []
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_body_exactly_at_the_cap_is_stored() -> None:
    """Rejecting at the boundary would make the declared limit off by one."""
    client = SurrealGraphClient(group_id="org-content-cap-edge", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="at_the_cap",
                entity_type=EntityType.NOTE,
                name="Exactly at the limit",
                content="x" * graph_module.MAX_ENTITY_CONTENT_CHARS,
                organization_id=client.group_id,
            )
        )

        stored = await manager.get("at_the_cap")
        assert len(stored.content) == graph_module.MAX_ENTITY_CONTENT_CHARS
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_one_oversized_entity_fails_the_whole_bulk_write() -> None:
    """A partially applied batch would be worse than a refused one."""
    client = SurrealGraphClient(group_id="org-content-cap-bulk", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        with pytest.raises(ValueError, match="oversized_member"):
            await manager.create_direct_bulk(
                [
                    Entity(
                        id="fine_member",
                        entity_type=EntityType.NOTE,
                        name="Fine",
                        content="short",
                        organization_id=client.group_id,
                    ),
                    Entity(
                        id="oversized_member",
                        entity_type=EntityType.NOTE,
                        name="Too big",
                        content="x" * (graph_module.MAX_ENTITY_CONTENT_CHARS + 1),
                        organization_id=client.group_id,
                    ),
                ]
            )

        rows = normalize_records(
            await client.execute_query(
                'SELECT uuid FROM entity WHERE group_id = $group_id AND uuid = "fine_member";',
                group_id=client.group_id,
            )
        )
        assert rows == []
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_memory_scope_is_promoted_to_a_column_on_write() -> None:
    """The scope lived only inside attributes, so no query could filter on it.

    A column also turns absence into a fact: an unstamped row is now
    distinguishable from one nobody has looked at, which is what the read-side
    fail-open needs before it can safely close.
    """
    client = SurrealGraphClient(group_id="org-scope-column", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="scoped_row",
                entity_type=EntityType.DECISION,
                name="A private decision",
                content="body",
                organization_id=client.group_id,
                metadata={"memory_scope": "private", "principal_id": "user-1"},
            )
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT memory_scope FROM entity
                WHERE group_id = $group_id AND uuid = "scoped_row" LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["memory_scope"] == "private"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_unstamped_row_leaves_the_scope_column_empty() -> None:
    """Work items are deliberately unstamped; the column must not invent a scope."""
    client = SurrealGraphClient(group_id="org-scope-unstamped", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="unstamped_row",
                entity_type=EntityType.TASK,
                name="A task",
                content="body",
                organization_id=client.group_id,
            )
        )

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT memory_scope FROM entity
                WHERE group_id = $group_id AND uuid = "unstamped_row" LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert not rows[0].get("memory_scope")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_write_that_says_nothing_about_scope_leaves_the_scope_alone() -> None:
    """A full upsert must not unscope a row by omission.

    Every write is a full replace, and most callers rebuild an ``Entity``
    without carrying the scope forward, so overwriting on absence let any
    reprojection or restore silently drop a row into the read path's fail-open
    and undo the scope backfill. Absence now means "this write does not speak
    to scope"; the column and its attributes copy have to stay in step, since
    the read path consults the attributes and queries filter on the column.
    """
    client = SurrealGraphClient(group_id="org-scope-durable", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        def row(metadata: dict[str, object]) -> Entity:
            return Entity(
                id="durable",
                entity_type=EntityType.DECISION,
                name="A private decision",
                content="body",
                organization_id=client.group_id,
                metadata=metadata,
            )

        async def scope() -> dict[str, object]:
            rows = normalize_records(
                await client.execute_query(
                    """
                    SELECT memory_scope, attributes.memory_scope AS attribute
                    FROM entity
                    WHERE group_id = $group_id AND uuid = "durable" LIMIT 1;
                    """,
                    group_id=client.group_id,
                )
            )
            return rows[0]

        await manager.create_direct(row({"memory_scope": "private", "principal_id": "user-1"}))
        await manager.create_direct_bulk([row({})], generate_embeddings=False)
        preserved = await scope()

        await manager.create_direct_bulk(
            [row({"memory_scope": "project", "scope_key": "proj-a"})],
            generate_embeddings=False,
        )
        changed = await scope()

        await manager.create_direct_bulk(
            [row({"memory_scope": CLEAR_MEMORY_SCOPE})], generate_embeddings=False
        )
        cleared = await scope()

        assert preserved == {"memory_scope": "private", "attribute": "private"}
        # An explicit scope still wins, or the column could never change.
        assert changed == {"memory_scope": "project", "attribute": "project"}
        # And a caller that means "no scope" can still say so.
        assert not cleared["memory_scope"]
        assert not cleared["attribute"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_the_scope_column_follows_an_update() -> None:
    """A promotion that only ran at create would drift the moment scope changed."""
    client = SurrealGraphClient(group_id="org-scope-update", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)

        await manager.create_direct(
            Entity(
                id="rescoped_row",
                entity_type=EntityType.DECISION,
                name="Was private",
                content="body",
                organization_id=client.group_id,
                metadata={"memory_scope": "private", "principal_id": "user-1"},
            )
        )
        await manager.update("rescoped_row", {"memory_scope": "project"})

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT memory_scope FROM entity
                WHERE group_id = $group_id AND uuid = "rescoped_row" LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["memory_scope"] == "project"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_the_v17_migration_backfills_scope_from_attributes() -> None:
    """The read-side fail-open cannot close until existing rows carry the column.

    Every row stamped at capture already holds its scope in attributes, so the
    migration promotes those rather than leaving them indistinguishable from
    rows that were never stamped at all.
    """
    client = SurrealGraphClient(group_id="org-scope-backfill", url="memory://")
    try:
        await prepare_graph_schema(client)

        # A row as it looked before the column existed: scope in attributes only.
        await client.execute_query(
            """
            CREATE entity SET
                uuid = "legacy_scoped",
                name = "Legacy private row",
                entity_type = "decision",
                group_id = $group_id,
                attributes = {{ memory_scope: "private" }};
            """,
            group_id=client.group_id,
        )

        # Pin the pre-state, or this test silently goes vacuous if the row ever
        # starts arriving with the column already populated.
        before = normalize_records(
            await client.execute_query(
                """
                SELECT attributes, memory_scope FROM entity
                WHERE group_id = $group_id AND uuid = "legacy_scoped" LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert before[0]["attributes"]["memory_scope"] == "private"
        assert not before[0].get("memory_scope")

        from sibyl_core.backends.surreal.schema import (
            ENTITY_MEMORY_SCOPE_COLUMN_DEFINITIONS,
        )
        from sibyl_core.backends.surreal.schema_helpers import split_statements

        for statement in split_statements(ENTITY_MEMORY_SCOPE_COLUMN_DEFINITIONS):
            await client.execute_query(statement)

        rows = normalize_records(
            await client.execute_query(
                """
                SELECT memory_scope FROM entity
                WHERE group_id = $group_id AND uuid = "legacy_scoped" LIMIT 1;
                """,
                group_id=client.group_id,
            )
        )
        assert rows[0]["memory_scope"] == "private"
    finally:
        await client.close()


class _TypePresenceSearchClient(_PerFieldFulltextClient):
    def __init__(self, presence: object) -> None:
        super().__init__()
        self.presence = presence

    async def execute_query(self, query: str, **params: object) -> object:
        if params.get("_query_label") == "entity.search.type_presence":
            self.calls.append((query, params))
            if isinstance(self.presence, Exception):
                raise self.presence
            return self.presence
        return await super().execute_query(query, **params)


@pytest.mark.asyncio
async def test_native_entity_manager_absent_type_skips_all_search_work() -> None:
    client = _TypePresenceSearchClient([])
    provider = AsyncMock()
    provider.embed = AsyncMock(side_effect=AssertionError("absent type must not embed"))
    manager = EntityManager(
        cast("SurrealGraphClient", client), group_id=client.group_id, embedding_provider=provider
    )

    result = await manager.search(
        query='On a `Report` record, what is under "Related Links"?',
        entity_types=[EntityType.NOTE],
    )

    assert result == []
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "WHERE group_id = $group_id AND entity_type = $entity_type" in query
    assert "LIMIT 1;" in query
    assert params == {
        "group_id": client.group_id,
        "entity_type": "note",
        "_query_label": "entity.search.type_presence",
    }
    assert provider.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "presence",
    [
        [{"uuid": "shared"}],
        None,
        0,
        False,
        "",
        {},
        {"result": []},
        {"status": "ERR", "result": []},
        [{"status": "ERR", "result": []}],
        [None],
        RuntimeError("presence lookup unavailable"),
    ],
)
async def test_native_entity_manager_uncertain_or_present_type_preserves_ranking(
    presence: object,
) -> None:
    client = _TypePresenceSearchClient(presence)
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)
    # A repeated type uses the original pipeline without the single-type probe.
    expected = await manager.search(
        query="surreal replay verification",
        entity_types=[EntityType.TOPIC, EntityType.TOPIC],
        limit=3,
    )
    baseline_calls = [
        (
            query,
            {**params, **({"entity_types": ["topic"]} if "entity_types" in params else {})},
        )
        for query, params in client.calls
    ]
    client.calls.clear()

    actual = await manager.search(
        query="surreal replay verification", entity_types=[EntityType.TOPIC], limit=3
    )

    assert actual == expected
    assert [entity.id for entity, _score in actual] == ["shared", "summary-only", "name-only"]
    assert client.calls[1:] == baseline_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("types", [None, [], [EntityType.NOTE, EntityType.TOPIC]])
async def test_native_entity_manager_untyped_and_mixed_skip_presence_probe(
    types: list[EntityType] | None,
) -> None:
    client = _TypePresenceSearchClient(AssertionError("unexpected presence probe"))
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)

    results = await manager.search(query="surreal replay verification", entity_types=types)

    assert results
    assert all(
        params.get("_query_label") != "entity.search.type_presence" for _, params in client.calls
    )


@pytest.mark.asyncio
async def test_native_entity_manager_absence_does_not_outlive_the_search() -> None:
    client = _TypePresenceSearchClient([])
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)
    assert await manager.search(query="surreal replay", entity_types=[EntityType.TOPIC]) == []
    client.presence = [{"uuid": "shared"}]

    results = await manager.search(query="surreal replay", entity_types=[EntityType.TOPIC])

    assert results
    assert (
        sum(
            params.get("_query_label") == "entity.search.type_presence"
            for _, params in client.calls
        )
        == 2
    )


@pytest.mark.asyncio
async def test_native_entity_manager_empty_query_does_not_probe_type() -> None:
    client = _TypePresenceSearchClient([])
    manager = EntityManager(cast("SurrealGraphClient", client), group_id=client.group_id)
    assert await manager.search(query="  ", entity_types=[EntityType.NOTE]) == []
    assert client.calls == []


@pytest.mark.asyncio
async def test_native_entity_manager_presence_is_group_scoped_and_observed_per_call() -> None:
    client = SurrealGraphClient(group_id="org-presence-race", url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)
        other = EntityManager(client, group_id="other-group")
        await other.create_direct(
            Entity(
                id="other_note",
                entity_type=EntityType.NOTE,
                name="presence race note",
                organization_id="other-group",
            )
        )
        observed_absence = asyncio.Event()
        insert_finished = asyncio.Event()
        original_execute = client.execute_query
        presence_results: list[object] = []

        async def execute_with_insert_barrier(query: str, **params: Any) -> object:
            result = await original_execute(query, **params)
            if params.get("_query_label") == "entity.search.type_presence":
                presence_results.append(result)
                if len(presence_results) == 1:
                    observed_absence.set()
                    await insert_finished.wait()
            return result

        client.execute_query = execute_with_insert_barrier  # type: ignore[method-assign]
        first = asyncio.create_task(
            manager.search(
                query="presence race",
                entity_types=[EntityType.NOTE],
            )
        )
        try:
            await asyncio.wait_for(observed_absence.wait(), timeout=5)
            await manager.create_direct(
                Entity(
                    id="new_note",
                    entity_type=EntityType.NOTE,
                    name="presence race note",
                    organization_id=client.group_id,
                )
            )
            insert_finished.set()
            # The first call observes the earlier indexed absence, not a shared cache.
            assert await first == []
            assert presence_results == [[]]
            results = await manager.search(query="presence race", entity_types=[EntityType.NOTE])
            assert [entity.id for entity, _score in results] == ["new_note"]
            assert len(presence_results) == 2
            assert presence_results[1]
        finally:
            insert_finished.set()
            await first
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_entity_manager_present_type_preserves_vector_fusion() -> None:
    client = _TypePresenceSearchClient([{"uuid": "shared"}])
    original_execute = client.execute_query

    async def with_vector_rows(query: str, **params: object) -> object:
        if params.get("_query_label") in {"entity.search.vector", "entity.search.vector.exact"}:
            client.calls.append((query, params))
            return [
                client._row("vector-only", score=0.99, day=1),
                client._row("shared", score=0.8, day=2),
            ]
        return await original_execute(query, **params)

    client.execute_query = with_vector_rows  # type: ignore[method-assign]
    manager = EntityManager(
        cast("SurrealGraphClient", client),
        group_id=client.group_id,
        embedding_provider=_deterministic_provider(),
    )
    expected = await manager.search(
        query="surreal replay",
        entity_types=[EntityType.TOPIC, EntityType.TOPIC],
        limit=3,
    )
    expected_calls = [
        (
            query,
            {**params, **({"entity_types": ["topic"]} if "entity_types" in params else {})},
        )
        for query, params in _search_calls(client.calls)
    ]
    client.calls.clear()

    actual = await manager.search(query="surreal replay", entity_types=[EntityType.TOPIC], limit=3)

    assert actual == expected
    assert "vector-only" in {entity.id for entity, _score in actual}
    assert _search_calls(client.calls)[1:] == expected_calls


@pytest.mark.asyncio
async def test_native_embedding_backfill_hydrates_thousands_in_one_scoped_rpc() -> None:
    provider = _deterministic_provider()
    metadata = provider.metadata.to_dict()
    rows = [
        {
            "uuid": f"bulk_{index}",
            "name": f"Bulk {index}",
            "entity_type": "session",
            "content": f"Evidence {index}",
            "group_id": "org-bulk-hydration",
            "name_embedding": [1.0] * 4,
            "attributes": {"embedding_metadata": metadata},
        }
        for index in range(2000)
    ]
    entities = [entity_from_surreal_row(row) for row in rows]
    foreign = entities[0].model_copy(update={"id": "foreign"})
    stale = entities[1].model_copy(update={"content": "recaptured evidence"})
    missing = entities[0].model_copy(update={"id": "missing"})
    client = AsyncMock()
    client.execute_query.return_value = [
        *reversed(rows),
        {**rows[0], "uuid": "foreign", "group_id": "other-org"},
        None,
    ]
    manager = EntityManager(client, group_id="org-bulk-hydration", embedding_provider=provider)
    embed = AsyncMock(wraps=provider.embed_texts)
    provider.embed_texts = embed  # type: ignore[method-assign]
    requested = [entities[-1], *entities, foreign, stale, missing, entities[0]]

    ready = await manager.backfill_embeddings_if_current(requested)

    assert ready == [entities[-1].id, *[entity.id for entity in entities], entities[0].id]
    embed.assert_not_awaited()
    client.execute_query.assert_awaited_once()
    query = client.execute_query.call_args.args[0]
    clumps = client.execute_query.call_args.kwargs
    assert "|$" not in query
    assert query.count("WHERE uuid IN $uuids_") == len(clumps)
    assert list(clumps) == [f"uuids_{index}" for index in range(len(clumps))]
    assert all(len(clump) <= 32 for clump in clumps.values())
    assert [uuid for clump in clumps.values() for uuid in clump] == list(
        dict.fromkeys(entity.id for entity in requested)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("description", "content"),
    [(None, None), ("", ""), ("  description\n", "  content\n")],
)
async def test_native_embedding_backfill_preserves_raw_fields_and_provider_fence(
    monkeypatch: pytest.MonkeyPatch, description: str | None, content: str | None
) -> None:
    provider = _deterministic_provider()
    row = {
        "uuid": "raw-backfill",
        "name": "  raw name\n",
        "entity_type": "session",
        "description": description,
        "content": content,
        "summary": "summary fallback",
        "group_id": "org-raw-backfill",
        "name_embedding": [0.25] * 4,
        "attributes": {"embedding_metadata": {"provider": "old-provider"}},
    }
    client = AsyncMock()
    client.execute_query.return_value = [row]
    manager = EntityManager(client, group_id="org-raw-backfill", embedding_provider=provider)
    update = AsyncMock(return_value={"raw-backfill"})
    monkeypatch.setattr(graph_entities_module, "_update_entity_embeddings_if_current", update)
    monkeypatch.setattr(graph_entities_module, "withheld_entity_ids", AsyncMock(return_value=set()))

    assert await manager.backfill_embeddings_if_current([entity_from_surreal_row(row)]) == [
        "raw-backfill"
    ]

    update.assert_awaited_once()
    prepared = update.call_args.args[1][0]
    assert prepared.name == row["name"]
    assert prepared.description == (description or "")
    assert prepared.content == (content or "")
    assert prepared.metadata["embedding_metadata"] == provider.metadata.to_dict()
    assert prepared.embedding != row["name_embedding"]
    assert update.call_args.kwargs == {"group_id": "org-raw-backfill"}


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["recapture", "delete"])
async def test_native_embedding_bulk_hydration_keeps_atomic_currency_fence(mutation: str) -> None:
    client = SurrealGraphClient(group_id=f"org-bulk-fence-{mutation}", url="memory://")
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=1024,
            cache_namespace="bulk-hydration-currency-fence",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    manager = EntityManager(client, group_id=client.group_id, embedding_provider=provider)
    original = Entity(
        id="recaptured-during-embedding",
        entity_type=EntityType.SESSION,
        name="  raw name\n",
        description="  original description\n",
        content="  original evidence\n",
        organization_id=client.group_id,
    )
    embed_texts = provider.embed_texts

    async def mutate_then_embed(
        texts: list[str], *, input_kind: EmbeddingInputKind = "document"
    ) -> list[list[float]]:
        if mutation == "delete":
            await manager.delete(original.id)
        else:
            await manager.create_direct(
                original.model_copy(update={"content": "new capture"}), generate_embedding=False
            )
        return await embed_texts(texts, input_kind=input_kind)

    provider.embed_texts = mutate_then_embed  # type: ignore[method-assign]
    try:
        await prepare_graph_schema(client)
        await manager.create_direct(original, generate_embedding=False)
        hydrated = await manager.get(original.id)
        assert await manager.backfill_embeddings_if_current([hydrated]) == []
        if mutation == "delete":
            with pytest.raises(KeyError):
                await manager.get(original.id)
        else:
            stored = await manager.get(original.id)
            assert stored.content == "new capture"
            assert stored.embedding is None
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_entity_bulk_lookup_empty_input_avoids_rpc() -> None:
    client = AsyncMock()
    manager = EntityManager(client, group_id="org-empty")
    assert await manager.get_many([]) == []
    assert await manager.backfill_embeddings_if_current([]) == []
    client.execute_query.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_shape", ["null", "mirrored", "whitespace"])
async def test_native_embedding_bulk_hydration_preserves_stored_cas_fields(
    stored_shape: str,
) -> None:
    client = SurrealGraphClient(group_id=f"org-bulk-raw-{stored_shape}", url="memory://")
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=1024,
            cache_namespace="bulk-hydration-raw-fields",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    manager = EntityManager(client, group_id=client.group_id, embedding_provider=provider)
    original = Entity(
        id="raw-fields",
        entity_type=EntityType.TASK if stored_shape == "mirrored" else EntityType.PATTERN,
        name="  stored name\n",
        description="  stored description\n",
        content="  stored description\n" if stored_shape == "mirrored" else "  stored content\n",
        organization_id=client.group_id,
    )
    try:
        await prepare_graph_schema(client)
        await manager.create_direct(original, generate_embedding=False)
        if stored_shape == "null":
            await client.execute_query(
                "UPDATE entity SET description = NONE, content = NONE WHERE uuid = $uuid;",
                uuid=original.id,
            )
        before = await manager._get_many_rows([original.id])
        hydrated = await manager.get(original.id)
        ready = await manager.backfill_embeddings_if_current([hydrated])
        after = await manager._get_many_rows([original.id])
        assert len(before) == len(after) == 1
        assert {key: after[0].get(key) for key in ("name", "description", "content")} == {
            key: before[0].get(key) for key in ("name", "description", "content")
        }
        if stored_shape == "null":
            # Existing CAS rejects NULL fields rather than equating them with empty strings.
            assert ready == []
            assert not after[0].get("name_embedding")
        else:
            assert ready == [original.id]
            assert after[0].get("name_embedding")
        if stored_shape == "mirrored":
            assert before[0]["content"] == original.description
    finally:
        await client.close()
