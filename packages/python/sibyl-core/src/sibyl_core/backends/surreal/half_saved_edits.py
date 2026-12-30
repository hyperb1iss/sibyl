"""Finish the edits that Sibyl 1.9.0 or an earlier release left half saved in embedded files.

Those releases opened the database without letting the engine of then (surrealkv 0.9)
keep the versions of a key. It read the first of two writes back when a transaction had
written a key twice. An edit writes its row twice, so the next save of the row could
lose the second half. Release 1.10.0 finished such edits at its first start. A database
that skips it is finished when its files are converted.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema_invariants import fetch_table_definitions
from sibyl_core.backends.surreal.schema_source_states import _SOURCE_TABLES
from sibyl_core.backends.surreal.schema_version import SurrealExecute
from sibyl_core.memory_pipeline.observations import SourceKind

# Where release 1.10.0 wrote down how far its repair of the database was.
_PROGRESS = "sibyl-indexes-built"


def rows_are_half_saved(folder: Path) -> bool:
    """Whether some rows can still lack the second half of an edit. This only reads files."""
    openings = _openings_without_versions(folder)
    noted: Any = {}
    with suppress(FileNotFoundError, ValueError):
        noted = json.loads((folder / _PROGRESS).read_text())
    if not isinstance(noted, dict):
        noted = {}
    if noted.get("openings", 0) != openings or _size(folder) < noted.get("size", 0):
        # Going back to an earlier release leaves new halves in what was finished before.
        # And after a write that was cut short, the engine can drop what came next.
        return True
    return "built" in noted and not noted["raised"]


def _size(folder: Path) -> int:
    """How long the log of the database is. The engine only appends to it."""
    return sum(file.stat().st_size for file in (folder / "clog").glob("*.clog"))


def _openings_without_versions(folder: Path) -> int:
    """How often the database changed over to being opened without versions.

    The engine adds its options to the manifest when they are other than the last
    time, and the last byte of them says whether it keeps versions.
    """
    count = 0
    for file in sorted((folder / "manifest").glob("*.manifest")):
        data = file.read_bytes()
        end = 4 + int.from_bytes(data[:4])
        while end < len(data):
            end += 4 + int.from_bytes(data[end : end + 4])
            count += data[end - 1] == 0
    return count


async def bring_rows_and_ledgers_together(read: SurrealExecute, say: Callable[[str], None]) -> None:
    """Give a row and its ledger the revision of the last edit, or no backup is made.

    A transaction that writes one of the two twice was read back as of its first
    write. A later write that is no edit, such as the stamp of a recall, then saved
    it that way for good. The other one still has the number of the edit.
    """
    tables = await fetch_table_definitions(read)
    for kind, (table, organization) in _SOURCE_TABLES.items():
        # Each kind of row is in one kind of database, and releases before 1.4.0 had no ledger.
        if table not in tables or "source_states" not in tables:
            continue
        rows = normalize_records(
            await read(
                f"SELECT id AS record, uuid, {organization} AS organization,"
                f" revision ?? 0 AS revision FROM {table};"
            )
        )
        states = normalize_records(
            await read(
                "SELECT id AS record, source_id, organization_id, revision FROM source_states"
                " WHERE source_kind = $kind;",
                kind=kind.value,
            )
        )
        # Compared here, because the engine would hold every whole row in memory.
        ledger: dict[Any, dict[str, Any]] = {
            (state["organization_id"], state["source_id"]): state for state in states
        }
        half_edited, half_counted = [], []
        for row in rows:
            state = ledger.get((row["organization"], row["uuid"]))
            if state is None:
                continue
            number: Any = row["revision"]
            if number < state["revision"]:
                half_edited.append({"record": row["record"], "revision": state["revision"]})
            elif number > state["revision"]:
                half_counted.append({"record": state["record"], "revision": number})
        await read(
            "FOR $state IN $states { UPDATE $state.record SET revision = $state.revision"
            " RETURN NONE; };",
            states=half_counted,
        )
        # Only the edit of an entry writes a row twice.
        if kind is SourceKind.GRAPH_ENTITY and half_edited:
            say(f"Finishing {len(half_edited):,} edits that were saved only in part")
            await _finish_edits(read, half_edited)


async def _finish_edits(read: SurrealExecute, rows: list[dict[str, Any]]) -> None:
    """Write what the second half of an edit writes, for rows that have only the first.

    ``EntityManager.update`` first writes the new values, and then the revision and
    what follows from the values. A summary that doesn't fit its description says
    that the description was edited. The text of a task repeats the description, so
    it is written again, unless somebody gave the task another text. The vector is
    of the old text. It goes if the embedding sweep makes a new one, and the sweep
    looks for rows that name a model and have no vector.
    """
    from sibyl_core.services.graph_entity_store import (
        _CONTENT_MIRRORS_DESCRIPTION_TYPES,
        ENTITY_SUMMARY,
    )

    # Each in a transaction of its own: to take many vectors out of their index in
    # one needs a lot of memory, and a stop would undo them all.
    for row in rows:
        await read(
            f"""
            UPDATE $record SET
                content = IF entity_type IN $mirrors AND (description ?? '') != ''
                    AND summary != {ENTITY_SUMMARY}
                    AND string::slice(content ?? '', 0, 500) IN ['', summary]
                    THEN description ELSE content END,
                summary = {ENTITY_SUMMARY},
                name_embedding = IF attributes.embedding_metadata IN [NONE, NULL]
                    THEN name_embedding ELSE NONE END,
                revision = $revision
            RETURN NONE;
            """,
            **row,
            mirrors=list(_CONTENT_MIRRORS_DESCRIPTION_TYPES),
        )
