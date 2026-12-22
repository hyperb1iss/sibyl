"""Restoring a memory puts it back into recall, on the row the engine stored."""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.services import content_client, memory_lifecycle
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.surreal_content import (
    RawMemory,
    get_raw_memory,
    raw_memory_recallable,
    remember_raw_memory,
)

ORG = str(uuid4())


@pytest.fixture(autouse=True)
async def content(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SurrealContentClient]:
    client = SurrealContentClient(url="memory://", namespace=f"restore_{uuid4().hex}")
    await bootstrap_content_schema(client)
    monkeypatch.setattr(
        content_client, "get_shared_surreal_content_client", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(
        memory_lifecycle, "get_surreal_graph_runtime", AsyncMock(side_effect=RuntimeError("off"))
    )
    yield client
    await client.close()


async def remember(text: str) -> RawMemory:
    return await remember_raw_memory(
        organization_id=ORG,
        principal_id="me",
        source_id=f"note:{text}",
        raw_content=text,
        metadata={"kept": "as it was"},
        embedding_provider=None,
    )


async def correct(memory: RawMemory, action: str, **values: str) -> str:
    """Apply a correction, and return why it was refused if it was."""
    result = await apply_memory_correction(
        organization_id=ORG, source_id=memory.id, principal_id="me", action=action, **values
    )
    return "" if result.applied else result.preview.reason


@pytest.mark.parametrize(
    ("action", "reference"),
    [
        ("supersede", "replacement_source_id"),
        ("mark_duplicate", "duplicate_of_source_id"),
        ("mark_stale", None),
        ("hide", None),
    ],
)
async def test_a_restored_memory_is_recalled_and_can_replace_another(
    action: str, reference: str | None
) -> None:
    memory, other = await remember("first"), await remember("second")
    assert await correct(memory, action, **({reference: other.id} if reference else {})) == ""
    retired = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert retired is not None
    assert not raw_memory_recallable(retired)

    assert await correct(memory, "restore") == ""

    restored = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert restored is not None
    assert raw_memory_recallable(restored)
    assert restored.metadata["kept"] == "as it was"
    assert [entry["action"] for entry in restored.metadata["correction_history"]] == [
        action,
        "restore",
    ]
    assert await correct(other, "supersede", replacement_source_id=memory.id) == ""
