"""An archive of several organizations has what the archives of each of them have together.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

import hashlib

import pytest

from sibyl_core.memory_pipeline.observations import (
    SourceIdentity,
    SourceKind,
    SourceObservation,
)
from sibyl_core.migrate.archive_stream import PageReader
from sibyl_core.migrate.source_integrity import validate_integrity_archive
from sibyl_core.services import content_client
from sibyl_core.services.memory_derivations import raw_derivation_record
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.source_archive_store import (
    export_source_integrity,
    read_source_archive_snapshot,
)
from sibyl_core.services.surreal_content import remember_raw_memory
from tests.test_reflection_identity import content_store as content_store

FIRST, SECOND, OTHER = "org-a", "org-b", "org-c"
SECTIONS = ("source_rows", "source_states", "derivations")


@pytest.fixture(params=["embedded", "live"])
def store(request) -> None:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    request.getfixturevalue("content_store")


async def seed(client, organization: str) -> None:
    """A memory that stays, one that was derived from others, and one that was deleted."""
    stays, derived, deleted = [
        await remember_raw_memory(
            organization_id=organization,
            principal_id="owner",
            source_id=words,
            raw_content=words,
            embedding_provider=None,
        )
        for words in ("stays", "derived", "deleted")
    ]
    await client.execute_query(
        "CREATE memory_derivations CONTENT $derivations;",
        derivations=raw_derivation_record(
            derived,
            [
                SourceObservation(
                    source=SourceIdentity(organization, SourceKind.RAW_CAPTURE, stays.id),
                    generation=1,
                    content_sha256=hashlib.sha256(stays.raw_content.encode()).hexdigest(),
                    revision=stays.revision,
                    durable=True,
                )
            ],
            SourceReadAuthority(principal_id="owner", projects=frozenset()),
        ),
    )
    await client.execute_query("DELETE raw_captures WHERE uuid = $uuid;", uuid=deleted.id)


async def test_several_organizations_are_read_like_one_after_the_other(store) -> None:
    async def read(organizations):
        snapshot = await read_source_archive_snapshot(
            client.execute_query, kind=SourceKind.RAW_CAPTURE, organizations=organizations
        )
        return {name: snapshot[name] for name in SECTIONS}

    async with content_client.surreal_content_client() as client:
        for organization in (SECOND, OTHER, FIRST):
            await seed(client, organization)
        first, second, other = [await read([one]) for one in (FIRST, SECOND, OTHER)]
        assert {name: len(rows) for name, rows in first.items()} == {
            "source_rows": 2,
            "source_states": 3,
            "derivations": 1,
        }

        both = await read([SECOND, FIRST, SECOND])
        assert both == {name: first[name] + second[name] for name in SECTIONS}
        assert await read(None) == {name: both[name] + other[name] for name in SECTIONS}

        exported = await export_source_integrity(
            client.execute_query, kind=SourceKind.RAW_CAPTURE, organizations=[FIRST, SECOND]
        )
        rows, states, derivations = validate_integrity_archive(
            exported, kind=SourceKind.RAW_CAPTURE, organizations=[FIRST, SECOND]
        )
        assert (len(rows), len(states), len(derivations)) == (4, 6, 2)

        # A server's backup reads the same rows a page at a time.
        pages = PageReader(client.execute_query, page_size=2)
        for table, kind_column, id_column, name in (
            ("source_states", "source_kind", "source_id", "source_states"),
            ("memory_derivations", "target_kind", "target_id", "derivations"),
        ):
            paged = await pages.read_all(
                table,
                fields="*",
                where=f"organization_id IN $organizations AND {kind_column} = $kind",
                params={"organizations": [FIRST, SECOND], "kind": "raw_capture"},
            )
            assert sorted((row["organization_id"], row[id_column]) for row in paged) == [
                (row["organization_id"], row[id_column]) for row in both[name]
            ]
