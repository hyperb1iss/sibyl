"""Write an embedded database of SDK 2.0 to stdout, for `sibyl.embedded_conversion`.

    python -I embedded_old_engine.py <engine file> <copy of the database>

This runs in a process of its own, with the one file of the old engine and without the
rest of its SDK. It must get a copy, because this engine changes files that it only
reads. The output is a row of CBOR values:

- for each database, its name and its definitions
- for each table, its definitions, how many rows follow and how many it leaves out because
  they are there twice, and then lists of rows, with those last whose change nobody has
  read from the change feed of the table
- at the end, how many rows there were

The rows are what the engine answered. Nothing turns its own types into Python's, so
that NULL and NONE, nanoseconds and decimals come out as they went in.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from typing import Any

import cbor2

# A row can have a megabyte of text.
_ROWS_AT_ONCE = 50
# Rows that are written at once are one change in the feed. Its reader asks for a number of
# changes and gets them with every row in full, vectors too.
_UNREAD_ROWS_AT_ONCE = 10
_CHANGES_AT_ONCE = 100

type Ask = Callable[..., Any]


def load_engine(file: str) -> Any:
    """The module in the file of the old engine."""
    loader = ExtensionFileLoader("_surrealdb_ext", file)
    spec = spec_from_loader("_surrealdb_ext", loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


def asking(engine: Any) -> Ask:
    """Queries for an engine, the old one or the new one."""

    def ask(text: str, /, **values: object) -> Any:
        """The result of the last statement."""
        request = {"id": "1", "method": "query", "params": [text, values]}
        answer = cbor2.loads(engine.execute(cbor2.dumps(request)))
        if answer.get("error"):
            raise RuntimeError(str(answer["error"]))
        for statement in answer["result"]:
            if statement["status"] != "OK":
                raise RuntimeError(str(statement["result"]))
        return answer["result"][-1]["result"]

    return ask


def _rows(ask: Ask, use: str, ids: list[Any]) -> list[Any]:
    try:
        rows = ask(f"{use} SELECT * FROM $ids;", ids=ids)  # noqa: S608
    except RuntimeError as exc:
        if not _holds_nul(exc):
            raise
        rows = [_in_parts(ask, use, record) for record in ids]
    if len(rows) != len(ids):
        raise RuntimeError(f"{len(rows)} rows for {len(ids)} ids")
    return rows


def _holds_nul(exc: Exception) -> bool:
    return "null byte" in str(exc)


def _in_parts(ask: Ask, use: str, record: Any, *at: str | int) -> Any:
    """A row, or a part of one, that can hold a string with a NUL character.

    Releases before 1.7.1 saved such a string, and restores still do. This engine can't
    return it, but it returns its bytes.
    """
    place = "$row" + "".join(f"[$at{number}]" for number in range(len(at)))
    names = {f"at{number}": name for number, name in enumerate(at)}

    def get(what: str) -> Any:
        row = "LET $row = (SELECT * FROM ONLY $record);"
        return ask(f"{use} {row} RETURN {what};", record=record, **names)

    try:
        return get(place)
    except RuntimeError as exc:
        if not _holds_nul(exc):
            raise
    if get(f"type::is::string({place})"):
        return get(f"<bytes> {place}").decode()
    if get(f"type::is::array({place})"):
        count = get(f"array::len({place})")
        return [_in_parts(ask, use, record, *at, number) for number in range(count)]
    keys = get(f"object::keys({place})")
    return {key: _in_parts(ask, use, record, *at, key) for key in keys}


def _twice(ask: Ask, use: str, table: str, indexes: dict[str, str]) -> set[bytes]:
    """The ids of rows that a unique index of the table should have refused.

    After a power cut this engine can have a row without its entry in the index, and then it
    lets the same row in again. Whoever looks for the row finds the one with the entry, and
    edits that. The new engine makes its index from the rows, and refuses two with one key.
    """
    out: set[bytes] = set()
    for name, definition in indexes.items():
        unique = re.search(r" FIELDS (.+?) UNIQUE\b", definition)
        if unique is None:
            continue
        fields = unique[1].split(", ")
        # Only a key without a gap is unique.
        whole = " AND ".join(f"{field} NOT IN [NONE, NULL]" for field in fields)
        same: dict[bytes, list[Any]] = {}
        for record, *key in ask(
            f"{use} SELECT VALUE [id, {unique[1]}] FROM `{table}` WITH NOINDEX WHERE {whole};"  # noqa: S608
        ):
            if cbor2.dumps(record) not in out:
                same.setdefault(cbor2.dumps(key), []).append(record)
        equal = " AND ".join(f"{field} = $key[{number}]" for number, field in enumerate(fields))
        for key, records in same.items():
            if len(records) > 1:
                found = ask(
                    f"{use} SELECT VALUE id FROM `{table}` WITH INDEX `{name}` WHERE {equal};",  # noqa: S608
                    key=cbor2.loads(key),
                )
                stays = next((record for record in records if record in found), records[0])
                out |= {cbor2.dumps(record) for record in records if record != stays}
    return out


def _unread(ask: Ask, use: str, table: str, ids: list[Any]) -> set[bytes]:
    """The ids of the rows with a change that nobody has read from the change feed of the table yet."""
    positions = ask(
        f"{use} SELECT VALUE versionstamp FROM content_changefeed_cursors"  # noqa: S608
        " WHERE table_name = $table;",
        table=table,
    )
    # This engine numbers the changes, and answers with the number times 65,536.
    last = min(positions, default=0) >> 16
    unread = set()
    while True:
        try:
            changes = ask(
                f"{use} SHOW CHANGES FOR TABLE `{table}` SINCE {last + 1} LIMIT {_CHANGES_AT_ONCE};"
            )
        except RuntimeError as exc:
            if not _holds_nul(exc):
                raise
            # A change holds its whole row. To read a row again does no harm.
            return {cbor2.dumps(record) for record in ids}
        if not changes:
            return unread
        last = changes[-1]["versionstamp"] >> 16
        for change in changes:
            for kind in change["changes"]:
                if row := kind.get("update") or kind.get("create"):
                    unread.add(cbor2.dumps(row["id"]))


def write(ask: Ask, out: Any) -> None:
    total = 0
    for namespace in sorted(ask("INFO FOR ROOT;")["namespaces"]):
        for database in sorted(ask(f"USE NS `{namespace}`; INFO FOR NS;")["databases"]):
            use = f"USE NS `{namespace}` DB `{database}`;"
            info = ask(f"{use} INFO FOR DB;")
            tables = info.pop("tables")
            others = [text for group in info.values() for text in group.values()]
            cbor2.dump({"namespace": namespace, "database": database, "define": others}, out)
            for table, definition in sorted(tables.items()):
                about = ask(f"{use} INFO FOR TABLE `{table}`;")
                every = ask(f"{use} SELECT VALUE id FROM `{table}` WITH NOINDEX;")  # noqa: S608
                twice = _twice(ask, use, table, about["indexes"])
                ids = [record for record in every if cbor2.dumps(record) not in twice]
                unread = _unread(ask, use, table, ids) if "CHANGEFEED" in definition else set()
                first = [record for record in ids if cbor2.dumps(record) not in unread]
                last = [record for record in ids if cbor2.dumps(record) in unread]
                head = {
                    "table": table,
                    "define": definition,
                    "fields": list(about["fields"].values()),
                    "events": list(about["events"].values()),
                    "indexes": about["indexes"],
                    "rows": len(ids),
                    "unread": len(last),
                    "twice": len(twice),
                }
                cbor2.dump(head, out)
                for group, at_once in ((first, _ROWS_AT_ONCE), (last, _UNREAD_ROWS_AT_ONCE)):
                    for start in range(0, len(group), at_once):
                        cbor2.dump(_rows(ask, use, group[start : start + at_once]), out)
                total += len(ids)
    cbor2.dump({"end": total}, out)


if __name__ == "__main__":
    # The engine prints there too, such as that it deletes a log with nothing in it.
    out = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    # With this scheme the engine keeps the versions of a key. Without them it reads the
    # first of two writes back when a transaction wrote a key twice.
    engine = load_engine(sys.argv[1]).SyncEmbeddedDB(f"surrealkv+versioned://{sys.argv[2]}")
    engine.connect()
    write(asking(engine), out)
    out.flush()
