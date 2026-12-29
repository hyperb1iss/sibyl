"""The condition a search hands to the database agrees with the checks that follow it.

It may let through a row that the checks drop. It must never leave one out that
they would keep, whatever the row looks like: rows written by older versions
have their fields in other places, and metadata can hold any type.
"""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY, memory_scope_policy_key
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_records import _entity_from_row
from sibyl_core.services.graph_row_filter import (
    EVERY_ROW,
    RowFilter,
    rows_asked_for,
    rows_open_to,
)
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.tools.search import _matches_graph_filters
from tests.test_retrieval_projectless_rows import graph as graph

PEOPLE = ("alice", "bob")
PROJECTS = ("proj-p", "proj-q", "proj-r")
EARLY, MIDDLE, LATE = (datetime(2026, month, 1, tzinfo=UTC) for month in (1, 6, 12))
GRANTS = {
    memory_scope_policy_key(scope, key)
    for scope, key in (
        (MemoryScope.PRIVATE, "alice"),
        (MemoryScope.PROJECT, "proj-p"),
        (MemoryScope.PROJECT, "proj-r"),
        (MemoryScope.TEAM, "team-b"),
        (MemoryScope.ORGANIZATION, None),
    )
}


def _reader(user: str | None, projects: set[str] | None, **also: Any) -> ReaderScope:
    return ReaderScope(
        user_id=user, accessible_projects=projects, **{"memory_grants": None, **also}
    )


READERS = {
    "one project": _reader("alice", {"proj-p"}),
    "no project": _reader("alice", set()),
    "two projects and a team": _reader(
        "alice",
        {"proj-p", "proj-q"},
        accessible_teams={"team-a"},
        accessible_delegations={"delegation-a"},
    ),
    "a key with limits": _reader("alice", {"proj-p"}, memory_grants=GRANTS),
    "nobody": _reader(None, {"proj-p"}),
    "unknown projects": _reader("alice", None),
}
QUESTIONS: tuple[dict[str, Any], ...] = (
    {},
    {"project": "proj-p"},
    # Its own row says that it is part of another one.
    {"project": "proj-q"},
    {"project": "proj-r"},
    {"status": "doing, Done"},
    {"project": "proj-p", "status": "todo"},
    {"category": "Infra"},
    {"category": "ß"},
    {"language": "python"},
    {"assignee": "ALICE"},
    {"source": "manual"},
    {"since_date": MIDDLE},
    {"as_of": MIDDLE},
)


def _rows(count: int) -> list[dict[str, Any]]:
    """Rows with every field in every place, and with values nobody planned for."""
    dice = random.Random(7)
    kinds = [kind.value for kind in (EntityType.TASK, EntityType.NOTE, EntityType.DECISION)]
    fields: dict[str, tuple[Any, ...]] = {
        "memory_scope": (None, None, "", *(scope.value for scope in MemoryScope)),
        "scope_key": (None, "", *PEOPLE, *PROJECTS, "team-a", "team-b", "delegation-a"),
        "principal_id": (None, "", *PEOPLE),
        "created_by": (None, "", *PEOPLE),
        "project_id": (None, None, "", *PROJECTS),
        "status": (None, "", "todo", "doing", "Done"),
        "category": (None, "infra", "Infrastructure", "STRAßE", ["infra"]),
        "languages": (None, [], ["Python", "go"], ["PYTHON3"], "python", [3]),
        "assignees": (None, [], ["alice"], ["Bob", "Alice"], "Alice", 7),
        "source_id": (None, "manual", "other"),
        "lifecycle_state": (*[None] * 9, "", "active", "Archived", "superseded", ["archived"]),
        "review_state": (*[None] * 9, "", "promoted", "hidden"),
    }
    columns = ("memory_scope", "created_by", "project_id", "status")
    rows = []
    for number in range(count):
        values = {name: dice.choice(options) for name, options in fields.items()}
        # Half of the metadata isn't there at all, which is different from null.
        bag = {name: value for name, value in values.items() if value is not None or number % 2}
        row = {name: dice.choice((None, values[name])) for name in columns}
        if number % 9 == 0:
            bag = {METADATA_COPY_KEY: json.dumps(bag) if number % 2 else bag}
        rows.append(
            {
                **{name: value for name, value in row.items() if value is not None},
                "uuid": f"row-{number}",
                "name": f"Row {number}",
                "entity_type": dice.choice(kinds),
                "attributes": bag,
                "created_at": dice.choice((EARLY, MIDDLE, LATE)),
            }
        )
    rows += [
        {"uuid": project, "name": project, "entity_type": "project", "attributes": part_of}
        | part_of
        for project, part_of in zip(PROJECTS, ({}, {"project_id": "proj-p"}, {}), strict=True)
    ]
    return rows


def _kept(entity: Any, reader: ReaderScope, asked: dict[str, Any]) -> bool:
    checks = dict.fromkeys(("language", "category", "status", "project", "source", "assignee"))
    return graph_metadata_recallable(entity.metadata) and _matches_graph_filters(
        entity,
        **{**checks, "since_date": None, **asked},
        principal_id=reader.user_id,
        allowed_memory_scope_keys=reader.memory_grants,
        accessible_projects=reader.accessible_projects,
        accessible_teams=reader.accessible_teams,
        accessible_delegations=reader.accessible_delegations,
    )


async def _read(graph: SurrealGraphClient, rows: RowFilter) -> set[str]:
    query = f"SELECT uuid FROM {rows.source} WHERE {rows.where};"
    found = await graph.execute_query(query, **rows.params)
    return {row["uuid"] for row in normalize_records(found)}


