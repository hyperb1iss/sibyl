"""Put an embedded database right once, after Sibyl 1.9.0 or an earlier release wrote it.

Those releases opened it without letting the bundled engine (surrealkv 0.9) keep
the versions of a key. The engine then read the first of two writes back when a
transaction had written a key twice. The rows of a bulk save share the keys of
their text and vector indexes, so a search missed most of them. Later writes built
on what was read, and only a new index is whole again. An edit writes its row twice,
so a row could lose the second half of it. This can go with the move to SDK 3.0,
whose engine has other files.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import time
from collections.abc import AsyncGenerator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal, NamedTuple

import structlog

from sibyl_core.backends.surreal.content_schema import _content_schema_migrations
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import (
    EDGE_DEFINITIONS,
    NODE_DEFINITIONS,
    render_fulltext_compatible_sql,
)
from sibyl_core.backends.surreal.schema_helpers import split_statements
from sibyl_core.backends.surreal.schema_invariants import (
    fetch_table_definitions,
    fetch_table_indexes,
    fetch_vector_field_dimension,
    surviving_indexes,
)
from sibyl_core.backends.surreal.schema_source_states import _SOURCE_TABLES
from sibyl_core.backends.surreal.schema_version import (
    SurrealExecute,
    _with_concurrently,
    get_index_build_status,
)
from sibyl_core.memory_pipeline.observations import SourceKind

log = structlog.get_logger()

_SEARCH = re.compile(r"\b(?:SEARCH ANALYZER|HNSW)\b")
_PROGRESS = "sibyl-indexes-built"
_AFTER_A_FAILURE = (
    "A search can miss entries, and saving an entry or a backup can fail. The next run tries again."
)
_POLL_SECONDS = 0.2
_PROGRESS_SECONDS = 15

# With more rows than this, a start doesn't wait for the indexes. With real text on an
# Apple M3 Pro, they took half a minute of CPU for 750 entries, 3 minutes for 2,850 and
# 14 for 10,000, so this is about two minutes.
ROWS_BEFORE_A_START = 2_000


class _Index(NamedTuple):
    namespace: str
    database: str
    table: str
    name: str
    definition: str
    rows: int

    @property
    def what(self) -> str:
        field = self.definition.partition(" FIELDS ")[2]
        kind = "vectors" if " HNSW " in field else "text"
        return f"{kind} of {self.table}.{field.split()[0]}"


Outcome = Literal["nothing", "done", "waits", "failed"]


def repair_embedded_database(
    url: str,
    folder: Path,
    *,
    say: Callable[[str], None],
    up_to: int | None = ROWS_BEFORE_A_START,
) -> Outcome:
    """Build the search indexes again if the database was opened without versions since.

    With more rows than `up_to` that waits for somebody to ask for it. Until then
    a search can miss entries, and a broken index can refuse what somebody saves.
    The caller holds the lock of the database, and no server runs yet: the engine
    gives an index up when somebody else writes to its table. A failure is logged,
    and a server can start after it.
    """
    try:
        return asyncio.run(_repair(url, folder, say, up_to))
    except Exception as exc:
        log.error(
            "embedded_database_repair_failed", error_type=type(exc).__name__, hint=_AFTER_A_FAILURE
        )
        return "failed"


async def _repair(url: str, folder: Path, say: Callable[[str], None], up_to: int | None) -> Outcome:
    noted = _left_to_do(folder)
    if noted is None:
        return "nothing"
    started = time.monotonic()
    # One client stays open, so that the engine opens the files once.
    async with _connected(url, "sibyl_auth", "auth") as root:
        databases = await _databases(url, root)
        indexes = await _search_indexes(url, databases)
        left = [index for index in indexes if [*index[:4]] not in noted["built"]]
        rows = sum({index[:3]: index.rows for index in left}.values())
        waits = up_to is not None and rows > up_to
        if waits:
            log.warning(
                "embedded_search_incomplete",
                rows=rows,
                minutes=max(1, round(0.7 * (rows / 1000) ** 1.3)),
                hint="Sibyl 1.9.0 or earlier damaged the search indexes. Search can miss entries "
                "and find some that don't match, and saving an entry can fail. To repair it, stop "
                "the server and run the command once. It takes about as many minutes as it says "
                "here.",
                command=rebuild_command(folder),
            )
        elif left:
            say(
                f"Building the search indexes again, once, for {rows:,} rows. Sibyl 1.9.0 and "
                "earlier left entries out of them. Sibyl answers when this is done. If you stop "
                "it, the next run goes on with the rest."
            )
            for number, index in enumerate(left, len(indexes) - len(left) + 1):
                say(f"{number} of {len(indexes)}: {index.what}")
                if await _build(url, index, say):
                    noted["built"].append([*index[:4]])
                    _note(folder, noted)
        # After the indexes, because a broken one refuses the rows.
        if not noted["raised"] and await _finish_rows(url, databases, say):
            noted["raised"] = True
            _note(folder, noted)
    if waits:
        return "waits"
    missing = sum([*index[:4]] not in noted["built"] for index in left)
    if missing or not noted["raised"]:
        log.error("embedded_database_repair_incomplete", missing=missing, hint=_AFTER_A_FAILURE)
        return "failed"
    _note(folder, {"openings": noted["openings"]})
    say(f"The search indexes are whole again after {time.monotonic() - started:,.0f} seconds.")
    return "done"


def repair_is_due(folder: Path) -> bool:
    """Whether an earlier version left something to repair. This doesn't open the database."""
    return _left_to_do(folder) is not None


