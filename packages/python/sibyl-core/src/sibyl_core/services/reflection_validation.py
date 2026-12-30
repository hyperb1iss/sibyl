"""Resolve ordinary stored reflection evidence for automatic semantic review."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WRITE_WITNESS
from sibyl_core.backends.surreal.value_digests import recorded_digests
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind, SourceObservation
from sibyl_core.models.reflection import ReflectionCandidate, claim_records_from_metadata
from sibyl_core.services.bookkeeping import EDITED_CAPTURE_FIELDS
from sibyl_core.services.content_models import (
    RawMemory,
    raw_memory_capture_sidecar,
    raw_memory_currently_recallable,
    raw_memory_from_record,
)
from sibyl_core.services.dream_checkpoints import _IMMUTABLE_CANDIDATE
from sibyl_core.services.memory_derivations import (
    load_raw_derivation,
    observation_from_record,
    raw_derivation_current,
)
from sibyl_core.services.memory_policy import _authorize_share_source_read
from sibyl_core.services.memory_source_validation import (
    SourceAuthorityResolver,
    SourceReadAuthority,
)
from sibyl_core.services.observed_sources import load_authorized_source_snapshot
from sibyl_core.services.source_observations import SourceUnavailableError
from sibyl_core.services.source_state_store import RawSourceSnapshot
from sibyl_core.services.validation_execution import _query, _read_query
from sibyl_core.tasks.episode_evidence import EvidenceCitation
from sibyl_core.tasks.memory_validation import (
    OriginalValidationEvidence,
    PreparedMemoryValidation,
    prepare_reflection_validation,
)
from sibyl_core.tasks.ordinary_packets import OrdinaryEvidencePacket
from sibyl_core.tasks.ordinary_projection import OrdinaryEvidenceProjection
from sibyl_core.tasks.procedure_review import review_digest

if TYPE_CHECKING:
    from sibyl_core.services.graph_read_validation import GraphReadValidation

ORDINARY_SNAPSHOT = f"""
LET $snapshot = {{
    captures: (SELECT {EDITED_CAPTURE_FIELDS} FROM raw_captures WHERE organization_id=$org AND uuid IN $source_ids ORDER BY uuid),
    states: (SELECT * OMIT validation_write_witness FROM source_states WHERE organization_id=$org AND source_kind='raw_capture' AND source_id IN $source_ids ORDER BY source_id),
    checkpoint: (SELECT uuid, organization_id, source_id, request_json, candidate_fingerprints[$validated_parent] AS fingerprint FROM dream_source_checkpoints WHERE organization_id=$org AND candidate_fingerprints[$validated_parent] != NONE),
    derivations: (SELECT * FROM memory_derivations WHERE organization_id=$org AND target_kind='raw_capture' AND target_id IN $source_ids ORDER BY target_id)
}};
LET $snapshot_digest = crypto::sha256(type::string($snapshot));
"""


@dataclass(frozen=True)
class AuthorizedReflection:
    memory: RawMemory
    candidate: ReflectionCandidate
    prepared: PreparedMemoryValidation
    sources: list[RawMemory]
    authority: SourceReadAuthority
    snapshot_sha256: str
    source_bindings: list[dict[str, object]]
    observations: list[SourceObservation]
    publication_policy_sha256: str
    evidence: OrdinaryEvidencePacket | OrdinaryEvidenceProjection | None = None
    origin_dependencies: tuple[dict, ...] = ()

    @property
    def source_ids(self) -> list[str]:
        return sorted([self.memory.id, *(source.id for source in self.sources)])


async def _published_checkpoint_fingerprints(
    memory, derivation, *, read: GraphReadValidation | None = None
) -> list[str]:
    """Undo only the publisher's terminal finding for the original checkpoint check."""
    from sibyl_core.models.reflection import ReflectionFinding

    execute_query = _query
    if read is not None:
        read._check_org(memory.organization_id)
        if read.content_execute_query is not None:
            execute_query = partial(_read_query, execute_query=read.content_execute_query)
    findings = memory.metadata.get("reflection_findings")
    entity_id = derivation.get("validation_entity_id")
    if (
        not isinstance(findings, list)
        or not findings
        or not isinstance(findings[-1], dict)
        or not isinstance(entity_id, str)
        or memory.metadata.get("promoted_entity_id") != entity_id
        or not isinstance(derivation.get("validation_binding_json"), str)
    ):
        raise SourceUnavailableError()
    finding = findings[-1]
    if not isinstance(finding.get("id"), str) or not isinstance(finding.get("created_at"), str):
        raise SourceUnavailableError()
    expected = ReflectionFinding(
        kind="promotion",
        target_source_id=memory.id,
        reason="accepted_reflection_candidate",
        id=finding["id"],
        created_at=finding["created_at"],
        action="promote",
        lifecycle_state="active",
        source_ids=[
            observation_from_record(value).source.id for value in derivation["observations"]
        ],
        related_source_ids=[entity_id],
        policy_reasons=memory.metadata.get("policy_reasons", []),
        metadata={"promoted_entity_id": entity_id},
    ).to_dict()
    if finding != expected:
        raise SourceUnavailableError()
    projection = _IMMUTABLE_CANDIDATE.replace(
        "$memory.metadata.reflection_findings", "$original_findings"
    )
    rows = await execute_query(
        "RETURN { LET $memory=(SELECT * FROM raw_captures WHERE organization_id=$org AND uuid=$candidate_id)[0];"
        "IF $memory.metadata.reflection_findings != $findings { THROW 'Publication finding changed'; };"
        "LET $original_findings=array::slice($findings,0,array::len($findings)-1);"
        "LET $present=" + recorded_digests(projection) + ";"
        "LET $original_findings=IF array::len($findings)=1 { NONE } ELSE { $original_findings };"
        "RETURN {fingerprints:array::concat($present," + recorded_digests(projection) + ")}; };",
        org=memory.organization_id,
        candidate_id=memory.id,
        findings=findings,
    )
    if len(rows) != 1 or not isinstance(rows[0].get("fingerprints"), list):
        raise SourceUnavailableError()
    return rows[0]["fingerprints"]


