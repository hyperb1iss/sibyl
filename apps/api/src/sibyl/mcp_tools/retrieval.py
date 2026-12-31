"""Retrieval and graph-navigation MCP tools."""

from dataclasses import asdict, replace
from typing import Annotated, Any, Literal

import structlog
from mcp.server import MCPServer
from pydantic import Field

import sibyl.mcp_tools.context as mcp_context
import sibyl.mcp_tools.policy as mcp_policy
from sibyl.api.context_audit import log_context_pack_audit
from sibyl.mcp_tools import serialization
from sibyl.mcp_tools.contracts import (
    AFTER_CONTEXT,
    PROJECT_REQUIRED_TO_READ,
    READ_ONLY,
    AllProjects,
    ContextIntentName,
    ProgrammingLanguage,
    ProjectToRead,
    RelationshipTypes,
    TaskStatuses,
    ToolRefusedError,
)
from sibyl.services.recall_limits import (
    RecallConcurrencyLimitExceededError,
    recall_concurrency_slot,
)
from sibyl_core.auth.memory_policy import MemoryPolicyAction
from sibyl_core.tools.context import DEFAULT_MARKDOWN_TOKEN_BUDGET, render_context_pack
from sibyl_core.tools.traverse import (
    DEFAULT_EXPAND_LIMIT,
    DEFAULT_NEIGHBOR_CONTENT_MAX_CHARS,
    DEFAULT_SLICE_CONTENT_MAX_CHARS,
    DEFAULT_SLICE_WINDOW,
    DEFAULT_TRAVERSAL_DEPTH,
)

log = structlog.get_logger()


async def compile_context_pack(
    *,
    goal: str,
    intent: ContextIntentName,
    layer: Literal["wake", "recall", "deep_search"],
    domain: str | None,
    project: str | None,
    agent_id: str | None,
    limit: int,
    include_related: bool,
    related_limit: int,
    audit: bool = False,
    markdown_token_budget: int | None = DEFAULT_MARKDOWN_TOKEN_BUDGET,
    all_projects: bool = False,
) -> dict[str, Any]:
    from sibyl_core.tools.core import (
        compile_context as _compile_context,
        context_pack_to_dict,
    )

    ctx = await mcp_context.require_context()
    # Credentials are checked first, so an unauthorized caller learns nothing
    # from the scope rule. A pack then reads one project unless every project
    # was asked for by name.
    if project is None and not all_projects:
        raise ToolRefusedError(PROJECT_REQUIRED_TO_READ)
    accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
    memory_scope = "project" if project else "private"
    scope_key = project
    if not mcp_policy.context_pack_scope_allowed(
        ctx,
        project=project,
        accessible_projects=accessible_projects,
    ):
        mcp_policy.deny_api_key_memory_scope(
            ctx=ctx,
            action=MemoryPolicyAction.READ,
            memory_scope=memory_scope,
            scope_key=scope_key,
            surface="mcp_context",
        )
    if ctx.user_id is None:
        raise ToolRefusedError("User context required for recall.")
    try:
        async with recall_concurrency_slot(
            organization_id=ctx.org_id,
            user_id=ctx.user_id,
            organization_role=ctx.org_role,
        ):
            pack = await _compile_context(
                goal=goal,
                intent=intent,
                layer=layer,
                domain=domain,
                project=project,
                accessible_projects=accessible_projects,
                readable_projects=await mcp_context.get_accessible_projects(ctx),
                accessible_teams=set(ctx.accessible_teams),
                accessible_delegations=set(ctx.accessible_delegations),
                principal_id=ctx.user_id,
                agent_id=agent_id,
                limit=limit,
                include_related=include_related,
                related_limit=related_limit,
                audit=audit,
                organization_id=ctx.org_id,
                allowed_memory_scope_keys=set(ctx.api_key_memory_scope_keys)
                if ctx.api_key_memory_scope_keys is not None
                else None,
            )
    except RecallConcurrencyLimitExceededError as exc:
        raise ToolRefusedError("recall_concurrency_limit_exceeded") from exc
    pack = replace(pack, usage_hint=AFTER_CONTEXT)
    payload = context_pack_to_dict(pack)
    rendered = render_context_pack(pack, token_budget=markdown_token_budget)
    payload["markdown"] = rendered.markdown
    payload["render_receipt"] = asdict(rendered.receipt)
    await log_context_pack_audit(
        user_id=ctx.user_id,
        organization_id=ctx.org_id,
        pack=pack,
        project=project,
        accessible_projects=accessible_projects,
        source_surface="mcp_context",
        agent_id=agent_id,
        limit=limit,
        include_related=include_related,
        related_limit=related_limit,
    )
    return payload


