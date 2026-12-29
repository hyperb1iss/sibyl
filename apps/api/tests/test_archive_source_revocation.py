"""Older public archives cannot undo newer source visibility decisions.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on the
server SIBYL_SURREAL_URL names. Recall picks its SurrealQL dialect from the
configured URL, so each case points the settings at the engine it opened.
"""

import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.config import settings
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.surreal_content import recall_raw_memory, remember_raw_memory


def engine_url(engine: str) -> str:
    if engine == "embedded":
        return "memory://"
    if os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1":
        pytest.skip("live SurrealDB tests are disabled")
    url = os.environ.get("SIBYL_SURREAL_URL", "")
    if not url or is_embedded_surreal_url(url):
        pytest.skip("live SurrealDB tests require SIBYL_SURREAL_URL to point at a server")
    return url


def _credentials(url: str) -> dict[str, str]:
    if is_embedded_surreal_url(url):
        return {}
    return {
        "username": os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
        "password": os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
    }


@pytest.fixture(params=["embedded", "live"])
def url(request, monkeypatch):
    url = engine_url(request.param)
    monkeypatch.setattr(settings, "surreal_url", url)
    return url


@pytest.fixture
async def open_store(url, monkeypatch):
    """Open content stores on the engine under test and make one the active store."""
    opened = []

    async def open_one():
        client = SurrealContentClient(
            url=url, namespace=f"verify_revocation_{uuid4().hex}", **_credentials(url)
        )
        opened.append((client, client.close))
        await bootstrap_content_schema(client)
        monkeypatch.setattr(client, "close", AsyncMock())
        monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: client)

        @asynccontextmanager
        async def session():
            yield client

        monkeypatch.setattr("sibyl_core.services.content_client.surreal_content_client", session)
        return client

    try:
        yield open_one
    finally:
        for client, close in opened:
            if not is_embedded_surreal_url(url):
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
            await close()


