"""Native first-write ownership races and transaction-bound revisions."""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from surrealdb.connections.async_ws import AsyncWsSurrealConnection

from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.errors import EntityExistsError, EntityNotFoundError
from sibyl_core.models.entities import Entity, EntityType, Pattern
from sibyl_core.pytest_stores import ask
from sibyl_core.services import graph_write_authority as authority
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_write_authority import row_author, row_project
from tests.bookkeeping_writes import ENTITY_BOOKKEEPING_WRITES, project_activity


@pytest_asyncio.fixture
async def native_authority(tmp_path):
    url = os.environ.get("SIBYL_ARCHIVE_TEST_SURREAL_URL")
    if not url:
        pytest.skip("first-write races require independent native sockets")
    user = os.environ["SIBYL_ARCHIVE_TEST_SURREAL_USERNAME"]
    password = os.environ["SIBYL_ARCHIVE_TEST_SURREAL_PASSWORD"]
    org = str(uuid4())
    prefix = "native_migration_authority_root_"
    namespace = prefix + org.replace("-", "")
    registry = Path(
        os.environ.get("SIBYL_AUTHORITY_TEST_REGISTRY", str(tmp_path / "registry.jsonl"))
    )
    registry.parent.mkdir(parents=True, exist_ok=True)

    def record(phase):
        with registry.open("a") as stream:
            stream.write(json.dumps({"phase": phase, "namespace": namespace}) + "\n")

    record("registered")
    root = AsyncWsSurrealConnection(url)
    client = SurrealGraphClient(
        group_id=org,
        url=url,
        username=user,
        password=password,
        namespace_prefix=prefix,
        pool_size=4,
    )
    try:
        await root.connect()
        await root.signin({"username": user, "password": password})
        assert namespace not in (await ask(root, "INFO FOR ROOT;"))["namespaces"]
        await ask(root, "DEFINE NAMESPACE " + namespace + ";")
        await prepare_graph_schema(client)
        yield client, EntityManager(client, group_id=org), org
    finally:
        await client.close()
        if root.socket is not None:
            if namespace in (await ask(root, "INFO FOR ROOT;"))["namespaces"]:
                await ask(root, "REMOVE NAMESPACE " + namespace + ";")
            assert namespace not in (await ask(root, "INFO FOR ROOT;"))["namespaces"]
            record("absent")
        await root.close()


def entity(org, owner="alice", project="project", **metadata):
    return Entity(
        id="same-title",
        name="Same title",
        entity_type=EntityType.NOTE,
        content=owner + " body",
        description=owner + " description",
        organization_id=org,
        created_by=owner,
        metadata={"principal_id": owner, "project_id": project, **metadata},
    )


async def write_as(manager, row, principal_id, project_id):
    async def own_ids(read):
        stored = await read(row.id)
        if stored is not None and (
            row_author(stored) not in (None, principal_id) or row_project(stored) != project_id
        ):
            raise EntityExistsError("under another owner or project")
        return [row.id]

    [stored] = await manager.create_direct_bulk_authorized([row], own_ids=own_ids)
    return stored


@pytest.mark.asyncio
async def test_authorized_create_returns_exact_revision_and_allows_own_rewrite(native_authority):
    _, manager, org = native_authority
    first = await write_as(manager, entity(org), "alice", "project")
    second = await write_as(manager, entity(org, custom="kept"), "alice", "project")
    assert first.revision == 1 and second.revision == 2
    assert second.metadata["custom"] == "kept"
    assert (await manager.get(first.id)).revision == second.revision


@pytest.mark.asyncio
@pytest.mark.parametrize("owner,project", [("bob", "project"), ("alice", "elsewhere")])
async def test_authorized_create_refuses_foreign_owner_or_project(native_authority, owner, project):
    _, manager, org = native_authority
    await manager.create_direct(entity(org), generate_embedding=False)
    with pytest.raises(ValueError, match="another owner or project"):
        await write_as(manager, entity(org, owner, project), owner, project)
    stored = await manager.get("same-title")
    assert stored.content == "alice body" and stored.revision == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shares", [False, True])
