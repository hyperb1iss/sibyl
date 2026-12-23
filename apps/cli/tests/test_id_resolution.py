"""Tests for CLI ID prefix resolution helpers."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from sibyl_cli.client import SibylClientError
from sibyl_cli.id_resolution import resolve_id_prefix, resolve_raw_memory_id_prefix


@pytest.mark.asyncio
async def test_resolve_id_prefix_returns_unambiguous_match() -> None:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "task_123456789abc"}]})

    resolved = await resolve_id_prefix(client, "123456", entity_type="task")

    assert resolved == "task_123456789abc"
    client.resolve_id_prefix.assert_awaited_once_with("123456", entity_type="task")


@pytest.mark.asyncio
async def test_resolve_id_prefix_reports_ambiguous_matches() -> None:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock(
        return_value={
            "matches": [
                {"id": "task_123456789abc"},
                {"id": "task_123456789def"},
            ]
        }
    )

    with pytest.raises(SibylClientError) as exc_info:
        await resolve_id_prefix(client, "123456", entity_type="task")

    assert "Ambiguous prefix" in str(exc_info.value)
    assert "task_123456789abc" in str(exc_info.value)
    assert "task_123456789def" in str(exc_info.value)


@pytest.mark.asyncio
async def test_resolve_id_prefix_skips_full_prefixed_ids() -> None:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock()

    resolved = await resolve_id_prefix(client, "task_123456789abc", entity_type="task")

    assert resolved == "task_123456789abc"
    client.resolve_id_prefix.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_raw_memory_id_prefix_uses_raw_memory_type() -> None:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "memory-123456789abc"}]})

    resolved = await resolve_raw_memory_id_prefix(client, "memory-123")

    assert resolved == "memory-123456789abc"
    client.resolve_id_prefix.assert_awaited_once_with(
        "memory-123",
        entity_type="raw_memory",
    )


def _graph_memory(metadata: dict[str, object]) -> MagicMock:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock(return_value={"matches": []})
    client.get_entity = AsyncMock(return_value={"id": GRAPH_ID, "metadata": metadata})
    return client


GRAPH_ID = "decision_123456789abc"


@pytest.mark.asyncio
async def test_a_graph_id_leads_to_the_memory_it_was_saved_from() -> None:
    client = _graph_memory({"raw_memory_id": "1f45df42-7bef-4898-80e2-ac9781b2ee8b"})

    resolved = await resolve_raw_memory_id_prefix(client, GRAPH_ID)

    assert resolved == "1f45df42-7bef-4898-80e2-ac9781b2ee8b"
    client.get_entity.assert_awaited_once_with(GRAPH_ID)


@pytest.mark.asyncio
async def test_a_source_named_like_a_graph_id_is_not_mistaken_for_it() -> None:
    """The raw lookup also matches source names, which their writers choose."""
    client = _graph_memory({"raw_memory_id": "1f45df42-7bef-4898-80e2-ac9781b2ee8b"})
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "unrelated-memory"}]})

    assert await resolve_raw_memory_id_prefix(client, GRAPH_ID) != "unrelated-memory"

    client.get_entity = AsyncMock(side_effect=SibylClientError("no such entity", status_code=404))
    assert await resolve_raw_memory_id_prefix(client, "codex_rollout_7") == "unrelated-memory"


@pytest.mark.parametrize(
    ("metadata", "says"),
    [
        ({"raw_source_ids": ["raw-1", "raw-2"]}, "distilled from other memories.*raw-1, raw-2"),
        ({}, "no saved original"),
    ],
)
@pytest.mark.asyncio
async def test_a_graph_id_without_an_original_says_what_to_do(
    metadata: dict[str, object], says: str
) -> None:
    with pytest.raises(SibylClientError, match=says) as exc_info:
        await resolve_raw_memory_id_prefix(_graph_memory(metadata), GRAPH_ID)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("shortened", ["task_1234567", "error_pattern_123456"])
async def test_a_shortened_graph_id_is_looked_up_even_when_it_is_long(shortened: str) -> None:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": f"{shortened}89abc"}]})

    assert await resolve_id_prefix(client, shortened) == f"{shortened}89abc"


@pytest.mark.asyncio
async def test_a_whole_graph_id_is_not_looked_up() -> None:
    client = MagicMock()
    client.resolve_id_prefix = AsyncMock()

    assert await resolve_id_prefix(client, "error_pattern_123456789abc")
    client.resolve_id_prefix.assert_not_awaited()
