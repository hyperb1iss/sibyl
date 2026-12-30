"""How Sibyl uses the SurrealDB SDK.

It opens every connection with `CONNECTION_OPTIONS`, reads replies with cbor2's C decoder
where there is one, and NULL as None. The SDK reads a reply in Python, which costs more than
the query on a large read, and gives NULL a value of its own that is neither None nor JSON.
A record id as text is what the engine makes of it.
"""

from __future__ import annotations

import inspect
import re
from typing import Any, Final, TypedDict

from surrealdb.connections import async_embedded, async_ws
from surrealdb.data import _decoder as sdk
from surrealdb.data.types import constants, record_id

_NONE = 6


class _ConnectionOptions(TypedDict):
    timeout: None
    reconnect: bool
    streaming: bool


# Sibyl bounds its own queries, and an index build takes longer than the 30 seconds that
# the SDK gives a reply. It also replaces a lost connection itself: it knows which
# queries can run again, and how to sign in.
CONNECTION_OPTIONS: Final[_ConnectionOptions] = {
    "timeout": None,
    "reconnect": False,
    "streaming": False,
}


class _NullAsNone(sdk.Decoder):
    def _simple(self, info: int) -> Any:
        return None if info == 22 else super()._simple(info)

    def _tag(self, tag: int) -> Any:
        return self._value() if tag == _NONE else super()._tag(tag)


def _decode_in_python(data: bytes, *, v2: bool = False) -> Any:
    return _NullAsNone(bytes(data), v2=v2).decode()


def _c_decoder() -> Any:
    try:
        import cbor2
    except ImportError:
        return None
    if not inspect.isbuiltin(cbor2.loads):
        return None
    frozen_map = getattr(cbor2, "frozendict", None) or getattr(cbor2, "FrozenDict", dict)
    tag_type, loads = cbor2.CBORTag, cbor2.loads

    def thaw(value: Any) -> Any:
        if isinstance(value, tuple):
            return [thaw(item) for item in value]
        if isinstance(value, frozen_map):
            return {key: thaw(item) for key, item in value.items()}
        return value

    def hook(*args: Any) -> Any:
        tag = next(arg for arg in args if isinstance(arg, tag_type))
        if tag.tag == _NONE:
            return None
        if tag.tag == constants.TAG_DURATION_COMPACT:
            return sdk._duration(list(tag.value))
        reader = sdk._TAGS.get(tag.tag)
        if reader is None:
            raise ValueError(f"tag {tag.tag} is not read here")
        return reader(thaw(tag.value))

    def decode(data: bytes, *, v2: bool = False) -> Any:
        try:
            return loads(bytes(data), tag_hook=hook)
        except Exception:
            # What the C decoder doesn't know, the SDK reads or refuses.
            return _decode_in_python(data, v2=v2)

    return decode


decode = _c_decoder() or _decode_in_python


_PLAIN_KEY = re.compile(r"\w*[A-Za-z]\w*", re.ASCII)
_record_id_in_the_sdk = record_id.RecordID.__str__


def _record_id_text(record: record_id.RecordID) -> str:
    """`table:key`. The SDK puts a key that begins with a digit in brackets, the engine doesn't.

    More than a quarter of the keys that the engine makes begin with one. Answers, exports
    and archives have this text, and so do those from before.
    """
    if isinstance(record.id, str) and _PLAIN_KEY.fullmatch(record.id):
        return f"{record_id.escape_identifier(record.table_name)}:{record.id}"
    return _record_id_in_the_sdk(record)


def adapt_sdk() -> None:
    """Have the SDK read its replies with `decode`, and write a record id as the engine does."""
    setattr(record_id.RecordID, "__str__", _record_id_text)  # noqa: B010
    setattr(async_ws, "decode", decode)  # noqa: B010
    setattr(async_embedded, "decode", decode)  # noqa: B010


__all__ = ["CONNECTION_OPTIONS", "adapt_sdk", "decode"]
