"""Source-grounded synthesis MCP tools."""

from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

import sibyl.mcp_tools.context as mcp_context
import sibyl.mcp_tools.policy as mcp_policy
from sibyl.mcp_tools.completion import uninterruptible
from sibyl.mcp_tools.contracts import (
    READ_ONLY,
    SynthesisArtifactKind,
    SynthesisDepthKind,
    SynthesisOutputKind,
)


async def _synthesis_mcp_plan(
    *,
    goal: str,
    output_type: SynthesisOutputKind = "documentation",
    audience: str | None = None,
    depth: SynthesisDepthKind = "standard",
    seed_query: str | None = None,
    project: str | None = None,
    domain: str | None = None,
    entity_ids: list[str] | None = None,
    decision_ids: list[str] | None = None,
    task_ids: list[str] | None = None,
    artifact_ids: list[str] | None = None,
    required_sections: list[dict[str, Any] | str] | None = None,
    constraints: list[str] | None = None,
    max_sections: int = 6,
    include_neighborhoods: bool = True,
) -> dict[str, Any]:
    from sibyl_core.tools.core import synthesis_plan

    ctx = await mcp_context.require_context()
    accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
    return await synthesis_plan(
        goal=goal,
        output_type=output_type,
        audience=audience,
        depth=depth,
        seed_query=seed_query,
        project=project,
        domain=domain,
        entity_ids=entity_ids,
        decision_ids=decision_ids,
        task_ids=task_ids,
        artifact_ids=artifact_ids,
        required_sections=required_sections,
        constraints=constraints,
        max_sections=max_sections,
        include_neighborhoods=include_neighborhoods,
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
    )


async def _synthesis_mcp_verify(
    *,
    goal: str,
    output_type: SynthesisOutputKind = "documentation",
    audience: str | None = None,
    depth: SynthesisDepthKind = "standard",
    seed_query: str | None = None,
    project: str | None = None,
    domain: str | None = None,
    entity_ids: list[str] | None = None,
    decision_ids: list[str] | None = None,
    task_ids: list[str] | None = None,
    artifact_ids: list[str] | None = None,
    required_sections: list[dict[str, Any] | str] | None = None,
    constraints: list[str] | None = None,
    max_sections: int = 6,
    include_neighborhoods: bool = True,
) -> dict[str, Any]:
    from sibyl_core.tools.core import synthesis_verify

    ctx = await mcp_context.require_context()
    accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
    return await synthesis_verify(
        goal=goal,
        output_type=output_type,
        audience=audience,
        depth=depth,
        seed_query=seed_query,
        project=project,
        domain=domain,
        entity_ids=entity_ids,
        decision_ids=decision_ids,
        task_ids=task_ids,
        artifact_ids=artifact_ids,
        required_sections=required_sections,
        constraints=constraints,
        max_sections=max_sections,
        include_neighborhoods=include_neighborhoods,
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
    )


