"""Reconstruct ordinary evidence through the candidate's protected execution lineage."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sibyl_core.services.graph_read_validation import GraphReadValidation
    from sibyl_core.services.ordinary_cohort import PreparedCohort
    from sibyl_core.services.reflection_validation import AuthorizedReflection

from pydantic import TypeAdapter

from sibyl_core.backends.surreal.value_digests import recorded_digests
from sibyl_core.services.bookkeeping import EDITED_CAPTURE_FIELDS
from sibyl_core.services.source_observations import SourceUnavailableError
from sibyl_core.services.validation_dependencies import dependency_reference
from sibyl_core.services.validation_execution import _read_query
from sibyl_core.services.validation_origin import load_validation_origin
from sibyl_core.tasks.ordinary_packets import QUALIFICATION, OrdinaryEvidencePacket
from sibyl_core.tasks.ordinary_projection import VERSION as COMPLETE_PROJECTION
from sibyl_core.tasks.ordinary_proposal_result import OrdinaryProposalResult
from sibyl_core.tasks.reflection_correction import ReflectionCorrectionResult


async def made_from(
    stored: object,
    prepared: PreparedCohort | AuthorizedReflection,
    *,
    read: GraphReadValidation | None = None,
) -> bool:
    """Whether a stored draft was made from these sources as they are now.

    The second look is for what an earlier release recorded. Releases up to
    1.7.1 hashed recall counts too, and up to 1.10.0 an embedded engine gave
    text with line breaks another digest.
    """
    if stored == prepared.snapshot_sha256:
        return True
    from sibyl_core.services import ordinary_cohort, reflection_validation

    if isinstance(prepared, ordinary_cohort.PreparedCohort):
        memory, ids = prepared.sources[0].memory, prepared.ids
        today = ordinary_cohort.COHORT_SNAPSHOT
        fields = (
            "* OMIT embedding, retrieval_count, citation_count, misled_count, "
            "last_recalled_at, last_used_at, metadata.embedding_metadata"
        )
    else:
        memory, ids = prepared.memory, prepared.source_ids
        today, fields = reflection_validation.ORDINARY_SNAPSHOT, "*"
    digests = recorded_digests("$snapshot")
    rows = await _read_query(
        "RETURN {"
        + today
        + f"LET $recorded={digests};"
        + today.replace(EDITED_CAPTURE_FIELDS, fields)
        + f"RETURN {{recorded:array::concat($recorded,{digests})}}; }};",
        execute_query=read.content_execute_query if read is not None else None,
        org=memory.organization_id,
        source_ids=ids,
        validated_parent=memory.id,
    )
    return len(rows) == 1 and stored in rows[0]["recorded"]


async def evidence_for_reflection(
    memory,
    derivation,
    observations,
    resolver,
    ancestors,
    *,
    read: GraphReadValidation | None = None,
):
    """Metadata can describe provenance but cannot select or remove the evidence boundary."""
    if read is not None:
        read._check_org(memory.organization_id)
    origin = await load_validation_origin(derivation, read=read)
    if origin is None:
        receipt = memory.metadata.get("ordinary_proposal_receipt")
        if isinstance(receipt, dict) and any(
            receipt.get(key) is not None for key in ("evidence_packet", "evidence_projection")
        ):
            raise SourceUnavailableError()
        return None, ()
    request = json.loads(origin["request_json"])
    value = json.loads(origin["result_json"])
    if value.get("status") == "ordinary_cohort_proposal":
        binding = request.get("evidence_packet")
        projection_binding = request.get("evidence_projection")
        if binding is not None and projection_binding is not None:
            raise SourceUnavailableError()
        if binding is None and projection_binding is None:
            return None, ()
        from sibyl_core.services.ordinary_cohort import prepare_stored_cohort
        from sibyl_core.tasks.ordinary_packets import reconstruct_ordinary_packet

        prepared = await prepare_stored_cohort(
            memory.organization_id,
            memory.principal_id,
            [observation.source.id for observation in observations],
            resolver,
            packet_binding=binding,
            evidence_mode=COMPLETE_PROJECTION if projection_binding is not None else "raw_v1",
            projection_binding=projection_binding,
            read=read,
        )
        result = TypeAdapter(OrdinaryProposalResult).validate_python(value)
        candidate = prepared.prepared.render(result.proposal)
        if (
            result.validation_error is not None
            or result.input_sha256 != prepared.prepared.input_sha256
            or request.get("input") != prepared.prepared.input_sha256
            or not await made_from(request.get("snapshot"), prepared, read=read)
            or request.get("source_bindings") != prepared.bindings
            or candidate is None
            or candidate.content != memory.raw_content
            or candidate.title != memory.title
            or candidate.kind != memory.entity_type
        ):
            raise SourceUnavailableError()
        if projection_binding is not None:
            from sibyl_core.tasks.ordinary_proposals import PartialCohort, _projection_for_cohort

            evidence = _projection_for_cohort(
                PartialCohort.model_validate_json(prepared.prepared.input_json),
                prepared.prepared.projection_json,
            )
        else:
            source = prepared.sources[0].memory
            evidence = reconstruct_ordinary_packet(source.id, source.raw_content.encode(), binding)
        return evidence, (dependency_reference(origin).model_dump(mode="json"),)
    if value.get("version") == "ordinary-reflection-correction-v1":
        from sibyl_core.services.reflection_validation import prepare_stored_reflection

        result = TypeAdapter(ReflectionCorrectionResult).validate_python(value)
        if result.status != "corrected" or result.content != memory.raw_content:
            raise SourceUnavailableError()
        parent = await prepare_stored_reflection(
            memory.organization_id,
            memory.principal_id,
            origin["parent_id"],
            resolver,
            _ancestors=ancestors,
            read=read,
        )
        if observations != parent.observations or not await made_from(
            result.parent_candidate_sha256, parent, read=read
        ):
            raise SourceUnavailableError()
        if parent.evidence is not None:
            from sibyl_core.tasks.ordinary_proposals import QUALIFICATION as COMPLETE_QUALIFICATION

            qualification = (
                QUALIFICATION
                if isinstance(parent.evidence, OrdinaryEvidencePacket)
                else COMPLETE_QUALIFICATION
            )
            if qualification not in memory.raw_content:
                raise SourceUnavailableError()
        if parent.evidence is None:
            return None, ()
        return parent.evidence, (
            dependency_reference(origin).model_dump(mode="json"),
            *parent.origin_dependencies,
        )
    raise SourceUnavailableError()