def register_retrieval_tools(mcp: MCPServer) -> None:
    """Register search, context, and graph-navigation tools."""

    @mcp.tool(title="Search memories and documents", annotations=READ_ONLY)
    async def search(
        query: Annotated[
            str, Field(description="Plain words, or an exact string such as an error code.")
        ],
        types: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Only these kinds, such as decision, rule, procedure, episode, "
                    "error_pattern or task. `document` finds pages of documentation."
                )
            ),
        ] = None,
        language: ProgrammingLanguage = None,
        category: str | None = None,
        status: TaskStatuses = None,
        project: ProjectToRead = None,
        source: Annotated[
            str | None, Field(description="Entries imported from the source with this ID.")
        ] = None,
        source_id: Annotated[
            str | None, Field(description="Documents from the source with this ID.")
        ] = None,
        source_name: Annotated[
            str | None, Field(description="Documents whose source has this in its name.")
        ] = None,
        assignee: str | None = None,
        since: Annotated[
            str | None,
            Field(description="Made since: an age such as 24h, 7d or 2w, or an ISO date."),
        ] = None,
        limit: Annotated[int, Field(description="1 to 50.")] = 10,
        include_content: bool = True,
        content_max_chars: Annotated[
            int, Field(description="Length of each preview, up to 50000.")
        ] = 500,
        include_documents: bool = True,
        include_graph: bool = True,
        use_enhanced: Annotated[
            bool, Field(description="Combine meaning, keywords and links.")
        ] = True,
        boost_recent: bool = True,
        temporal_decay_days: Annotated[
            float | None,
            Field(description="Age in days at which the boost for recent ones has fallen to 37%."),
        ] = None,
        all_projects: AllProjects = False,
    ) -> dict[str, Any]:
        """Find one particular thing: an error message, a name, a decision, a document.

        For a question about the past, or before you start something, `context` gathers more.

        `content` is a preview, `content_max_chars` long, and nothing marks where it was cut.
        Before you rely on a result, read it in full with
        `fetch_slice(entity_id="<id>", window=64, content_max_chars=50000)`. A document can't be
        opened that way: search again with a higher `content_max_chars`. `score` only orders the
        results of one search. `metadata.raw_memory_id` is the ID that corrects a memory, and so is
        the `id` if it starts with `raw_memory:`.
        """
        from sibyl_core.tools.core import search as _search

        # Get full context from authenticated MCP session
        ctx = await mcp_context.require_context()
        if not project and not all_projects:
            raise ToolRefusedError(PROJECT_REQUIRED_TO_READ)
        if project is not None and all_projects:
            raise ToolRefusedError("Choose project or all_projects, not both.")
        accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
        api_key_memory_scope_keys = ctx.api_key_memory_scope_keys

        result = await _search(
            query=query,
            types=types,
            language=language,
            category=category,
            status=status,
            project=project,
            accessible_projects=accessible_projects,
            readable_projects=await mcp_context.get_accessible_projects(ctx),
            accessible_teams=set(ctx.accessible_teams),
            accessible_delegations=set(ctx.accessible_delegations),
            source=source,
            source_id=source_id,
            source_name=source_name,
            assignee=assignee,
            since=since,
            limit=limit,
            include_content=include_content,
            content_max_chars=content_max_chars,
            include_documents=include_documents,
            include_graph=include_graph,
            use_enhanced=use_enhanced,
            boost_recent=boost_recent,
            temporal_decay_days=temporal_decay_days,
            organization_id=ctx.org_id,
            principal_id=getattr(ctx, "user_id", None),
            allowed_memory_scope_keys=(
                set(api_key_memory_scope_keys) if api_key_memory_scope_keys is not None else None
            ),
        )
        payload = serialization.to_dict(result)
        payload["filters"]["scope"] = "project" if project else "all_projects"
        payload["filters"]["project"] = project
        return payload

    @mcp.tool(title="Gather what is known", annotations=READ_ONLY)
    async def context(
        goal: Annotated[
            str, Field(description="What you are about to do, or the question, in plain words.")
        ],
        intent: Annotated[
            ContextIntentName,
            Field(description="Decides which sections come back, and their order."),
        ] = "build",
        layer: Annotated[
            Literal["wake", "recall", "deep_search"],
            Field(description="How much: `wake` up to 8 entries, `recall` 24, `deep_search` 50."),
        ] = "recall",
        domain: Annotated[str | None, Field(description="A subject area to favor.")] = None,
        project: ProjectToRead = None,
        agent_id: Annotated[
            str | None, Field(description="Also read the diary that this agent keeps.")
        ] = None,
        limit: Annotated[int, Field(description="Entries, no more than `layer` allows.")] = 24,
        include_related: bool = True,
        related_limit: Annotated[
            int, Field(description="Linked entries for each entry, 0 to 5.")
        ] = 3,
        audit: Annotated[bool, Field(description="Return all metadata.")] = False,
        markdown_token_budget: Annotated[
            int | None,
            Field(
                description=(
                    "Rough size of `markdown`, null for no limit. `sections` keeps everything."
                )
            ),
        ] = DEFAULT_MARKDOWN_TOKEN_BUDGET,
        all_projects: AllProjects = False,
    ) -> dict[str, Any]:
        """Gather decisions, rules, tasks and memories about a goal or a question.

        Call this first: before you answer a question about the past, and before you start work
        that others may have touched. `sections` holds the entries, and `markdown` is a shorter
        version of the same. Unlike in `search`, `content` isn't cut down to a preview. An entry of
        the type `passage` is a piece of a longer memory: `fetch_slice` reads around it.

        `metadata.raw_memory_id` is the ID that corrects a memory, and so is the `id` if it starts
        with `raw_memory:`. One memory can come back twice, under such an ID and under one like
        `decision_...`. That is not a duplicate.
        """
        return await compile_context_pack(
            goal=goal,
            intent=intent,
            layer=layer,
            domain=domain,
            project=project,
            agent_id=agent_id,
            limit=limit,
            include_related=include_related,
            related_limit=related_limit,
            audit=audit,
            markdown_token_budget=markdown_token_budget,
            all_projects=all_projects,
        )

    @mcp.tool(title="List entries and their links", annotations=READ_ONLY)
    async def explore(
        mode: Annotated[
            Literal["list", "related", "traverse", "dependencies"],
            Field(description="`traverse` does the same as `related`."),
        ] = "list",
        types: Annotated[
            list[str] | None,
            Field(
                description=(
                    "For `list`: the kinds to list, such as project, epic, task or decision. "
                    "Without it, only patterns, rules, templates and topics are listed."
                )
            ),
        ] = None,
        entity_id: Annotated[
            str | None, Field(description="Where to start, in every mode but `list`.")
        ] = None,
        relationship_types: RelationshipTypes = None,
        language: ProgrammingLanguage = None,
        category: str | None = None,
        project: Annotated[
            str | None, Field(description="Only entries of the project with this ID.")
        ] = None,
        status: TaskStatuses = None,
        limit: Annotated[int, Field(description="1 to 1000.")] = 50,
    ) -> dict[str, Any]:
        """List entries by kind, or see what one entry is linked to.

        - Projects: `explore(mode="list", types=["project"])`
        - Open tasks: `explore(mode="list", types=["task"], status="todo,doing,blocked,review")`
        - What an entry is linked to: `explore(mode="related", entity_id="decision_...")`
        - What has to be done before a task: `explore(mode="dependencies", entity_id="task_...")`

        For links of links, use `expand_neighbors`. An ID that names nothing, or an entry that
        this account may not open, gives an empty list. Archived tasks are left out.
        """
        from sibyl_core.tools.core import explore as _explore

        # Get full context from authenticated MCP session
        ctx = await mcp_context.require_context()
        accessible_projects = await mcp_context.get_accessible_projects(ctx)
        if entity_id:
            (entity_id,) = await mcp_policy.entry_ids(ctx, [entity_id])

        api_key_memory_scope_keys = ctx.api_key_memory_scope_keys
        result = await _explore(
            mode=mode,
            types=types,
            entity_id=entity_id,
            relationship_types=relationship_types,
            language=language,
            category=category,
            project=project,
            accessible_projects=accessible_projects,
            accessible_teams=set(ctx.accessible_teams),
            accessible_delegations=set(ctx.accessible_delegations),
            status=status,
            limit=limit,
            organization_id=ctx.org_id,
            principal_id=getattr(ctx, "user_id", None),
            allowed_memory_scope_keys=(
                set(api_key_memory_scope_keys) if api_key_memory_scope_keys is not None else None
            ),
        )
        return serialization.to_dict(result)

    # =========================================================================
    # TOOL 7: expand_neighbors
    # =========================================================================

    @mcp.tool(title="Follow links further", annotations=READ_ONLY)
    async def expand_neighbors(
        entity_ids: Annotated[list[str], Field(description="Where to start, at most 8.")],
        relationship_types: RelationshipTypes = None,
        types: Annotated[
            list[str] | None,
            Field(description="Return only these kinds. Links still lead through the others."),
        ] = None,
        depth: Annotated[
            int, Field(description="How many links away, 1 to 3. Start with 1.")
        ] = DEFAULT_TRAVERSAL_DEPTH,
        limit: Annotated[int, Field(description="1 to 24.")] = DEFAULT_EXPAND_LIMIT,
        content_max_chars: Annotated[
            int, Field(description="Length of each preview.")
        ] = DEFAULT_NEIGHBOR_CONTENT_MAX_CHARS,
        include_incoming: Annotated[
            bool,
            Field(
                description=(
                    "Also follow links that point at the start, as passages do. SUPPORTS, REQUIRES "
                    "and DECIDES are only followed forwards."
                )
            ),
        ] = True,
        project: Annotated[
            str | None, Field(description="Stay inside the project with this ID.")
        ] = None,
    ) -> dict[str, Any]:
        """Find what is linked to entries that you already have, up to three links away.

        `search` or `context` comes first, and often is enough. Widen at most twice and then
        answer, since a third round rarely finds more. The neighbors are previews, with the
        strongest links first. `truncated` says that there were more, and `unresolved` lists the
        IDs that name nothing or an entry that this account may not open.
        """
        from sibyl_core.tools.core import expand_neighbors as _expand_neighbors

        ctx = await mcp_context.require_context()
        accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
        api_key_memory_scope_keys = ctx.api_key_memory_scope_keys
        result = await _expand_neighbors(
            await mcp_policy.entry_ids(ctx, entity_ids),
            organization_id=ctx.org_id,
            relationship_types=relationship_types,
            types=types,
            depth=depth,
            limit=limit,
            content_max_chars=content_max_chars,
            include_incoming=include_incoming,
            principal_id=getattr(ctx, "user_id", None),
            accessible_projects=accessible_projects,
            accessible_teams=set(ctx.accessible_teams),
            accessible_delegations=set(ctx.accessible_delegations),
            allowed_memory_scope_keys=(
                set(api_key_memory_scope_keys) if api_key_memory_scope_keys is not None else None
            ),
        )
        return serialization.to_dict(result)

    # =========================================================================
    # TOOL 8: fetch_slice
    # =========================================================================

    @mcp.tool(title="Read a memory in full", annotations=READ_ONLY)
    async def fetch_slice(
        entity_id: Annotated[
            str, Field(description="The ID of a memory or a task, as another answer has it.")
        ],
        window: Annotated[
            int, Field(description="Passages to return, 1 to 64.")
        ] = DEFAULT_SLICE_WINDOW,
        content_max_chars: Annotated[
            int, Field(description="Limit for the whole text, up to 50000.")
        ] = DEFAULT_SLICE_CONTENT_MAX_CHARS,
        project: Annotated[
            str | None, Field(description="Read only inside the project with this ID.")
        ] = None,
    ) -> dict[str, Any]:
        """Read one memory or task, in full or around one passage.

        `search` returns previews, so open a result here before you rely on it. For the whole
        text, pass `window=64` and `content_max_chars=50000`. Long memories are cut into passages:
        with the ID of a passage, the window centers on it, otherwise it starts at the beginning.
        `covers_parent: true` says that this is the whole text, and `truncated` that a passage was
        cut at `content_max_chars`. Cite `parent_id`, because the IDs of passages change when their
        memory does.
        """
        from sibyl_core.tools.core import fetch_slice as _fetch_slice

        ctx = await mcp_context.require_context()
        accessible_projects = await mcp_context.resolve_project_scope(ctx, project)
        api_key_memory_scope_keys = ctx.api_key_memory_scope_keys
        (entry_id,) = await mcp_policy.entry_ids(ctx, [entity_id])
        try:
            result = await _fetch_slice(
                entry_id,
                organization_id=ctx.org_id,
                window=window,
                content_max_chars=content_max_chars,
                principal_id=getattr(ctx, "user_id", None),
                accessible_projects=accessible_projects,
                accessible_teams=set(ctx.accessible_teams),
                accessible_delegations=set(ctx.accessible_delegations),
                allowed_memory_scope_keys=(
                    set(api_key_memory_scope_keys)
                    if api_key_memory_scope_keys is not None
                    else None
                ),
            )
        except KeyError as exc:
            # Missing and unreadable memories raise the same error on purpose.
            refusal = f"Entity not found: {entity_id}"
            if mcp_policy.may_name_a_memory(entity_id):
                # A memory can be there without an entry of its own to open.
                refusal += ". If that is the ID of a memory, look for its title with `context`."
            raise ToolRefusedError(refusal) from exc
        return serialization.to_dict(result)
