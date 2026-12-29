"""`since` narrows a search by when an entry was created."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl_core.services import content_client, content_raw_recall
from sibyl_core.services.graph_runtime import get_surreal_graph_runtime
from sibyl_core.services.surreal_content import remember_raw_memory
from sibyl_core.tools.search import _matches_graph_filters, parse_since, search
from tests.test_reflection_identity import content_store as content_store

NOW = datetime(2026, 3, 15, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("since", "expected"),
    [
        (None, None),
        ("", None),
        ("24h", NOW - timedelta(hours=24)),
        ("7d", NOW - timedelta(days=7)),
        ("2W", NOW - timedelta(weeks=2)),
        # The web app's date picker sends a date with no time and no zone.
        ("2026-03-01", datetime(2026, 3, 1, tzinfo=UTC)),
        ("2026-03-01T06:00:00Z", datetime(2026, 3, 1, 6, tzinfo=UTC)),
        ("2026-03-01T06:00:00+02:00", datetime(2026, 3, 1, 4, tzinfo=UTC)),
    ],
)
def test_since_reads_an_age_or_a_date(since: str | None, expected: datetime | None) -> None:
    assert parse_since(since, now=NOW) == expected


@pytest.mark.parametrize("since", ["last week", "7", "7 days ago", "99999999999w"])
def test_since_refuses_what_it_cannot_read(since: str) -> None:
    """Ignoring it would answer a narrowed question with everything."""
    with pytest.raises(ValueError, match="since must be a date"):
        parse_since(since, now=NOW)


@pytest.mark.parametrize(
    ("created_at", "kept"),
    [
        ("2026-02-28T23:00:00Z", False),
        ("2026-03-02T00:00:00Z", True),
        (datetime(2026, 2, 28, tzinfo=UTC), False),
        (datetime(2026, 2, 28), False),
        (None, True),
    ],
)
def test_since_filters_graph_entities(created_at: object, kept: bool) -> None:
    entity = SimpleNamespace(
        id="decision_1",
        entity_type="decision",
        created_at=created_at,
        created_by="user_a",
        metadata={},
    )

    assert kept is _matches_graph_filters(
        entity,
        language=None,
        category=None,
        status=None,
        project=None,
        principal_id="user_a",
        allowed_memory_scope_keys=None,
        source=None,
        assignee=None,
        since_date=parse_since("2026-03-01"),
        accessible_projects=None,
    )


@pytest.mark.parametrize("lexical_fallback", [False, True])
async def test_since_filters_raw_memories_before_the_limit(
    content_store: object, monkeypatch: pytest.MonkeyPatch, lexical_fallback: bool
) -> None:
    monkeypatch.setattr(
        content_raw_recall, "raw_memory_query_embedding", AsyncMock(return_value=None)
    )
    if lexical_fallback:
        monkeypatch.setattr(
            content_raw_recall,
            "_recall_raw_memory_fulltext",
            AsyncMock(side_effect=RuntimeError("lexical fallback")),
        )
    org = str(uuid4())
    await get_surreal_graph_runtime(org)

    async def remember(text: str) -> str:
        memory = await remember_raw_memory(
            organization_id=org,
            principal_id="owner",
            source_id=str(uuid4()),
            raw_content=text,
            embedding_provider=None,
        )
        return memory.id

    recent = await remember("One telescope note among other words written this week")
    old = [await remember("telescope telescope telescope") for _ in range(3)]
    async with content_client.surreal_content_client() as client:
        await client.execute_query(
            "UPDATE raw_captures SET created_at = $then WHERE uuid IN $old",
            then=datetime.now(UTC) - timedelta(days=30),
            old=old,
        )

    async def found(since: str | None, limit: int) -> list[str]:
        response = await search(
            "telescope",
            since=since,
            limit=limit,
            organization_id=org,
            principal_id="owner",
            include_graph=False,
            include_documents=False,
            record_exposure=False,
        )
        return [result.id for result in response.results]

    assert await found("7d", limit=1) == [f"raw_memory:{recent}"]
    assert len(await found(None, limit=10)) == 4
