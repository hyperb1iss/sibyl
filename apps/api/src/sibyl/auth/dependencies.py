"""FastAPI auth dependencies."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status

from sibyl.auth.api_key_common import ApiKeyAuth
from sibyl.auth.context import AuthContext
from sibyl.auth.http import select_access_token
from sibyl.auth.jwt import JwtError, verify_access_token
from sibyl.auth.middleware import JWT_CHECKED_STATE_ATTR
from sibyl.config import settings
from sibyl.persistence.auth_runtime import (
    InvalidAuthClaimsError,
    SuspendedPrincipalError,
    UserNotFoundError,
    authenticate_api_key,
    get_server_instance_id,
    get_user_by_id,
    reset_server_instance_id_cache,
    resolve_auth_context,
    validate_access_session,
)
from sibyl_core.ai.llm.budget import set_llm_budget_context
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.backends.surreal.connection import SurrealConnectTimeout

_logger = logging.getLogger(__name__)

# API key scope enforcement for REST.
#
# API keys are intended for least-privilege automation. For REST usage, we enforce:
# - Safe methods (GET/HEAD/OPTIONS): require api:read OR api:write
# - Mutating methods: require api:write
_SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_REST_READ_SCOPES = frozenset({"api:read", "api:write"})
_REST_WRITE_SCOPE = "api:write"
_VALIDATED_AUTH_CLAIMS_ATTR = "validated_auth_claims"

# Security warning at startup if auth is disabled
if settings.disable_auth:
    _logger.warning(
        "SECURITY WARNING: Authentication is DISABLED (SIBYL_DISABLE_AUTH=true). "
        "This should only be used for local development. Environment: %s",
        settings.environment,
    )


def _is_rest_request(request: Request) -> bool:
    return request.url.path.startswith("/api/")


def _api_key_allows_rest(*, scopes: list[str], method: str) -> bool:
    normalized = {s.strip() for s in scopes if str(s).strip()}
    if method.upper() in _SAFE_HTTP_METHODS:
        return bool(normalized & _REST_READ_SCOPES)
    return _REST_WRITE_SCOPE in normalized


def _insufficient_api_scope(*, scopes: list[str], method: str) -> HTTPException:
    expected = "api:read or api:write" if method.upper() in _SAFE_HTTP_METHODS else "api:write"
    actual = ", ".join(scope for scope in scopes if scope.strip()) or "none"
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "insufficient_api_scope",
            "message": "Request is missing required REST scope.",
            "remediation": "Use a REST scope that matches this request.",
            "details": {
                "expected": expected,
                "actual": actual,
            },
        },
    )


def _api_key_claims(auth: ApiKeyAuth, *, scopes: list[str]) -> dict[str, object]:
    claims: dict[str, object] = {
        "sub": str(auth.user_id),
        "org": str(auth.organization_id),
        "typ": "api_key",
        "api_key_id": str(auth.api_key_id),
        "scopes": scopes,
    }
    if auth.project_ids is not None:
        claims["api_key_project_ids"] = [str(project_id) for project_id in auth.project_ids]
    if auth.memory_space_ids is not None:
        claims["api_key_memory_space_ids"] = [
            str(memory_space_id) for memory_space_id in auth.memory_space_ids
        ]
    if auth.memory_spaces is not None:
        claims["api_key_memory_scope_keys"] = [space.policy_key for space in auth.memory_spaces]
    return claims


def _auth_storage_unavailable(error: TimeoutError) -> HTTPException:
    """Return the 503 for an auth store that could not answer in time.

    A connect timeout says the API could not open a socket, which is a
    different fault from a store that answered too slowly, so it gets its own
    wording. Neither detail carries internals.
    """
    detail = (
        "Authentication storage connection timed out"
        if isinstance(error, SurrealConnectTimeout)
        else "Authentication storage temporarily unavailable"
    )
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


async def resolve_claims(
    request: Request, _session: object | None = None
) -> dict[str, object] | None:
    cached_claims = getattr(request.state, _VALIDATED_AUTH_CLAIMS_ATTR, None)
    if isinstance(cached_claims, dict):
        return cast("dict[str, object]", cached_claims)

    claims = getattr(request.state, "jwt_claims", None)

    token = select_access_token(
        authorization=request.headers.get("authorization"),
        cookie_token=request.cookies.get("sibyl_access_token"),
    )
    if token:
        verified_claims = None if token.startswith("sk_") else claims
        if (
            verified_claims is None
            and not token.startswith("sk_")
            and not getattr(request.state, JWT_CHECKED_STATE_ATTR, False)
        ):
            try:
                verified_claims = verify_access_token(token)
            except JwtError:
                verified_claims = None
        if verified_claims is not None:
            try:
                if await validate_access_session(token):
                    resolved_claims = cast("dict[str, object]", verified_claims)
                    setattr(request.state, _VALIDATED_AUTH_CLAIMS_ATTR, resolved_claims)
                    return resolved_claims
            except TimeoutError as e:
                raise _auth_storage_unavailable(e) from e
            return None

        if token.startswith("sk_"):
            # API keys hit the same auth pool as a session, so they owe the
            # caller the same 503 rather than an unhandled timeout.
            try:
                auth = await authenticate_api_key(token)
            except TimeoutError as e:
                raise _auth_storage_unavailable(e) from e
            if auth:
                scopes = list(auth.scopes or [])
                if _is_rest_request(request) and not _api_key_allows_rest(
                    scopes=scopes, method=request.method
                ):
                    raise _insufficient_api_scope(scopes=scopes, method=request.method)
                api_key_claims = _api_key_claims(auth, scopes=scopes)
                setattr(request.state, _VALIDATED_AUTH_CLAIMS_ATTR, api_key_claims)
                return api_key_claims

        return None

    return cast("dict[str, object] | None", claims)


async def get_current_user(
    request: Request,
) -> AuthUser:
    claims = await resolve_claims(request)
    if not claims:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    try:
        user_id = UUID(str(claims.get("sub", "")))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from e

    cached_ctx = getattr(request.state, "auth_context", None)
    cached_user = getattr(cached_ctx, "user", None)
    if getattr(cached_user, "id", None) == user_id:
        await _validate_replay_server_instance(request)
        return cast("AuthUser", cached_user)

    if cached_ctx is not None:
        request.state.auth_context = None

    if claims.get("org"):
        return (await build_auth_context(request)).user

    try:
        user = await get_user_by_id(user_id)
    except TimeoutError as e:
        raise _auth_storage_unavailable(e) from e
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    await _validate_replay_server_instance(request)
    return user


async def get_current_organization(
    request: Request,
) -> AuthOrganization:
    ctx = await build_auth_context(request)
    if ctx.organization is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
    return ctx.organization


async def get_current_org_role(
    request: Request,
) -> OrganizationRole:
    ctx = await build_auth_context(request)
    if ctx.org_role is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member")
    return ctx.org_role


def require_org_role(*allowed: OrganizationRole):
    async def _check_role(role: OrganizationRole = Depends(get_current_org_role)) -> None:
        if role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    async def _noop() -> None:
        pass

    if settings.disable_auth:
        return _noop
    return _check_role


async def _validate_replay_server_instance(request: Request) -> None:
    expected = request.headers.get("X-Sibyl-Server-Instance")
    if expected is None or request.method.upper() in _SAFE_HTTP_METHODS:
        return
    if getattr(request.state, "replay_server_instance_validated", False):
        return
    if expected != await get_server_instance_id():
        # The identity is cached per process and a full archive restore in
        # another process replaces it. A mismatch is the one signal that the
        # cache may be stale, so re-read it once before refusing the replay:
        # a client stamped with the restored identity is accepted and the
        # cache heals, while a genuinely foreign stamp still gets the 409.
        reset_server_instance_id_cache()
        if expected != await get_server_instance_id():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": "replay_identity_mismatch",
                    "message": "The server data instance changed. The write was not applied.",
                    "remediation": "Verify the destination before recovering this pending write.",
                },
            )
    request.state.replay_server_instance_validated = True


async def build_auth_context(
    request: Request,
    session=None,
) -> AuthContext:
    """Build AuthContext from request. Standalone function for direct calls.

    This is the core implementation used by both FastAPI dependency injection
    and direct calls from other auth modules (e.g., rls.py).
    """
    if session is None:
        cached = getattr(request.state, "auth_context", None)
        if cached is not None:
            await _validate_replay_server_instance(request)
            return cached

    claims = await resolve_claims(request)
    if not claims:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    try:
        ctx = await resolve_auth_context(claims=claims, session=session)
    except TimeoutError as e:
        raise _auth_storage_unavailable(e) from e
    except InvalidAuthClaimsError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from e
    except SuspendedPrincipalError as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "bot_suspended",
                "message": "This bot's sponsor is no longer an active member of the organization.",
                "remediation": "An organization admin can transfer the bot to a new sponsor.",
            },
        ) from e
    except UserNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found"
        ) from e
    await _validate_replay_server_instance(request)
    organization = getattr(ctx, "organization", None)
    set_llm_budget_context(
        user_id=str(ctx.user.id),
        organization_id=str(organization.id) if organization else None,
    )
    if session is None:
        request.state.auth_context = ctx
    return ctx


async def get_auth_context(
    request: Request,
) -> AuthContext:
    """FastAPI dependency wrapper for build_auth_context."""
    return await build_auth_context(request)


def require_org_admin():
    async def _check_admin(ctx: AuthContext = Depends(get_auth_context)) -> None:
        if ctx.organization is None or ctx.org_role not in {
            OrganizationRole.OWNER,
            OrganizationRole.ADMIN,
        }:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    async def _noop() -> None:
        pass

    if settings.disable_auth:
        return _noop
    return _check_admin


def bot_forbidden() -> HTTPException:
    """The refusal for an action only a person may take."""
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "bot_forbidden",
            "message": "Bots cannot do this; only a person can.",
            "remediation": "Ask the bot's sponsor or an organization admin.",
        },
    )


async def require_person(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Refuse a bot. For actions that mint credentials, organizations or projects."""
    if user.is_service:
        raise bot_forbidden()
    return user


def refuse_bound_key(ctx: AuthContext, action: str) -> None:
    """Refuse an API key narrowed to projects or memory spaces.

    For actions that reach past any one project: changing who belongs to the
    organization, minting credentials or sessions, or acting on the whole
    organization's data. A narrowed key that could do these could widen its
    own reach, so they need a session or an unrestricted key. ``action``
    names what was refused in the error message.
    """
    if ctx.api_key_project_ids is None and ctx.api_key_memory_space_ids is None:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "api_key_scope_denied",
            "message": f"{action} needs a session or an unrestricted API key.",
            "remediation": "Sign in, or use a key with no project or memory-space limits.",
        },
    )


def require_unbound_credential(action: str) -> Callable[..., Awaitable[None]]:
    """Dependency form of ``refuse_bound_key``."""

    async def dependency(ctx: AuthContext = Depends(get_auth_context)) -> None:
        refuse_bound_key(ctx, action)

    return dependency