async def test_no_row_that_the_checks_keep_is_left_out(graph: SurrealGraphClient) -> None:
    await graph.execute_query("DELETE entity RETURN NONE;")
    rows = [{**row, "group_id": graph.group_id} for row in _rows(800)]
    await graph.execute_query("INSERT INTO entity $rows RETURN NONE;", rows=rows)
    stored = normalize_records(await graph.execute_query("SELECT * FROM entity;"))
    entities = [_entity_from_row(row) for row in stored]
    assert len(entities) == len(rows)

    kept_somewhere = set()
    for name, reader in READERS.items():
        for asked in QUESTIONS:
            kept = {entity.id for entity in entities if _kept(entity, reader, asked)}
            words = {key.removesuffix("_date"): value for key, value in asked.items()}
            project = words.pop("project", None)
            condition = rows_asked_for(rows_open_to(reader, project=project), **words)
            read = await _read(graph, condition)
            of_the_table = await _read(graph, replace(condition, source=EVERY_ROW.source))
            assert kept - read == set(), (name, asked)
            assert read == of_the_table, (name, asked)
            if reader.accessible_projects is not None:
                # It narrows as well, or it would be of no use.
                assert len(read) < len(rows) * 0.6, (name, asked, len(read))
            if kept:
                kept_somewhere.add((name, str(asked)))
    # Every reader gets something for nearly every question.
    assert len(kept_somewhere) > len(READERS) * len(QUESTIONS) * 0.7


async def test_rows_that_no_answer_can_hold_are_not_read(graph: SurrealGraphClient) -> None:
    """They are in the reader's project, and still can't take the place of another row."""
    here = {"project_id": "proj-p", "principal_id": "bob"}
    rows = {
        "for the project": here,
        "for everybody": {**here, "memory_scope": "project", "scope_key": "proj-p"},
        "her own": {**here, "memory_scope": "private", "principal_id": "alice"},
        "of her team": {**here, "memory_scope": "team", "scope_key": "team-a"},
        "his own": {**here, "memory_scope": "private"},
        "of another team": {**here, "memory_scope": "team", "scope_key": "team-b"},
        "archived": {**here, "lifecycle_state": "archived"},
        "replaced": {**here, "lifecycle_state": "superseded"},
        "hidden": {**here, "review_state": "hidden"},
    }
    await graph.execute_query("DELETE entity RETURN NONE;")
    stored = [
        {"uuid": f"{name}, {place}", "name": name, "entity_type": "note", **fields}
        for name, bag in rows.items()
        for place, fields in {
            "in its metadata": {"attributes": bag, "project_id": "proj-p"},
            # Releases before 1.3 wrote some fields only as columns.
            "in its columns": {
                "attributes": {key: bag[key] for key in bag if key != "memory_scope"},
                "project_id": "proj-p",
                "memory_scope": bag.get("memory_scope"),
            },
        }.items()
    ]
    await graph.execute_query(
        "INSERT INTO entity $rows RETURN NONE;",
        rows=[
            {key: value for key, value in row.items() if value is not None}
            | {"group_id": graph.group_id}
            for row in stored
        ],
    )
    reader = _reader("alice", {"proj-p"}, accessible_teams={"team-a"})

    read = await _read(graph, rows_open_to(reader))

    assert {name.split(",")[0] for name in read} == {
        "for the project",
        "for everybody",
        "her own",
        "of her team",
    }
    assert len(read) == 8


async def test_a_row_without_a_project_is_read_only_by_whom_it_is_for(
    graph: SurrealGraphClient,
) -> None:
    rows = {
        "hers": {"created_by": "alice"},
        "his": {"created_by": "bob"},
        "for everybody": {"created_by": "bob", "memory_scope": "organization"},
        "in a project": {"created_by": "bob", "project_id": "proj-r"},
    }
    await graph.execute_query("DELETE entity RETURN NONE;")
    await graph.execute_query(
        "INSERT INTO entity $rows RETURN NONE;",
        rows=[
            {"uuid": name, "name": name, "entity_type": "note", "attributes": bag}
            | {"group_id": graph.group_id}
            for name, bag in rows.items()
        ],
    )
    for projects, theirs in ((None, {"in a project"}), ({"proj-p"}, set())):
        read = await _read(graph, rows_open_to(_reader("alice", projects)))
        assert read == {"hers", "for everybody"} | theirs


async def test_rows_of_other_projects_are_not_read(graph: SurrealGraphClient) -> None:
    reader = _reader("alice", {"proj-p", "proj-q"})
    for project, theirs in ((None, {"proj-p", "proj-q"}), ("proj-p", {"proj-p"})):
        condition = rows_open_to(reader, project=project)
        rows = normalize_records(
            await graph.execute_query(
                "SELECT uuid, project_id ?? attributes.project_id AS project FROM entity "
                f"WHERE {condition.where};",
                **condition.params,
            )
        )
        assert rows
        assert {row["project"] for row in rows if row.get("project")} <= theirs


@pytest.mark.parametrize("text", ["it's", 'a "word"', "back\\slash", "Größe", "tab\there", ""])
def test_a_text_that_the_database_may_compare_differently_is_left_to_the_checks(text: str) -> None:
    open_rows = rows_open_to(_reader("alice", {"proj-p"}))

    asked = rows_asked_for(open_rows, status=text, category=text, language=text, assignee=text)

    assert asked == open_rows


def test_only_the_rows_of_one_project_are_read_by_index() -> None:
    """One by one, the rows of many projects take longer than the whole table."""
    one, two = (rows_open_to(_reader("alice", set(names))) for names in (PROJECTS[:1], PROJECTS))

    assert "project_id IN $project_ids" in one.source
    assert two.source == EVERY_ROW.source
