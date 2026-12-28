from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any
from unittest.mock import patch

import pytest

from sibyl_core.auth.memory_policy import (
    MEMORY_OWNER_METADATA_KEYS,
    memory_metadata_read_allowed,
    memory_row_names_audience,
    stamp_memory_scope_metadata,
)
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.migrate import row_changes
from sibyl_core.migrate.scope_backfill import (
    LEFT_NEEDS_OWNER,
    LEFT_PRIVATE_WITHOUT_OWNER,
    LEFT_PROJECT_UNREADABLE,
    SCOPE_BACKFILL_PRIOR_KEY,
    SCOPE_BACKFILL_SOURCE_KEY,
    SOURCE_CRAWLER,
    SOURCE_DERIVED_PROJECT,
    SOURCE_OLD_COPY,
    SOURCE_ORGANIZATION_OWNER,
    SOURCE_RAW_CAPTURE,
    SOURCE_RECORDED_WRITER,
    SOURCE_SOURCE_MEMORY,
    SOURCE_TASK,
    ScopeBackfillResult,
    backfill_entity_scope_in_org,
    count_waiting_rows,
    name_of_closed_scope,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import AuthorType
from sibyl_core.services import graph_entity_store
from sibyl_core.services.graph import (
    EntityManager,
    RelationshipManager,
    SurrealGraphClient,
    normalize_records,
    prepare_graph_schema,
)
from sibyl_core.services.graph_client import mark_graph_schema_dirty
from sibyl_core.services.graph_entity_store import _update_entity_embeddings_if_current
from sibyl_core.services.graph_records import entities_from_rows, entity_from_surreal_row
from sibyl_core.services.graph_task_notes import Insert
from sibyl_core.services.graph_visibility import graph_row_read_allowed
from sibyl_core.services.usage import (
    MemoryUsageItemKind,
    MemoryUsageStamp,
    _stamp_graph_entity,
)
from sibyl_core.tasks.notes import write_task_note
from tests.conftest import StoreConnection


# Each test gets its own org: the embedded memory:// store is keyed by group
# id within the process, so a shared one lets rows from one test be scanned by
# the next and every count assertion becomes a lie.
def _org(name: str) -> str:
    return f"org-scope-{name}"


@pytest.fixture(params=["embedded", "live"])
def connection(request: pytest.FixtureRequest) -> StoreConnection:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    return request.getfixturevalue("store_connection")


@asynccontextmanager
async def _graph(
    name: str, connection: StoreConnection | None = None
) -> AsyncIterator[tuple[SurrealGraphClient, EntityManager]]:
    store = connection.graph if connection else {"url": "memory://"}
    client = SurrealGraphClient(group_id=_org(name), **store)
    try:
        await prepare_graph_schema(client)
        yield client, EntityManager(client, group_id=client.group_id)
    finally:
        await client.close()
        # The next store starts empty, and preparing one is remembered per group.
        mark_graph_schema_dirty(client.group_id)


# Everybody in the organization: three people, and a bot.
PEOPLE = frozenset({"ada", "bo", "olive"})
BOT = "bot"
MEMBERS = PEOPLE | {BOT}
# An account that isn't in it any more.
FORMER = "11111111-1111-4111-8111-111111111111"


@dataclass
class _Captures:
    """The raw captures of a test: what each one says, and whose copy stands beside a row."""

    said: dict[str, tuple[str, str | None, str | None]] = field(default_factory=dict)
    writers: dict[str, str] = field(default_factory=dict)

    async def audience(self, raw_memory_id: str) -> tuple[str, str | None, str | None] | None:
        return self.said.get(raw_memory_id)

    async def writer(self, entity_id: str) -> str | None:
        return self.writers.get(entity_id)


async def _run(
    client: SurrealGraphClient,
    *,
    captures: dict[str, tuple[str, str | None, str | None]] | None = None,
    writers: dict[str, str] | None = None,
    owner: str | None = None,
    dry_run: bool = False,
    reverse: bool = False,
) -> ScopeBackfillResult:
    return await backfill_entity_scope_in_org(
        client,
        group_id=client.group_id,
        captures=_Captures(captures or {}, writers or {}),
        members=MEMBERS,
        bots=frozenset({BOT}),
        owner=owner,
        dry_run=dry_run,
        reverse=reverse,
    )


async def _waiting(client: SurrealGraphClient, captures: _Captures | None = None) -> int:
    """How many rows a server would tell its operator about."""
    return await count_waiting_rows(
        client, group_id=client.group_id, captures=captures or _Captures(), members=MEMBERS
    )


async def _readers(
    client: SurrealGraphClient, read_allowed: Callable[..., bool] = graph_row_read_allowed
) -> dict[str, set[str]]:
    """Who reads each stored row: ada and bo in proj-a, bo in team-7, olive in neither."""
    rows = normalize_records(await client.execute_query("SELECT * FROM entity;"))
    return {
        entity.id: {
            person
            for person, projects, teams in (
                ("ada", {"proj-a"}, set()),
                ("bo", {"proj-a"}, {"team-7"}),
                ("olive", set(), set()),
            )
            if read_allowed(
                entity,
                principal_id=person,
                accessible_projects=projects,
                accessible_teams=teams,
                allowed_memory_scope_keys=None,
            )
        }
        for entity in entities_from_rows(rows)
    }


async def _as_given(records: Sequence[dict[str, Any]], insert: Insert) -> object:
    return await insert(list(records), "", {})


async def _seed(manager: EntityManager, rows: list[Entity]) -> None:
    """Store rows as old releases did, which put no note beside its task."""
    with patch.object(graph_entity_store, "insert_where_they_belong", _as_given):
        for row in rows:
            await manager.create_direct(row)


async def _keep_only_in_the_json_copy(client: SurrealGraphClient, *names: str) -> None:
    """Rewrite rows the way the oldest releases stored them."""
    for row in normalize_records(
        await client.execute_query("SELECT * FROM entity WHERE uuid IN $names;", names=names)
    ):
        await client.execute_query(
            "UPDATE entity SET project_id = NONE, memory_scope = NONE,"
            " attributes = { metadata: $kept } WHERE uuid = $uuid;",
            uuid=row["uuid"],
            kept=json.dumps(entity_from_surreal_row(row).metadata, default=str),
        )


def _row(
    entity_id: str,
    *,
    entity_type: EntityType = EntityType.EPISODE,
    created_by: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Entity:
    return Entity(
        id=entity_id,
        entity_type=entity_type,
        name=entity_id,
        content="body",
        created_by=created_by,
        metadata=metadata or {},
    )


async def _scopes(client: SurrealGraphClient) -> dict[str, dict[str, Any]]:
    rows = normalize_records(
        await client.execute_query(
            """
            SELECT uuid, memory_scope, attributes FROM entity
            WHERE group_id = $group_id ORDER BY uuid;
            """,
            group_id=client.group_id,
        )
    )
    return {
        str(row["uuid"]): {
            "column": row.get("memory_scope"),
            "attributes": row.get("attributes") or {},
        }
        for row in rows
    }


@pytest.mark.asyncio
async def test_a_graph_with_nothing_to_do_is_a_no_op() -> None:
    """A fresh install has no legacy rows, and the pass must not invent work."""
    async with _graph("nothing-to-do") as (client, manager):
        await _seed(
            manager, [_row("already", metadata={"memory_scope": "private", "principal_id": "ada"})]
        )

        result = await _run(client)

        assert result.success is True
        assert result.scanned == 0
        assert result.stamped == 0


@pytest.mark.asyncio
async def test_a_dry_run_counts_without_writing() -> None:
    async with _graph("dry-run") as (client, manager):
        await _seed(manager, [_row("scopeless", metadata={"project_id": "proj-a"})])

        result = await _run(client, dry_run=True)

        assert result.stamped == 1
        assert (await _scopes(client))["scopeless"]["column"] in (None, "")
        # A dry run writes nothing, so the row it would stamp is still scopeless
        # and the sweep sees it. That is not outstanding work: reporting it as
        # unreached told an operator to re-run a pass that had nothing to finish.
        assert result.remaining == 1
        assert result.outstanding == 0


@pytest.mark.asyncio
async def test_the_true_scope_is_recovered_before_any_default_applies() -> None:
    """Deriving first would stamp a genuinely private memory as org-readable.

    That converts a missing field into a real leak, so recovery has to win.
    """
    async with _graph("recovery-first") as (client, manager):
        # Carries a project_id too, so the derivation would have claimed it.
        await _seed(
            manager,
            [_row("was_private", metadata={"raw_memory_id": "raw-1", "project_id": "proj-a"})],
        )

        result = await _run(client, captures={"raw-1": ("private", None, "user-1")})

        assert result.stamped_by_rule == {SOURCE_RAW_CAPTURE: {"episode": 1}}
        row = (await _scopes(client))["was_private"]
        assert row["column"] == "private"
        assert row["attributes"]["principal_id"] == "user-1"
        assert row["attributes"][SCOPE_BACKFILL_SOURCE_KEY] == SOURCE_RAW_CAPTURE


@pytest.mark.asyncio
async def test_a_project_row_keeps_its_project_gate_rather_than_widening() -> None:
    """Defaulting a project-gated row to org would widen who can read it."""
    async with _graph("project-gate") as (client, manager):
        await _seed(manager, [_row("in_project", metadata={"project_id": "proj-a"})])

        result = await _run(client)

        assert result.stamped_by_rule == {SOURCE_DERIVED_PROJECT: {"episode": 1}}
        row = (await _scopes(client))["in_project"]
        assert row["column"] == "project"
        assert row["attributes"]["scope_key"] == "proj-a"
        assert row["attributes"][SCOPE_BACKFILL_SOURCE_KEY] == SOURCE_DERIVED_PROJECT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "scope_key", "writer", "readers"),
    [
        pytest.param("private", None, "ada", {"ada"}, id="private"),
        pytest.param("project", "proj-a", "ada", {"ada", "bo"}, id="project"),
        pytest.param("team", "team-7", "ada", {"bo"}, id="team"),
        # Nobody can belong to these, so they stay with whoever wrote them.
        pytest.param("team", None, "ada", {"ada"}, id="team-without-a-key"),
        pytest.param("shared", "team-7", "ada", {"ada"}, id="retired-shared"),
        pytest.param("nonsense", None, "ada", {"ada"}, id="unknown"),
        # Without that person they are the owner's, unless they said private.
        pytest.param("shared", "team-7", FORMER, {"olive"}, id="retired-shared-of-somebody-gone"),
        pytest.param("private", None, FORMER, set(), id="private-of-somebody-gone"),
    ],
)
async def test_a_memory_takes_the_audience_its_capture_was_given(
    scope: str, scope_key: str | None, writer: str, readers: set[str]
) -> None:
    async with _graph(f"capture-{scope}-{scope_key}-{writer}") as (client, manager):
        await _seed(manager, [_row("memory", metadata={"raw_memory_id": "raw-1"})])
        assert (await _readers(client))["memory"] == set()

        result = await _run(client, captures={"raw-1": (scope, scope_key, writer)}, owner="olive")

        rule = SOURCE_ORGANIZATION_OWNER if readers == {"olive"} else SOURCE_RAW_CAPTURE
        assert result.stamped_by_rule == {rule: {"episode": 1}}
        assert (await _readers(client))["memory"] == readers


