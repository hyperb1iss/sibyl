"""Text a request asks to store, checked before anything is written."""

from fastapi import Request

from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.config import settings
from sibyl_core.errors import WriteRefusedError


def _holds_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_holds_nul(key) or _holds_nul(item) for key, item in value.items())
    return isinstance(value, list) and any(_holds_nul(item) for item in value)


def refuse_unreadable_text(value: object) -> None:
    """Refuse text that the embedded engine would save but could not return.

    It keeps a NUL character, but no query can return a string that holds one,
    so a single row with one breaks every list it is in. A SurrealDB server has
    no such limit. Restores carry stored rows as they are and don't come here.
    """
    if is_embedded_surreal_url(settings.resolved_surreal_url) and _holds_nul(value):
        raise WriteRefusedError(
            "The embedded database cannot return a NUL character (U+0000). "
            "Remove it from the text and send it again."
        )


async def readable_body(request: Request) -> None:
    """Route dependency: `refuse_unreadable_text` for the JSON body."""
    # JSON can only spell the character as an escape, so most bodies end here.
    if b"\\u0000" in await request.body():
        refuse_unreadable_text(await request.json())
