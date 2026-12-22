"""A new worker can finish one obligation without settling its siblings."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.services import content_client, continuity

SCOPE = ("org", "project", "repo#42")
THREAD = "https://chat.example/123"
REPORT = "https://sibyl.example/a/123/1"


@pytest.fixture(autouse=True)
async def store(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    client = SurrealContentClient(url="memory://", namespace=f"attention_{uuid4().hex}")

    @asynccontextmanager
    async def session() -> AsyncIterator[SurrealContentClient]:
        yield client

    monkeypatch.setattr(content_client, "surreal_content_client", session)
    try:
        await bootstrap_content_schema(client)
        yield
    finally:
        await client.close()


async def test_continuity_handoff() -> None:
    first = await continuity.track_subject(*SCOPE, "A", THREAD)
    assert first["version"] == 1
    repeat = await continuity.track_subject(*SCOPE, "A", THREAD)
    assert repeat["version"] == 1
    reasons = [
        ("review", "retry failure", "fixed", "nova", "alice"),
        ("release", "enable retries", "staged", "operator", "bob"),
    ]
    await asyncio.gather(*(continuity.add_reason(*SCOPE, "A", *reason) for reason in reasons))
    current = await continuity.add_reason(*SCOPE, "A", *reasons[0])
    assert len(current["reasons"]) == 2
    with pytest.raises(continuity.ContinuityConflict, match="reason_id_conflict"):
        await continuity.add_reason(*SCOPE, "A", "review", "changed", "fixed", "nova", "bob")
    with pytest.raises(continuity.ContinuityConflict, match="stale_revision"):
        await continuity.track_subject(*SCOPE, "B", THREAD)
    await continuity.track_subject(*SCOPE, "B", THREAD, expected_revision="A")
    with pytest.raises(continuity.ContinuityConflict, match="stale_revision"):
        await continuity.settle_reason(*SCOPE, "A", "review", REPORT, "alice")
    with pytest.raises(continuity.ContinuityConflict, match="stale_revision"):
        await continuity.track_subject(*SCOPE, "A", THREAD, expected_revision="B")
    updated = await continuity.settle_reason(*SCOPE, "B", "review", REPORT, "bob")
    replay = await continuity.settle_reason(*SCOPE, "B", "review", REPORT, "alice")
    assert replay["version"] == updated["version"]
    with pytest.raises(continuity.ContinuityConflict, match="reason_already_settled"):
        await continuity.settle_reason(*SCOPE, "B", "review", THREAD, "bob")
    reread = await continuity.brief(*SCOPE)
    assert reread["revision"] == "B"
    indexed = {item["reason_id"]: item for item in reread["reasons"]}
    assert indexed["review"]["settled_by"] == "bob"
    assert indexed["review"]["settled_revision"] == "B"
    assert indexed["review"]["evidence_url"] == REPORT
    assert "settled_revision" not in indexed["release"]


async def test_continuity_reverse_lookup_and_isolation() -> None:
    with pytest.raises(continuity.ContinuityNotFound):
        await continuity.brief(*SCOPE)
    await continuity.track_subject(*SCOPE, "A", THREAD)
    await continuity.track_subject(*SCOPE, "A", REPORT)
    await continuity.track_subject("org", "project", "repo#43", "A", THREAD)
    await continuity.track_subject("org", "other", "repo#42", "B", THREAD)
    await continuity.track_subject("other", "project", "repo#42", "C", THREAD)
    both = await continuity.list_subjects("org", "project", THREAD)
    assert [row["subject"] for row in both] == ["repo#42", "repo#43"]
    assert both[0]["sources"] == [THREAD, REPORT]
    assert len(await continuity.list_subjects("org", "project", REPORT)) == 1
    assert len(await continuity.list_subjects("org", "project", after="repo#42")) == 1
    assert (await continuity.brief(*SCOPE))["revision"] == "A"
    with pytest.raises(continuity.ContinuityNotFound, match="reason_not_found"):
        await continuity.settle_reason(*SCOPE, "A", "missing", REPORT, "alice")