@pytest.mark.asyncio
async def test_a_task_note_is_read_by_the_people_who_read_its_task() -> None:
    async with _graph("task-notes") as (client, manager):
        await _seed(
            manager,
            [
                _row("shared", entity_type=EntityType.TASK, metadata={"project_id": "proj-a"}),
                _row("own", entity_type=EntityType.TASK, created_by="ada"),
                _row(
                    "for_team",
                    entity_type=EntityType.TASK,
                    metadata={"memory_scope": "team", "scope_key": "team-7"},
                ),
                *(
                    _row(
                        f"note_on_{task}",
                        entity_type=EntityType.NOTE,
                        created_by="olive",
                        metadata={"task_id": task},
                    )
                    for task in ("shared", "own", "for_team", "gone")
                ),
            ],
        )

        result = await _run(client)

        assert result.stamped_by_rule[SOURCE_TASK] == {"note": 3}
        # The task is gone, so the note is what its writer said.
        assert result.stamped_by_rule[SOURCE_RECORDED_WRITER] == {"note": 1}
        readers = await _readers(client)
        assert readers["note_on_shared"] == readers["shared"] == {"ada", "bo"}
        assert readers["note_on_own"] == readers["own"] == {"ada"}
        assert readers["note_on_for_team"] == readers["for_team"] == {"bo"}
        assert readers["note_on_gone"] == {"olive"}
        # The same shape a note is written in, so project lists include it.
        notes = await _scopes(client)
        assert notes["note_on_shared"]["attributes"]["project_id"] == "proj-a"


