"""Documentation ingestion: folders of Markdown, and the pages stored from them.

This module provides:
- Reading a folder of Markdown on the server
- Smart chunking for RAG retrieval
- Embedding generation
- Full ingestion pipeline
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from sibyl.crawler.chunker import (
    Chunk,
    ChunkStrategy,
    DocumentChunker,
    chunk_document,
)
from sibyl.crawler.embedder import (
    EmbeddingService,
    embed_chunks,
    embed_text,
    get_embedding_service,
)
from sibyl.crawler.local import LocalFileCrawler

if TYPE_CHECKING:
    from sibyl.crawler.pipeline import (
        IngestionPipeline,
        IngestionStats,
    )

__all__ = [
    # Pipeline
    "IngestionPipeline",
    "IngestionStats",
    # Folders
    "LocalFileCrawler",
    # Chunker
    "Chunk",
    "ChunkStrategy",
    "DocumentChunker",
    "chunk_document",
    # Embedder
    "EmbeddingService",
    "embed_chunks",
    "embed_text",
    "get_embedding_service",
]

_LAZY_EXPORTS = {
    "IngestionPipeline": ("sibyl.crawler.pipeline", "IngestionPipeline"),
    "IngestionStats": ("sibyl.crawler.pipeline", "IngestionStats"),
}


def __getattr__(name: str) -> Any:
    module_name, attr_name = _LAZY_EXPORTS.get(name, (None, None))
    if not module_name or not attr_name:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value
