"""Execute source-authorized procedure critique with durable cost history."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from pydantic_ai import Agent, NativeOutput

from sibyl_core.ai.llm.config import (
    LLMSurface,
    consolidation_input_budget,
    resolve_consolidation_input_budget,
    resolve_llm_config,
)
from sibyl_core.ai.llm.extractor import Extractor, effective_output_mode
from sibyl_core.ai.providers import build_model
from sibyl_core.ai.transport import transport_policy
from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WRITE_WITNESS
from sibyl_core.config import settings
from sibyl_core.services.bookkeeping import EDITED_CAPTURE_FIELDS
from sibyl_core.services.content_models import (
    raw_memory_currently_recallable,
    raw_memory_from_record,
)
from sibyl_core.services.eval_publication_guards import verify_publication_admissions
from sibyl_core.services.memory_policy import _authorize_share_source_read
from sibyl_core.services.procedure_artifact import ProcedureArtifact, resolve_procedure_artifact
from sibyl_core.services.validation_execution import (
    ValidationExecution,
    ValidationExecutionUnavailable,
    _query,
    _read_query,
)
from sibyl_core.services.validation_progress import ProgressContext
from sibyl_core.tasks._evidence_json import canonical
from sibyl_core.tasks.consolidation import (
    METADATA_KEY,
    ConsolidationInputBudgetExceeded,
    DraftConditionalProcedure,
    procedure_review_citations,
)
from sibyl_core.tasks.memory_validation import (
    CriticOutput,
    OriginalValidationEvidence,
    PreparedMemoryValidation,
    prepare_procedure_validation,
    run_memory_validation,
)
from sibyl_core.tasks.procedure_review import review_digest

if TYPE_CHECKING:
    from sibyl_core.services.graph_read_validation import GraphReadValidation

# Hash the server's representation before SDK datetime/null normalization. The
# same selection closes the final write race without persisting source bodies.
_SNAPSHOT = f"""
LET $validation_ledger = (SELECT * FROM eval_consolidations WHERE organization_id = $org
    AND candidate_id = $validated_parent LIMIT 1)[0];
LET $ids = array::distinct(array::concat([$validated_parent], ($validation_ledger.admission_bindings ?? []).map(|$b| $b.capture_id)));
LET $captures = (SELECT {EDITED_CAPTURE_FIELDS} FROM raw_captures WHERE organization_id = $org AND uuid IN $ids ORDER BY uuid);
LET $states = (SELECT * OMIT validation_write_witness FROM source_states WHERE organization_id = $org AND source_kind = 'raw_capture'
    AND source_id IN $ids ORDER BY source_id);
LET $attempts = (SELECT * FROM eval_attempts WHERE organization_id = $org
    AND capture_id IN $ids ORDER BY uuid);