_TASKS: dict[str, dict[str, Any]] = {
    "in a project": {"project_id": "proj-a"},
    "in a project by a stamp": {
        "project_id": "proj-a",
        "memory_scope": "project",
        "scope_key": "proj-a",
    },
    "private in a project": {
        "project_id": "proj-a",
        "memory_scope": "private",
        "principal_id": "ada",
    },
    "for a team": {"memory_scope": "team", "scope_key": "team-7"},
    "outside every project": {},
    "in a project, in the old copy": {"project_id": "proj-a"},
    "private, in the old copy": {
        "project_id": "proj-a",
        "memory_scope": "private",
        "principal_id": "ada",
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("task", _TASKS)
async def test_an_old_note_ends_with_the_readers_a_new_one_gets(task: str) -> None:
    """The releases up to 1.7 stored a note without its task's project."""
    async with _graph(f"old-note-{task}") as (client, manager):
        await _seed(
            manager,
            [
                _row("task", entity_type=EntityType.TASK, created_by="ada", metadata=_TASKS[task]),
                _row(
                    "old",
                    entity_type=EntityType.NOTE,
                    created_by="bo",
                    metadata={"task_id": "task"},
                ),
                _row(
                    "old-passage",
                    entity_type=EntityType.PASSAGE,
                    metadata={
                        "source_entity_id": "old",
                        "parent_entity_id": "old",
                        "source_entity_type": "note",
                    },
                ),
                _row(
                    "hers",
                    entity_type=EntityType.NOTE,
                    created_by="ada",
                    metadata={
                        "task_id": "task",
                        "memory_scope": "private",
                        "principal_id": "ada",
                    },
                ),
            ],
        )
        if "old copy" in task:
            await _keep_only_in_the_json_copy(client, "task")
        may_read = (await _readers(client))["task"]
        assert may_read

        result = await _run(client)

        assert (result.outstanding, result.left) == (0, {})
        await write_task_note(
            await manager.get("task"),
            entity_manager=manager,
            relationship_manager=RelationshipManager(client, group_id=client.group_id),
            note_id="new",
            content="body",
            author_type=AuthorType.USER,
            author_name="Bo",
            created_at=datetime.now(UTC),
            created_by="bo",
        )
        assert await _readers(client) == {
            "task": may_read,
            "old": may_read,
            "old-passage": may_read,
            "new": may_read,
            "hers": {"ada"},
        }
        assert (await _run(client)).scanned == 0


def _read_allowed_in_1_7(entity: Entity, **reader: Any) -> bool:
    """1.7 showed a row that named no reader to everybody, and knew no scope for that."""
    if not memory_row_names_audience(entity.metadata):
        return True
    if entity.metadata.get("memory_scope") == "organization":
        return False
    return graph_row_read_allowed(entity, **reader)


@pytest.mark.asyncio
async def test_a_server_not_yet_upgraded_shows_each_row_to_its_new_readers() -> None:
    """An operator can run the pass first, so no upgrade hides a row without a writer."""
    async with _graph("before-the-upgrade") as (client, manager):
        await _seed(
            manager,
            [
                _row("work", entity_type=EntityType.TASK, metadata={"project_id": "proj-a"}),
                _row("note", entity_type=EntityType.NOTE, metadata={"task_id": "work"}),
                _row("crawled", metadata={"created_by": "crawler_graph_integration"}),
                _row("private", metadata={"raw_memory_id": "raw-private"}),
                _row("team", metadata={"raw_memory_id": "raw-team"}),
                _row("lost"),
            ],
        )
        everybody = set(PEOPLE)
        in_project = {"work": {"ada", "bo"}}
        loose = ("note", "crawled", "private", "team", "lost")
        assert await _readers(client) == in_project | {row: set() for row in loose}
        assert await _readers(client, _read_allowed_in_1_7) == in_project | {
            row: everybody for row in loose
        }

        await _run(
            client,
            captures={
                "raw-private": ("private", None, "ada"),
                "raw-team": ("team", "team-7", "ada"),
            },
            owner="olive",
        )

        found = in_project | {
            "note": {"ada", "bo"},
            "private": {"ada"},
            "team": {"bo"},
            "lost": {"olive"},
        }
        assert await _readers(client) == found | {"crawled": everybody}
        # Only what was crawled waits for the upgrade.
        assert await _readers(client, _read_allowed_in_1_7) == found | {"crawled": set()}


@pytest.mark.asyncio
async def test_a_note_that_names_another_project_keeps_its_readers() -> None:
    """The old releases left notes behind when their task moved."""
    async with _graph("left-behind") as (client, manager):
        await _seed(
            manager,
            [
                _row("task", entity_type=EntityType.TASK, metadata={"project_id": "proj-b"}),
                _row(
                    "note",
                    entity_type=EntityType.NOTE,
                    metadata={"task_id": "task", "project_id": "proj-a"},
                ),
            ],
        )
        before = await _readers(client)

        result = await _run(client)

        assert result.stamped_by_rule == {SOURCE_DERIVED_PROJECT: {"task": 1, "note": 1}}
        assert await _readers(client) == before == {"task": set(), "note": {"ada", "bo"}}


@pytest.mark.asyncio
async def test_a_row_keeps_the_audience_only_its_old_copy_names() -> None:
    async with _graph("old-copy") as (client, manager):
        await _seed(
            manager,
            [
                _row(
                    "hers",
                    metadata={
                        "project_id": "proj-a",
                        "memory_scope": "private",
                        "principal_id": "ada",
                    },
                ),
                _row("teams", metadata={"memory_scope": "team", "scope_key": "team-7"}),
                _row("work", entity_type=EntityType.TASK, metadata={"project_id": "proj-a"}),
            ],
        )
        before = await _readers(client)
        await _keep_only_in_the_json_copy(client, "hers", "teams", "work")
        # Their readers find them without the run, so no operator hears of them.
        assert await _waiting(client) == 0

        result = await _run(client)

        assert result.stamped_by_rule == {
            SOURCE_OLD_COPY: {"episode": 2},
            SOURCE_DERIVED_PROJECT: {"task": 1},
        }
        assert (
            await _readers(client)
            == before
            == {"hers": {"ada"}, "teams": {"bo"}, "work": {"ada", "bo"}}
        )
        assert (await _scopes(client))["hers"]["column"] == "private"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [EntityType.TASK, EntityType.EPIC, EntityType.EPISODE])
async def test_a_private_row_whose_old_copy_names_nobody_goes_to_its_writer(
    kind: EntityType, connection: StoreConnection
) -> None:
    async with _graph(f"private-old-copy-{kind.value}", connection) as (client, manager):
        private = {"memory_scope": "private"}
        await _seed(manager, [_row("row", entity_type=kind, created_by="ada", metadata=private)])
        await _keep_only_in_the_json_copy(client, "row")
        assert await _readers(client) == {"row": set()}

        result = await _run(client)

        assert result.stamped_by_rule == {SOURCE_RECORDED_WRITER: {kind.value: 1}}
        assert (result.repaired, result.outstanding, result.left) == (1, 0, {})
        assert await _readers(client) == {"row": {"ada"}}


@pytest.mark.asyncio
async def test_what_was_taken_out_of_a_memory_stays_with_the_memory() -> None:
    """A passage holds the memory's own words, and records no writer of its own."""
    async with _graph("derived-rows") as (client, manager):
        await _seed(
            manager,
            [
                _row("kept", metadata={"raw_memory_id": "raw-1", "project_id": "proj-a"}),
                _row(
                    "passage",
                    entity_type=EntityType.PASSAGE,
                    metadata={"source_entity_id": "kept", "project_id": "proj-a"},
                ),
            ],
        )

        result = await _run(client, captures={"raw-1": ("private", None, "ada")}, owner="olive")

        assert result.stamped_by_rule[SOURCE_SOURCE_MEMORY] == {"passage": 1}
        assert await _readers(client) == {"kept": {"ada"}, "passage": {"ada"}}


@pytest.mark.asyncio
async def test_a_memory_nobody_else_claims_goes_to_its_writer_then_the_owner() -> None:
    """A program's name in the writer field is nobody, and neither is a deleted account."""
    async with _graph("writer-then-owner") as (client, manager):
        await _seed(
            manager,
            [
                _row("by_ada", created_by="ada"),
                _row("by_bo_in_the_bag", metadata={"created_by": "bo"}),
                _row("by_a_program", created_by="raw_promotion"),
                _row("by_someone_gone", created_by="former-user"),
                _row("by_nobody"),
            ],
        )

        waiting = await _run(client)
        assert waiting.stamped_by_rule == {SOURCE_RECORDED_WRITER: {"episode": 2}}
        assert waiting.left == dict.fromkeys(
            ("by_a_program", "by_nobody", "by_someone_gone"), LEFT_NEEDS_OWNER
        )
        assert waiting.needs_owner == 3
        assert (await _readers(client))["by_nobody"] == set()

        named = await _run(client, owner="olive")

        assert named.stamped_by_rule == {SOURCE_ORGANIZATION_OWNER: {"episode": 3}}
        assert named.left == {}
        assert await _readers(client) == {
            "by_ada": {"ada"},
            "by_bo_in_the_bag": {"bo"},
            "by_a_program": {"olive"},
            "by_someone_gone": {"olive"},
            "by_nobody": {"olive"},
        }


@pytest.mark.asyncio
async def test_what_somebody_who_left_kept_private_never_goes_to_the_owner() -> None:
    """The rest of what they wrote does, as a deleted account's does."""
    private = {"memory_scope": "private"}
    async with _graph("left-the-organization") as (client, manager):
        await _seed(
            manager,
            [
                _row("unscoped", created_by=FORMER),
                _row("work", entity_type=EntityType.TASK, created_by=FORMER),
                _row("kept_private", metadata={"raw_memory_id": "raw-1"}),
                _row("part", metadata={"source_entity_id": "kept_private"}),
                _row("lost_its_owner", created_by=FORMER, metadata=dict(private)),
                _row("private_before", metadata=private | {"principal_id": FORMER}),
                _row("keyed_before", metadata=private | {"scope_key": FORMER}),
                _row("hers", metadata=private | {"principal_id": "ada"}),
            ],
        )
        captures = {"raw-1": ("private", None, FORMER)}
        assert await _waiting(client, _Captures(captures)) == 4

        result = await _run(client, captures=captures, owner="olive")

        assert result.stamped_by_rule == {
            SOURCE_ORGANIZATION_OWNER: {"episode": 1, "task": 1},
            SOURCE_RAW_CAPTURE: {"episode": 1},
            SOURCE_SOURCE_MEMORY: {"episode": 1},
            SOURCE_RECORDED_WRITER: {"episode": 1},
        }
        assert await _waiting(client, _Captures(captures)) == 0
        again = await _run(client, captures=captures, owner="olive")
        assert (again.scanned, again.outstanding) == (0, 0)
        assert await _readers(client) == {
            "unscoped": {"olive"},
            "work": {"olive"},
            "kept_private": set(),
            "part": set(),
            "lost_its_owner": set(),
            "private_before": set(),
            "keyed_before": set(),
            "hers": {"ada"},
        }
        scopes = await _scopes(client)
        for name in ("kept_private", "part", "lost_its_owner"):
            assert scopes[name]["attributes"]["principal_id"] == FORMER


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "captured", [{"raw_policy_reason": "same_scope_write_allowed"}, {"raw_memory_id": "deleted"}]
)
async def test_a_row_whose_capture_is_gone_stays_with_its_writer(captured: dict[str, str]) -> None:
    """It was private unless its writer said otherwise, so the owner never gets it.

    In a project nothing says that it was private, and its readers keep it.
    """
    async with _graph("capture-gone") as (client, manager):
        await _seed(
            manager,
            [
                _row("adas", created_by="ada", metadata=dict(captured)),
                _row("formers", created_by=FORMER, metadata=dict(captured)),
                _row("part", metadata={"source_entity_id": "formers"}),
                _row("copied_bos", metadata=dict(captured)),
                _row("copied_formers", metadata=dict(captured)),
                _row("nobodys", metadata=dict(captured)),
                _row("in_the_project", metadata=captured | {"project_id": "proj-a"}),
                # The part of a memory that the owner got, captured on its own.
                _row("the_owners"),
                _row(
                    "part_of_the_owners",
                    created_by="bo",
                    metadata=captured | {"source_entity_id": "the_owners"},
                ),
            ],
        )
        writers = {"copied_bos": "bo", "copied_formers": FORMER}

        counted = await _run(client, writers=writers, owner="olive", dry_run=True)
        result = await _run(client, writers=writers, owner="olive")

        assert counted.stamped_by_rule == result.stamped_by_rule
        assert result.stamped_by_rule == {
            SOURCE_RECORDED_WRITER: {"episode": 5},
            SOURCE_SOURCE_MEMORY: {"episode": 1},
            SOURCE_DERIVED_PROJECT: {"episode": 1},
            SOURCE_ORGANIZATION_OWNER: {"episode": 1},
        }
        assert counted.left == result.left == {"nobodys": LEFT_PRIVATE_WITHOUT_OWNER}
        assert await _readers(client) == {
            "adas": {"ada"},
            "formers": set(),
            "part": set(),
            "copied_bos": {"bo"},
            "copied_formers": set(),
            "nobodys": set(),
            "in_the_project": {"ada", "bo"},
            "the_owners": {"olive"},
            "part_of_the_owners": {"bo"},
        }


