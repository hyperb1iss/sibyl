"""Restoring a memory puts it back into recall, on the row the engine stored."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import (
    _CONTENT_REVIEW_STATE_VALUES,
    bootstrap_content_schema,
)
from sibyl_core.memory_pipeline.lifecycle import (
    RECALL_EXCLUDED_LIFECYCLE_FLAGS,
    RECALL_EXCLUDED_LIFECYCLE_STATES,
    RECALL_EXCLUDED_METADATA_KEYS,
    RECALL_EXCLUDED_REVIEW_STATES,
)
from sibyl_core.models.reflection import MemoryLifecycle, with_memory_lifecycle_metadata
from sibyl_core.services import content_client, memory_lifecycle
from sibyl_core.services.memory_correction import (
    apply_memory_correction,
    preview_memory_correction,
)
from sibyl_core.services.surreal_content import (
    RawMemory,
    get_raw_memory,
    raw_memory_recallable,
    remember_raw_memory,
    save_raw_memory,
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
        ("redact", None),
        ("delete", None),
    ],
)
async def test_a_restored_memory_is_recalled_and_can_replace_another(
    action: str, reference: str | None
) -> None:
    memory, other = await remember("first"), await remember("second")
    values = {reference: other.id} if reference else {}
    preview = await preview_memory_correction(
        organization_id=ORG, source_id=memory.id, principal_id="me", action=action, **values
    )
    assert preview.reversible
    assert await correct(memory, action, **values) == ""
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


async def test_a_memory_that_was_never_hidden_is_left_alone_even_without_the_graph() -> None:
    memory = await remember("first")
    assert await correct(memory, "restore") == "nothing_to_restore"
    assert await correct(memory, "revise", revised_content="edited") == ""
    assert await correct(memory, "restore") == "nothing_to_restore"
    stored = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert stored is not None
    assert [entry["action"] for entry in stored.metadata["correction_history"]] == ["revise"]


def out_of_recall(memory: RawMemory, by: str, value: str, other: RawMemory) -> RawMemory:
    """The memory as it is stored once this one mark excludes it from recall."""
    metadata = dict(memory.metadata)
    if by == "review state":
        # The column and its mirror in the metadata, as a review writes them.
        return replace(
            memory,
            review_state=value,
            metadata={**metadata, "review_state": value, f"{value}_at": "now"},
        )
    if by == "metadata key":
        return replace(memory, metadata={**metadata, value: other.id})
    lifecycle = MemoryLifecycle(
        state=value if by == "lifecycle state" else "active",
        source_id=memory.id,
        action="retire",
        reason="",
        flags=[value] if by == "lifecycle flag" else [],
    )
    return replace(memory, metadata=with_memory_lifecycle_metadata(metadata, lifecycle))


@pytest.mark.parametrize("revised", [False, True], ids=["as written", "after a revision"])
@pytest.mark.parametrize(
    ("by", "value"),
    [
        (by, value)
        for by, values in (
            # The database refuses the others in this column.
            (
                "review state",
                RECALL_EXCLUDED_REVIEW_STATES.intersection(_CONTENT_REVIEW_STATE_VALUES),
            ),
            ("lifecycle state", RECALL_EXCLUDED_LIFECYCLE_STATES),
            ("lifecycle flag", RECALL_EXCLUDED_LIFECYCLE_FLAGS),
            ("metadata key", RECALL_EXCLUDED_METADATA_KEYS),
        )
        for value in sorted(values)
    ],
)
async def test_restore_undoes_everything_recall_excludes_a_memory_for(
    by: str, value: str, revised: bool
) -> None:
    memory, other = await remember("first"), await remember("second")
    if revised:
        # A correction leaves an active snapshot, which outlives a later review.
        assert await correct(memory, "revise", revised_content="edited") == ""
    stored = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert stored is not None
    await save_raw_memory(out_of_recall(stored, by, value, other), embedding_provider=None)
    retired = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert retired is not None
    assert not raw_memory_recallable(retired)

    assert await correct(memory, "restore") == ""

    restored = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert restored is not None
    assert raw_memory_recallable(restored)
    # The metadata mirrors the review state, and graph rows are read from it.
    assert restored.metadata.get("review_state", restored.review_state) == restored.review_state
    assert restored.metadata.get(f"{value}_at") is None


@pytest.mark.parametrize(
    ("prior", "restored_as"),
    [
        ("promoted", "promoted"),
        ("deferred", "deferred"),
        ("pending", "pending"),
        ("archived", "pending"),
        ("hidden", "pending"),
        ("stale", "pending"),
        ("wrong", "pending"),
    ],
)
async def test_an_older_rows_prior_state_never_keeps_it_out_of_recall(
    prior: str, restored_as: str
) -> None:
    memory = await remember("first")
    archived = out_of_recall(memory, "review state", "archived", memory)
    archived.metadata["prior_review_state"] = prior
    await save_raw_memory(archived, embedding_provider=None)

    assert await correct(memory, "restore") == ""

    restored = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
    assert restored is not None
    assert restored.review_state == restored_as
    assert raw_memory_recallable(restored)
