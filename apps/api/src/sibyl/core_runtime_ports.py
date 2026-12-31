"""Install apps/api runtime implementations for sibyl-core ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sibyl_core.runtime_ports import (
    install_content_port,
    install_queue_port,
)


class ApiQueuePort:
    async def enqueue_create_entity(
        self,
        *,
        entity_id: str,
        entity_data: Mapping[str, Any],
        entity_type: str,
        group_id: str,
        relationships: Sequence[Mapping[str, Any]] | None,
        auto_link_params: Mapping[str, Any],
        generate_embeddings: bool = True,
    ) -> str:
        from sibyl.jobs.queue import enqueue_create_entity

        return await enqueue_create_entity(
            entity_id=entity_id,
            entity_data=dict(entity_data),
            entity_type=entity_type,
            group_id=group_id,
            relationships=[dict(relationship) for relationship in relationships or ()] or None,
            auto_link_params=dict(auto_link_params),
            generate_embeddings=generate_embeddings,
        )

    async def enqueue_entity_embedding_backfill(
        self,
        *,
        entities_data: Sequence[Mapping[str, Any]],
        group_id: str,
        relationships: Sequence[Mapping[str, Any]] | None,
        completion_manifest: Mapping[str, Any] | None = None,
    ) -> str:
        from sibyl.jobs.queue import enqueue_entity_embedding_backfill

        return await enqueue_entity_embedding_backfill(
            [dict(entity_data) for entity_data in entities_data],
            group_id,
            relationships=[dict(relationship) for relationship in relationships or ()] or None,
            completion_manifest=dict(completion_manifest) if completion_manifest else None,
        )

    async def enqueue_memory_projection(
        self, *, sources_data: Sequence[Mapping[str, Any]], group_id: str
    ) -> str:
        from sibyl.jobs.queue import enqueue_memory_projection

        return await enqueue_memory_projection([dict(source) for source in sources_data], group_id)

    async def enqueue_memory_extraction(
        self, *, sources_data: Sequence[Mapping[str, Any]], group_id: str
    ) -> None:
        from sibyl.jobs.memory_extraction import enqueue_memory_extraction_batches

        await enqueue_memory_extraction_batches([dict(source) for source in sources_data], group_id)


class ApiContentPort:
    async def get_shared_client(self) -> Any:
        from sibyl.persistence.surreal.content import get_shared_surreal_content_client

        return await get_shared_surreal_content_client()


def install_core_runtime_ports() -> None:
    from sibyl.api.pubsub import announce_graph_update
    from sibyl.jobs.lifecycle_repair import resolve_source_authority
    from sibyl_core.backends.surreal.sdk import adapt_sdk
    from sibyl_core.runtime_ports import (
        install_graph_update_announcer,
        install_source_authority_resolver,
    )

    adapt_sdk()
    install_source_authority_resolver(resolve_source_authority)
    install_graph_update_announcer(announce_graph_update)
    install_queue_port(ApiQueuePort())
    install_content_port(ApiContentPort())


__all__ = ["install_core_runtime_ports"]
