"""Canonical raw-to-graph memory capture orchestration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sibyl_core.auth.memory_policy import stamp_memory_scope_metadata
from sibyl_core.memory_pipeline.quality import normalize_memory_quality_metadata
from sibyl_core.memory_pipeline.retrieval_keys import normalize_retrieval_keys
from sibyl_core.memory_pipeline.source_lifecycle import SOURCE_BINDINGS_KEY
from sibyl_core.memory_pipeline.structure import MemoryStructure, build_memory_structure


@dataclass(frozen=True, slots=True)
class MemoryCaptureRequest:
    title: str
    content: str
    entity_type: str = "episode"
    domain: str | None = None
    tags: Sequence[str] | None = None
    related_to: Sequence[str] | None = None
    languages: Sequence[str] | None = None
    # Exact-match keys the writing agent declares for this memory: an error
    # string, a symbol, an alias. Not derived from the content, so a key may
    # name something the body never spells out.
    retrieval_keys: Sequence[str] | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    provenance: Mapping[str, Any] = field(default_factory=dict)
    source_id: str | None = None
    # None defers to the raw write, which resolves the project's default write
    # scope; the graph row then takes whatever that write landed in.
    memory_scope: str | None = None
    scope_key: str | None = None
    principal_id: str | None = None
    capture_surface: str = "cli"
    wait_searchable: bool = False
    skip_conflicts: bool = False
    diary: bool = False
    agent_id: str | None = None
    project_id: str | None = None
    # Structure the writing agent supplies for its own memory. Spans are
    # ``[start, end)`` offsets into ``stored_content`` and never replacement
    # text; ``atomic`` refuses cutting outright; probes are the questions this
    # memory has to answer, rehearsed against live retrieval at write time.
    spans: Sequence[Mapping[str, Any]] | None = None
    atomic: bool | None = None
    probes: Sequence[str] | None = None

    @property
    def stored_content(self) -> str:
        """The body the graph row will hold, and the string spans address.

        The graph write strips the content, so offsets computed against an
        unstripped string would land one place at validation and another at
        projection. Validating against this property keeps both readings the
        same one.
        """
        return self.content.strip()

    def structure(self) -> MemoryStructure:
        """Validate the declared structure against the body that will be stored."""
        return build_memory_structure(
            self.stored_content,
            spans=self.spans,
            atomic=bool(self.atomic),
            probes=self.probes,
        )


@dataclass(frozen=True, slots=True)
class MemoryCaptureResult:
    payload: dict[str, Any]
    raw_memory_id: str | None
    raw_source_id: str | None
    raw_policy_reason: str | None
    mutation_receipt: dict[str, Any] | None = None
    # Where the memory landed and, when the caller named no scope, which rule
    # put it there. The caller reads these instead of assuming its default.
    memory_scope: str | None = None
    scope_resolution: str | None = None

    @property
    def stored(self) -> bool:
        """Whether the entry itself is stored, which a stored source doesn't say.

        A stored entry has a revision. Servers up to 1.8.0 answer a capture
        without one. They say ``complete`` for an entry that they stored at
        once, which a caller has to ask for, and ``queued`` for every other.
        """
        if self.payload.get("revision") is not None:
            return True
        jobs = self.payload.get("background_jobs")
        create = jobs.get("entity_create") if isinstance(jobs, Mapping) else None
        return isinstance(create, Mapping) and create.get("status") == "complete"

    def to_payload(self) -> dict[str, Any]:
        payload = dict(self.payload)
        if self.mutation_receipt is not None:
            payload["mutation_receipt"] = {
                **self.mutation_receipt,
                "applied": bool(self.mutation_receipt.get("applied")) and self.stored,
            }
        if self.memory_scope is not None:
            payload["memory_scope"] = self.memory_scope
        if self.scope_resolution is not None:
            payload["scope_resolution"] = self.scope_resolution
        return payload


type RawMemoryCaptureWriter = Callable[
    [MemoryCaptureRequest],
    Awaitable[Mapping[str, Any]],
]
type GraphMemoryCaptureWriter = Callable[
    [MemoryCaptureRequest, Mapping[str, Any]],
    Awaitable[Mapping[str, Any]],
]


class MemoryCaptureService:
    def __init__(
        self,
        *,
        remember_raw_memory: RawMemoryCaptureWriter,
        create_graph_entity: GraphMemoryCaptureWriter,
    ) -> None:
        self._remember_raw_memory = remember_raw_memory
        self._create_graph_entity = create_graph_entity

    async def capture(self, request: MemoryCaptureRequest) -> MemoryCaptureResult:
        # Everything the writer declared is validated before the raw write, not
        # after. The raw capture lands first and the graph write validates the
        # same declarations again, so validating late would leave a verbatim
        # record behind for a write that then fails, and the caller would retry
        # into a duplicate. Validating here rather than at the storage edge is
        # also what lets the caller be told its declaration was refused, instead
        # of finding out by never retrieving the memory again.
        request.structure()
        declared_keys, _match_forms = normalize_retrieval_keys(request.retrieval_keys)

        raw_memory = await self._remember_raw_memory(request)
        raw_memory_id = _optional_str(raw_memory.get("id"))
        raw_source_id = _optional_str(raw_memory.get("source_id"))
        raw_policy_reason = _optional_str(raw_memory.get("policy_reason"))
        raw_receipt = raw_memory.get("mutation_receipt")
        mutation_receipt = dict(raw_receipt) if isinstance(raw_receipt, Mapping) else None

        # The graph row carries no scope column, so retrieval and projection
        # authorize a candidate from this metadata alone. An unstamped row reads
        # as unscoped and is served to everyone in its project, and an owner
        # field surviving from request.metadata names whoever the caller chose
        # rather than whoever the capture was authorized for.
        # The raw write is authoritative for scope: when the caller named none
        # it resolved one, and the graph row must read as the same audience.
        # A response without a scope keeps the request's, and an unresolved
        # request falls to private rather than to no scope at all.
        landed_scope = _optional_str(raw_memory.get("memory_scope"))
        if landed_scope is not None:
            graph_scope, graph_scope_key = landed_scope, _optional_str(raw_memory.get("scope_key"))
        else:
            graph_scope = request.memory_scope or "private"
            graph_scope_key = request.scope_key
        graph_metadata = normalize_memory_quality_metadata(
            stamp_memory_scope_metadata(
                request.metadata,
                memory_scope=graph_scope,
                scope_key=graph_scope_key,
                principal_id=request.principal_id,
            )
        )
        if declared_keys:
            graph_metadata["retrieval_keys"] = declared_keys
        if raw_memory_id:
            graph_metadata["raw_memory_id"] = raw_memory_id
        if raw_source_id:
            graph_metadata["raw_source_id"] = raw_source_id
        source_bindings = raw_memory.get(SOURCE_BINDINGS_KEY)
        if isinstance(source_bindings, Mapping):
            graph_metadata[SOURCE_BINDINGS_KEY] = dict(source_bindings)
        if raw_policy_reason:
            graph_metadata["raw_policy_reason"] = raw_policy_reason

        graph_payload = dict(await self._create_graph_entity(request, graph_metadata))
        graph_payload["raw_memory_id"] = raw_memory_id
        graph_payload["raw_source_id"] = raw_source_id
        graph_payload["raw_policy_reason"] = raw_policy_reason
        return MemoryCaptureResult(
            payload=graph_payload,
            raw_memory_id=raw_memory_id,
            raw_source_id=raw_source_id,
            raw_policy_reason=raw_policy_reason,
            mutation_receipt=mutation_receipt,
            memory_scope=graph_scope,
            scope_resolution=_optional_str(raw_memory.get("scope_resolution")),
        )


def _optional_str(value: object) -> str | None:
    return str(value) if value else None