async def prepare_stored_reflection(
    organization_id: str,
    principal_id: str,
    parent_id: str,
    resolver: SourceAuthorityResolver,
    *,
    publication: bool = False,
    read: GraphReadValidation | None = None,
    _ancestors: frozenset[str] = frozenset(),
) -> AuthorizedReflection:
    """Require protected derivation observations and freshly resolved memberships."""
    execute_query = _query
    if read is not None:
        read._check_org(organization_id)
        if read.content_execute_query is not None:
            execute_query = partial(_read_query, execute_query=read.content_execute_query)
    if parent_id in _ancestors:
        raise SourceUnavailableError()
    _ancestors = _ancestors | {parent_id}
    authority = (
        await read.resolve_authority(organization_id, principal_id, resolver)
        if read is not None
        else await resolver(organization_id, principal_id)
    )
    if authority is None or authority.principal_id != principal_id:
        raise SourceUnavailableError()
    # The id is bound as $candidate_id, never $parent: SurrealDB 4.0 plans
    # $parent and $this as the enclosing row whatever the client bound, so an
    # equality on either reads every capture instead of the uuid index.
    rows = await execute_query(
        "SELECT * FROM raw_captures WHERE organization_id=$org AND uuid=$candidate_id;",
        org=organization_id,
        candidate_id=parent_id,
    )
    if len(rows) != 1:
        raise SourceUnavailableError()
    if read is not None:
        await read._publication_source(
            SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, parent_id), candidate=True
        )
    memory = raw_memory_from_record(rows[0])
    if (
        memory.principal_id != principal_id
        or memory.deleted_at is not None
        or memory.review_state not in ({"pending", "promoted"} if publication else {"pending"})
        or not raw_memory_currently_recallable(memory)
        or not _authorize_share_source_read(
            memory=memory,
            principal_id=principal_id,
            accessible_projects=authority.projects,
            accessible_teams=authority.teams,
            accessible_delegations=authority.delegations,
            allowed_memory_scope_keys=authority.scope_keys,
        ).allowed
    ):
        raise SourceUnavailableError()
    checkpoints = await execute_query(
        "RETURN { LET $memory=(SELECT * FROM raw_captures WHERE organization_id=$org AND uuid=$candidate_id)[0];"
        "LET $stage=(SELECT * FROM dream_source_checkpoints WHERE organization_id=$org AND candidate_fingerprints[$candidate_id] != NONE);"
        "RETURN {stages:$stage, fingerprints:" + recorded_digests(_IMMUTABLE_CANDIDATE) + "}; };",
        org=organization_id,
        candidate_id=parent_id,
    )
    if len(checkpoints) != 1:
        raise SourceUnavailableError()
    derivation = await load_raw_derivation(
        organization_id,
        parent_id,
        execute_query=read.content_execute_query if read is not None else None,
    )
    derived_observations = None
    if derivation is not None:
        if not await raw_derivation_current(memory, authority, read=read):
            raise SourceUnavailableError()
        values = derivation["observations"]
        if not isinstance(values, list):
            raise SourceUnavailableError()
        derived_observations = [observation_from_record(value) for value in values]
    # Publication adds a derivation to a checkpoint-backed candidate. Keep the
    # original operation identity while requiring both source views to agree.
    if derivation is not None and not checkpoints[0]["stages"]:
        assert derived_observations is not None
        observations = derived_observations
        parent_operation = review_digest(
            {
                "parent": parent_id,
                "observations": derivation["observations"],
                "body": derivation["body_sha256"],
            }
        )
    else:
        if len(checkpoints[0]["stages"]) != 1:
            raise SourceUnavailableError()
        stage = checkpoints[0]["stages"][0]
        recorded = stage["candidate_fingerprints"][parent_id]["stored"]
        if recorded not in checkpoints[0]["fingerprints"]:
            if not publication or memory.review_state != "promoted" or derivation is None:
                raise SourceUnavailableError()
            fingerprints = await _published_checkpoint_fingerprints(memory, derivation, read=read)
            if recorded not in fingerprints:
                raise SourceUnavailableError()
        import json

        request = json.loads(stage["request_json"])
        if read is not None:
            await read._publication_source(
                SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, stage["source_id"])
            )
        if read is not None:
            read.depend_on(
                SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, parent_id),
                [SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, stage["source_id"])],
            )
        source = await load_authorized_source_snapshot(
            SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, stage["source_id"]),
            authority,
            organization_id=organization_id,
            execute_query=read.content_execute_query if read is not None else None,
        )
        observation = source.observation
        if (
            observation.generation != request["generation"]
            or observation.effective_incarnation != request["incarnation"]
            or observation.content_sha256 != request["evidence"]
        ):
            raise SourceUnavailableError()
        observations = [observation]
        if derived_observations is not None and derived_observations != observations:
            raise SourceUnavailableError()
        parent_operation = stage["uuid"]
    sources = []
    evidence = []
    citations = {}
    for index, observation in enumerate(observations):
        # Dream extraction currently consumes raw captures. Graph-derived input
        # requires its own cross-database publication fence before this adapter.
        if observation.source.kind is not SourceKind.RAW_CAPTURE:
            raise SourceUnavailableError()
        source = await load_authorized_source_snapshot(
            observation.source,
            authority,
            organization_id=organization_id,
            execute_query=read.content_execute_query if read is not None else None,
        )
        if not isinstance(source, RawSourceSnapshot) or not source.observation.same_evidence(
            observation
        ):
            raise SourceUnavailableError()
        # Without a read this evidence is on its way to a model or a new memory.
        if read is None and raw_memory_capture_sidecar(source.memory):
            raise SourceUnavailableError()
        if read is not None:
            await read._publication_source(source.observation.source)
            read.record_observation(source.observation)
        if read is not None:
            read.depend_on(
                SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, parent_id),
                [source.observation.source],
            )
        sources.append(source.memory)
        content = source.memory.raw_content.encode("utf-8")
        evidence.append(
            OriginalValidationEvidence(
                source.memory.id, content, review_digest(asdict(observation)), "reported"
            )
        )
        citations[f"s{index}"] = EvidenceCitation(
            episode_id=source.memory.id, ranges=((0, len(content)),)
        )
    confidence = memory.metadata.get("confidence", 0)
    from sibyl_core.services.ordinary_evidence_origin import evidence_for_reflection

    selected_evidence, origin_dependencies = await evidence_for_reflection(
        memory, derivation, observations, resolver, _ancestors, read=read
    )
    if selected_evidence is not None:
        citations = selected_evidence.citations
    if not isinstance(confidence, int | float):
        raise SourceUnavailableError()
    candidate = ReflectionCandidate(
        kind=memory.entity_type,
        title=memory.title,
        content=memory.raw_content,
        reason=str(memory.metadata.get("reflection_reason", "stored reflection")),
        confidence=float(confidence),
        tags=list(memory.tags),
        raw_source_ids=[source.id for source in sources],
        claim_records=claim_records_from_metadata(memory.metadata),
    )
    source_ids = sorted([parent_id, *(source.id for source in sources)])
    snapshot = await execute_query(
        "RETURN {" + ORDINARY_SNAPSHOT + "RETURN {token:$snapshot_digest, data:$snapshot}; };",
        org=organization_id,
        source_ids=source_ids,
        validated_parent=parent_id,
    )
    if len(snapshot) != 1:
        raise SourceUnavailableError()
    states = snapshot[0]["data"]["states"]
    if {state["source_id"] for state in states} != set(source_ids):
        raise SourceUnavailableError()
    # The complete server snapshot is the immutable parent artifact identity;
    # the shared core independently hashes its model-facing claim view.
    digest = snapshot[0]["token"]
    prepared = prepare_reflection_validation(
        candidate,
        parent_operation_id=parent_operation,
        parent_candidate_sha256=digest,
        evidence=evidence,
        citations=citations,
        packet=selected_evidence if isinstance(selected_evidence, OrdinaryEvidencePacket) else None,
        projection=selected_evidence
        if isinstance(selected_evidence, OrdinaryEvidenceProjection)
        else None,
    )
    from sibyl_core.services.ordinary_publication import ordinary_policy_digest

    publication_policy = ordinary_policy_digest(
        [raw_memory_from_record(row) for row in snapshot[0]["data"]["captures"]]
    )
    return AuthorizedReflection(
        memory,
        candidate,
        prepared,
        sources,
        authority,
        digest,
        [
            {key: state[key] for key in ("source_id", "incarnation", "generation")}
            for state in states
        ],
        observations,
        publication_policy,
        selected_evidence,
        origin_dependencies,
    )


