"""Runtime ports installed by host applications around sibyl-core."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from sibyl_core.services.memory_source_validation import SourceAuthorityResolver


class RuntimePortUnavailable(RuntimeError):
    """Raised when a host-only runtime operation has no installed port."""


class QueuePort(Protocol):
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
    ) -> str: ...

    async def enqueue_entity_embedding_backfill(
        self,
        *,
        entities_data: Sequence[Mapping[str, Any]],
        group_id: str,
        relationships: Sequence[Mapping[str, Any]] | None,
        completion_manifest: Mapping[str, Any] | None = None,
    ) -> str: ...

    async def enqueue_memory_projection(
        self, *, sources_data: Sequence[Mapping[str, Any]], group_id: str
    ) -> str: ...

    async def enqueue_memory_extraction(
        self, *, sources_data: Sequence[Mapping[str, Any]], group_id: str
    ) -> None:
        """Have a model look for names in these entries, where that is switched on."""
        ...


class ContentPort(Protocol):
    async def get_shared_client(self) -> Any: ...


type GraphUpdateAnnouncer = Callable[[str], Awaitable[None]]

_source_authority_resolver: SourceAuthorityResolver | None = None
_queue_port: QueuePort | None = None
_graph_update_announcer: GraphUpdateAnnouncer | None = None
_content_port: ContentPort | None = None


def install_source_authority_resolver(resolver: SourceAuthorityResolver) -> None:
    global _source_authority_resolver
    _source_authority_resolver = resolver


def get_source_authority_resolver() -> SourceAuthorityResolver:
    if _source_authority_resolver is None:
        raise RuntimePortUnavailable("Source authority resolver is not installed")
    return _source_authority_resolver


def install_queue_port(port: QueuePort) -> None:
    global _queue_port
    _queue_port = port


def install_graph_update_announcer(announcer: GraphUpdateAnnouncer | None) -> None:
    """Route graph-changed announcements to the host's event bus."""
    global _graph_update_announcer
    _graph_update_announcer = announcer


def get_graph_update_announcer() -> GraphUpdateAnnouncer | None:
    """The installed announcer, or None when this process has no bus to announce on."""
    return _graph_update_announcer


def install_content_port(port: ContentPort) -> None:
    global _content_port
    _content_port = port


def reset_runtime_ports() -> None:
    global _content_port, _queue_port, _source_authority_resolver
    global _graph_update_announcer
    _graph_update_announcer = None
    _source_authority_resolver = None
    _queue_port = None
    _content_port = None


def get_queue_port() -> QueuePort:
    if _queue_port is None:
        raise RuntimePortUnavailable("queue runtime port is not installed")
    return _queue_port


def get_content_port() -> ContentPort:
    if _content_port is None:
        raise RuntimePortUnavailable("content runtime port is not installed")
    return _content_port


__all__ = [
    "ContentPort",
    "QueuePort",
    "RuntimePortUnavailable",
    "get_content_port",
    "get_queue_port",
    "install_content_port",
    "install_queue_port",
    "reset_runtime_ports",
]
