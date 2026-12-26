"""What an organization's raw captures say about the graph rows made from them."""

from sibyl_core.services import surreal_content


class StoredRowCaptures:
    """Reads the captures, and lists the archived copies once, when one is asked for."""

    def __init__(self, organization_id: str) -> None:
        self._organization_id = organization_id
        self._writers: dict[str, str] | None = None

    async def audience(self, raw_memory_id: str) -> tuple[str, str | None, str | None] | None:
        capture = await surreal_content.get_raw_memory(
            organization_id=self._organization_id, memory_id=raw_memory_id
        )
        if capture is None:
            return None
        return str(capture.memory_scope), capture.scope_key, capture.principal_id

    async def writer(self, entity_id: str) -> str | None:
        if self._writers is None:
            self._writers = await surreal_content.list_archived_copy_writers(self._organization_id)
        return self._writers.get(entity_id)
