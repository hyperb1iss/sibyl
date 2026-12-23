"""Client-side helpers for resolving short graph ID prefixes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sibyl_cli.client import SibylClientError


def _is_full_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _is_full_prefixed_id(value: str, entity_type: str | None) -> bool:
    if not entity_type:
        return "_" in value and len(value.rpartition("_")[2]) >= 12
    return value.startswith(f"{entity_type}_") and len(value) >= len(entity_type) + 13


async def resolve_id_prefix(
    client: Any,
    value: str,
    *,
    entity_type: str | None = None,
) -> str:
    """Resolve a potentially short graph ID to a full ID."""
    candidate = value.strip()
    if not candidate:
        raise SibylClientError("ID cannot be empty", status_code=400, detail="ID cannot be empty")
    if _is_full_uuid(candidate) or _is_full_prefixed_id(candidate, entity_type):
        return candidate

    response = await client.resolve_id_prefix(candidate, entity_type=entity_type)
    matches = response.get("matches", [])
    if not matches:
        label = f" {entity_type}" if entity_type else ""
        raise SibylClientError(
            f"No{label} ID matches prefix: {candidate}",
            status_code=404,
            detail=f"No{label} ID matches prefix: {candidate}",
        )
    if len(matches) > 1:
        ids = [str(match.get("id", "")) for match in matches]
        raise SibylClientError(
            f"Ambiguous prefix; matches: {', '.join(ids)}",
            status_code=409,
            detail=f"Ambiguous prefix; matches: {', '.join(ids)}",
        )
    resolved = str(matches[0].get("id") or "")
    if not resolved:
        raise SibylClientError(
            f"No ID matches prefix: {candidate}",
            status_code=404,
            detail=f"No ID matches prefix: {candidate}",
        )
    return resolved


async def _graph_entity(client: Any, value: str) -> dict[str, Any] | None:
    try:
        return await client.get_entity(await resolve_id_prefix(client, value))
    except SibylClientError as exc:
        if exc.status_code != 404:
            raise
        return None


async def resolve_raw_memory_id_prefix(client: Any, value: str) -> str:
    """The raw memory an ID stands for.

    `context` and `show` print graph IDs, so one of those is followed to the
    memory it was saved from. A graph ID is looked up as one first: the raw
    lookup also matches the names writers give their sources, and one of those
    can be another entity's ID.
    """
    candidate = value.strip()
    is_graph_id = "_" in candidate and not candidate.startswith("raw_memory_")
    entity = await _graph_entity(client, candidate) if is_graph_id else None
    if entity is None:
        try:
            return await resolve_id_prefix(client, candidate, entity_type="raw_memory")
        except SibylClientError as exc:
            if exc.status_code != 404:
                raise
            entity = None if is_graph_id else await _graph_entity(client, candidate)
            if entity is None:
                detail = f"No memory matches: {candidate}"
                raise SibylClientError(detail, status_code=404, detail=detail) from exc
    entity_id = str(entity.get("id") or candidate)
    metadata = entity.get("metadata") or {}
    if raw_memory_id := metadata.get("raw_memory_id"):
        return str(raw_memory_id)
    sources = [str(source) for source in metadata.get("raw_source_ids") or []]
    detail = (
        f"{entity_id} was distilled from other memories. Correct the one that is wrong: "
        + ", ".join(sources[:5])
        if sources
        else f"{entity_id} has no saved original to correct. Save the right version with "
        "'sibyl remember'."
    )
    raise SibylClientError(detail, status_code=404, detail=detail)
