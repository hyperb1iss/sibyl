"""HTTP auth helpers."""

from __future__ import annotations

from uuid import UUID

from starlette.requests import Request

from sibyl_core.auth.jwt import decode_token_unverified


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    if not authorization.lower().startswith("bearer "):
        return None
    token = authorization[7:].strip()
    return token or None


def select_access_token(*, authorization: str | None, cookie_token: str | None) -> str | None:
    """Pick the access token from Authorization header or cookie."""
    bearer = extract_bearer_token(authorization)
    if bearer:
        return bearer
    if cookie_token:
        token = cookie_token.strip()
        return token or None
    return None


def request_session_id(request: Request) -> UUID | None:
    """The session a signed-in request came from.

    A refresh replaces the token a session stores, and the one before it works
    until it expires, so only the session ID in the token names the session.
    The request has to be authenticated already: nothing is verified here.
    """
    token = select_access_token(
        authorization=request.headers.get("authorization"),
        cookie_token=request.cookies.get("sibyl_access_token"),
    )
    sid = decode_token_unverified(token).get("sid") if token else None
    try:
        return UUID(str(sid))
    except ValueError:
        return None
