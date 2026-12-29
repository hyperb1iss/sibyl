"""The links between content rows after a restore, on the embedded engine and a live server.

SurrealDB keeps a link as a record that names two others by their record ids. A
restored row gets a new record id, so a link can't be copied from an archive.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.backends.surreal import (
    SurrealContentClient,
    bootstrap_content_schema,
    content_schema,
)
from sibyl_core.services import content_lineage
from sibyl_core.services.content_lineage import (
    lineage_edge_id,
    lineage_record_ref,
    materialize_content_lineage,
)

LIVE = pytest.mark.skipif(
    os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1", reason="needs a live SurrealDB"
)
LINKS = ("derived_from", "chunk_of", "supersedes", "extracted_into")
ORG, PAGES_ONLY = str(uuid4()), str(uuid4())
LONG_AGO = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)


@pytest.fixture(params=["embedded", pytest.param("live", marks=LIVE)])
async def stores(request, monkeypatch) -> AsyncIterator[list[SurrealContentClient]]:
    """Two servers. What `restore` and `export` open is one of them."""
    made = []
    for _ in range(2):
        where = {"url": "memory://"}
        if request.param == "live":
            where = {
                "url": os.environ["SIBYL_SURREAL_URL"],
                "username": os.environ["SIBYL_SURREAL_USERNAME"],
                "password": os.environ["SIBYL_SURREAL_PASSWORD"],
                "namespace": f"verify_links_{uuid4().hex}",
            }
        client = SurrealContentClient(**where)
        await bootstrap_content_schema(client)
        made.append((client, client.close))
        monkeypatch.setattr(client, "close", _stays_open)
    try:
        yield [client for client, _ in made]
    finally:
        for client, close in made:
            if request.param == "live":
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
            await close()


async def _stays_open() -> None:
    return None


async def create(client: SurrealContentClient, table: str, organization: str, **record) -> None:
    await client.execute_query(
        f"CREATE {table} CONTENT $record;", record={"organization_id": organization, **record}
    )


async def add_page(
    client: SurrealContentClient, organization: str, name: str, *topics: str
) -> None:
    """A page with one passage, which names entities."""
    page = f"page-{name}"
    url = f"https://example.test/{name}"
    await create(client, "crawled_documents", organization, uuid=page, source_id="docs", url=url)
    fields = {"uuid": f"passage-{name}", "document_id": page, "source_id": "docs"}
    await create(
        client, "document_chunks", organization, **fields, chunk_index=0, entity_ids=topics
    )


async def replace(client: SurrealContentClient, new: str, old: str) -> None:
    """The link that a correction writes when it is saved."""
    link = lineage_edge_id("supersedes", ORG, new, old)
    await client.execute_query(
        "LET $new = (SELECT VALUE id FROM raw_captures WHERE uuid = $new_id)[0];"
        "LET $old = (SELECT VALUE id FROM raw_captures WHERE uuid = $old_id)[0];"
        "LET $link = type::record($ref);"
        "RELATE $new->$link->$old CONTENT { uuid: $uuid, organization_id: $org,"
        " raw_memory_id: $new_id, superseded_raw_memory_id: $old_id, source_id: 'diary', created_at: $at };",
        new_id=new,
        old_id=old,
        ref=lineage_record_ref("supersedes", link),
        uuid=link,
        org=ORG,
        at=LONG_AGO,
    )


async def fill(client: SurrealContentClient) -> None:
    """An organization with memories, an import and a page, and one with only a page."""
    for name in ("old", "newer", "newest"):
        await create(
            client,
            "raw_captures",
            ORG,
            uuid=name,
            principal_id="ada",
            source_id="diary",
            raw_content=name,
            # Of its two replacements a memory names only the last.
            metadata={
                "superseded_by_source_id": "newest",
                "correction_history": [{"action": "supersede", "superseded_by": "newest"}],
            }
            if name == "old"
            else {},
        )
    await replace(client, "newer", "old")
    await create(
        client, "source_imports", ORG, uuid="import", principal_id="ada", raw_memory_ids=["newer"]
    )
    await add_page(client, ORG, "lamp", "topic_lamp", "topic_desk")
    await add_page(client, PAGES_ONLY, "door", "topic_door")
    for organization in (ORG, PAGES_ONLY):
        await materialize_content_lineage(client, organization_id=organization)
    for table in LINKS:
        await client.execute_query(f"UPDATE {table} SET created_at = $at;", at=LONG_AGO)  # noqa: S608


async def links(client: SurrealContentClient) -> dict[str, list[dict[str, object]]]:
    """Each link with the rows that it leads to, which are gone if it leads nowhere."""
    return {
        table: await client.execute_query(
            "SELECT *, in.uuid AS start, out.uuid AS end OMIT id, in, out"  # noqa: S608
            f" FROM {table} ORDER BY uuid;"
        )
        for table in LINKS
    }


async def export(client: SurrealContentClient, monkeypatch, organization: str | None = ORG) -> dict:
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: client)
    payload = await content_archive.export_content_archive_payload(organization)
    return json.loads(json.dumps(payload, default=str))


async def restore(client: SurrealContentClient, payload: dict, monkeypatch, *, clean: bool = False):
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: client)
    return await content_archive.restore_content_archive_payload(
        payload, clean=clean, global_scope=payload["organization_id"] is None
    )


@pytest.mark.parametrize("clean", [False, True], ids=["merge", "clean"])
@pytest.mark.parametrize("target", ["another server", "the same server"])
async def test_a_backup_of_a_server_is_restored_with_its_links(
    stores, monkeypatch, target: str, clean: bool
) -> None:
    source, other = stores
    await fill(source)
    before = await links(source)
    assert {table: len(rows) for table, rows in before.items()} == {
        "derived_from": 1,
        "chunk_of": 2,
        "supersedes": 2,
        "extracted_into": 3,
    }
    assert all(link["start"] and link["end"] for rows in before.values() for link in rows)
    payload = await export(source, monkeypatch, None)

    destination = other if target == "another server" else source
    for _ in range(2):
        result = await restore(destination, payload, monkeypatch, clean=clean)

        assert result.success, result.errors
        assert await links(destination) == before
        for table in ("raw_captures", "source_imports", "crawled_documents", "document_chunks"):
            query = f"SELECT VALUE uuid FROM {table} ORDER BY uuid;"  # noqa: S608
            assert await destination.execute_query(query) == await source.execute_query(query)


async def test_a_backup_leaves_links_alone_that_it_does_not_have(stores, monkeypatch) -> None:
    source, destination = stores
    await fill(source)
    payload = await export(source, monkeypatch)
    await add_page(destination, ORG, "window", "topic_window", "topic_lamp")
    await add_page(destination, PAGES_ONLY, "roof", "topic_roof")
    for organization in (ORG, PAGES_ONLY):
        await materialize_content_lineage(destination, organization_id=organization)
    # What an import left behind that stopped at the first link. Two organizations
    # can have an entity with the same id.
    await create(destination, "entity", PAGES_ONLY, uuid="topic_desk")
    others = await links(destination)

    result = await restore(destination, payload, monkeypatch)

    assert result.success, result.errors
    expected, found = await links(source), await links(destination)
    for table, rows in found.items():
        mine = [link for link in expected[table] if link["organization_id"] == ORG]
        assert rows == sorted([*mine, *others[table]], key=lambda link: str(link["uuid"]))
    names = await destination.execute_query("SELECT VALUE uuid FROM entity ORDER BY uuid;")
    assert names == ["topic_desk", "topic_lamp", "topic_roof", "topic_window"]


async def test_a_backup_with_many_links_is_restored_with_all_of_them(stores, monkeypatch) -> None:
    source, destination = stores
    await add_page(source, ORG, "lamp", "topic_lamp")
    for number in range(1, 300):
        passage = {"uuid": f"passage-{number}", "document_id": "page-lamp", "chunk_index": number}
        await create(source, "document_chunks", ORG, **passage)
    await materialize_content_lineage(source, organization_id=ORG, limit=1000)
    payload = await export(source, monkeypatch)

    result = await restore(destination, payload, monkeypatch)

    assert result.success, result.errors
    restored = await links(destination)
    assert len(restored["chunk_of"]) == 300
    assert restored == await links(source)


async def test_a_link_without_one_of_its_ends_is_left_out(stores, monkeypatch) -> None:
    source, destination = stores
    await fill(source)
    await source.execute_query("DELETE crawled_documents WHERE organization_id = $org;", org=ORG)
    payload = await export(source, monkeypatch)
    payload["tables"]["chunk_of"] = [
        {
            "uuid": "gone",
            "organization_id": ORG,
            "chunk_id": "passage-lamp",
            "document_id": "page-lamp",
        }
    ]

    result = await restore(destination, payload, monkeypatch)

    assert result.success, result.errors
    assert (await links(destination))["chunk_of"] == []


async def test_a_restore_that_fails_at_its_links_says_so_and_can_be_repeated(
    stores, monkeypatch
) -> None:
    source, destination = stores
    await fill(source)
    payload = await export(source, monkeypatch, None)
    write = content_lineage.restore_content_links

    async def fails(*_: object, **__: object) -> None:
        raise TimeoutError("the database is busy")

    monkeypatch.setattr(content_lineage, "restore_content_links", fails)
    result = await restore(destination, payload, monkeypatch)
    assert not result.success
    assert "the database is busy" in result.errors[0]
    marked = "SELECT VALUE uuid FROM raw_captures WHERE correction_due_at != NONE ORDER BY uuid;"
    assert await destination.execute_query(marked) == ["old"]

    monkeypatch.setattr(content_lineage, "restore_content_links", write)
    result = await restore(destination, payload, monkeypatch)
    assert result.success, result.errors
    assert await links(destination) == await links(source)


def test_every_link_table_is_restored_as_links() -> None:
    schema = "\n".join(value for value in vars(content_schema).values() if isinstance(value, str))
    declared = set(re.findall(r"DEFINE TABLE (?:\w+ )*?(\w+) SCHEMAFULL TYPE RELATION", schema))
    assert declared == content_archive._CONTENT_RELATION_ARCHIVE_TABLES == set(LINKS)
    assert declared == set(content_lineage._LINK_ENDS)
