"""Text a request asks to store, checked before anything is written."""

from fastapi import Request

from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.config import settings
from sibyl_core.errors import WriteRefusedError


def _engine_loses_nul() -> bool:
    return is_embedded_surreal_url(settings.resolved_surreal_url)


def _holds_nul(value: object) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and "\x00" in item:
            return True
        if isinstance(item, dict):
            pending += [*item, *item.values()]
        elif isinstance(item, list):
            pending += item
    return False


def refuse_unreadable_text(value: object) -> None:
    """Refuse text that the embedded engine would save but could not return.

    It keeps a NUL character, but no query can return a string that holds one,
    so a single row with one breaks every list it is in. A SurrealDB server has
    no such limit. Restores carry stored rows as they are and don't come here.
    """
    if _engine_loses_nul() and _holds_nul(value):
        raise WriteRefusedError(
            "The embedded database cannot return a NUL character (U+0000). "
            "Remove it from the text and send it again."
        )


async def readable_body(request: Request) -> None:
    """Route dependency: `refuse_unreadable_text` for the JSON body."""
    if not _engine_loses_nul():
        return
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        # Not JSON. The route says so, if it reads a body at all.
        return
    refuse_unreadable_text(body)
