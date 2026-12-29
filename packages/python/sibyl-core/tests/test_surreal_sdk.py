"""What Sibyl changes about the SurrealDB SDK, and what has to stay as the SDK does it."""

from __future__ import annotations

import decimal
import uuid
from typing import Any

import cbor2
import pytest
from surrealdb import AsyncSurreal
from surrealdb.connections import async_embedded, async_ws
from surrealdb.data import _decoder as sdk_decoder
from surrealdb.data import cbor as sdk_cbor
from surrealdb.data.types.datetime import Datetime
from surrealdb.data.types.duration import Duration
from surrealdb.data.types.geometry import (
    GeometryCollection,
    GeometryLine,
    GeometryMultiLine,
    GeometryMultiPoint,
    GeometryMultiPolygon,
    GeometryPoint,
    GeometryPolygon,
)
from surrealdb.data.types.range import BoundExcluded, BoundIncluded, Range
from surrealdb.data.types.record_id import RecordID
from surrealdb.data.types.table import Table
from surrealdb.errors import UnexpectedResponseError

from sibyl_core.backends.surreal import sdk
from sibyl_core.backends.surreal.dedicated_client import _new_sdk_client


def _shape(value: Any) -> Any:
    """Types and values together, so a matching repr of another type still differs."""
    if isinstance(value, dict):
        return ("dict", sorted((_shape(k), _shape(v)) for k, v in value.items()))
    if isinstance(value, list | tuple):
        return (type(value).__name__, [_shape(v) for v in value])
    return (f"{type(value).__module__}.{type(value).__qualname__}", repr(value))


def _frames() -> list[bytes]:
    point = GeometryPoint(1.5, -2.25)
    line = GeometryLine(point, GeometryPoint(3.0, 4.0))
    corner, east, north = GeometryPoint(0.0, 0.0), GeometryPoint(4.0, 0.0), GeometryPoint(4.0, 3.0)
    ring = GeometryLine(corner, east, north, corner)
    polygon = GeometryPolygon(ring, ring)
    encoded = sdk_cbor.encode(
        {
            "none": None,
            "flags": [True, False],
            "numbers": [0, -1, 2**63 - 1, 1.25, float("inf")],
            "text": "héllo",
            "bytes": b"\x00\x01",
            "record": RecordID("entity", "abc123"),
            "record_complex": RecordID("entity", ["a", 1]),
            "record_object": RecordID("entity", {"org": "o", "path": ["x", [2, 3]]}),
            "table": Table("entity"),
            "decimal": decimal.Decimal("12.3400"),
            "duration": Duration.parse("1h30m"),
            "datetime": Datetime("2026-10-07T12:34:56.123456789Z"),
            "uuid": uuid.UUID("01961171-9df4-7efd-8533-019611719df4"),
            "range": Range(BoundIncluded(1), BoundExcluded(10)),
            "geometry": [
                point,
                line,
                polygon,
                GeometryMultiPoint(point, GeometryPoint(7.0, 8.0)),
                GeometryMultiLine(line, line),
                GeometryMultiPolygon(polygon, polygon),
                GeometryCollection(point, line),
            ],
            "nested": {"deep": [{"record": RecordID("relates_to", "x")}]},
        }
    )
    # The forms the engine itself sends for datetimes, durations, uuids and NONE.
    from_the_engine = cbor2.dumps(
        {
            "compact_datetime": cbor2.CBORTag(12, [1_791_000_000, 123_456_789]),
            "compact_duration": cbor2.CBORTag(14, [5400, 7]),
            "spec_uuid": cbor2.CBORTag(37, uuid.UUID(int=7).bytes),
            "none": cbor2.CBORTag(6, None),
        }
    )
    return [encoded, from_the_engine]


@pytest.mark.parametrize("decode", [sdk.decode, sdk._decode_in_python], ids=["in C", "in Python"])
def test_a_reply_is_read_as_the_sdk_reads_it(decode: Any) -> None:
    assert sdk.decode is not sdk._decode_in_python

    for frame in _frames():
        assert _shape(decode(frame)) == _shape(sdk_decoder.Decoder(frame, v2=False).decode())


@pytest.mark.parametrize("decode", [sdk.decode, sdk._decode_in_python], ids=["in C", "in Python"])
def test_null_is_none(decode: Any) -> None:
    frame = cbor2.dumps({"null": None, "list": [None, 1]})

    assert decode(frame) == {"null": None, "list": [None, 1]}


def test_the_c_decoder_reads_what_the_engine_sends_without_help(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One value that it leaves to Python makes a large read several times slower."""

    def in_python(data: bytes, *, v2: bool = False) -> Any:
        raise AssertionError("read in Python")

    monkeypatch.setattr(sdk, "_decode_in_python", in_python)
    for frame in _frames():
        sdk.decode(frame)


@pytest.mark.parametrize("number", sorted(sdk_decoder._SIZED_INTS))
def test_the_sdk_reads_what_the_c_decoder_does_not_know(number: int) -> None:
    frame = cbor2.dumps({"sized": cbor2.CBORTag(number, 5)})

    assert _shape(sdk.decode(frame, v2=True)) == _shape(
        sdk_decoder.Decoder(frame, v2=True).decode()
    )
    for refused in (frame, cbor2.dumps(cbor2.CBORTag(60_000, 5))):
        with pytest.raises(UnexpectedResponseError):
            sdk.decode(refused)


def test_every_connection_has_sibyls_options_and_its_decoder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The SDK gives up on a reply after 30 seconds, and an index build can take longer. It would
    connect again by itself, without the rules for what may run twice. And NULL would be an
    object."""
    for module in (async_ws, async_embedded):
        monkeypatch.setattr(module, "decode", sdk_decoder.Decoder)

    socket: Any = _new_sdk_client("ws://localhost:1/rpc")

    assert socket._timeout is None
    assert not socket._reconnect.enabled
    assert not socket._streaming_enabled
    assert async_ws.decode is async_embedded.decode is sdk.decode


async def test_a_record_id_has_the_text_that_the_engine_gives_it() -> None:
    sdk.adapt_sdk()
    keys = [
        "a1",
        "00f2y7aye1xkzr1zdusw",
        "12e4",
        "7",
        "_",
        "1_2",
        "_a",
        "1e5",
        "0x1f",
        "with space",
        "a-b",
        "Ünï",
        7,
    ]
    keys.append("6f1c2a5e-0000-4000-8000-000000000001")
    records = [RecordID(table, key) for table in ("entity", "2nd table") for key in keys]
    async with AsyncSurreal("memory://", **sdk.CONNECTION_OPTIONS) as engine:
        await engine.use("n", "d")
        [texts] = await engine.query(
            "RETURN $records.map(|$record| type::string($record));", {"records": records}
        )

    # What the engine puts in backticks, the SDK puts in brackets. Both read either.
    assert [str(record).replace("⟨", "`").replace("⟩", "`") for record in records] == texts