@pytest.fixture
async def revocation_store(url, open_store, monkeypatch):
    org = str(uuid4())
    graph = SurrealGraphClient(
        group_id=org,
        url=url,
        namespace_prefix=f"verify_revocation_{uuid4().hex}_",
        **_credentials(url),
    )
    try:
        client = await open_store()
        await prepare_graph_schema(graph)
        runtime = GraphRuntime(
            client=graph,
            entity_manager=EntityManager(graph, group_id=org),
            relationship_manager=RelationshipManager(graph, group_id=org),
        )
        for path in (
            "sibyl_core.services.graph_runtime.get_surreal_graph_runtime",
            "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        ):
            monkeypatch.setattr(path, AsyncMock(return_value=runtime))
        monkeypatch.setattr(
            "sibyl_core.services.content_models.configured_raw_memory_embedding_provider",
            lambda: None,
        )
        yield client, org
    finally:
        if not is_embedded_surreal_url(url):
            await graph.execute_query(f"REMOVE NAMESPACE IF EXISTS {graph.namespace};")
        await graph.close()


async def capture(org, source_id="original"):
    return await remember_raw_memory(
        organization_id=org,
        principal_id="owner",
        source_id=source_id,
        raw_content="amethyst deployment evidence",
        embedding_provider=None,
    )


async def visible(org):
    return {
        row.id
        for row in await recall_raw_memory(
            organization_id=org,
            principal_id="owner",
            query="amethyst",
        )
    }


async def source_fingerprint(client, source_id):
    # A restore has the server look at every correction once more, and marks it for that.
    return await client.execute_query(
        "RETURN crypto::sha256(type::string({"
        "row: (SELECT * OMIT correction_due_at FROM raw_captures WHERE uuid=$source_id),"
        "state: (SELECT * FROM source_states WHERE source_id=$source_id)}));",
        source_id=source_id,
    )


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("action", ["hide", "delete", "supersede"])
async def test_public_restore_retains_newer_raw_revocation(revocation_store, clean, action):
    client, org = revocation_store
    source = await capture(org)
    replacement = await capture(org, "replacement")
    archive = await content_archive.export_content_archive_payload(org)
    await apply_memory_correction(
        organization_id=org,
        principal_id="owner",
        source_id=source.id,
        action=action,
        **({"replacement_source_id": replacement.id} if action == "supersede" else {}),
    )
    assert source.id not in await visible(org)
    before = await source_fingerprint(client, source.id)
    result = await content_archive.restore_content_archive_payload(archive, clean=clean)
    assert result.success, result.errors
    assert source.id not in await visible(org)
    assert await source_fingerprint(client, source.id) == before
    assert any(
        row["source_id"] == source.id and row["reason"] == "retained_source_revocation"
        for row in result.integrity_conflicts
    )


async def test_clean_omission_retains_tombstone_before_later_restore(revocation_store):
    client, org = revocation_store
    empty = await content_archive.export_content_archive_payload(org)
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    await apply_memory_correction(
        organization_id=org,
        principal_id="owner",
        source_id=source.id,
        action="hide",
    )
    result = await content_archive.restore_content_archive_payload(empty, clean=True)
    assert result.success, result.errors
    assert not await client.execute_query(
        "SELECT * FROM raw_captures WHERE uuid=$id;", id=source.id
    )
    state = await client.execute_query(
        "SELECT * FROM source_states WHERE source_id=$id;", id=source.id
    )
    assert state[0]["deleted"] is True
    before = await source_fingerprint(client, source.id)
    result = await content_archive.restore_content_archive_payload(archive, clean=True)
    assert result.success, result.errors
    assert source.id not in await visible(org)
    assert await source_fingerprint(client, source.id) == before
    assert any(row["reason"] == "retained_tombstone" for row in result.integrity_conflicts)


async def test_forward_archive_restores_explicitly_unhidden_source(revocation_store, open_store):
    _, org = revocation_store
    source = await capture(org)
    await apply_memory_correction(
        organization_id=org,
        principal_id="owner",
        source_id=source.id,
        action="hide",
    )
    hidden = await content_archive.export_content_archive_payload(org)
    await apply_memory_correction(
        organization_id=org,
        principal_id="owner",
        source_id=source.id,
        action="restore",
    )
    active = await content_archive.export_content_archive_payload(org)
    await open_store()
    result = await content_archive.restore_content_archive_payload(hidden, clean=True)
    assert result.success, result.errors
    assert source.id not in await visible(org)
    result = await content_archive.restore_content_archive_payload(active, clean=True)
    assert result.success, result.errors
    assert not result.integrity_conflicts
    assert source.id in await visible(org)


async def test_older_active_content_remains_restorable_with_same_audience(revocation_store):
    from sibyl_core.services.surreal_content import get_raw_memory

    _, org = revocation_store
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    await apply_memory_correction(
        organization_id=org,
        principal_id="owner",
        source_id=source.id,
        action="revise",
        revised_content="amethyst changed deployment",
    )
    result = await content_archive.restore_content_archive_payload(archive, clean=True)
    assert result.success, result.errors
    restored = await get_raw_memory(memory_id=source.id, organization_id=org)
    assert restored.raw_content == source.raw_content
    assert source.id in await visible(org)


async def test_older_archive_cannot_change_current_raw_owner(revocation_store):
    from dataclasses import replace

    from sibyl_core.services.content_raw_persistence import save_raw_memory
    from sibyl_core.services.surreal_content import get_raw_memory

    client, org = revocation_store
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    await save_raw_memory(replace(source, principal_id="other-owner"), embedding_provider=None)
    before = await source_fingerprint(client, source.id)
    result = await content_archive.restore_content_archive_payload(archive, clean=True)
    assert result.success, result.errors
    assert await source_fingerprint(client, source.id) == before
    assert source.id not in await visible(org)
    restored = await get_raw_memory(memory_id=source.id, organization_id=org)
    assert restored.principal_id == "other-owner"
    assert any(row["reason"] == "retained_source_authority" for row in result.integrity_conflicts)


async def stored_row(client, source_id):
    rows = await client.execute_query(
        "SELECT * OMIT id FROM raw_captures WHERE uuid=$id;", id=source_id
    )
    return rows[0]


EDITED = "tags = ['after'], review_state = 'promoted', metadata.topic = 'after'"
REVISED = "raw_content = 'amethyst revised since'"
# The entry of the capture got another text.
MARK = {"text_replaced_at": "2026-12-27T00:00:00+00:00", "text_replaced_by": "later"}
REPLACED = ", ".join(f"metadata.{key} = '{value}'" for key, value in MARK.items())


async def change(client, source_id, fields):
    await client.execute_query(
        f"UPDATE raw_captures SET {fields}, revision += 1 WHERE uuid=$id;",  # noqa: S608
        id=source_id,
    )


def mark_of(row):
    return {key: value for key, value in row["metadata"].items() if key in MARK}


async def test_clean_restore_brings_back_what_changed_beside_the_words(revocation_store):
    client, org = revocation_store
    source = await capture(org)
    other = await capture(org, "other")
    archive = await content_archive.export_content_archive_payload(org)
    before = await stored_row(client, source.id)
    await change(client, source.id, EDITED)
    changed = await stored_row(client, source.id)
    untouched = await source_fingerprint(client, other.id)

    result = await content_archive.restore_content_archive_payload(archive, clean=True)

    assert result.success, result.errors
    assert not result.integrity_conflicts
    restored = await stored_row(client, source.id)
    assert restored == {**before, "revision": changed["revision"] + 1}
    assert await source_fingerprint(client, other.id) == untouched
    first = await source_fingerprint(client, source.id)

    result = await content_archive.restore_content_archive_payload(archive, clean=True)

    assert result.success, result.errors
    assert await source_fingerprint(client, source.id) == first


@pytest.mark.parametrize("clean", [False, True])
async def test_restore_leaves_the_mark_of_a_replaced_text(revocation_store, clean):
    client, org = revocation_store
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    await change(client, source.id, REPLACED)
    before = await source_fingerprint(client, source.id)

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    assert not result.integrity_conflicts
    assert await source_fingerprint(client, source.id) == before


@pytest.mark.parametrize(
    ("why", "clean"),
    [
        ("edited", True),
        ("newer text", False),
        ("newer text", True),
        ("another history", False),
        ("another history", True),
    ],
)
async def test_a_capture_that_is_written_keeps_the_mark_of_a_replaced_text(
    revocation_store, open_store, why, clean
):
    client, org = revocation_store
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    if why == "newer text":
        older = archive
        await change(client, source.id, REVISED)
        archive = await content_archive.export_content_archive_payload(org)
    expected = await stored_row(client, source.id)
    if why != "edited":
        client = await open_store()
    if why == "newer text":
        result = await content_archive.restore_content_archive_payload(older)
        assert result.success, result.errors
    elif why == "another history":
        await client.execute_query("CREATE raw_captures CONTENT $row;", row=expected)
    await change(client, source.id, REPLACED if why == "newer text" else f"{EDITED}, {REPLACED}")

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    restored = await stored_row(client, source.id)
    assert mark_of(restored) == MARK
    for key in ("raw_content", "tags", "review_state"):
        assert restored[key] == expected[key]


@pytest.mark.parametrize("clean", [False, True])
async def test_clean_restore_brings_a_mark_that_only_the_archive_has(revocation_store, clean):
    client, org = revocation_store
    source = await capture(org)
    await change(client, source.id, REPLACED)
    archive = await content_archive.export_content_archive_payload(org)
    await change(client, source.id, ", ".join(f"metadata.{key} = NONE" for key in MARK))
    assert mark_of(await stored_row(client, source.id)) == {}

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    assert mark_of(await stored_row(client, source.id)) == (MARK if clean else {})


async def test_merge_leaves_a_changed_capture_as_it_is(revocation_store):
    client, org = revocation_store
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    await change(client, source.id, EDITED)
    before = await source_fingerprint(client, source.id)

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    assert await source_fingerprint(client, source.id) == before


async def test_merge_leaves_a_newer_text_and_says_so(revocation_store):
    client, org = revocation_store
    source = await capture(org)
    archive = await content_archive.export_content_archive_payload(org)
    await change(client, source.id, REVISED)
    before = await source_fingerprint(client, source.id)

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    assert await source_fingerprint(client, source.id) == before
    assert result.integrity_conflicts == [
        {
            "organization_id": org,
            "source_id": source.id,
            "reason": "existing_source_preserved",
        }
    ]

    result = await content_archive.restore_content_archive_payload(archive, clean=True)

    assert result.success, result.errors
    restored = await stored_row(client, source.id)
    assert restored["raw_content"] == source.raw_content


async def test_merge_takes_a_newer_text_from_the_archive(revocation_store, open_store):
    client, org = revocation_store
    source = await capture(org)
    older = await content_archive.export_content_archive_payload(org)
    await change(client, source.id, REVISED)
    newer = await content_archive.export_content_archive_payload(org)
    other = await open_store()
    result = await content_archive.restore_content_archive_payload(older)
    assert result.success, result.errors

    result = await content_archive.restore_content_archive_payload(newer)

    assert result.success, result.errors
    assert not result.integrity_conflicts
    assert (await stored_row(other, source.id))["raw_content"] == "amethyst revised since"
