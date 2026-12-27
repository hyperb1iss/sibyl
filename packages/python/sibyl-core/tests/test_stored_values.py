"""What a store accepts, and what a reader makes of a row that is already in it."""

from __future__ import annotations

import itertools
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from sibyl_core.auth.memory_policy import (
    UNREADABLE_PROJECT_ID,
    memory_metadata_read_allowed,
    memory_row_project_id,
)
from sibyl_core.errors import WriteRefusedError
from sibyl_core.models.entities import Entity, EntityType, Procedure
from sibyl_core.models.tasks import MAX_TITLE_LENGTH, Epic, Task
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_records import (
    entity_from_surreal_row,
    metadata_with_its_copy,
)
from sibyl_core.services.graph_visibility import graph_row_only_reader
from sibyl_core.services.graph_write_authority import row_project
from sibyl_core.tasks.manager import TaskManager
from sibyl_core.tools import helpers, traverse

FITS = "x" * MAX_TITLE_LENGTH
LONG = FITS + "x"
ODD_VALUES = (
    None,
    "",
    "words",
    LONG,
    7,
    -1,
    True,
    float("inf"),
    float("nan"),
    {"a": 1},
    ["b", 2, None],
    [{"order": "x"}],
    # Read as JSON where an old copy of the metadata may be.
    "[" * 5000,
    "9" * 5000,
    json.dumps({"estimated_hours": 10**400, "confidence": 10**400}),
    '{"deep": ' + "[" * 300 + "]" * 300 + "}",
)


@pytest.mark.parametrize("model", [Task, Procedure, Epic])
def test_no_stored_value_makes_a_row_unreadable(model: type[Entity]) -> None:
    """A row that can't be read takes the whole list it is in with it."""
    kind = model.model_fields["entity_type"].default
    columns = {"attributes", "group_id", "labels", "name_embedding", "project_id", "summary"}
    fields = (set(model.model_fields) | columns) - {"id", "entity_type"}
    for field, value in itertools.product(sorted(fields), ODD_VALUES):
        row = {"uuid": "row", "entity_type": kind.value, "name": "A row"}
        for odd in ({field: value}, {"attributes": {field: value}}):
            entity = entity_from_surreal_row({**row, **odd})
            assert (entity.id, entity.entity_type) == ("row", kind), odd
            assert entity.model_dump_json(), odd


def test_a_procedure_keeps_the_steps_that_can_be_read() -> None:
    steps = [{"description": "no title"}, {"order": 1, "title": "Go"}, "text", None]
    procedure = entity_from_surreal_row(
        {
            "uuid": "row",
            "entity_type": "procedure",
            "name": "A row",
            "attributes": {"steps": steps},
        }
    )
    assert isinstance(procedure, Procedure)
    assert [step.title for step in procedure.steps] == ["Go"]
    assert procedure.metadata["steps"] == steps


def test_a_task_that_was_read_is_not_built_a_second_time() -> None:
    row = {"uuid": "row", "entity_type": "task", "name": LONG}
    task = entity_from_surreal_row({**row, "attributes": {"task_order": float("inf")}})
    assert TaskManager._entity_to_task(TaskManager.__new__(TaskManager), task) is task


@pytest.fixture
async def manager() -> AsyncIterator[EntityManager]:
    client = SurrealGraphClient(group_id="org-title-limit", url="memory://")
    await prepare_graph_schema(client)
    yield EntityManager(client, group_id=client.group_id)
    await client.close()


def row(kind: EntityType, name: str, **metadata: object) -> Entity:
    return Entity(id=f"{kind.value}_one", entity_type=kind, name=name, metadata=metadata)


async def test_a_title_over_the_limit_is_refused_by_every_write(manager: EntityManager) -> None:
    refused = pytest.raises(WriteRefusedError, match=r"exceeds 200 characters.*It has 201")
    for entity in (row(EntityType.TASK, LONG), row(EntityType.TASK, "Short", title=LONG)):
        with refused:
            await manager.create_direct(entity)
        with refused:
            await manager.create_direct_bulk([entity])

    await manager.create_direct(row(EntityType.TASK, FITS), generate_embedding=False)
    for updates in ({"name": LONG}, {"title": LONG}, {"metadata": {"title": LONG}}):
        with refused:
            await manager.update("task_one", updates)
    assert (await manager.get("task_one")).name == FITS


async def test_a_stored_title_over_the_limit_can_stay_or_get_shorter(
    manager: EntityManager,
) -> None:
    await manager.create_direct(row(EntityType.TASK, "Short"), generate_embedding=False)
    await manager._client.execute_query(
        "UPDATE entity SET attributes.title = $long WHERE uuid = 'task_one';", long=LONG
    )
    kept = await manager.update("task_one", {"name": "Shorter", "metadata": {"title": LONG}})
    assert kept is not None
    with pytest.raises(WriteRefusedError):
        await manager.update("task_one", {"title": LONG + "x"})
    fixed = await manager.update("task_one", {"title": "Short again"})
    assert fixed is not None
    assert (await manager.get("task_one")).name == "Short again"


