"""Client operations for source imports, document imports and documentation sources."""

from typing import Any
from urllib.parse import quote


class ClientSourcesMixin:
    """Client operations for source imports, document imports and documentation sources."""

    async def source_import_status(self, import_id: str) -> dict[str, Any]:
        """Inspect a source import receipt from the memory surface."""
        encoded_import_id = quote(import_id, safe="")
        return await self._request("GET", f"/memory/source-imports/{encoded_import_id}")

    async def start_source_import(
        self,
        *,
        source_uri: str,
        adapter_name: str,
        target_memory_scope: str = "private",
        target_scope_key: str | None = None,
        options: dict[str, Any] | None = None,
        batch_size: int = 100,
        promotion_preview_approved: bool = False,
    ) -> dict[str, Any]:
        """Create a source import run through the ingestion surface."""
        data: dict[str, Any] = {
            "source_uri": source_uri,
            "adapter_name": adapter_name,
            "target_memory_scope": target_memory_scope,
            "target_scope_key": target_scope_key,
            "options": options or {},
            "batch_size": batch_size,
            "promotion_preview_approved": promotion_preview_approved,
        }
        return await self._request("POST", "/ingestion/imports", json=data)

    async def start_document_import(
        self,
        *,
        kind: str,
        source_uri: str | None = None,
        text: str | None = None,
        title: str | None = None,
        collection: str | None = None,
        target_scope_key: str,
        batch_size: int = 100,
        promotion_preview_approved: bool = False,
    ) -> dict[str, Any]:
        """Create a document import run through the ingestion surface."""
        data: dict[str, Any] = {
            "kind": kind,
            "source_uri": source_uri,
            "text": text,
            "title": title,
            "collection": collection,
            "target_scope_key": target_scope_key,
            "batch_size": batch_size,
            "promotion_preview_approved": promotion_preview_approved,
        }
        return await self._request("POST", "/ingestion/documents", json=data)

    async def list_document_collections(self) -> dict[str, Any]:
        """List accessible document import collections."""
        return await self._request("GET", "/ingestion/collections")

    async def list_crawl_sources(
        self,
        status: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """List documentation sources."""
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        return await self._request("GET", "/sources", params=params)

    async def get_crawl_source(self, source_id: str) -> dict[str, Any]:
        """Get a source by ID."""
        return await self._request("GET", f"/sources/{source_id}")

    async def delete_crawl_source(self, source_id: str) -> dict[str, Any]:
        """Delete a source."""
        return await self._request("DELETE", f"/sources/{source_id}")

    async def start_crawl(
        self,
        source_id: str,
        generate_embeddings: bool = True,
    ) -> dict[str, Any]:
        """Read the folder of a source again."""
        return await self._request(
            "POST",
            f"/sources/{source_id}/ingest",
            json={"generate_embeddings": generate_embeddings},
        )

    async def get_crawl_status(self, source_id: str) -> dict[str, Any]:
        """Get what a source has, and the job that reads it."""
        return await self._request("GET", f"/sources/{source_id}/status")

    async def list_crawl_documents(
        self,
        source_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List the documents of sources."""
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if source_id:
            return await self._request("GET", f"/sources/{source_id}/documents", params=params)
        return await self._request("GET", "/sources/documents", params=params)

    async def get_crawl_document(self, document_id: str) -> dict[str, Any]:
        """Get a document of a source by ID."""
        return await self._request("GET", f"/sources/documents/{document_id}")
