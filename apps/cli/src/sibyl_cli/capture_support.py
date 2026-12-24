"""Shared validation and write mechanics for CLI memory capture."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import typer

from sibyl_cli import command_support
from sibyl_cli.client import SibylClientError
from sibyl_cli.common import NEON_CYAN, err_console
from sibyl_cli.project_refs import resolve_project_reference
from sibyl_core.memory_pipeline.capture import MemoryCaptureRequest, MemoryCaptureService
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope

ENTITY_TYPE_VALUES = [entity_type.value for entity_type in EntityType]
ADVERTISED_ENTITY_TYPE_VALUES = (
    "episode",
    "decision",
    "procedure",
    "error_pattern",
    "rule",
    "plan",
    "idea",
    "claim",
    "artifact",
    "session",
    "note",
)
ADVERTISED_MEMORY_SCOPE_VALUES = ("private", "project", "team")
# Org-wide memory has no read or write policy yet; the server refuses it.
UNAVAILABLE_MEMORY_SCOPE_VALUES = ("org", MemoryScope.ORGANIZATION.value)
MEMORY_BASIS_VALUES = ("observed", "inferred", "told", "assumed")
MEMORY_PROPOSAL_SCOPE_VALUES = ("team",)
# Words that name exactly one kind. A learning is an episode because that is how
# completed tasks store theirs, and the only kind past learnings are looked up
# in. Anything less certain stays rejected, since a wrong kind is stored for good.
MEMORY_KIND_SYNONYMS = {
    "gotcha": "error_pattern",
    "learning": "episode",
    "learnings": "episode",
    "insight": "episode",
    "discovery": "episode",
}
ENTITY_TYPE_HELP = f"Memory kind: {', '.join(ADVERTISED_ENTITY_TYPE_VALUES)}"
MEMORY_SCOPE_HELP = f"Memory scope: {', '.join(ADVERTISED_MEMORY_SCOPE_VALUES)}"


def normalize_entity_type(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in ENTITY_TYPE_VALUES:
        return normalized
    choices = ", ".join(ENTITY_TYPE_VALUES)
    raise typer.BadParameter(f"{value!r} is not one of: {choices}")


def normalize_memory_kind(value: str | None) -> str | None:
    if value is None:
        return None
    word = value.strip().lower().replace("-", "_")
    if kind := MEMORY_KIND_SYNONYMS.get(word):
        err_console.print(f"[{NEON_CYAN}]→[/{NEON_CYAN}] --kind {word} is stored as {kind}")
        return kind
    return normalize_entity_type(word)


def normalize_memory_basis(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in MEMORY_BASIS_VALUES:
        return normalized
    choices = ", ".join(MEMORY_BASIS_VALUES)
    raise typer.BadParameter(f"{value!r} is not one of: {choices}")


def normalize_memory_proposal_scope(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in MEMORY_PROPOSAL_SCOPE_VALUES:
        return normalized
    choices = ", ".join(MEMORY_PROPOSAL_SCOPE_VALUES)
    raise typer.BadParameter(f"{value!r} is not one of: {choices}")


def normalize_memory_proposal_scope_key(value: str | None) -> str | None:
    if value is None:
        return None
    candidate = value.strip()
    try:
        return str(UUID(candidate))
    except ValueError as exc:
        raise typer.BadParameter(f"{value!r} is not a team UUID; see `sibyl team list`") from exc


def normalize_memory_scope(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in UNAVAILABLE_MEMORY_SCOPE_VALUES:
        raise typer.BadParameter(
            "organization scope isn't enabled yet; use project or team instead"
        )
    try:
        return MemoryScope(normalized).value
    except ValueError as exc:
        choices = ", ".join(ADVERTISED_MEMORY_SCOPE_VALUES)
        raise typer.BadParameter(f"{value!r} is not one of: {choices}") from exc


async def resolve_capture_links(
    client: Any,
    project: str | None,
    related_ids: list[str],
    active_task: bool,
) -> list[str] | None:
    links = command_support.append_unique_ids([], related_ids)
    if not active_task or not project:
        return links or None

    try:
        response = await client.explore(
            mode="list",
            types=["task"],
            status="doing",
            project=project,
            limit=2,
        )
    except SibylClientError:
        return links or None

    tasks = response.get("entities", [])
    if len(tasks) != 1:
        return links or None

    task_id = tasks[0].get("id")
    if not task_id:
        return links or None

    return command_support.append_unique_ids(links, [str(task_id)])


async def write_memory_capture(
    client: Any,
    *,
    title: str,
    content: str,
    kind: str,
    tags: list[str] | None,
    related_ids: list[str],
    active_task: bool,
    effective_project: str | None,
    capture_mode: str,
    wait_searchable: bool,
    memory_scope: str | None = None,
    scope_key: str | None = None,
    source_id: str | None = None,
    skip_conflicts: bool = False,
    languages: list[str] | None = None,
    retrieval_keys: list[str] | None = None,
    capture_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "capture_mode": capture_mode,
        "capture_surface": "cli",
        "remember_kind": kind,
    }
    if languages:
        metadata["languages"] = languages
    metadata.update(capture_metadata or {})

    resolved_project = (
        await resolve_project_reference(client, effective_project) if effective_project else None
    )
    if resolved_project:
        metadata["project_id"] = resolved_project

    resolved_links = await resolve_capture_links(
        client=client,
        project=resolved_project,
        related_ids=related_ids,
        active_task=active_task,
    )
    raw_scope_key = resolved_project if memory_scope == "project" else scope_key

    request = MemoryCaptureRequest(
        title=title,
        content=content,
        entity_type=kind,
        tags=tags,
        related_to=resolved_links,
        languages=languages,
        metadata=metadata,
        retrieval_keys=retrieval_keys,
        provenance={
            "remember_kind": kind,
            "related_to": resolved_links or [],
        },
        source_id=source_id,
        memory_scope=memory_scope,
        scope_key=raw_scope_key,
        capture_surface="cli",
        wait_searchable=wait_searchable,
        skip_conflicts=skip_conflicts,
    )

    async def remember_raw_memory(capture: MemoryCaptureRequest) -> dict[str, Any]:
        return await client.remember_raw_memory(
            title=capture.title,
            raw_content=capture.content,
            source_id=capture.source_id,
            memory_scope=capture.memory_scope,
            scope_key=capture.scope_key,
            diary=capture.diary,
            agent_id=capture.agent_id,
            project_id=capture.project_id,
            tags=list(capture.tags) if capture.tags is not None else None,
            metadata=dict(capture.metadata),
            provenance=dict(capture.provenance),
            capture_surface=capture.capture_surface,
        )

    async def create_graph_entity(
        capture: MemoryCaptureRequest,
        graph_metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        try:
            return await client.create_entity(
                name=capture.title,
                content=capture.content,
                entity_type=capture.entity_type,
                languages=list(capture.languages) if capture.languages is not None else None,
                tags=list(capture.tags) if capture.tags is not None else None,
                related_to=list(capture.related_to) if capture.related_to is not None else None,
                metadata=dict(graph_metadata),
                sync=capture.wait_searchable,
                skip_conflicts=capture.skip_conflicts,
                retrieval_keys=list(capture.retrieval_keys)
                if capture.retrieval_keys is not None
                else None,
            )
        except SibylClientError as exc:
            if exc.error_code == "constraint_violation" and "raw_memory_id" in graph_metadata:
                kept = (
                    f"Your text is not lost. It is kept as a {graph_metadata['memory_scope']} "
                    f"memory: {graph_metadata['raw_memory_id']}"
                )
                exc.remediation = f"{exc.remediation} {kept}" if exc.remediation else kept
            raise

    service = MemoryCaptureService(
        remember_raw_memory=remember_raw_memory,
        create_graph_entity=create_graph_entity,
    )
    result = await service.capture(request)
    return result.to_payload()


# ============================================================================
# Global callback for context override
# ============================================================================


# Leaves whose whole subject is the local config file. None of them opens a
# connection, so dropping a broken selection cannot retarget anything. Groups
# never appear here: `sibyl context` is the network recall command and
