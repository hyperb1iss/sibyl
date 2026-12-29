"""The links of a graph in a backup and after a restore, on the embedded engine and a live server.

A link needs both its ends. A backup has only the links whose ends it has, and a
restore leaves out a link when one of its ends is neither in the archive nor in
the database.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import bootstrap_schema
from sibyl_core.migrate.archive import (
    GRAPH_FILENAME,
    LoadedArchive,
    build_manifest,
    effective_graph_counts,
)
from sibyl_core.migrate.verify import verify_graph_archive
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.graph import EntityManager, RelationshipManager, SurrealGraphClient
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.tools import admin
from sibyl_core.tools.admin import BackupData, RestoreResult
from tests.conftest import StoreConnection
from tests.test_graph_archive_atomicity import STAMP, episode

GROUP = "links-org"
MERGE_OR_CLEAN = pytest.mark.parametrize("clean", [False, True], ids=["merge", "clean"])
# By the table: each has an end that isn't there.
LOOSE = {
    "relates_to": {"lamp to gone": ("lamp", "gone"), "gone to lamp": ("gone", "lamp")},
    "mentions": {"talk to gone": ("talk", "gone"), "gone to desk": ("gone", "desk")},
}


@pytest.fixture(params=["embedded", "live"])
def connection(request: pytest.FixtureRequest) -> StoreConnection:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    return request.getfixturevalue("store_connection")


@pytest.fixture
async def graphs(connection: StoreConnection) -> AsyncIterator[SimpleNamespace]:
    """Two databases of one organization: one with two entries and an episode, and an empty one."""
    made = {}
    for name in ("filled", "empty"):
        client = SurrealGraphClient(group_id=GROUP, database=name, **connection.graph)
        await bootstrap_schema(client)
        made[name] = GraphRuntime(
            client=client,
            entity_manager=EntityManager(client, group_id=GROUP),
            relationship_manager=RelationshipManager(client, group_id=GROUP),
        )
    filled = made["filled"]
    await add(filled, "lamp", "desk")
    await filled.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id="lamp to desk",
                source_id="lamp",
                target_id="desk",
                relationship_type=RelationshipType.RELATED_TO,
            )
        ]
    )
    await episode(filled.client, "talk")
    await link_by_hand(filled.client, "mentions", {"talk to lamp": ("talk", "lamp")})
    yield SimpleNamespace(**made)
    for runtime in made.values():
        await runtime.client.close()


async def add(runtime: GraphRuntime, *names: str) -> None:
    for name in names:
        await runtime.entity_manager.create_direct(
            Entity(id=name, entity_type=EntityType.TOPIC, name=name)
        )


async def link_by_hand(
    client: SurrealGraphClient, table: str, links: dict[str, tuple[str, str]]
) -> None:
    """Store links as they are. An end that has no row is a record that isn't there."""
    start, more = {
        "relates_to": ("entity", "name: 'RELATED_TO', fact: '', source_id: $s, target_id: $t,"),
        "mentions": ("episode", ""),
    }[table]
    define = f"DEFINE TABLE OVERWRITE {table} SCHEMAFULL TYPE RELATION IN {start} OUT entity"
    await client.execute_query(f"{define};")
    for uuid, (source, target) in links.items():
        await client.execute_query(
            f"""
            INSERT RELATION INTO {table} {{
                in: (SELECT VALUE id FROM {start} WHERE uuid = $s)[0] ?? {start}:gone,
                out: (SELECT VALUE id FROM entity WHERE uuid = $t)[0] ?? entity:gone,
                {more} uuid: $uuid, group_id: $group, created_at: time::now()
            }};
            """,
            uuid=uuid,
            s=source,
            t=target,
            group=GROUP,
        )
    await client.execute_query(f"{define} ENFORCED;")
    assert links.keys() <= set(await stored(client, table))


async def stored(client: SurrealGraphClient, table: str) -> list[str]:
    rows = await client.execute_query(f"SELECT uuid FROM {table} ORDER BY uuid;")
    return [row["uuid"] for row in normalize_records(rows)]


def opened(monkeypatch: pytest.MonkeyPatch, runtime: GraphRuntime) -> None:
    """Backup, restore and verify open this database from here on."""

    async def open_it(_organization_id: str) -> GraphRuntime:
        return runtime

    for module in ("tools.admin", "migrate.verify"):
        monkeypatch.setattr(f"sibyl_core.{module}.get_graph_runtime", open_it)


async def backup_of(runtime: GraphRuntime, monkeypatch: pytest.MonkeyPatch) -> BackupData:
    opened(monkeypatch, runtime)
    backup = await admin.create_backup(organization_id=GROUP)
    assert backup.success, backup.message
    assert backup.backup_data is not None
    return backup.backup_data


async def restore(
    runtime: GraphRuntime, archive: BackupData, monkeypatch: pytest.MonkeyPatch, *, clean: bool
) -> RestoreResult:
    opened(monkeypatch, runtime)
    result = await admin.restore_backup(archive, organization_id=GROUP, clean=clean)
    assert result.success, result.errors
    return result