def rows_are_half_saved(folder: Path) -> bool:
    """Whether some rows can still lack the second half of an edit. This only reads files."""
    noted = _left_to_do(folder)
    return noted is not None and not noted["raised"]


def _left_to_do(folder: Path) -> dict[str, Any] | None:
    """How far the repair of a database is, or None if there is nothing to repair."""
    openings = _openings_without_versions(folder)
    noted: Any = {}
    with suppress(FileNotFoundError, ValueError):
        noted = json.loads((folder / _PROGRESS).read_text())
    if not isinstance(noted, dict):
        noted = {}
    if noted.get("openings", 0) != openings or _size(folder) < noted.get("size", 0):
        # Going back to an earlier release leaves new gaps in what was built before.
        # And after a write that was cut short, the engine can drop what came next.
        return {"openings": openings, "raised": False, "built": []}
    return noted if "built" in noted else None


def rebuild_command(folder: Path) -> str:
    """The command that builds the indexes of this database, for somebody to paste."""
    # Sibyl refuses to start with a folder and an address, and a server can have either.
    return (
        f"SIBYL_SURREAL_URL= SIBYL_SURREAL_DATA_DIR={shlex.quote(str(folder.absolute()))} "
        "sibyld db rebuild-search"
    )


def _note(folder: Path, content: dict[str, Any]) -> None:
    """Write down what is done, once it would survive a power cut."""
    new = folder / f"{_PROGRESS}.new"
    new.write_text(json.dumps({**content, "size": _size(folder)}))
    for place in (*(folder / "clog").iterdir(), new):
        with place.open() as handle:
            os.fsync(handle.fileno())
    new.replace(folder / _PROGRESS)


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


@asynccontextmanager
async def _connected(
    url: str, namespace: str, database: str
) -> AsyncGenerator[DedicatedSurrealClient]:
    client = DedicatedSurrealClient(url=url, namespace=namespace, database=database)
    try:
        yield client
    finally:
        await client.close()


async def _finish_rows(
    url: str, databases: list[tuple[str, str]], say: Callable[[str], None]
) -> bool:
    """Bring rows and ledgers together, and say whether that worked in every database."""
    finished = True
    for namespace, database in databases:
        try:
            async with _connected(url, namespace, database) as client:
                await bring_rows_and_ledgers_together(client.execute_query, say)
        except Exception as exc:
            finished = False
            # The message can quote a row.
            log.warning(
                "embedded_rows_not_finished",
                namespace=namespace,
                database=database,
                error_type=type(exc).__name__,
                hint="Some entries still have their text from before an edit, and a backup can "
                "fail. The repair of the search indexes puts this right, too.",
            )
    return finished


async def bring_rows_and_ledgers_together(read: SurrealExecute, say: Callable[[str], None]) -> None:
    """Give a row and its ledger the revision of the last edit, or no backup is made.

    A transaction that writes one of the two twice was read back as of its first
    write. A later write that is no edit, such as the stamp of a recall, then saved
    it that way for good. The other one still has the number of the edit.
    """
    for kind, (table, organization) in _SOURCE_TABLES.items():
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


