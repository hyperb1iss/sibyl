"""Authenticated MCP caller context and project-scope resolution."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property

import structlog
from mcp.server.auth.middleware.auth_context import get_access_token

from sibyl.auth.mcp_auth import (
    effective_api_key_scopes,
    insufficient_mcp_scope_message,
    mcp_scopes_allow,
)
from sibyl.mcp_tools.contracts import PROJECT_REQUIRED_TO_SAVE, ToolRefusedError
from sibyl.persistence.auth_runtime import (
    InvalidAuthClaimsError,
    UserNotFoundError,
    authenticate_api_key,
    list_accessible_project_graph_ids,
    resolve_auth_context,
    resolve_project_graph_grants,
)
from sibyl_core.auth import ProjectRole
from sibyl_core.auth.context import AuthContext, MemoryPolicyContext

log = structlog.get_logger()


@dataclass(frozen=True)
class McpContext:
    """Context extracted from MCP authentication token."""

    org_id: str
    user_id: str | None = None
    scopes: list[str] | None = None
    api_key_id: str | None = None
    # API key project restrictions (None = all, list = only these)
    api_key_project_ids: list[str] | None = None
    api_key_memory_space_ids: list[str] | None = None
    api_key_memory_scope_keys: list[str] | None = None
    org_role: str | None = None
    delegated_authority: str | None = None
    agent_id: str | None = None
    # True when the caller authenticated with an API key. Scope enforcement is
    # an API-key concern on both surfaces: user sessions carry no scope claim,
    # and REST gates scopes only on its own API-key branch.
    is_api_key: bool = False
    accessible_teams: frozenset[str] = frozenset()
    accessible_delegations: frozenset[str] = frozenset()
    # The resolved principal authority this context was built from. Grants
    # reuse it so a tool call resolves the principal once, not once here and
    # again inside the project read. It is derived state, so it stays out of
    # equality.
    authority: AuthContext | None = field(default=None, compare=False, repr=False)

    @cached_property
    def project_grants(self) -> asyncio.Task[tuple[frozenset[str], frozenset[str]]]:
        """Share one authorization read among consumers of this request context."""
        return asyncio.create_task(
            resolve_project_graph_grants(
                user_id=self.user_id or "",
                org_id=self.org_id,
                scopes=self.scopes,
                api_key_project_ids=self.api_key_project_ids,
                authority=self.authority,
            )
        )

    def to_memory_policy_context(
        self,
        *,
        memory_space: str | None = None,
        scope_key: str | None = None,
        project_id: str | None = None,
        accessible_projects: Iterable[str] | None = None,
        accessible_teams: Iterable[str] | None = None,
        accessible_delegations: Iterable[str] | None = None,
        source_surface: str = "mcp",
    ) -> MemoryPolicyContext:
        return MemoryPolicyContext(
            actor_user_id=self.user_id,
            organization_id=self.org_id,
            organization_role=self.org_role,
            accessible_projects=frozenset(str(value) for value in accessible_projects)
            if accessible_projects is not None
            else None,
            accessible_teams=frozenset(str(value) for value in accessible_teams)
            if accessible_teams is not None
            else self.accessible_teams,
            accessible_delegations=frozenset(str(value) for value in accessible_delegations)
            if accessible_delegations is not None
            else self.accessible_delegations,
            delegated_authority=self.delegated_authority,
            agent_id=self.agent_id,
            project_id=project_id,
            memory_space=memory_space,
            scope_key=scope_key,
            source_surface=source_surface,
        )


async def _resolve_principal_authority(
    *, user_id: str, org_id: str, scopes: list[str] | None
) -> AuthContext | None:
    try:
        ctx = await resolve_auth_context(
            claims={"sub": user_id, "org": org_id, "scopes": scopes or []}
        )
    except (InvalidAuthClaimsError, UserNotFoundError):
        return None
    if ctx.user_id != user_id or ctx.organization_id != org_id or ctx.org_role is None:
        return None
    return ctx


async def get_context() -> McpContext | None:
    """Extract full context (org_id, user_id, scopes) from MCP token.

    Returns:
        McpContext if authenticated, None otherwise.
    """
    token = get_access_token()
    if token is None:
        return None

    raw = token.token
    if not raw:
        return None

    # API Key authentication. The SDK's bearer backend already authenticated
    # this request through the OAuth provider; reuse its result when the token
    # carries one, and only run the KDF and scope reads for a bare token.
    if raw.startswith("sk_"):
        auth = getattr(token, "api_key_auth", None)
        if auth is None:
            auth = await authenticate_api_key(raw)
        if auth:
            # Convert project UUIDs to graph IDs (strings)
            project_ids = (
                [str(pid) for pid in auth.project_ids] if auth.project_ids is not None else None
            )
            org_id = str(auth.organization_id)
            user_id = str(auth.user_id)
            authority = await _resolve_principal_authority(
                user_id=user_id, org_id=org_id, scopes=auth.scopes
            )
            if authority is None or authority.org_role is None:
                return None
            org_role = authority.org_role.value
            return McpContext(
                org_id=org_id,
                user_id=user_id,
                scopes=auth.scopes,
                api_key_id=str(auth.api_key_id),
                api_key_project_ids=project_ids,
                api_key_memory_space_ids=[
                    str(memory_space_id)
                    for memory_space_id in getattr(auth, "memory_space_ids", None) or []
                ]
                if getattr(auth, "memory_space_ids", None) is not None
                else None,
                api_key_memory_scope_keys=[
                    memory_space.policy_key
                    for memory_space in getattr(auth, "memory_spaces", None) or []
                ]
                if getattr(auth, "memory_spaces", None) is not None
                else None,
                org_role=org_role,
                accessible_teams=authority.accessible_teams,
                accessible_delegations=authority.accessible_delegations,
                is_api_key=True,
                authority=authority,
            )
        return None

    # JWT authentication
    claims = getattr(token, "jwt_claims", None)
    if claims is None:
        from sibyl.auth.jwt import JwtError, verify_access_token

        try:
            claims = verify_access_token(raw)
        except JwtError:
            return None

    org_id = claims.get("org")
    user_id = claims.get("sub")

    if org_id:
        log.debug("mcp_context", org_id=org_id, user_id=user_id)
        authority = await _resolve_principal_authority(
            user_id=str(user_id or ""), org_id=str(org_id), scopes=claims.get("scopes")
        )
        if authority is None or authority.org_role is None:
            return None
        org_role = authority.org_role.value
        return McpContext(
            org_id=str(org_id),
            user_id=str(user_id) if user_id else None,
            scopes=claims.get("scopes"),
            org_role=org_role,
            accessible_teams=authority.accessible_teams,
            accessible_delegations=authority.accessible_delegations,
            authority=authority,
        )
    return None


async def optional_org_id() -> str | None:
    """Extract the organization ID when the caller presents a usable credential.

    Health reporting works without an org, so an anonymous caller gets None
    rather than an error. A credential that is presented still has to clear the
    read gate: failing scopes are refused, not silently downgraded to anonymous.

    Returns:
        The organization ID string if authenticated and org-scoped, None otherwise.
    """
    ctx = await get_context()
    if ctx is None:
        return None
    authorize_scope(ctx, write=False)
    return ctx.org_id


def authorize_scope(ctx: McpContext, *, write: bool) -> None:
    """Enforce API-key scopes for an MCP tool call.

    Raises:
        ToolRefusedError: If the key lacks the scope this tool requires.
    """
    if not ctx.is_api_key:
        return
    scopes = effective_api_key_scopes(ctx.scopes)
    if mcp_scopes_allow(scopes, write=write):
        return
    log.warning(
        "mcp_insufficient_scope",
        org_id=ctx.org_id,
        write=write,
        scopes=sorted(scopes),
    )
    raise ToolRefusedError(insufficient_mcp_scope_message(scopes, write=write))


def refuse_bound_key(ctx: McpContext, action: str) -> None:
    """Refuse an API key narrowed to projects or memory spaces, as REST does.

    Raises:
        ToolRefusedError: If the key is narrowed. ``action`` says what was refused.
    """
    if ctx.api_key_project_ids is None and ctx.api_key_memory_space_ids is None:
        return
    raise ToolRefusedError(f"{action} needs a session or an unrestricted API key.")


async def require_context(*, write: bool = False) -> McpContext:
    """Require full MCP context including user_id.

    Args:
        write: True when the caller is about to mutate state, which demands the
            `api:write` scope from any key that carries granular REST scopes.

    Raises:
        ToolRefusedError: If no context is available or its scopes are insufficient.

    Returns:
        McpContext with org_id and user_id.
    """
    ctx = await get_context()
    if not ctx:
        raise ToolRefusedError(
            "Organization context required. Authenticate with an org-scoped token."
        )
    authorize_scope(ctx, write=write)
    if write and ctx.org_role not in {"owner", "admin", "member"}:
        raise ToolRefusedError("organization_write_forbidden")
    return ctx


async def get_accessible_projects(ctx: McpContext) -> set[str] | None:
    """Get project IDs the user can access based on their permissions.

    Combines user permissions with API key project restrictions (if any).

    Returns:
        Set of accessible project graph IDs, or None if no filtering needed (admin).
    """
    if not ctx.user_id:
        # No user context - can't filter by user permissions
        # But still enforce API key restrictions if present
        if ctx.api_key_project_ids is not None:
            return set(ctx.api_key_project_ids)
        return None

    readable, _ = await ctx.project_grants
    return set(readable)


async def resolve_project_scope(
    ctx: McpContext,
    project: str | None,
    *,
    require_project_when_restricted: bool = False,
) -> set[str] | None:
    """Resolve accessible project scope for MCP tools."""
    accessible_projects = await get_accessible_projects(ctx)
    if accessible_projects is None:
        if project:
            return {project}
        return None
    if project:
        if project not in accessible_projects:
            raise ToolRefusedError(f"Project access denied: {project}")
        return {project}
    if require_project_when_restricted:
        raise ToolRefusedError(PROJECT_REQUIRED_TO_SAVE)
    return accessible_projects


async def require_org_id() -> str:
    """Require organization ID from MCP context.

    Raises:
        ToolRefusedError: If no organization context is available.

    Returns:
        The organization ID string.
    """
    ctx = await require_context()
    return ctx.org_id


async def get_writable_projects(ctx: McpContext) -> set[str]:
    """Resolve project write roles within the credential project restriction."""
    if not ctx.user_id:
        return set()
    _, writable = await ctx.project_grants
    return set(writable)


async def get_maintained_projects(ctx: McpContext) -> set[str]:
    """Resolve project maintainer grants within the credential project restriction."""
    if not ctx.user_id:
        return set()
    authority = ctx.authority or await _resolve_principal_authority(
        user_id=ctx.user_id, org_id=ctx.org_id, scopes=ctx.scopes
    )
    if authority is None:
        return set()
    maintained = await list_accessible_project_graph_ids(
        authority, required_role=ProjectRole.MAINTAINER
    )
    if ctx.api_key_project_ids is not None:
        maintained &= set(ctx.api_key_project_ids)
    return maintained