async def validate_reflection_stage(
    original: AuthorizedReflection,
    resolver: SourceAuthorityResolver,
    review=None,
    *,
    progress_context=None,
    review_execution_id: str | None = None,
) -> dict[str, object]:
    """Run the shared semantic critic as a replayable, source-fenced stage."""
    from sibyl_core.services.procedure_validation import (
        _close_resources,
        _OwnedValidationExtractor,
        _validation_extractor,
        validation_extractor,
    )

    if progress_context is None:
        extractor, policy = await validation_extractor()
    else:
        from sibyl_core.tasks.memory_progress import ProgressCriticOutput

        extractor, policy = await _validation_extractor(ProgressCriticOutput)
    try:
        return await _validate_prepared_reflection(
            original,
            resolver,
            extractor,
            policy,
            review,
            progress_context=progress_context,
            review_execution_id=review_execution_id,
        )
    finally:
        if isinstance(extractor, _OwnedValidationExtractor):
            await _close_resources(extractor.resources)


async def _validate_prepared_reflection(
    original: AuthorizedReflection,
    resolver: SourceAuthorityResolver,
    extractor,
    policy: str,
    review=None,
    *,
    progress_context=None,
    review_execution_id: str | None = None,
) -> dict[str, object]:
    from sibyl_core.services.procedure_validation import enforce_policy_input_budget
    from sibyl_core.services.validation_execution import ValidationExecution
    from sibyl_core.services.validation_stages import run_validation_stage
    from sibyl_core.tasks._evidence_json import canonical
    from sibyl_core.tasks.memory_validation import run_memory_validation

    memory = original.memory
    correction_prior = None
    prepared = original.prepared
    extensions = {}
    if progress_context is not None:
        if review is not None:
            raise ValueError("Correction and progress critique are separate stages")
        prepared, extensions = await progress_context.prepare(
            prepared, memory.organization_id, memory.principal_id
        )
    prompt = prepared.prompt
    schema = await extractor.output_schema()
    if review is not None:
        import json

        from pydantic_ai import Agent, NativeOutput
        from pydantic_ai.models import Model

        from sibyl_core.ai.llm.extractor import Extractor
        from sibyl_core.tasks.reflection_correction import (
            ReflectionCorrection,
            prepare_reflection_correction,
            reconsider_reflection,
        )

        if review_execution_id is not None:
            from sibyl_core.services.validation_result_codec import decode_validation_result
            from sibyl_core.tasks.memory_validation import MemoryValidationResult

            prior = ValidationExecution(
                review_execution_id, memory.organization_id, memory.principal_id
            )
            await prior.result()
            row = await prior.load()
            if row is None or row["parent_id"] != memory.id:
                raise SourceUnavailableError()
            critique = decode_validation_result(json.loads(row["result_json"]))
            if not isinstance(critique, MemoryValidationResult) or critique.submission != review:
                raise SourceUnavailableError()
            correction_prior = row

        model = (await extractor._get_agent()).model
        if not isinstance(model, Model):
            raise ValueError("Correction requires a resolved model")
        correction = Extractor(
            ReflectionCorrection,
            agent=Agent(
                model,
                output_type=NativeOutput(ReflectionCorrection, strict=True)
                if extractor.output_mode == "native_strict"
                else ReflectionCorrection,
                retries={"output": 2},
            ),
            max_tokens=extractor.max_tokens,
            output_retries=2,
            output_mode=extractor.output_mode,
            openrouter_provider=extractor.openrouter_provider,
            model_override=extractor.model_override,
        )
        prompt = prepare_reflection_correction(original.prepared, review)
        schema = await correction.output_schema()
        policy = canonical(
            {**json.loads(policy), "purpose": "ordinary_correction", "schema": schema}
        )

        async def run():
            return await reconsider_reflection(original.prepared, review, correction)
    else:

        async def run():
            return await run_memory_validation(prepared, extractor)

    enforce_policy_input_budget(len(prompt) + len(canonical(schema)), policy)
    from sibyl_core.services.ordinary_publication import ordinary_semantic_digest

    request: dict[str, Any] = {
        "kind": "ordinary_reflection_validation-v2",
        "ordinary_semantic_input": ordinary_semantic_digest(original.prepared),
        "ordinary_publication_policy": original.publication_policy_sha256,
        "org": memory.organization_id,
        "principal": memory.principal_id,
        "parent": memory.id,
        "input": prepared.input_sha256 if review is None else review_digest(prompt),
        "prompt_sha256": review_digest(prompt),
        "snapshot": original.snapshot_sha256,
        "source_bindings": original.source_bindings,
        "policy": policy,
        **extensions,
    }
    if original.origin_dependencies:
        from sibyl_core.services.validation_dependencies import merge_dependency_references

        request["execution_dependencies"] = merge_dependency_references(
            request.get("execution_dependencies", []),
            original.origin_dependencies,
        )
    prior_guard = ""
    if correction_prior is not None:
        from sibyl_core.services.validation_progress import correction_request

        request, prior_guard = await correction_request(request, correction_prior)

    async def current():
        refreshed = await prepare_stored_reflection(
            memory.organization_id, memory.principal_id, memory.id, resolver
        )
        if (
            refreshed.snapshot_sha256 != original.snapshot_sha256
            or refreshed.prepared.input_sha256 != original.prepared.input_sha256
        ):
            raise SourceUnavailableError()

    execution = ValidationExecution(
        review_digest(request),
        memory.organization_id,
        memory.principal_id,
        authorize=current,
        dispatch_guard=prior_guard
        + ORDINARY_SNAPSHOT
        + "IF $snapshot_digest != $expected { THROW 'Ordinary validation source changed'; };"
        + "LET $source_states_to_fence=$snapshot.states;"
        + SOURCE_STATE_WRITE_WITNESS,
        guard_params={
            "validated_parent": memory.id,
            "source_ids": original.source_ids,
            "expected": original.snapshot_sha256,
        },
    )
    return await run_validation_stage(
        execution=execution,
        parent_id=memory.id,
        source_ids=original.source_ids,
        request=request,
        policy=policy,
        check_current=current,
        run=run,
    )
