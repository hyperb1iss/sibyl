"""The digests a stored value can have on record.

A digest is the SHA-256 of a value's text, and the engine writes that text. The
embedded engine of release 1.10.0 and earlier left line breaks, tabs, form feeds
and backspaces in a string as they are. Every engine since writes them as escapes.
Its files keep their digests when they are converted, so a value with one of
these characters has another digest today than the one that was recorded.

It also put a record ID that needs quotes into other quotes. That is not undone
here, because no recorded digest covers such an ID.
"""

from __future__ import annotations

# SurrealQL literals: what stands in the text today, and what the earlier engine wrote.
# An escaped backslash is set aside first, or `\\n` would read as a line break. The
# character that stands for it is one the earlier engine couldn't return in a text.
_ESCAPES = (
    (r"'\\\\'", r"'\u{0}'"),
    (r"'\\n'", r"'\n'"),
    (r"'\\t'", r"'\t'"),
    (r"'\\r'", r"'\r'"),
    (r"'\\f'", r"'\f'"),
    (r"'\\u{8}'", r"'\u{8}'"),
    (r"'\u{0}'", r"'\\\\'"),
)


def recorded_digests(value: str) -> str:
    """SurrealQL for the digests that a record of `value` can hold: today's, then the earlier one."""
    text = f"type::string({value})"
    earlier = text
    for escape, character in _ESCAPES:
        earlier = f"string::replace({earlier}, {escape}, {character})"
    return f"[crypto::sha256({text}), crypto::sha256({earlier})]"
