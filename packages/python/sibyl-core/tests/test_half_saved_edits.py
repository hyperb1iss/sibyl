"""Edits that Sibyl 1.9.0 or an earlier release left half saved are finished by a conversion.

Such a row has the new values, and from before the edit the four fields that follow from
them. Its ledger has the revision of the edit.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.backends.surreal.half_saved_edits import (
    bring_rows_and_ledgers_together,
    rows_are_half_saved,
)
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import content_client
from sibyl_core.services.content_raw_persistence import remember_raw_memory
from sibyl_core.services.graph import EntityManager, SurrealGraphClient
from sibyl_core.services.graph_runtime import prepare_graph_schema

VECTOR = [1.0] + [0.0] * (EMBEDDING_DIM - 1)
SECOND_HALF = "content, summary, revision, name_embedding"
LEDGERS = "SELECT source_id, organization_id, revision FROM source_states ORDER BY revision;"


@asynccontextmanager
async def graph() -> AsyncGenerator[tuple[EntityManager, Any]]:
    organization = str(uuid4())
    client = SurrealGraphClient(group_id=organization, url="memory://")
    try:
        await prepare_graph_schema(client)
        yield EntityManager(client, group_id=organization), client.execute_query
    finally:
        await client.close()


def task(name: str, description: str = "first", **fields: Any) -> Entity:
    stamp = {"embedding_metadata": {"provider": "somebody", "model": "one"}}
    fields = {"entity_type": EntityType.TASK, "metadata": stamp, "content": description, **fields}
    return Entity(id=name, name=name, description=description, embedding=VECTOR, **fields)


OLD, NEW = "old" * 200, "new" * 200
ENTITIES = [
    task("task", OLD),
    task("without a text", content=""),
    task("without a stamp", metadata={}),
    task("with its own text", content="mine"),
    task("without a description", "", content="without a description"),
    task("not described again", content=""),
    task("pattern", entity_type=EntityType.PATTERN),
    task("saved whole"),
    task("not edited"),
]
EDITS: dict[str, dict[str, Any]] = {
    **{entity.id: {"description": NEW} for entity in ENTITIES if entity.id != "not edited"},
    "without a description": {"name": "renamed"},
    "not described again": {"name": "renamed"},
}


async def test_an_edit_that_was_saved_in_half_is_finished() -> None:
    """The rows are then as they are in a database that never lost anything."""
    said: list[str] = []
    async with graph() as (entries, query):
        for entity in ENTITIES:
            await entries.create_direct(entity, generate_embedding=False)
        # As no edit leaves it, to see that nobody touches the row.
        await query("UPDATE entity SET summary = 'odd' WHERE uuid = 'not edited';")
        rows = f"SELECT uuid, name, description, {SECOND_HALF} FROM entity ORDER BY uuid;"
        before = await query(rows)
        for entity_id, edit in EDITS.items():
            await entries.update(entity_id, edit)
        expected = {row["uuid"]: row for row in await query(rows)}
        half = [row for row in before if row["uuid"] not in ("saved whole", "not edited")]
        for row in half:
            await query(
                "UPDATE entity SET content = $content, summary = $summary, revision = $revision,"
                " name_embedding = $name_embedding WHERE uuid = $uuid;"
                " UPDATE source_states SET revision = $edited WHERE source_id = $uuid;",
                **row,
                edited=expected[row["uuid"]]["revision"],
            )

        await bring_rows_and_ledgers_together(query, said.append)

        found = {row["uuid"]: row for row in await query(rows)}
        ledger = {row["source_id"]: row["revision"] for row in await query(LEDGERS)}
    assert said == [f"Finishing {len(half)} edits that were saved only in part"]
    assert ledger == {key: row["revision"] for key, row in found.items()}
    # Somebody set it, so it isn't taken for the text from before the edit.
    assert expected["with its own text"]["content"] == NEW
    expected["with its own text"]["content"] = "mine"
    # Nothing would make this one a new vector.
    assert expected["without a stamp"]["name_embedding"] is None
    expected["without a stamp"]["name_embedding"] = VECTOR
    assert found == expected


async def test_a_ledger_that_was_saved_in_half_gets_the_number_of_its_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It says nothing about the row of another organization with the same id."""
    client = SurrealContentClient(url="memory://")

    @asynccontextmanager
    async def session() -> AsyncGenerator[SurrealContentClient]:
        yield client

    monkeypatch.setattr(content_client, "surreal_content_client", session)
    try:
        await bootstrap_content_schema(client)
        memory = await remember_raw_memory(
            organization_id="mine",
            principal_id="me",
            source_id="session",
            raw_content="text",
            embedding_provider=None,
        )
        await client.execute_query(
            "UPDATE raw_captures SET revision = 3;"
            " CREATE source_states CONTENT object::from_entries(array::concat("
            "object::entries((SELECT * OMIT id FROM ONLY source_states LIMIT 1)),"
            " [['organization_id', 'another'], ['revision', 7]]));"
        )

        await bring_rows_and_ledgers_together(client.execute_query, print)

        ledgers = await client.execute_query(LEDGERS)
        numbers = await client.execute_query("SELECT VALUE revision FROM raw_captures;")
    finally:
        await client.close()
    assert numbers == [3]
    assert [(row["source_id"], row["organization_id"], row["revision"]) for row in ledgers] == [
        (memory.id, "mine", 3),
        (memory.id, "another", 7),
    ]


def _files(folder: Path, *options: bytes) -> None:
    """The old engine adds its options to the manifest when they are other than before."""
    (folder / "clog").mkdir(parents=True)
    (folder / "clog" / "0.clog").write_bytes(b"x" * 100)
    (folder / "manifest").mkdir()
    records = [b"head", *options]
    data = b"".join(len(record).to_bytes(4) + record for record in records)
    (folder / "manifest" / "0.manifest").write_bytes(data)


WITHOUT_VERSIONS, WITH_VERSIONS = b"options\0", b"options\1"


@pytest.mark.parametrize(
    ("options", "note", "expected"),
    [
        ([WITH_VERSIONS], None, False),
        ([WITHOUT_VERSIONS], None, True),
        ([WITHOUT_VERSIONS, WITH_VERSIONS], None, True),
        ([WITHOUT_VERSIONS, WITH_VERSIONS], {"openings": 1, "size": 100}, False),
        (
            [WITHOUT_VERSIONS, WITH_VERSIONS],
            {"openings": 1, "size": 100, "built": [], "raised": True},
            False,
        ),
        (
            [WITHOUT_VERSIONS, WITH_VERSIONS],
            {"openings": 1, "size": 100, "built": [["a"]], "raised": False},
            True,
        ),
        # An earlier release ran again after the repair.
        (
            [WITHOUT_VERSIONS, WITH_VERSIONS, WITHOUT_VERSIONS],
            {"openings": 1, "size": 100},
            True,
        ),
        # The log lost its end since.
        ([WITHOUT_VERSIONS, WITH_VERSIONS], {"openings": 1, "size": 101}, True),
        ([WITHOUT_VERSIONS], [1], True),
    ],
)
def test_the_files_say_whether_an_edit_can_be_half_saved(
    tmp_path: Path, options: list[bytes], note: Any, expected: bool
) -> None:
    _files(tmp_path, *options)
    if note is not None:
        (tmp_path / "sibyl-indexes-built").write_text(json.dumps(note))

    assert rows_are_half_saved(tmp_path) is expected