async def test_authorized_create_preserves_legacy_private_owner_before_any_heal(
    native_authority, shares
):
    client, manager, org = native_authority
    legacy = entity(org, "service", memory_scope="private", scope_key="alice")
    legacy.metadata.pop("principal_id")
    await manager.create_direct(legacy, generate_embedding=False)
    await client.execute_query(
        "UPDATE entity SET attributes.metadata = $snapshot WHERE uuid=$uuid;",
        uuid=legacy.id,
        snapshot=json.dumps({"custom": "legacy"}),
    )
    before = await client.execute_query("SELECT * FROM entity WHERE uuid=$uuid;", uuid=legacy.id)
    with pytest.raises(ValueError, match="another owner"):
        await write_as(manager, entity(org, "bob"), "bob", "project")
    after = await client.execute_query("SELECT * FROM entity WHERE uuid=$uuid;", uuid=legacy.id)
    assert before == after
    scope = {} if shares else {"memory_scope": "private", "scope_key": "alice"}
    written = await write_as(manager, entity(org, "alice", **scope), "alice", "project")
    # Others don't get to read what the snapshot held, and alice hears of it.
    assert written.metadata.get("custom") == (None if shares else "legacy")
    assert written.left_out.get("custom") == ("legacy" if shares else None)
    assert "metadata" not in written.metadata


@pytest.mark.asyncio
async def test_two_first_authors_cannot_overwrite_each_other(native_authority, monkeypatch):
    _, manager, org = native_authority
    execute = authority.execute_graph_transaction
    ready = asyncio.Event()
    count = 0

    async def barrier(client, query, **params):
        nonlocal count
        result = await execute(client, query, **params)
        if "RETURN {rows:" in query:
            count += 1
            if count == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=10)
        return result

    monkeypatch.setattr(authority, "execute_graph_transaction", barrier)
    results = await asyncio.gather(
        *(write_as(manager, entity(org, owner), owner, "project") for owner in ("alice", "bob")),
        return_exceptions=True,
    )
    winners = [result for result in results if isinstance(result, Entity)]
    assert len(winners) == 1, results
    stored = await manager.get("same-title")
    assert stored.content == winners[0].content and stored.revision == 1
    assert stored.metadata["principal_id"] == winners[0].metadata["principal_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["edited", "edited unseen", "deleted and made again", "edited twice"]
)
async def test_a_decision_holds_only_for_the_row_it_was_made_on(native_authority, change):
    """Whatever a writer may do is decided on a stored row, and made again when that changes."""
    _, manager, org = native_authority

    def saying(text):
        return entity(org).model_copy(update={"content": text})

    await manager.create_direct(saying("first"), generate_embedding=False)
    changes = ["second", "third"] if change == "edited twice" else ["second"]
    # An edit of a counter shows in nothing but the revision.
    unseen = {"total_tasks": 5} if change == "edited unseen" else {}
    decided_on = []

    async def own_ids(read):
        stored = await read("same-title")
        decided_on.append((stored.content, stored.revision))
        if len(decided_on) <= len(changes):
            if change == "deleted and made again":
                await manager.delete(stored.id)
                await manager.create_direct(saying(changes[0]), generate_embedding=False)
            else:
                await manager.update(stored.id, unseen or {"content": changes[len(decided_on) - 1]})
        return [stored.id]

    [stored] = await manager.create_direct_bulk_authorized([saying("mine")], own_ids=own_ids)
    remade = change == "deleted and made again"
    revisions = [1, 1] if remade else range(1, len(changes) + 2)
    texts = ["first", "first"] if unseen else ["first", *changes]
    assert decided_on == list(zip(texts, revisions, strict=True))
    assert (stored.content, stored.revision) == ("mine", len(changes) + (1 if remade else 2))


@pytest.mark.asyncio
async def test_a_write_that_an_edit_in_between_rules_out_changes_nothing(native_authority):
    _, manager, org = native_authority
    await manager.create_direct(entity(org), generate_embedding=False)
    asked = 0

    async def own_ids(read):
        nonlocal asked
        asked += 1
        stored = await read("same-title")
        if stored.metadata.get("memory_scope") == "team":
            raise EntityExistsError("narrower than the stored row")
        await manager.update(stored.id, {"memory_scope": "team", "content": "for the team"})
        return [stored.id]

    with pytest.raises(EntityExistsError, match="narrower"):
        await manager.create_direct_bulk_authorized([entity(org)], own_ids=own_ids)
    assert asked == 2
    assert (await manager.get("same-title")).content == "for the team"