@pytest.mark.asyncio
async def test_an_operator_hears_only_about_rows_that_a_run_would_change() -> None:
    """What is private to nobody known stays as it is, so it can't wait for the command."""
    private = {"memory_scope": "private"}
    captures = {"raw-1": ("private", None, None)}
    async with _graph("nothing-to-run-for") as (client, manager):
        note = partial(_row, entity_type=EntityType.NOTE)
        await _seed(
            manager,
            [
                _row("task", entity_type=EntityType.TASK, metadata=private),
                note("note", metadata={"task_id": "task"}),
                _row("capture_names_nobody", metadata={"raw_memory_id": "raw-1"}),
                _row("captured_by_nobody", metadata={"raw_policy_reason": "allowed"}),
                note("adas_note", created_by="ada", metadata={"task_id": "task"}),
                _row("needs_an_owner"),
                _row("adas", created_by="ada"),
            ],
        )

        assert await _waiting(client, _Captures(captures)) == 3
        left = (await _run(client, captures=captures)).left
        assert left.pop("needs_an_owner") == LEFT_NEEDS_OWNER
        assert left == dict.fromkeys(
            ("capture_names_nobody", "captured_by_nobody", "note", "task"),
            LEFT_PRIVATE_WITHOUT_OWNER,
        )
        assert await _waiting(client, _Captures(captures)) == 1
        await _run(client, captures=captures, owner="olive")
        assert await _waiting(client, _Captures(captures)) == 0


@pytest.mark.asyncio
async def test_a_row_that_records_nobody_goes_to_whoever_the_archived_copy_names() -> None:
    """Only a member gets it that way. A memory that nobody marked private has an heir."""
    async with _graph("archived-copy") as (client, manager):
        lost = {"memory_scope": "private"}
        await _seed(
            manager,
            [_row("bos"), _row("formers"), _row("lost_its_owner", metadata=lost), _row("nobodys")],
        )

        await _run(
            client,
            writers={"bos": "bo", "formers": FORMER, "lost_its_owner": "ada"},
            owner="olive",
        )

        assert await _readers(client) == {
            "bos": {"bo"},
            "formers": {"olive"},
            "lost_its_owner": {"ada"},
            "nobodys": {"olive"},
        }