async def _synthesis_mcp_draft(
    *,
    goal: str,
    output_type: SynthesisOutputKind = "documentation",
    audience: str | None = None,
    depth: SynthesisDepthKind = "standard",
    seed_query: str | None = None,
    project: str | None = None,
    domain: str | None = None,
    entity_ids: list[str] | None = None,
    decision_ids: list[str] | None = None,
    task_ids: list[str] | None = None,
    artifact_ids: list[str] | None = None,
    required_sections: list[dict[str, Any] | str] | None = None,
    constraints: list[str] | None = None,
    max_sections: int = 6,
    include_neighborhoods: bool = True,
    output_format: SynthesisArtifactKind = "markdown",
    remember: bool = False,
    memory_scope: str = "private",
    scope_key: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    from sibyl_core.tools.core import synthesis_draft

    ctx = await mcp_context.require_context(write=remember)
    accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
    resolved_scope_key = scope_key
    policy_reason: str | None = None
    if remember:
        if memory_scope == "project":
            resolved_scope_key = resolved_scope_key or project
            await mcp_context.resolve_project_scope(
                ctx,
                resolved_scope_key,
                require_project_when_restricted=True,
            )
        decision = await mcp_policy.authorize_memory_request(
            ctx=ctx,
            write=True,
            memory_scope=memory_scope,
            scope_key=resolved_scope_key,
            surface="mcp_synthesis",
        )
        policy_reason = decision.reason

    payload = await synthesis_draft(
        goal=goal,
        output_type=output_type,
        audience=audience,
        depth=depth,
        seed_query=seed_query,
        project=project,
        domain=domain,
        entity_ids=entity_ids,
        decision_ids=decision_ids,
        task_ids=task_ids,
        artifact_ids=artifact_ids,
        required_sections=required_sections,
        constraints=constraints,
        max_sections=max_sections,
        include_neighborhoods=include_neighborhoods,
        output_format=output_format,
        remember=remember,
        memory_scope=memory_scope,
        scope_key=resolved_scope_key,
        tags=tags,
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
    )
    if policy_reason:
        payload["policy_reason"] = policy_reason
    return payload


def register_synthesis_tools(mcp: MCPServer) -> None:
    """Register synthesis planning, drafting, and verification tools."""

    # What the arguments mean is said here once, and the other two point to it.
    @mcp.tool(title="Outline a document", annotations=READ_ONLY)
    async def synthesis_plan(
        goal: Annotated[str, Field(description="What the document is about.")],
        output_type: SynthesisOutputKind = "documentation",
        audience: Annotated[
            str | None, Field(description="Who it is for. Printed at the top.")
        ] = None,
        depth: SynthesisDepthKind = "standard",
        seed_query: Annotated[
            str | None, Field(description="What to search for, in place of the goal.")
        ] = None,
        project: Annotated[
            str | None,
            Field(
                description="ID of a project. Without it, every project that you can access is read."
            ),
        ] = None,
        domain: Annotated[str | None, Field(description="A subject area.")] = None,
        entity_ids: list[str] | None = None,
        decision_ids: list[str] | None = None,
        task_ids: list[str] | None = None,
        artifact_ids: Annotated[
            list[str] | None,
            Field(description="Saved documents to use as sources. All others are skipped."),
        ] = None,
        required_sections: Annotated[
            list[dict[str, Any] | str] | None,
            Field(
                description=(
                    'Your own outline: "title::what it covers", or an object with `title`, '
                    "`prompt` and `required_source_ids`."
                )
            ),
        ] = None,
        constraints: list[str] | None = None,
        max_sections: Annotated[int, Field(description="1 to 12.")] = 6,
        include_neighborhoods: bool = True,
    ) -> dict[str, Any]:
        """Outline a document from what Sibyl knows, with the sources for each section.

        Start here to see which sections have sources, and pass the same arguments to
        `synthesis_draft`. A section that doesn't use one of its `required_source_ids` is reported
        as a gap. `entity_ids`, `decision_ids`, `task_ids`, `depth`, `constraints` and
        `include_neighborhoods` are only recorded.
        """
        return await _synthesis_mcp_plan(
            goal=goal,
            output_type=output_type,
            audience=audience,
            depth=depth,
            seed_query=seed_query,
            project=project,
            domain=domain,
            entity_ids=entity_ids,
            decision_ids=decision_ids,
            task_ids=task_ids,
            artifact_ids=artifact_ids,
            required_sections=required_sections,
            constraints=constraints,
            max_sections=max_sections,
            include_neighborhoods=include_neighborhoods,
        )

    # =========================================================================
    # TOOL 4: synthesis_draft
    # =========================================================================

    # Saving a draft adds a memory of its own each time.
    @mcp.tool(
        title="Put a document together",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    )
    async def synthesis_draft(
        goal: str,
        output_type: SynthesisOutputKind = "documentation",
        audience: str | None = None,
        depth: SynthesisDepthKind = "standard",
        seed_query: str | None = None,
        project: str | None = None,
        domain: str | None = None,
        entity_ids: list[str] | None = None,
        decision_ids: list[str] | None = None,
        task_ids: list[str] | None = None,
        artifact_ids: list[str] | None = None,
        required_sections: list[dict[str, Any] | str] | None = None,
        constraints: list[str] | None = None,
        max_sections: int = 6,
        include_neighborhoods: bool = True,
        output_format: SynthesisArtifactKind = "markdown",
        remember: Annotated[bool, Field(description="Save the document as a memory.")] = False,
        memory_scope: Annotated[
            str,
            Field(
                description=(
                    "Who finds the saved document: `private` or `project`, as in the tool "
                    "`remember`."
                )
            ),
        ] = "private",
        scope_key: Annotated[
            str | None,
            Field(
                description="With `memory_scope` `project`: its ID, if not the one in `project`."
            ),
        ] = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Put a document together from excerpts of what Sibyl knows, each with its source.

        The arguments mean what they mean in `synthesis_plan`. No language model writes the
        document, so turn the excerpts into flowing text yourself. It is only saved with
        `remember`. The excerpts can come from memories that nobody but this account finds, so read
        a draft before you save it for the `project`.
        """
        # Only a remembering draft writes, so only that one must land whole.
        draft = uninterruptible(_synthesis_mcp_draft) if remember else _synthesis_mcp_draft
        return await draft(
            goal=goal,
            output_type=output_type,
            audience=audience,
            depth=depth,
            seed_query=seed_query,
            project=project,
            domain=domain,
            entity_ids=entity_ids,
            decision_ids=decision_ids,
            task_ids=task_ids,
            artifact_ids=artifact_ids,
            required_sections=required_sections,
            constraints=constraints,
            max_sections=max_sections,
            include_neighborhoods=include_neighborhoods,
            output_format=output_format,
            remember=remember,
            memory_scope=memory_scope,
            scope_key=scope_key,
            tags=tags,
        )

    # =========================================================================
    # TOOL 5: synthesis_verify
    # =========================================================================

    @mcp.tool(title="Check a document's sources", annotations=READ_ONLY)
    async def synthesis_verify(
        goal: str,
        output_type: SynthesisOutputKind = "documentation",
        audience: str | None = None,
        depth: SynthesisDepthKind = "standard",
        seed_query: str | None = None,
        project: str | None = None,
        domain: str | None = None,
        entity_ids: list[str] | None = None,
        decision_ids: list[str] | None = None,
        task_ids: list[str] | None = None,
        artifact_ids: list[str] | None = None,
        required_sections: list[dict[str, Any] | str] | None = None,
        constraints: list[str] | None = None,
        max_sections: int = 6,
        include_neighborhoods: bool = True,
    ) -> dict[str, Any]:
        """Say which sections of a planned document lack sources, dates or confirmed statements.

        The arguments mean what they mean in `synthesis_plan`.
        """
        return await _synthesis_mcp_verify(
            goal=goal,
            output_type=output_type,
            audience=audience,
            depth=depth,
            seed_query=seed_query,
            project=project,
            domain=domain,
            entity_ids=entity_ids,
            decision_ids=decision_ids,
            task_ids=task_ids,
            artifact_ids=artifact_ids,
            required_sections=required_sections,
            constraints=constraints,
            max_sections=max_sections,
            include_neighborhoods=include_neighborhoods,
        )
