"""Project-level authorization module.

This module implements project RBAC on top of the existing org RBAC.
It provides:
- Resolution of graph project IDs through the active auth runtime
- Project access verification through the active auth runtime
- FastAPI dependencies that hold an API key to its bindings

Inheritance rules:
- Org owner/admin: implicit project_owner on all projects
- Org member/viewer: access determined by project visibility + explicit grants
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status

from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import get_auth_context
from sibyl.persistence.auth_common import project_not_found_detail
from sibyl.persistence.auth_runtime import (
    get_project_record_by_id,
    list_accessible_project_graph_ids as list_runtime_accessible_project_graph_ids,
    verify_entity_project_access as verify_runtime_entity_project_access,
)
from sibyl_core.auth import ProjectRole
from sibyl_core.errors import EntityExistsError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_visibility import graph_row_only_reader
from sibyl_core.services.graph_write_authority import row_author, row_project


def _request_project_id(request: Request, project_id_param: str) -> str | None:
    path_value = request.path_params.get(project_id_param)
    if isinstance(path_value, str):
        return path_value

    query_value = request.query_params.get(project_id_param)
    return query_value or None


async def list_accessible_project_graph_ids(
    session: object,
    ctx: AuthContext,
) -> set[str]:
    """Get all graph project IDs the user can access.

    Used for filtering graph queries. Returns graph_project_id strings.

    Args:
        session: Database session
        ctx: Auth context with user and org info

    Returns:
        Set of accessible graph_project_id strings.
    """
    del session
    return await list_runtime_accessible_project_graph_ids(ctx) or set()


class ProjectAuthorizationError(HTTPException):
    """Structured 403 for project authorization failures.

    DEPRECATED: Use ProjectAccessDeniedError from sibyl.auth.errors instead.
    Kept for backwards compatibility.
    """

    def __init__(
        self,
        project_id: str,
        required_role: ProjectRole,
        actual_role: ProjectRole | None,
    ):
        detail = {
            "error": "project_access_denied",
            "message": f"Requires {required_role.value} access to project",
            "details": {
                "project_id": project_id,
                "required_role": required_role.value,
                "actual_role": actual_role.value if actual_role else None,
            },
        }
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


class ApiKeyProjectScopeError(ProjectAuthorizationError):
    """403 for an API key used outside the projects it is bound to.

    The message is the same whether the project exists or not.
    """

    def __init__(self) -> None:
        HTTPException.__init__(
            self, status_code=status.HTTP_403_FORBIDDEN, detail="project_scope_denied"
        )


# =============================================================================
# API-Key Narrowing for Project Administration Routes
# =============================================================================


async def resolve_graph_project_id(ctx: AuthContext, project_id: str | None) -> str | None:
    """Graph id of a project a request names by graph id or by record UUID.

    A graph id is returned as given. A UUID resolves through the project record
    in the caller's organization; a value that names no project resolves to
    None, so callers refuse an unknown project and an excluded one alike.
    """
    if not project_id:
        return None
    if project_id.startswith("project_"):
        return project_id
    if ctx.organization is None:
        return None
    try:
        project_uuid = UUID(project_id)
    except ValueError:
        return None
    try:
        project = await get_project_record_by_id(
            organization_id=ctx.organization.id,
            project_id=project_uuid,
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            return None
        raise
    return str(project.graph_project_id or "").strip() or None


async def verify_api_key_project_scope(ctx: AuthContext, project_id: str | None) -> None:
    """Refuse a bound key whose project falls outside its project binding.

    The project may be named by graph id or record UUID. Session callers and
    unbound keys pass untouched. A bound key gets the same 403 the search and
    capture routes give for a project outside its grants, whether the project
    exists or not.
    """
    allowed = ctx.api_key_project_ids
    if allowed is None:
        return
    graph_project_id = await resolve_graph_project_id(ctx, project_id)
    if graph_project_id is None or graph_project_id not in allowed:
        raise ApiKeyProjectScopeError


async def verify_api_key_project_memory_grant(ctx: AuthContext, project_id: str | None) -> None:
    """Require a memory-bound key to hold the project's memory space.

    For changes to who reaches a project's memory or where its captures land.
    Session callers and keys without a memory-space binding pass untouched.
    """
    allowed = ctx.api_key_memory_scope_keys
    if allowed is None:
        return
    graph_project_id = await resolve_graph_project_id(ctx, project_id)
    if (
        graph_project_id is None
        or api_key_memory_scope_key(MemoryScope.PROJECT.value, graph_project_id) not in allowed
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="api_key_memory_space_denied",
        )


def require_api_key_project_scope(
    project_id_param: str = "project_id",
) -> Callable[..., Awaitable[None]]:
    """Dependency form of verify_api_key_project_scope for a path or query project.

    As a router dependency it runs before any role lookup.
    """

    async def dependency(
        request: Request,
        ctx: AuthContext = Depends(get_auth_context),
    ) -> None:
        await verify_api_key_project_scope(ctx, _request_project_id(request, project_id_param))

    return dependency


def require_api_key_project_memory_grant(
    project_id_param: str = "project_id",
) -> Callable[..., Awaitable[None]]:
    """Dependency form of verify_api_key_project_memory_grant for a path or query project."""

    async def dependency(
        request: Request,
        ctx: AuthContext = Depends(get_auth_context),
    ) -> None:
        await verify_api_key_project_memory_grant(
            ctx, _request_project_id(request, project_id_param)
        )

    return dependency


# =============================================================================
# Entity-Based Authorization (for tasks, agents, etc.)
# =============================================================================


async def verify_entity_project_access(
    session: object | None,
    ctx: AuthContext,
    entity_project_id: str | None,
    *,
    required_role: ProjectRole = ProjectRole.VIEWER,
    require_existing_project: bool = False,
    only_reader: str | None = None,
) -> ProjectRole | None:
    """Verify access to an entity's project.

    For entities (tasks, agents, etc.) that have a project_id in their metadata,
    this checks if the current user has access to that project.

    Args:
        session: Database session
        ctx: Auth context
        entity_project_id: The project_id from the entity's metadata (graph_project_id)
        required_role: Minimum role required for access
        only_reader: The one person who may read the entity, when there is one;
            they may change it too, without the role

    Returns:
        The effective role if access granted, None otherwise

    Raises:
        ApiKeyProjectScopeError: If the API key is bound to other projects
        ProjectAuthorizationError: If user lacks required access
    """
    del session
    return await verify_runtime_entity_project_access(
        ctx=ctx,
        entity_project_id=entity_project_id,
        required_role=required_role,
        require_existing_project=require_existing_project,
        only_reader=only_reader,
    )


async def may_change_row(ctx: AuthContext, row: Entity) -> bool:
    """Whether the caller may save over a stored row that they wrote.

    Saving an entry again under its title edits it, so this asks the rule for
    an edit. A project without a record broke off while it was created, and
    whoever made it saves it again to finish it.

    Raises:
        EntityExistsError: If only the API key keeps its owner from the row. No
            other row is meant then, so the title is taken.
    """
    is_project = row.entity_type is EntityType.PROJECT
    project_id = row.id if is_project else row_project(row)
    try:
        await verify_entity_project_access(
            None,
            ctx,
            project_id,
            required_role=ProjectRole.CONTRIBUTOR,
            require_existing_project=True,
            # Outside a project the row is the caller's own.
            only_reader=graph_row_only_reader(row) if project_id else row_author(row),
        )
    except ApiKeyProjectScopeError as exc:
        raise EntityExistsError(f"A {row.entity_type.value} with this title exists") from exc
    except ProjectAuthorizationError:
        return False
    except HTTPException as exc:
        if exc.status_code != status.HTTP_404_NOT_FOUND:
            raise
        return is_project and row_author(row) == str(ctx.user.id)
    return True


def role_to_retire(ctx: AuthContext, row: Entity) -> ProjectRole:
    """The role that taking a stored row out of recall needs. Its author needs only an editor's."""
    author = ctx.user is not None and row_author(row) == str(ctx.user.id)
    return ProjectRole.CONTRIBUTOR if author else ProjectRole.MAINTAINER


async def may_retire_row(ctx: AuthContext, row: Entity) -> bool:
    """Whether the caller could take a stored row out of recall by an edit.

    Outside a project the organization's owner and admins hold every role.
    """
    try:
        await verify_entity_project_access(
            None,
            ctx,
            row_project(row),
            required_role=role_to_retire(ctx, row),
            require_existing_project=True,
            only_reader=graph_row_only_reader(row),
        )
    except HTTPException as exc:
        if exc.status_code not in {status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND}:
            raise
        return False
    return True


async def require_readable_project(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
) -> None:
    """Dependency for routes that describe the path's project to its readers.

    A project the caller may not open gets the answer for one that does not
    exist, so neither its people nor its existence show.
    """
    project_id = _request_project_id(request, "project_id")
    graph_project_id = await resolve_graph_project_id(ctx, project_id)
    absent = HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=project_not_found_detail(project_id)
    )
    if graph_project_id is None:
        raise absent
    try:
        await verify_entity_project_access(
            None, ctx, graph_project_id, require_existing_project=True
        )
    except ProjectAuthorizationError as exc:
        raise absent from exc