@pytest.mark.asyncio
async def test_a_note_stays_with_its_writer_when_nobody_reads_its_task() -> None:
    async with _graph("task-of-somebody-gone") as (client, manager):
        private = {"memory_scope": "private", "principal_id": FORMER}
        await _seed(
            manager,
            [
                _row("task", entity_type=EntityType.TASK, metadata=private),
                _row(
                    "bos",
                    entity_type=EntityType.NOTE,
                    created_by="bo",
                    metadata={"task_id": "task"},
                ),
                _row(
                    "bos_in_a_project",
                    entity_type=EntityType.NOTE,
                    created_by="bo",
                    metadata={"task_id": "private_in_a_project", "project_id": "proj-a"},
                ),
                _row(
                    "private_in_a_project",
                    entity_type=EntityType.TASK,
                    metadata={**private, "project_id": "proj-a"},
                ),
                _row("nobodys", entity_type=EntityType.NOTE, metadata={"task_id": "task"}),
            ],
        )

        await _run(client, owner="olive")

        assert await _readers(client) == {
            "task": set(),
            "private_in_a_project": set(),
            "bos": {"bo"},
            "bos_in_a_project": {"bo"},
            "nobodys": set(),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("project", [5, 0, False, ["proj-a"], {}])
async def test_a_project_that_is_not_text_is_not_guessed(project: object) -> None:
    """The row was for the members of a project, and nothing says of which."""
    async with _graph("project-not-text") as (client, manager):
        there = {"project_id": project}
        fact = partial(_row, entity_type=EntityType.CLAIM)
        await _seed(
            manager,
            [
                _row("memory", created_by="ada", metadata=dict(there)),
                _row("captured", metadata={**there, "raw_memory_id": "raw-1"}),
                _row("task", entity_type=EntityType.TASK, created_by="ada", metadata=dict(there)),
                _row(
                    "note",
                    entity_type=EntityType.NOTE,
                    created_by="bo",
                    metadata={"task_id": "task"},
                ),
                fact("bos_fact", created_by="bo", metadata={"source_entity_id": "memory"}),
                fact("a_fact", metadata={"source_entity_id": "memory"}),
                # This one says whose it is.
                _row("private", metadata={**there, "memory_scope": "private", "scope_key": "ada"}),
                _row("lost", created_by="ada", metadata={**there, "memory_scope": "private"}),
                fact("its_fact", created_by="bo", metadata={"source_entity_id": "private"}),
            ],
        )
        captures = {"raw-1": ("private", None, "ada")}
        unreadable = ["captured", "lost", "memory", "task"]
        stored = "SELECT * FROM entity WHERE uuid IN $names ORDER BY uuid;"
        before = await client.execute_query(stored, names=unreadable)
        assert await _waiting(client, _Captures(captures)) == 4

        planned = await _run(client, captures=captures, owner="olive", dry_run=True)
        done = await _run(client, captures=captures, owner="olive")

        assert planned.left == done.left == dict.fromkeys(unreadable, LEFT_PROJECT_UNREADABLE)
        assert await client.execute_query(stored, names=unreadable) == before
        assert await _waiting(client, _Captures(captures)) == 0
        assert await _readers(client) == {
            **{name: set() for name in unreadable},
            "note": {"bo"},
            "bos_fact": {"bo"},
            "a_fact": {"olive"},
            "private": {"ada"},
            "its_fact": {"ada"},
        }
        back = await _run(client, reverse=True)
        assert (back.reverted, back.moved_since) == (done.stamped, 0)


@pytest.mark.asyncio
async def test_a_row_whose_old_metadata_cannot_be_read_waits_for_its_repair(
    connection: StoreConnection,
) -> None:
    """The text says who the row is for, so nothing beside it is asked to guess."""
    said = {
        "captured": {"memory_scope": "project", "scope_key": "proj-a", "project_id": "proj-a"},
        "adas": {"project_id": "proj-a"},
        "lost": {"project_id": "proj-a", "principal_id": "bo"},
        "task": {"memory_scope": "private", "principal_id": "bo"},
        "bos": {"principal_id": "bo"},
        "bos_by_key": {"scope_key": "bo"},
        "bo_wrote_it": {"created_by": "bo"},
    }
    # These name nobody, so they are their writer's like any other row.
    free = {"adas_own": {"project_id": "", "memory_scope": None}, "own_task": {"project_id": ""}}
    private = {"memory_scope": "private"}
    beside = {
        "captured": {"raw_memory_id": "raw-1"},
        **dict.fromkeys(["lost", "bos", "bos_by_key", "bo_wrote_it"], private),
    }
    captures = {"raw-1": ("private", None, "ada")}
    async with _graph("unreadable-old-copy", connection) as (client, manager):
        kinds = {"task": EntityType.TASK, "own_task": EntityType.TASK}
        await _seed(
            manager,
            [
                *(
                    _row(name, entity_type=kinds.get(name, EntityType.EPISODE), created_by="ada")
                    for name in (*said, *free)
                ),
                _row(
                    "fact",
                    entity_type=EntityType.CLAIM,
                    created_by="ada",
                    metadata={"source_entity_id": "adas"},
                ),
            ],
        )

        async def store_text(odd: str, rows: dict[str, dict[str, Any]]) -> None:
            for name, metadata in rows.items():
                text = f'{json.dumps(metadata)[:-1]}, "odd": {odd}}}'
                await client.execute_query(
                    "UPDATE entity SET attributes = $attributes WHERE uuid = $uuid;",
                    attributes={"metadata": text, **beside.get(name, {})},
                    uuid=name,
                )

        await store_text(r'"\ud83d"', said | free)
        stored = "SELECT * FROM entity WHERE uuid IN $names ORDER BY uuid;"
        before = await client.execute_query(stored, names=list(said))
        assert await _waiting(client, _Captures(captures)) == 2

        planned = await _run(client, captures=captures, owner="olive", dry_run=True)
        done = await _run(client, captures=captures, owner="olive")

        assert planned.left == done.left == dict.fromkeys(said, LEFT_PROJECT_UNREADABLE)
        assert set(planned.planned) == {"adas_own", "fact"}
        assert await client.execute_query(stored, names=list(said)) == before
        hers = {name: {"ada"} for name in ("fact", *free)}
        assert await _readers(client) == {**{name: set() for name in said}, **hers}

        await store_text(r'"\ud83d\ude00"', said)
        assert await _readers(client) == {
            "captured": {"ada", "bo"},
            "adas": {"ada", "bo"},
            "lost": {"bo"},
            "task": {"bo"},
            "bos": {"bo"},
            "bos_by_key": {"bo"},
            "bo_wrote_it": set(),
            **hers,
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["shared", "public", "galaxy", "", "project", "team"])
async def test_a_scope_that_lets_nobody_in_is_not_passed_on(scope: str) -> None:
    """What belongs to such a row goes to its own project, its writer or the owner."""
    async with _graph(f"no-readers-to-pass-on-{scope or 'empty'}") as (client, manager):
        closed = {"memory_scope": scope, "principal_id": "ada"}
        in_project = {"project_id": "proj-a"}
        note = partial(_row, entity_type=EntityType.NOTE)
        await _seed(
            manager,
            [
                _row("task", entity_type=EntityType.TASK, metadata=dict(closed)),
                _row("memory", metadata=dict(closed)),
                note("bos_note", created_by="bo", metadata={"task_id": "task"}),
                note("a_note", metadata={"task_id": "task"}),
                note("project_note", metadata={"task_id": "task", **in_project}),
                _row("task_there", entity_type=EntityType.TASK, metadata={**closed, **in_project}),
                *(
                    note(name, created_by=writer, metadata={"task_id": "task_there", **in_project})
                    for name, writer in (
                        ("note_there", None),
                        ("bos_note_there", "bo"),
                        ("note_there_of_somebody_gone", FORMER),
                    )
                ),
                _row("bos_fact", created_by="bo", metadata={"source_entity_id": "memory"}),
                _row(
                    "bos_fact_there",
                    created_by="bo",
                    metadata={"source_entity_id": "memory", **in_project},
                ),
                _row("a_fact", metadata={"source_entity_id": "memory"}),
                _row("part_of_a_fact", metadata={"source_entity_id": "bos_fact"}),
                # Nothing else says whose this one is.
                _row(
                    "lost_its_owner",
                    metadata={"memory_scope": "private", "source_entity_id": "memory"},
                ),
                # The oldest releases kept the scope in the copy alone.
                _row("in_the_old_copy", metadata=dict(closed)),
            ],
        )
        await _keep_only_in_the_json_copy(client, "in_the_old_copy")

        await _run(client, owner="olive")

        assert await _readers(client) == {
            "task": set(),
            "memory": set(),
            "bos_note": {"bo"},
            "a_note": {"olive"},
            "project_note": {"ada", "bo"},
            "task_there": set(),
            "note_there": {"ada", "bo"},
            "bos_note_there": {"ada", "bo"},
            "note_there_of_somebody_gone": {"ada", "bo"},
            "bos_fact": {"bo"},
            "bos_fact_there": {"ada", "bo"},
            "a_fact": {"olive"},
            "part_of_a_fact": {"bo"},
            "lost_its_owner": {"ada"},
            "in_the_old_copy": set(),
        }


@pytest.mark.asyncio
async def test_a_bot_keeps_what_it_wrote_and_the_count_says_so() -> None:
    async with _graph("written-by-a-bot") as (client, manager):
        await _seed(manager, [_row("bots", created_by=BOT), _row("adas", created_by="ada")])

        result = await _run(client, owner="olive")

        assert result.stamped_by_rule == {SOURCE_RECORDED_WRITER: {"episode": 2}}
        assert result.kept_by_bots == {"episode": 1}
        assert result.left == {}
        assert (await _scopes(client))["bots"]["attributes"]["principal_id"] == BOT


@pytest.mark.asyncio
async def test_a_private_row_that_lost_its_owner_gets_only_its_own_person_back() -> None:
    """Never the organization's owner, and never the project its task is in."""
    private = {"memory_scope": "private"}
    async with _graph("lost-owner") as (client, manager):
        await _seed(
            manager,
            [
                _row("own", entity_type=EntityType.TASK, created_by="ada"),
                _row("episode_own", metadata={**private, "task_id": "own"}),
                _row("names_own", metadata={**private, "task_id": "own"}),
                _row("shared", entity_type=EntityType.TASK, metadata={"project_id": "proj-a"}),
                _row("episode_shared", metadata={**private, "task_id": "shared"}),
                _row("captured", metadata={**private, "raw_memory_id": "raw-1"}),
                _row("signed", created_by="olive", metadata=dict(private)),
                _row("untraceable", metadata=dict(private)),
            ],
        )

        result = await _run(client, captures={"raw-1": ("project", "proj-a", "bo")}, owner="olive")

        assert result.repaired == 3
        assert result.left == dict.fromkeys(
            ("names_own", "episode_shared", "untraceable"), LEFT_PRIVATE_WITHOUT_OWNER
        )
        readers = await _readers(client)
        assert readers["episode_own"] == {"ada"}
        assert readers["captured"] == {"bo"}
        assert readers["signed"] == {"olive"}
        assert readers["names_own"] == readers["episode_shared"] == readers["untraceable"] == set()


@pytest.mark.asyncio
async def test_a_private_row_that_lost_its_owner_asks_its_own_writer_first() -> None:
    private = {"memory_scope": "private"}
    async with _graph("lost-owner-order") as (client, manager):
        await _seed(
            manager,
            [
                _row("adas", entity_type=EntityType.TASK, created_by="ada"),
                *(
                    _row(name, entity_type=EntityType.NOTE, created_by=writer, metadata=metadata)
                    for name, writer, metadata in (
                        ("by_bo", "bo", private | {"task_id": "adas"}),
                        ("by_somebody_gone", FORMER, private | {"task_id": "adas"}),
                        ("by_nobody", None, private | {"task_id": "adas"}),
                    )
                ),
            ],
        )

        result = await _run(client, owner="olive")

        assert result.repaired == 3
        assert await _readers(client) == {
            "adas": {"ada"},
            "by_bo": {"bo"},
            "by_somebody_gone": set(),
            "by_nobody": {"ada"},
        }


@pytest.mark.asyncio
async def test_a_private_row_never_reaches_the_owner_through_what_it_belongs_to() -> None:
    """Not on a later run either, when the task already says it is the owner's."""
    async with _graph("lost-owner-chain") as (client, manager):
        await _seed(
            manager,
            [
                _row("unsigned", entity_type=EntityType.TASK),
                _row("note", entity_type=EntityType.NOTE, metadata={"task_id": "unsigned"}),
                *(
                    _row(name, metadata={"memory_scope": "private", "source_entity_id": source})
                    for name, source in (("part_of_task", "unsigned"), ("part_of_note", "note"))
                ),
            ],
        )

        for _ in range(2):
            result = await _run(client, owner="olive")

            assert result.left == dict.fromkeys(
                ("part_of_note", "part_of_task"), LEFT_PRIVATE_WITHOUT_OWNER
            )
            assert await _readers(client) == {
                "unsigned": {"olive"},
                "note": {"olive"},
                "part_of_task": set(),
                "part_of_note": set(),
            }


@pytest.mark.asyncio
async def test_a_task_outside_every_project_stays_its_writers_without_a_stamp() -> None:
    """A stamp would keep it private after it moved into a project."""
    async with _graph("own-task") as (client, manager):
        await _seed(
            manager,
            [
                _row("written", entity_type=EntityType.TASK, created_by="ada"),
                _row("unsigned", entity_type=EntityType.TASK),
                _row("proj-b", entity_type=EntityType.PROJECT),
            ],
        )

        result = await _run(client, owner="olive")

        assert result.stamped_by_rule == {SOURCE_ORGANIZATION_OWNER: {"task": 1}}
        assert (await _scopes(client))["written"]["column"] is None
        assert await _readers(client) == {
            "written": {"ada"},
            "unsigned": {"olive"},
            "proj-b": set(),
        }


@pytest.mark.asyncio
async def test_what_was_kept_for_everyone_is_never_given_to_one_person() -> None:
    async with _graph("for-everyone") as (client, manager):
        await _seed(
            manager,
            [
                _row(
                    "page",
                    entity_type=EntityType.DOCUMENT,
                    metadata={"created_by": "crawler_graph_integration"},
                ),
                _row("guidance:1", entity_type=EntityType.GUIDE),
                _row("chosen", metadata={"raw_memory_id": "raw-1"}),
                _row("published", metadata={"raw_memory_id": "raw-2"}),
                _row("chosen-part", metadata={"source_entity_id": "chosen"}),
            ],
        )

        result = await _run(
            client,
            captures={"raw-1": ("organization", None, "ada"), "raw-2": ("public", None, "ada")},
            owner="olive",
        )

        assert result.stamped_by_rule == {
            SOURCE_CRAWLER: {"document": 1, "guide": 1},
            SOURCE_RAW_CAPTURE: {"episode": 2},
            SOURCE_SOURCE_MEMORY: {"episode": 1},
        }
        assert result.left == {}
        assert set(map(frozenset, (await _readers(client)).values())) == {PEOPLE}


@pytest.mark.asyncio
async def test_rows_that_already_said_organization_are_left_alone() -> None:
    async with _graph("said-organization") as (client, manager):
        crawled = {"created_by": "crawler_graph_integration", "memory_scope": "organization"}
        await _seed(
            manager,
            [
                _row("said-organization", metadata={"memory_scope": "organization"}),
                _row("page", entity_type=EntityType.DOCUMENT, metadata=crawled),
            ],
        )
        before = await _scopes(client)

        result = await _run(client, owner="olive")

        assert (result.stamped, result.left) == (0, {})
        assert await _scopes(client) == before
        assert await _readers(client) == {"said-organization": PEOPLE, "page": PEOPLE}


@pytest.mark.asyncio
async def test_rows_whose_scope_lets_nobody_in_are_named_and_left_alone(
    connection: StoreConnection,
) -> None:
    """The pass doesn't guess who should read them, and doesn't pass over them either."""
    nobody_in = {
        "retired": {"memory_scope": "shared", "scope_key": "team-7"},
        "never-opened": {"memory_scope": "public"},
        "unknown": {"memory_scope": "nonsense"},
        "project-without-a-key": {"memory_scope": "project", "project_id": "proj-a"},
        "team-without-a-key": {"memory_scope": "team"},
        "empty": {"memory_scope": "private", "principal_id": "ada"},
        "empty-column": {},
    }
    async with _graph("nobody-in", connection) as (client, manager):
        await _seed(
            manager,
            [
                *(_row(name, metadata=metadata) for name, metadata in nobody_in.items()),
                _row("teams", metadata={"memory_scope": "team", "scope_key": "team-7"}),
                _row("work", entity_type=EntityType.TASK, created_by="ada"),
            ],
        )
        await client.execute_query(
            "UPDATE entity SET attributes.memory_scope = '' WHERE uuid = 'empty';"
            " UPDATE entity SET memory_scope = '' WHERE uuid = 'empty-column';"
        )
        before = await _scopes(client)

        result = await _run(client, owner="olive")

        stored = entities_from_rows(
            normalize_records(await client.execute_query("SELECT * FROM entity;"))
        )
        assert {row.id: name_of_closed_scope(row) for row in stored if row.id in nobody_in} == {
            "retired": "shared",
            "never-opened": "public",
            "unknown": "nonsense",
            "project-without-a-key": "project without a key",
            "team-without-a-key": "team without a key",
            "empty": "empty",
            "empty-column": "empty",
        }
        assert result.stamped == 0
        assert await _scopes(client) == before
        readers = await _readers(client)
        assert readers == {name: set() for name in nobody_in} | {"teams": {"bo"}, "work": {"ada"}}
        assert result.outstanding == 0


@pytest.mark.asyncio
async def test_reverse_puts_every_kind_of_stamp_back() -> None:
    def audiences(rows: dict[str, dict[str, Any]]) -> dict[str, tuple[Any, ...]]:
        keys = (*MEMORY_OWNER_METADATA_KEYS, "project_id")
        return {
            name: (row["column"], *(row["attributes"].get(key) for key in sorted(keys)))
            for name, row in rows.items()
        }

    async with _graph("reverse-all") as (client, manager):
        await _seed(
            manager,
            [
                _row("t", entity_type=EntityType.TASK, metadata={"project_id": "proj-a"}),
                _row("n", entity_type=EntityType.NOTE, metadata={"task_id": "t"}),
                _row("captured", metadata={"raw_memory_id": "raw-1", "principal_id": "stale"}),
                _row("signed", created_by="ada", metadata={"memory_scope": "private"}),
                _row("unsigned"),
            ],
        )
        before = audiences(await _scopes(client))

        stamped = await _run(client, captures={"raw-1": ("private", None, "bo")}, owner="olive")
        assert audiences(await _scopes(client)) != before
        undone = await _run(client, reverse=True)

        assert stamped.stamped == undone.scanned == 5
        assert audiences(await _scopes(client)) == before


@pytest.mark.asyncio
async def test_a_project_row_is_rekeyed_to_its_own_project_not_a_stale_audience() -> None:
    """A scope_key naming a different project is a widening if preserved.

    Before the stamp, authorization reads project_id; after, it reads
    scope_key. Keeping a stale key hands the row to that project's members
    instead of its own, so the derived key replaces it and the prior value is
    recorded for rollback.
    """
    async with _graph("stale-scope-key") as (client, manager):
        await _seed(manager, [_row("mixed", metadata={"project_id": "A", "scope_key": "B"})])
        reader = {
            "principal_id": "user-1",
            "row_author_id": None,
            "private_scope_granted": False,
        }
        before = memory_metadata_read_allowed(
            {"project_id": "A", "scope_key": "B"}, accessible_projects={"B"}, **reader
        )

        await _run(client)

        attributes = (await _scopes(client))["mixed"]["attributes"]
        assert attributes["scope_key"] == "A"
        assert attributes[SCOPE_BACKFILL_PRIOR_KEY]["prior"]["scope_key"] == "B"
        after = memory_metadata_read_allowed(attributes, accessible_projects={"B"}, **reader)
        assert before is False
        assert after == before


@pytest.mark.asyncio
async def test_the_capture_owns_the_principal_rather_than_a_stale_row_value() -> None:
    """A stale principal_id would lock the owner out and admit a stranger.

    Private reads resolve the owner from principal_id, so deferring to whatever
    the legacy row carried gives that value private access and denies the
    capture's real owner.
    """
    async with _graph("stale-principal") as (client, manager):
        await _seed(
            manager,
            [_row("owned", metadata={"raw_memory_id": "raw-1", "principal_id": "stale-user"})],
        )

        await _run(client, captures={"raw-1": ("private", None, "real-owner")})

        attributes = (await _scopes(client))["owned"]["attributes"]
        assert attributes["principal_id"] == "real-owner"
        assert attributes[SCOPE_BACKFILL_PRIOR_KEY]["prior"]["principal_id"] == "stale-user"
        allowed = {
            "row_author_id": None,
            "private_scope_granted": True,
            "accessible_projects": None,
        }
        assert memory_metadata_read_allowed(attributes, principal_id="real-owner", **allowed)
        assert not memory_metadata_read_allowed(attributes, principal_id="stale-user", **allowed)


@pytest.mark.asyncio
async def test_running_twice_changes_nothing_the_second_time() -> None:
    """The absent scope is the gate, so the pass is idempotent by construction.

    A row left alone still names no audience, so it is found again every run and
    stays visible instead of looking migrated.
    """
    async with _graph("idempotent") as (client, manager):
        await _seed(manager, [_row("a"), _row("b", metadata={"project_id": "proj-a"})])

        first = await _run(client)
        after_first = await _scopes(client)
        second = await _run(client)

        assert (first.stamped, first.left) == (1, {"a": LEFT_NEEDS_OWNER})
        assert second.scanned == 1
        assert second.stamped == 0
        assert await _scopes(client) == after_first


@pytest.mark.asyncio
async def test_an_existing_stamp_is_never_downgraded() -> None:
    """The pass has no path to lowering a scope: it only selects absent ones."""
    async with _graph("no-downgrade") as (client, manager):
        await _seed(
            manager,
            [
                _row(
                    "stays_private",
                    metadata={"memory_scope": "private", "principal_id": "user-1"},
                )
            ],
        )

        await _run(client)

        row = (await _scopes(client))["stays_private"]
        assert row["column"] == "private"
        assert SCOPE_BACKFILL_SOURCE_KEY not in row["attributes"]


@pytest.mark.asyncio
async def test_reverse_clears_only_what_the_pass_stamped() -> None:
    async with _graph("reverse-scoped") as (client, manager):
        await _seed(
            manager,
            [
                _row("stamped_by_us", metadata={"project_id": "proj-a"}),
                _row("stamped_before", metadata={"memory_scope": "private", "principal_id": "ada"}),
            ],
        )
        await _run(client)

        result = await _run(client, reverse=True)

        scopes = await _scopes(client)
        assert result.scanned == 1
        assert not scopes["stamped_by_us"]["column"]
        assert SCOPE_BACKFILL_SOURCE_KEY not in scopes["stamped_by_us"]["attributes"]
        assert scopes["stamped_before"]["column"] == "private"


@pytest.mark.asyncio
async def test_reverse_restores_what_the_pass_overwrote_rather_than_deleting_it() -> None:
    """Rollback has to be an inverse, not an approximation of one.

    An earlier version deleted scope_key from every row it had stamped, which
    destroyed a pre-existing key the forward pass had merely replaced. Reverse
    now reads the recorded prior value, so a round trip is the identity on every
    field the pass touches.
    """
    async with _graph("reverse-inverse") as (client, manager):
        seeded = {"project_id": "A", "scope_key": "B", "principal_id": "stale"}
        await _seed(manager, [_row("round_trip", metadata=dict(seeded))])
        before = (await _scopes(client))["round_trip"]["attributes"]

        await _run(client)
        await _run(client, reverse=True)

        after = (await _scopes(client))["round_trip"]["attributes"]
        for key, value in seeded.items():
            assert after.get(key) == value == before.get(key)
        assert SCOPE_BACKFILL_PRIOR_KEY not in after
        assert SCOPE_BACKFILL_SOURCE_KEY not in after


@pytest.mark.asyncio
async def test_reverse_leaves_a_row_that_somebody_moved_since() -> None:
    """Putting the old audience back would show the row to people it is not for."""
    async with _graph("reverse-moved") as (client, manager):
        await _seed(
            manager,
            [
                _row("private_note", created_by="ada"),
                _row("project_note", metadata={"project_id": "proj-a"}),
                _row("still", metadata={"project_id": "proj-a"}),
            ],
        )
        await _run(client)
        await manager.update("private_note", {"metadata": {"project_id": "proj-a"}})
        await manager.update(
            "project_note", {"metadata": {"project_id": "proj-b", "scope_key": "proj-b"}}
        )
        moved = await _readers(client)
        assert (moved["private_note"], moved["project_note"]) == ({"ada"}, set())

        counted = await _run(client, reverse=True, dry_run=True)
        result = await _run(client, reverse=True)

        assert await _readers(client) == moved
        scopes = await _scopes(client)
        assert scopes["private_note"]["column"] == "private"
        assert scopes["project_note"]["attributes"]["project_id"] == "proj-b"
        assert not scopes["still"]["column"]
        assert (result.reverted, result.moved_since) == (1, 2)
        assert (counted.reverted, counted.moved_since) == (1, 2)
        # They are not the pass's any more, so a second run has nothing to do.
        assert (await _run(client, reverse=True)).scanned == 0


def test_the_write_path_refuses_to_carry_this_passes_provenance() -> None:
    """A caller may not supply this pass's provenance, and here is why.

    Reverse selects rows by its own marker and restores them from its own
    record, and a legitimate revert of a recovered row correctly returns it to
    scopeless -- that is the pre-migration state. So reverse cannot defend
    itself by inspection: a forged record is indistinguishable from a real one,
    and acting on it would take a private row's scope away.

    The boundary therefore has to be the write path, which is the only place
    caller metadata enters. Both markers join the owner fields it drops
    unconditionally. The forward pass also drops any it finds on a scopeless
    row, since it never writes one without a scope.
    """
    smuggled = stamp_memory_scope_metadata(
        {
            "note": "kept",
            SCOPE_BACKFILL_SOURCE_KEY: SOURCE_RAW_CAPTURE,
            SCOPE_BACKFILL_PRIOR_KEY: {"touched": ["memory_scope"], "prior": {}},
        },
        memory_scope="private",
        scope_key=None,
        principal_id="owner",
    )

    assert SCOPE_BACKFILL_SOURCE_KEY not in smuggled
    assert SCOPE_BACKFILL_PRIOR_KEY not in smuggled
    assert smuggled["note"] == "kept"
    assert smuggled["memory_scope"] == "private"


@pytest.mark.asyncio
async def test_the_forward_pass_drops_provenance_it_did_not_write() -> None:
    """A scopeless row carrying the markers did not get them from this pass.

    The forward pass writes them only alongside a scope and reverse removes
    both together, so finding one on a scopeless row means it arrived some
    other way. It is dropped rather than carried into the row's new record,
    where reverse would later restore from it.
    """
    async with _graph("stale-provenance") as (client, manager):
        await _seed(
            manager,
            [
                _row(
                    "smuggled",
                    metadata={
                        "project_id": "proj-a",
                        SCOPE_BACKFILL_SOURCE_KEY: SOURCE_RAW_CAPTURE,
                        SCOPE_BACKFILL_PRIOR_KEY: {
                            "touched": ["memory_scope"],
                            "prior": {"memory_scope": "public"},
                        },
                    },
                )
            ],
        )

        await _run(client)

        attributes = (await _scopes(client))["smuggled"]["attributes"]
        assert attributes[SCOPE_BACKFILL_SOURCE_KEY] == SOURCE_DERIVED_PROJECT
        # The forged prior is gone: a revert restores scopeless, not "public".
        assert attributes[SCOPE_BACKFILL_PRIOR_KEY] == {
            "touched": ["memory_scope", "scope_key", "project_id"],
            "prior": {"project_id": "proj-a"},
            "left": {"memory_scope": "project", "scope_key": "proj-a", "project_id": "proj-a"},
        }


@pytest.mark.asyncio
async def test_a_partial_run_reports_the_batches_that_landed() -> None:
    """Writes commit per batch, so a failure is not the same as a no-op.

    Zeroing the counts on abort would describe a partially migrated org as
    untouched, which is the report that gets someone to re-run blind.
    """
    async with _graph("partial-run") as (client, manager):
        await manager.create_direct_bulk(
            [_row(f"p_{index:04d}", metadata={"project_id": "proj-a"}) for index in range(250)],
            generate_embeddings=False,
        )
        calls = {"n": 0}

        class _Unavailable(_Captures):
            async def audience(self, raw_memory_id: str) -> None:
                calls["n"] += 1
                raise RuntimeError("capture store unavailable")

        await _seed(manager, [_row("needs_lookup", metadata={"raw_memory_id": "raw-1"})])
        result = await backfill_entity_scope_in_org(
            client,
            group_id=client.group_id,
            captures=_Unavailable(),
            members=MEMBERS,
            bots=frozenset(),
            dry_run=False,
        )

        assert result.success is False
        assert result.errors
        assert calls["n"] == 1
        # The rows walked before the raise are reported, not silently dropped.
        assert result.scanned >= 1


@pytest.mark.asyncio
async def test_the_run_counts_what_it_could_not_reach() -> None:
    """A cursor cannot see a row that became scopeless behind it.

    So completeness is measured by a sweep after the walk. ``outstanding`` is
    what says "run again", and it must not count rows the pass deliberately left
    alone.
    """
    async with _graph("remaining-sweep") as (client, manager):
        await _seed(
            manager,
            [_row("stampable", metadata={"project_id": "proj-a"}), _row("never_stampable")],
        )

        result = await _run(client)

        assert result.stamped == 1
        # One row remains, and it is the one waiting for an owner.
        assert result.remaining == 1
        assert result.needs_owner == 1
        assert result.outstanding == 0


@pytest.mark.asyncio
async def test_only_the_audience_of_a_row_is_written() -> None:
    """What was taken out of a row compares its generation, which follows its text.

    The revision goes up, because that is how whoever is making something from
    a row notices that its readers changed. ``updated_at`` stays with the rest.
    """
    revisions: list[dict[str, int]] = []

    async def stored(client: SurrealGraphClient) -> tuple[dict[str, Any], dict[str, int]]:
        rows = normalize_records(await client.execute_query("SELECT * FROM entity;"))
        states = normalize_records(await client.execute_query("SELECT * FROM source_states;"))
        revisions.append({row["uuid"]: row.pop("revision") for row in rows})
        assert all(row["updated_at"] for row in rows)
        return (
            {row["uuid"]: row for row in rows},
            {state["source_id"]: state["generation"] for state in states},
        )

    async with _graph("audience-only") as (client, manager):
        await _seed(
            manager,
            [
                _row("task", entity_type=EntityType.TASK, metadata={"project_id": "proj-a"}),
                _row("note", entity_type=EntityType.NOTE, metadata={"task_id": "task"}),
                _row("own", created_by="ada", metadata={"retrieval_keys": ["one key"]}),
                _row("oldest", metadata={"project_id": "proj-a", "status": "kept"}),
            ],
        )
        await _keep_only_in_the_json_copy(client, "oldest")
        rows, generations = await stored(client)

        assert (await _run(client)).stamped == 4
        stamped, after = await stored(client)
        audience = {"memory_scope", "scope_key", "principal_id", "project_id"}
        for name, row in rows.items():
            assert {
                k: v for k, v in stamped[name].items() if k not in {"attributes", *audience}
            } == {k: v for k, v in row.items() if k not in {"attributes", *audience}}
            written = {
                key
                for key, value in stamped[name]["attributes"].items()
                if value != row["attributes"].get(key)
            }
            assert written <= {*audience, SCOPE_BACKFILL_SOURCE_KEY, SCOPE_BACKFILL_PRIOR_KEY}
        # A list of one project looks for it here, and not in the oldest rows' copy.
        assert stamped["oldest"]["project_id"] == "proj-a"
        assert after == generations

        await _run(client, reverse=True)
        undone, _ = await stored(client)
        assert {name: undone[name] for name in ("task", "note", "own")} == {
            name: rows[name] for name in ("task", "note", "own")
        }
        first, second, third = revisions
        assert second == {name: revision + 1 for name, revision in first.items()}
        assert third == {name: revision + 1 for name, revision in second.items()}


type Meanwhile = Callable[[SurrealGraphClient, EntityManager], Awaitable[object]]


@contextmanager
def _somebody_works(meanwhile: Meanwhile, manager: EntityManager) -> Iterator[None]:
    """Let work land after the pass read its rows, and before each time it writes them."""
    heal = row_changes.heal_entity_metadata_snapshots

    async def after_the_read(client: SurrealGraphClient, *args: Any, **kwargs: Any) -> None:
        await meanwhile(client, manager)
        await heal(client, *args, **kwargs)

    with patch.object(row_changes, "heal_entity_metadata_snapshots", after_the_read):
        yield


def _once(work: Meanwhile) -> Meanwhile:
    done = False

    async def meanwhile(client: SurrealGraphClient, manager: EntityManager) -> None:
        nonlocal done
        if not done:
            done = True
            await work(client, manager)

    return meanwhile


async def _edited(client: SurrealGraphClient, manager: EntityManager) -> None:
    await manager.update("busy", {"content": "new body"})


async def _recalled(client: SurrealGraphClient, manager: EntityManager) -> None:
    await _stamp_graph_entity(
        client,
        organization_id=client.group_id,
        stamp=MemoryUsageStamp(
            item_kind=MemoryUsageItemKind.GRAPH_ENTITY,
            item_id="busy",
            retrieval_count=7,
            citation_count=2,
            last_recalled_at=datetime(2026, 5, 1, tzinfo=UTC),
            last_used_at=datetime(2026, 5, 2, tzinfo=UTC),
        ),
    )


async def _embedded_again(client: SurrealGraphClient, manager: EntityManager) -> None:
    embedded = _row("busy", metadata={"embedding_metadata": {"model": "the-new-model"}})
    embedded.embedding = [0.25] * EMBEDDING_DIM
    assert await _update_entity_embeddings_if_current(
        client, [embedded], group_id=client.group_id
    ) == {"busy"}


async def _moved(client: SurrealGraphClient, manager: EntityManager) -> None:
    scope = (await manager.get("busy")).metadata.get("memory_scope")
    key = {"scope_key": "proj-b"} if scope else {}
    await manager.update("busy", {"metadata": {"project_id": "proj-b"} | key})


async def _whole(client: SurrealGraphClient, name: str) -> dict[str, Any]:
    """A stored row without what the pass is there to change."""
    (row,) = normalize_records(
        await client.execute_query("SELECT * FROM entity WHERE uuid = $name;", name=name)
    )
    written = {"memory_scope", "scope_key", "principal_id", "revision"}
    marks = {SCOPE_BACKFILL_SOURCE_KEY, SCOPE_BACKFILL_PRIOR_KEY}
    attributes = {k: v for k, v in row["attributes"].items() if k not in written | marks}
    return {k: v for k, v in row.items() if k not in written} | {"attributes": attributes}


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("work", [_edited, _recalled, _embedded_again, _moved])
async def test_what_lands_between_the_read_and_the_write_stays(
    connection: StoreConnection, work: Meanwhile, reverse: bool
) -> None:
    """A server may keep serving, and the pass writes a while after it read."""
    async with _graph(f"meanwhile{work.__name__}-{reverse}", connection) as (client, manager):
        busy = _row("busy", metadata={"project_id": "proj-a"})
        # A vector from a release that did not record which model made it.
        busy.embedding = [0.5] * EMBEDDING_DIM
        await _seed(manager, [busy, _row("still", metadata={"project_id": "proj-a"})])
        if reverse:
            await _run(client)
        landed: dict[str, Any] = {}

        async def meanwhile(client: SurrealGraphClient, manager: EntityManager) -> None:
            before = await _whole(client, "busy")
            await work(client, manager)
            landed.update(await _whole(client, "busy"))
            assert landed != before

        with _somebody_works(_once(meanwhile), manager):
            result = await _run(client, reverse=reverse)

        assert await _whole(client, "busy") == landed
        assert (result.success, result.outstanding) == (True, 0)
        scopes = await _scopes(client)
        project = "proj-b" if work is _moved else "proj-a"
        # Whoever moves a stamped row decides who reads it, so that stamp stays.
        stamped = not reverse or work is _moved
        assert scopes["busy"]["column"] == ("project" if stamped else None)
        assert scopes["busy"]["attributes"].get("scope_key") == (project if stamped else None)
        assert scopes["busy"]["attributes"]["project_id"] == project
        assert (SCOPE_BACKFILL_PRIOR_KEY in scopes["busy"]["attributes"]) is not reverse
        assert scopes["still"]["column"] == (None if reverse else "project")
        done = (result.reverted + result.moved_since) if reverse else result.stamped
        assert (result.scanned, done) == (2, 2)
        assert (await _run(client, reverse=reverse)).scanned == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_a_memory_deleted_and_saved_again_is_another_row(
    connection: StoreConnection, reverse: bool
) -> None:
    """Its title gives it the same id, and it can be at the same revision."""
    async with _graph(f"again-{reverse}", connection) as (client, manager):
        await _seed(manager, [_row("again", metadata={"project_id": "proj-a"})])
        if reverse:
            await _run(client)
        old = await manager.get("again")

        async def saved_as_private(client: SurrealGraphClient, manager: EntityManager) -> None:
            await manager.delete("again")
            private = {"project_id": "proj-a", "memory_scope": "private", "principal_id": "ada"}
            await _seed(manager, [_row("again", metadata=private)])
            await client.execute_query(
                "UPDATE entity SET revision = $revision;", revision=old.revision
            )

        with _somebody_works(_once(saved_as_private), manager):
            result = await _run(client, reverse=reverse)

        assert (await _readers(client))["again"] == {"ada"}
        assert (await manager.get("again")).revision == old.revision
        assert (result.success, result.stamped, result.reverted) == (True, 0, 0)
        assert (await _run(client, reverse=reverse)).scanned == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_a_row_that_never_rests_waits_for_the_next_run(
    connection: StoreConnection, reverse: bool
) -> None:
    async with _graph(f"never-rests-{reverse}", connection) as (client, manager):
        await _seed(manager, [_row(name, created_by="ada") for name in ("busy", "gone", "still")])
        if reverse:
            await _run(client)
        before = await _scopes(client)
        edits = 0

        async def edited_each_time(client: SurrealGraphClient, manager: EntityManager) -> None:
            nonlocal edits
            edits += 1
            if edits == 1:
                await manager.delete("gone")
            await manager.update("busy", {"content": f"body {edits}"})

        with _somebody_works(edited_each_time, manager):
            result = await _run(client, reverse=reverse)

        after = await _scopes(client)
        assert set(after) == {"busy", "still"}
        assert (await manager.get("busy")).content == f"body {edits}"
        assert after["busy"]["column"] == before["busy"]["column"]
        assert after["still"]["column"] != before["still"]["column"]
        # The run says what it wrote and what is left, and the next one reaches it.
        assert (result.reverted if reverse else result.stamped) == 1
        assert result.outstanding == 1
        assert (await _run(client, reverse=reverse)).outstanding == 0
        assert (await _scopes(client))["busy"]["column"] == after["still"]["column"]
        assert (await manager.get("busy")).content == f"body {edits}"


@pytest.mark.asyncio
async def test_a_graph_larger_than_one_page_is_fully_covered() -> None:
    """Paging must not strand rows past the first page on a real user's graph.

    Both passes select on the field they then write, so a stamped page leaves
    the result set and the survivors slide down into offsets already consumed.
    Offset paging skipped exactly one page's worth of rows per page and still
    reported success, so those rows would read as deliberately unscoped rather
    than as not yet migrated. The population has to exceed _PAGE_SIZE or every
    count here passes vacuously.
    """
    async with _graph("multi-page") as (client, manager):
        # Project rows, so the population is one the pass actually stamps: a
        # skipped row stays selectable and would mask a paging gap.
        await manager.create_direct_bulk(
            [_row(f"bulk_{index:04d}", metadata={"project_id": "proj-a"}) for index in range(620)],
            generate_embeddings=False,
        )

        result = await _run(client)

        assert result.scanned == 620
        assert result.stamped == 620
        remaining = await _run(client, dry_run=True)
        assert remaining.scanned == 0

        # Reverse pages the marker it wrote, so it strands rows the same way.
        undone = await _run(client, reverse=True)
        assert undone.scanned == 620
        assert all(not row["column"] for row in (await _scopes(client)).values())