@pytest.mark.parametrize("kind", [EntityType.DOCUMENT, EntityType.EPIC])
async def test_only_tasks_have_the_limit(manager: EntityManager, kind: EntityType) -> None:
    await manager.create_direct(row(kind, LONG), generate_embedding=False)
    await manager.update(f"{kind.value}_one", {"name": LONG + "x"})
    assert (await manager.get(f"{kind.value}_one")).name == LONG + "x"


@pytest.mark.parametrize("value", [[], {}, False, 0, 5, ["project"], b"project"])
@pytest.mark.parametrize("kind", ["task", "epic", "note"])
def test_a_project_that_is_no_text_is_nobodys_to_every_reader(kind: str, value: object) -> None:
    row = {
        "uuid": "row",
        "entity_type": kind,
        "created_by": "ada",
        "attributes": {"project_id": value},
    }
    entity = entity_from_surreal_row(row)
    readings = {
        row_project(entity),
        helpers._project_id_for_policy(entity),
        traverse._entity_project_id(entity),
        memory_row_project_id(entity.metadata),
        memory_row_project_id(row["attributes"]),
    }
    assert readings == {UNREADABLE_PROJECT_ID}
    # Not even its writer's: that would take it for a row that has no project.
    assert graph_row_only_reader(entity) is None
    for metadata in (
        entity.metadata,
        row["attributes"],
        {**entity.metadata, "memory_scope": "organization"},
    ):
        for stated in (None, UNREADABLE_PROJECT_ID):
            assert not memory_metadata_read_allowed(
                metadata,
                principal_id="ada",
                row_author_id="ada",
                private_scope_granted=True,
                accessible_projects={UNREADABLE_PROJECT_ID, str(value)},
                row_project_id=stated,
            )


def test_a_private_row_stays_its_owners_whatever_its_project_is() -> None:
    row = {
        "uuid": "row",
        "entity_type": "note",
        "attributes": {"project_id": [], "memory_scope": "private", "principal_id": "ada"},
    }
    readers = {
        reader: memory_metadata_read_allowed(
            entity_from_surreal_row(row).metadata,
            principal_id=reader,
            row_author_id=None,
            private_scope_granted=True,
            accessible_projects=set(),
        )
        for reader in ("ada", "grace")
    }
    assert readers == {"ada": True, "grace": False}


@pytest.mark.parametrize(
    "odd",
    [r'"\ud83d"', "[" * 300 + "]" * 300, "9" * 5000],
    ids=["half an emoji", "too deep", "too long a number"],
)
@pytest.mark.parametrize(
    ("said", "outside", "readers"),
    [
        ({"memory_scope": "private", "principal_id": "ada"}, {}, set()),
        ({"memory_scope": "private", "principal_id": "ada"}, {"project_id": "team"}, set()),
        ({"project_id": "team"}, {}, set()),
        ({"project_id": "team"}, {"project_id": "team"}, {"ada", "grace"}),
        ({}, {}, {"ada"}),
        # These name nobody, as in a copy that can be read.
        ({"project_id": None, "memory_scope": None}, {}, {"ada"}),
        ({"project_id": "", "memory_scope": ""}, {}, {"ada"}),
        ({"note": "project_id"}, {}, {"ada"}),
        ({"project_id": None, "memory_scope": "private"}, {}, set()),
        ({"project_id": 5}, {}, set()),
        ({"principal_id": "grace"}, {"memory_scope": "private"}, set()),
        ({"principal_id": "grace"}, {"memory_scope": "private", "principal_id": "ada"}, {"ada"}),
        ({"created_by": "grace"}, {"project_id": "team"}, {"ada", "grace"}),
        ({"created_by": "grace"}, {"created_by": "ada"}, {"ada"}),
    ],
)
def test_a_snapshot_that_cannot_be_read_opens_nothing(
    odd: str, said: dict[str, Any], outside: dict[str, str], readers: set[str]
) -> None:
    snapshot = json.dumps(said)[:-1] + (", " if said else "") + f'"odd": {odd}}}'
    row = {
        "uuid": "row",
        "entity_type": "note",
        "attributes": {**outside, "metadata": snapshot},
    }
    projects = {"ada": {"team"}, "grace": {"team"}, "stranger": set()}
    read = entity_from_surreal_row(row).metadata
    # No writer stores a copy, so what is stored anew has to say this without it.
    for metadata in (read, metadata_with_its_copy(row["attributes"])):
        assert {
            reader
            for reader, theirs in projects.items()
            if memory_metadata_read_allowed(
                {key: value for key, value in metadata.items() if key != "metadata"},
                row_author_id="ada",
                principal_id=reader,
                private_scope_granted=True,
                accessible_projects=theirs,
            )
        } == readers