async def _databases(url: str, root: DedicatedSurrealClient) -> list[tuple[str, str]]:
    found = []
    for namespace in await _names(root, "ROOT", "namespaces"):
        async with _connected(url, namespace, "graph") as client:
            found += [(namespace, name) for name in await _names(client, "NS", "databases")]
    return found


async def _search_indexes(url: str, databases: list[tuple[str, str]]) -> list[_Index]:
    """The text and vector indexes that the schema has for the tables of every database.

    They come from the code: when a repair was killed, the database can lack one.
    """
    graph = _defined(url, split_statements(NODE_DEFINITIONS) + split_statements(EDGE_DEFINITIONS))
    content = _defined(
        url, (text for step in _content_schema_migrations(url=url) for text in step.statements)
    )
    found = []
    for namespace, database in databases:
        async with _connected(url, namespace, database) as client:
            read = client.execute_query
            tables = await fetch_table_definitions(read)
            known = content if "raw_captures" in tables else graph
            for table in tables:
                ours = {name: known[table, name] for on, name in known if on == table}
                for name, definition in (await fetch_table_indexes(read, table)).items():
                    if name not in ours and _SEARCH.search(definition):
                        log.warning("embedded_index_left_alone", table=table, index=name)
                if not ours:
                    continue
                counted = normalize_records(await read(f"SELECT count() FROM {table} GROUP ALL;"))
                rows = int(str(counted[0]["count"])) if counted else 0
                for name, definition in ours.items():
                    body = definition["body"]
                    # The column, not the setting, says how long its vectors are.
                    size = await fetch_vector_field_dimension(read, table, body.split()[0])
                    if size is not None:
                        body = re.sub(r"DIMENSION \d+", f"DIMENSION {size}", body)
                    text = _with_concurrently(f"DEFINE INDEX {name} ON {table} FIELDS {body}")
                    found.append(_Index(namespace, database, table, name, text, rows))
    return found


def _defined(url: str, statements: Iterable[str]) -> dict[tuple[str, str], re.Match[str]]:
    """The text and vector indexes that the statements leave behind."""
    rendered = (render_fulltext_compatible_sql(statement, url=url) for statement in statements)
    indexes = surviving_indexes(rendered)
    return {key: index for key, index in indexes.items() if _SEARCH.search(index["body"])}


async def _names(client: DedicatedSurrealClient, level: str, kind: str) -> list[str]:
    [info] = normalize_records(await client.execute_query(f"INFO FOR {level};"))
    names = info[kind]
    return list(names) if isinstance(names, Mapping) else []


async def _build(url: str, index: _Index, say: Callable[[str], None]) -> bool:
    """Build one index from the rows, and say whether it has them all."""
    on = f"{index.name} ON {index.table}"
    named = {"table": index.table, "index": index.name, "rows": index.rows}
    try:
        async with _connected(url, index.namespace, index.database) as client:
            # Without its index every search fails, so Ctrl-C must not come in between.
            # Not in one transaction: the build would begin before the old index is
            # gone, and what it reads of it makes the engine abort the process.
            # A removal that was written in part, for example to a full disk, leaves
            # data behind that no definition names. REMOVE INDEX then does nothing,
            # and a new index has gaps where the data is. With a definition of the
            # name, whatever it says, the rest goes as well.
            await client.execute_query(
                f"DEFINE INDEX IF NOT EXISTS {on} FIELDS uuid;"
                f" REMOVE INDEX IF EXISTS {on}; {index.definition}"
            )
            told = time.monotonic()
            while (
                state := await get_index_build_status(
                    client.execute_query, name=index.name, table=index.table
                )
            ) and state.status in {"started", "indexing"}:
                if time.monotonic() - told > _PROGRESS_SECONDS:
                    told = time.monotonic()
                    say(f"  {state.initial or 0:,} of {index.rows:,} rows")
                await asyncio.sleep(_POLL_SECONDS)
            status, built = (state.status, state.initial) if state else (None, None)
            if (status, built) != ("ready", index.rows):
                log.error("embedded_index_not_built", **named, status=status, built=built)
                return False
    except Exception as exc:
        # The message can quote a row.
        log.error("embedded_index_not_built", **named, error_type=type(exc).__name__)
        return False
    return True