@pytest.mark.asyncio
async def test_one_refused_row_keeps_the_whole_batch_out(native_authority):
    _, manager, org = native_authority
    await manager.create_direct(entity(org), generate_embedding=False)
    other = entity(org, "bob").model_copy(update={"id": "other-title"})

    async def own_ids(read):
        await read(other.id)
        if row_author(await read("same-title")) != "bob":
            raise EntityExistsError("under another owner or project")
        return [other.id, "same-title"]

    with pytest.raises(EntityExistsError):
        await manager.create_direct_bulk_authorized([other, entity(org, "bob")], own_ids=own_ids)
    with pytest.raises(EntityNotFoundError):
        await manager.get(other.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ENTITY_BOOKKEEPING_WRITES)
async def test_a_decision_stands_beside_a_write_that_edits_nothing(native_authority, write):
    graph, manager, org = native_authority
    await manager.create_direct(entity(org), generate_embedding=False)
    landed = []

    async def own_ids(read):
        await read("same-title")
        await write(graph, "same-title")
        landed.extend(await graph.execute_query("SELECT * FROM entity;"))
        return ["same-title"]

    [rewritten] = await manager.create_direct_bulk_authorized(
        [entity(org, custom="kept")], own_ids=own_ids
    )
    assert rewritten.revision == 2 and rewritten.metadata["custom"] == "kept"
    [before] = landed
    [after] = await graph.execute_query("SELECT * FROM entity;")
    for kept in ("retrieval_count", "total_tasks", "probe_rehearsal"):
        assert (after["attributes"].get(kept) or 0) == (before["attributes"].get(kept) or 0)


@pytest.mark.asyncio
async def test_a_rewrite_folds_a_legacy_snapshot_under_what_landed(native_authority):
    graph, manager, org = native_authority
    await manager.create_direct(entity(org), generate_embedding=False)
    await graph.execute_query(
        "UPDATE entity SET attributes.metadata=$snapshot;",
        snapshot=json.dumps({"custom": "legacy", "total_tasks": 1}),
    )

    async def own_ids(read):
        await read("same-title")
        await project_activity(graph, "same-title")
        return ["same-title"]

    await manager.create_direct_bulk_authorized([entity(org)], own_ids=own_ids)
    [row] = await graph.execute_query("SELECT * FROM entity;")
    assert (row["attributes"]["custom"], row["attributes"]["total_tasks"]) == ("legacy", 3)
    assert row["attributes"].get("metadata") is None


@pytest.mark.asyncio
async def test_a_rewrite_leaves_alone_what_its_writer_did_not_name(native_authority):
    """A default of the model isn't something the writer said, and nor is ``unnamed``."""
    graph, manager, org = native_authority
    pattern = Pattern(**entity(org).model_dump(exclude={"entity_type"}), confidence=0.4)
    pattern.metadata["category"] = "network"
    await write_as(manager, pattern, "alice", "project")
    [before] = await graph.execute_query(
        "UPDATE entity SET name_embedding = $vector;", vector=[0.5] * EMBEDDING_DIM
    )

    again = Pattern(**entity(org).model_dump(exclude={"entity_type", "created_at"}))
    again.content = again.description = "Same title"
    again.metadata |= {"category": "", "runbook": "lanes.md"}
    again.unnamed = frozenset({"category", "content", "description"})
    stored = await write_as(manager, again, "alice", "project")

    [after] = await graph.execute_query("SELECT * FROM entity;")
    for kept in ("content", "description", "name_embedding", "created_at"):
        assert after[kept] == before[kept], kept
    assert (after["attributes"]["confidence"], after["attributes"]["category"]) == (0.4, "network")
    assert after["attributes"]["runbook"] == "lanes.md"
    assert (stored.content, stored.created_at) == ("alice body", before["created_at"])


@pytest.mark.asyncio
async def test_a_new_row_gets_what_its_writer_did_not_name(native_authority):
    graph, manager, org = native_authority
    pattern = Pattern(**entity(org).model_dump(exclude={"entity_type"}))
    pattern.metadata["category"] = "general"
    pattern.unnamed = frozenset({"category", "content"})
    await write_as(manager, pattern, "alice", "project")
    [row] = await graph.execute_query("SELECT * FROM entity;")
    assert (row["content"], row["attributes"]["category"]) == ("alice body", "general")
    assert row["attributes"]["confidence"] == pattern.confidence