async def verified(archive: BackupData) -> list[str]:
    """What `sibyld migrate verify` finds wrong."""
    files = {GRAPH_FILENAME: json.dumps(asdict(archive), default=str).encode()}
    manifest = build_manifest(
        organization_id=GROUP,
        source_store="surreal",
        files=files,
        file_metadata={GRAPH_FILENAME: {"kind": "graph"}},
    )
    loaded = LoadedArchive(source=Path("backup.tar.gz"), manifest=manifest, files=files)
    return (await verify_graph_archive(loaded, organization_id=GROUP)).errors


def with_links(archive: BackupData, links: dict[str, dict[str, tuple[str, str]]]) -> None:
    for uuid, (source, target) in links["relates_to"].items():
        archive.relationships.append(
            {
                "id": uuid,
                "source_id": source,
                "target_id": target,
                "relationship_type": "RELATED_TO",
            }
        )
    for uuid, (source, target) in links["mentions"].items():
        ends: dict[str, Any] = {"source_id": source, "target_id": target}
        archive.mentions.append({"uuid": uuid, **ends, "created_at": STAMP})
    archive.relationship_count = len(archive.relationships)
    archive.mention_count = len(archive.mentions)


@MERGE_OR_CLEAN
@pytest.mark.parametrize("target", ["empty", "filled"])
async def test_a_backup_has_the_links_whose_ends_it_has(
    graphs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, target: str, clean: bool
) -> None:
    for table, links in LOOSE.items():
        await link_by_hand(graphs.filled.client, table, links)

    archive = await backup_of(graphs.filled, monkeypatch)

    assert [link["id"] for link in archive.relationships] == ["lamp to desk"]
    assert [link["uuid"] for link in archive.mentions] == ["talk to lamp"]
    assert (archive.relationship_count, archive.mention_count) == (1, 1)
    runtime = getattr(graphs, target)
    await restore(runtime, archive, monkeypatch, clean=clean)
    assert await stored(runtime.client, "entity") == ["desk", "lamp"]
    assert await verified(archive) == []


@MERGE_OR_CLEAN
async def test_a_backup_has_the_links_of_an_entry_whose_id_has_spaces(
    graphs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, clean: bool
) -> None:
    await add(graphs.filled, " shelf ")
    links = {"lamp to shelf": ("lamp", " shelf "), "shelf to desk": (" shelf ", "desk")}
    await link_by_hand(graphs.filled.client, "relates_to", links)
    assert await stored(graphs.filled.client, "entity") == [" shelf ", "desk", "lamp"]

    archive = await backup_of(graphs.filled, monkeypatch)

    assert {link["id"] for link in archive.relationships} == {"lamp to desk", *links}
    await restore(graphs.empty, archive, monkeypatch, clean=clean)
    assert await stored(graphs.empty.client, "relates_to") == sorted(["lamp to desk", *links])
    assert effective_graph_counts(asdict(archive))["relationship_count"] == 3


@MERGE_OR_CLEAN
async def test_a_link_without_one_of_its_ends_is_left_out(
    graphs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, clean: bool
) -> None:
    archive = await backup_of(graphs.filled, monkeypatch)
    with_links(archive, LOOSE)

    result = await restore(graphs.empty, archive, monkeypatch, clean=clean)

    assert (result.entities_restored, result.episodes_restored) == (2, 1)
    assert (result.relationships_restored, result.relationships_skipped) == (1, 2)
    assert (result.mentions_restored, result.mentions_skipped) == (1, 2)
    assert await stored(graphs.empty.client, "relates_to") == ["lamp to desk"]
    assert await stored(graphs.empty.client, "mentions") == ["talk to lamp"]
    assert await verified(archive) == []


@MERGE_OR_CLEAN
async def test_the_last_link_with_an_id_counts(
    graphs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, clean: bool
) -> None:
    """The archive has the links twice, and the last ones have no end."""
    archive = await backup_of(graphs.filled, monkeypatch)
    again = {
        "relates_to": {"lamp to desk": ("lamp", "gone")},
        "mentions": {"talk to lamp": ("talk", "gone")},
    }
    with_links(archive, again)

    result = await restore(graphs.empty, archive, monkeypatch, clean=clean)

    assert (result.relationships_restored, result.mentions_restored) == (0, 0)
    assert await verified(archive) == []


@MERGE_OR_CLEAN
async def test_an_end_can_be_in_the_database_already(
    graphs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, clean: bool
) -> None:
    """A clean restore deletes it first, so the links to it stay out."""
    archive = await backup_of(graphs.filled, monkeypatch)
    links = {
        "relates_to": {"lamp to chair": ("lamp", "chair")},
        "mentions": {"talk to chair": ("talk", "chair"), "walk to lamp": ("walk", "lamp")},
    }
    with_links(archive, links)
    await add(graphs.empty, "chair")
    await episode(graphs.empty.client, "walk")

    await restore(graphs.empty, archive, monkeypatch, clean=clean)

    there = {table: [] if clean else [*ends] for table, ends in links.items()}
    assert await stored(graphs.empty.client, "relates_to") == sorted(
        ["lamp to desk", *there["relates_to"]]
    )
    assert await stored(graphs.empty.client, "mentions") == sorted(
        ["talk to lamp", *there["mentions"]]
    )