LET $snapshot = {{ledger: $validation_ledger, captures: $captures, states: $states, attempts: $attempts}};
LET $snapshot_digest = crypto::sha256(type::string($snapshot));
"""


@dataclass(frozen=True)
class AuthorizedProcedureValidation:
    prepared: PreparedMemoryValidation
    snapshot_sha256: str
    source_ids: list[str]
    source_bindings: list[dict[str, Any]]
    artifact: ProcedureArtifact
    assignments: tuple[dict[str, Any], ...]


async def prepare_stored_procedure_validation(
    org: str, principal: str, parent: str, *, read: GraphReadValidation | None = None
) -> AuthorizedProcedureValidation:
    """Resolve persisted private artifacts; HTTP/job callers authenticate principal."""
    execute_query = _query
    if read is not None:
        read._check_org(org)
        if read.content_execute_query is not None:
            execute_query = partial(_read_query, execute_query=read.content_execute_query)
    rows = await execute_query(
        "RETURN {" + _SNAPSHOT + "RETURN {snapshot: $snapshot, token: $snapshot_digest}; };",
        org=org,
        validated_parent=parent,
    )
    if len(rows) != 1:
        raise ValidationExecutionUnavailable("Parent snapshot unavailable")
    data = rows[0]["snapshot"]
    ledger = data.get("ledger") or {}
    captures = data.get("captures") or []
    by_id = {row["uuid"]: row for row in captures}
    parent_row = by_id.get(parent)
    if parent_row is None or ledger.get("principal_id") != principal:
        raise ValidationExecutionUnavailable("Parent is outside private scope")
    if read is not None:
        from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind

        await read._publication_procedure(parent)
        for identifier in by_id:
            await read._publication_source(
                SourceIdentity(org, SourceKind.RAW_CAPTURE, identifier),
                candidate=identifier == parent,
            )
    if read is not None:
        from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind

        read.depend_on(
            SourceIdentity(org, SourceKind.RAW_CAPTURE, parent),
            [
                SourceIdentity(org, SourceKind.RAW_CAPTURE, identifier)
                for identifier in by_id
                if identifier != parent
            ],
        )
    memory = raw_memory_from_record(parent_row)
    # Pending procedures are reviewable, not recallable. All other retirement
    # and audience checks remain unchanged after removing this one recall gate.
    view = replace(
        memory,
        metadata={
            k: v
            for k, v in memory.metadata.items()
            if k not in {"eval_consolidation", "source_validation_pending"}
        },
    )
    if (
        memory.principal_id != principal
        or not _authorize_share_source_read(
            memory=memory, principal_id=principal, accessible_projects=()
        ).allowed
        or memory.deleted_at is not None
        or not raw_memory_currently_recallable(view)
    ):
        raise ValidationExecutionUnavailable("Parent is retired or inaccessible")
    if not await verify_publication_admissions(memory, read=read):
        raise ValidationExecutionUnavailable("Parent admissions changed")
    artifact = await asyncio.to_thread(resolve_procedure_artifact, memory, ledger, captures)
    if artifact is None:
        raise ValidationExecutionUnavailable("Parent artifact is invalid")
    states = {row["source_id"]: row for row in data["states"]}
    for identifier, row in by_id.items():
        state = states.get(identifier)
        if (
            state is None
            or state.get("deleted") is not False
            or state.get("revision") != row.get("revision")
            or not state.get("incarnation")
        ):
            raise ValidationExecutionUnavailable("Source identity unavailable")
        source = raw_memory_from_record(row)
        if identifier != parent and (
            source.principal_id != principal
            or not _authorize_share_source_read(
                memory=source, principal_id=principal, accessible_projects=()
            ).allowed
            or source.deleted_at is not None
            or not raw_memory_currently_recallable(source)
        ):
            raise ValidationExecutionUnavailable("Source is retired or inaccessible")
    audit = artifact.candidate.metadata[METADATA_KEY]
    procedure = DraftConditionalProcedure.model_validate(audit["procedure"])
    evidence = []
    citations = await asyncio.to_thread(procedure_review_citations, artifact.group)
    for episode in artifact.group.episodes:
        source_id = episode.stored_sources[0].source_id
        evidence.append(
            OriginalValidationEvidence(
                episode.episode_id,
                episode.artifact,
                review_digest(
                    {
                        key: states[source_id][key]
                        for key in (
                            "organization_id",
                            "source_kind",
                            "source_id",
                            "incarnation",
                            "generation",
                            "revision",
                        )
                    }
                ),
                "signed",
            )
        )
    prepared = await asyncio.to_thread(
        prepare_procedure_validation,
        procedure,
        parent_operation_id=ledger["uuid"],
        parent_candidate_sha256=review_digest(audit),
        evidence=evidence,
        citations=citations,
    )
    return AuthorizedProcedureValidation(
        prepared,
        rows[0]["token"],
        sorted(by_id),
        [
            {key: states[identifier][key] for key in ("source_id", "incarnation", "generation")}
            for identifier in sorted(by_id)
        ],
        artifact,
        tuple(json.loads(row["assignment_json"]) for row in data["attempts"]),
    )


async def _close_resources(resources: AsyncExitStack) -> None:
    closing = asyncio.create_task(resources.aclose())
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            await asyncio.shield(closing)
            break
        except asyncio.CancelledError as failure:
            if closing.cancelled():
                raise
            cancelled = failure
        except BaseException as failure:
            if cancelled is not None:
                raise cancelled from failure
            raise
    if cancelled is not None:
        raise cancelled


class _OwnedValidationExtractor[T](Extractor[T]):
    resources: AsyncExitStack


async def validation_extractor() -> tuple[Extractor[CriticOutput], str]:
    return await _validation_extractor(CriticOutput)


def policy_input_budget(policy: str) -> int:
    """The input budget frozen beside a validation extractor, from the same resolved model."""
    budget = json.loads(policy).get("max_input_chars")
    if type(budget) is not int or budget <= 0:
        raise ValueError("validation policy does not record its input budget")
    return budget


def enforce_policy_input_budget(chars: int, policy: str) -> int:
    budget = policy_input_budget(policy)
    if chars > budget:
        raise ConsolidationInputBudgetExceeded(chars, budget, model=json.loads(policy).get("model"))
    return budget


async def _validation_extractor[T](output_type: type[T]) -> tuple[Extractor[T], str]:
    """Freeze one resolved model and whitelist its effective policy, never repr/key."""
    resolved = await resolve_llm_config(LLMSurface.MEMORY)
    config = resolved.to_llm_config()
    if config.provider not in {"openai", "anthropic", "bedrock"}:
        raise ValueError("Durable validation requires an observed SDK transport")
    resources = AsyncExitStack()
    try:
        model = build_model(config, resources=resources)
        mode = effective_output_mode(settings.consolidation_output_mode, config)
        agent = Agent(
            model,
            output_type=NativeOutput(output_type, strict=True)
            if mode == "native_strict"
            else output_type,
            retries={"output": 2},
        )
        extractor = _OwnedValidationExtractor(
            output_type,
            agent=agent,
            surface=LLMSurface.MEMORY,
            model_override=model.model_name,
            output_retries=2,
            max_tokens=config.max_tokens,
            output_mode=mode,
            openrouter_provider=settings.consolidation_openrouter_provider,
        )
        extractor.resources = resources
        schema = await extractor.output_schema()
        policy = canonical(
            {
                "version": "memory-validation-execution-v1",
                "provider": config.provider,
                "model": model.model_name,
                "model_settings": {
                    k: v
                    for k, v in (model.settings or {}).items()
                    if k in {"temperature", "max_tokens", "timeout", "anthropic_effort"}
                },
                "max_tokens": config.max_tokens,
                "output_retries": 2,
                "output_mode": mode,
                "route": settings.consolidation_openrouter_provider,
                "schema": schema,
                "transport": transport_policy(config),
                "max_input_chars": consolidation_input_budget(config),
            }
        )
        return extractor, policy
    except BaseException:
        await _close_resources(resources)
        raise


async def validate_stored_procedure(
    *,
    organization_id: str,
    principal_id: str,
    parent_id: str,
    authorize: Callable[[], Awaitable[None]],
    progress_context: ProgressContext | None = None,
) -> dict[str, Any]:
    """Run actual shared validation; callbacks reauthenticate, never supply evidence."""
    await authorize()
    original = await prepare_stored_procedure_validation(organization_id, principal_id, parent_id)
    extensions: dict[str, Any] = {}
    if progress_context is not None:
        base_input = original.prepared.input_sha256
        prepared, extensions = await progress_context.prepare(
            original.prepared, organization_id, principal_id
        )
        original = replace(original, prepared=prepared)
        extensions["base_input"] = base_input
    # Refuse before a transport exists. The binding check runs against the budget
    # frozen with the extractor, so a model change in between still fails closed.
    prompt_chars = len(original.prepared.prompt)
    budget = await resolve_consolidation_input_budget()
    if prompt_chars > budget:
        raise ConsolidationInputBudgetExceeded(prompt_chars, budget)
    if progress_context is None:
        extractor, policy = await validation_extractor()
    else:
        from sibyl_core.tasks.memory_progress import ProgressCriticOutput

        extractor, policy = await _validation_extractor(ProgressCriticOutput)
    try:
        return await _validate_prepared_procedure(
            original,
            extractor,
            policy,
            organization_id=organization_id,
            principal_id=principal_id,
            parent_id=parent_id,
            authorize=authorize,
            request_extensions=extensions,
        )
    finally:
        if isinstance(extractor, _OwnedValidationExtractor):
            await _close_resources(extractor.resources)


async def _validate_prepared_procedure(
    original: AuthorizedProcedureValidation,
    extractor,
    policy: str,
    *,
    organization_id: str,
    principal_id: str,
    parent_id: str,
    authorize: Callable[[], Awaitable[None]],
    request_extensions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    enforce_policy_input_budget(
        len(original.prepared.prompt) + len(canonical(await extractor.output_schema())), policy
    )
    request = {
        "org": organization_id,
        "principal": principal_id,
        "parent": parent_id,
        "input": original.prepared.input_sha256,
        "snapshot": original.snapshot_sha256,
        "source_bindings": original.source_bindings,
        "policy": policy,
        **(request_extensions or {}),
    }
    identity = review_digest(request)
    execution = ValidationExecution(
        identity,
        organization_id,
        principal_id,
        authorize=authorize,
        dispatch_guard=_SNAPSHOT
        + "IF $snapshot_digest != $expected { THROW 'Validation sources changed before dispatch'; };"
        + "LET $source_states_to_fence=$states;"
        + SOURCE_STATE_WRITE_WITNESS,
        guard_params={"validated_parent": parent_id, "expected": original.snapshot_sha256},
    )
    from sibyl_core.services.validation_stages import run_validation_stage

    async def current():
        await authorize()
        refreshed = await prepare_stored_procedure_validation(
            organization_id, principal_id, parent_id
        )
        if refreshed.snapshot_sha256 != original.snapshot_sha256:
            raise ValidationExecutionUnavailable("Validation sources changed")

    return await run_validation_stage(
        execution=execution,
        parent_id=parent_id,
        source_ids=original.source_ids,
        request=request,
        policy=policy,
        check_current=current,
        run=lambda: run_memory_validation(original.prepared, extractor),
    )
