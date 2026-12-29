"""Time-boxed captures retire through the correction path once their expiry passes."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.reflection import memory_lifecycle_from_metadata
from sibyl_core.services import memory_correction, surreal_content
from sibyl_core.services.content_models import RawMemory
from sibyl_core.services.graph_read_availability import available_graph_entities
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.memory_expiry import (
    CAPTURE_EXPIRED_AT_METADATA_KEY,
    CAPTURE_EXPIRES_AT_METADATA_KEY,
    capture_expiry_stamp,
    capture_ran_out,
    expire_due_captures,
    expiry_of_save,
    parse_capture_ttl,
    resolve_capture_expiry,
)
from sibyl_core.services.surreal_content import (
    get_raw_memory,
    recall_raw_memory,
    remember_raw_memory,
)
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
TEAM = "team-oncall"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("30m", timedelta(minutes=30)),
        ("2h", timedelta(hours=2)),
        ("1d", timedelta(days=1)),
        ("1h30m", timedelta(hours=1, minutes=30)),
        (" 2H ", timedelta(hours=2)),
        ("1w", timedelta(weeks=1)),
    ],
)
def test_ttl_parses_compact_durations(text: str, expected: timedelta) -> None:
    assert parse_capture_ttl(text) == expected


@pytest.mark.parametrize("text", ["", "2", "h", "2 hours", "-1h", "1.5h", "2h-", "tomorrow"])
def test_ttl_rejects_anything_else(text: str) -> None:
    with pytest.raises(ValueError, match="not a duration"):
        parse_capture_ttl(text)


def test_absurd_duration_is_a_value_error_not_an_overflow() -> None:
    with pytest.raises(ValueError, match="at most 30 days"):
        parse_capture_ttl("99999999999999d")
    with pytest.raises(ValueError, match="at most 30 days"):
        resolve_capture_expiry(expires_in="99999999999999d", now=NOW)


def test_expiry_resolves_from_duration_or_instant() -> None:
    assert resolve_capture_expiry(now=NOW) is None
    assert resolve_capture_expiry(expires_in="2h", now=NOW) == NOW + timedelta(hours=2)
    instant = datetime(2026, 10, 31, 9, 15, 42, 123456, tzinfo=UTC)
    assert resolve_capture_expiry(expires_at=instant, now=NOW) == instant.replace(microsecond=0)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"expires_in": "30s"}, "at least one minute"),
        ({"expires_in": "31d"}, "at most 30 days"),
        ({"expires_at": NOW - timedelta(hours=1)}, "at least one minute"),
        ({"expires_at": datetime(2026, 11, 1)}, "timezone"),
        ({"expires_in": "1h", "expires_at": NOW + timedelta(hours=1)}, "not both"),
    ],
)
def test_expiry_rejects_nonsense(kwargs: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        resolve_capture_expiry(now=NOW, **kwargs)


@pytest.mark.parametrize(
    ("stored", "asked", "ends"),
    [
        (timedelta(hours=2), {}, timedelta(hours=2)),
        (timedelta(hours=2), {"expires_in": "3h"}, timedelta(hours=3)),
        (timedelta(hours=2), {"expires_in": "never"}, None),
        (timedelta(hours=2), {"expires_in": " Never "}, None),
        (timedelta(seconds=59), {}, None),
        (timedelta(0), {}, None),
        (None, {}, None),
        (None, {"expires_in": "never"}, None),
    ],
)
async def test_a_save_that_names_no_end_keeps_the_stored_one(
    content_store, stored: timedelta | None, asked: dict, ends: timedelta | None
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    memory = await remember_raw_memory(
        organization_id="org-expiry",
        principal_id="user-1",
        source_id="mcp",
        raw_content="Nobody deploys until six.",
        expires_at=None if stored is None else now + stored,
    )
    # The date on the entry is one that its text had once.
    entry = Entity(
        id="freeze",
        entity_type=EntityType.DECISION,
        name="Freeze",
        metadata={
            "raw_memory_id": memory.id,
            CAPTURE_EXPIRES_AT_METADATA_KEY: capture_expiry_stamp(now + timedelta(days=1)),
        },
    )

    async def end_of(edited: Entity | None) -> datetime | None:
        return await expiry_of_save(edited, organization_id="org-expiry", now=now, **asked)

    assert await end_of(entry) == (None if ends is None else now + ends)
    unnamed = None if "expires_in" not in asked or ends is None else now + ends
    assert await end_of(None) == unnamed
    assert await end_of(entry.model_copy(update={"metadata": {}})) == unnamed


async def test_stamp_is_server_owned(content_store) -> None:
    forged = await remember_raw_memory(
        organization_id="org-expiry",
        principal_id="user_a",
        source_id="forged",
        raw_content="Caller tries to schedule its own expiry.",
        embedding_provider=None,
        metadata={CAPTURE_EXPIRES_AT_METADATA_KEY: "2099-01-01T00:00:00Z"},
    )
    assert CAPTURE_EXPIRES_AT_METADATA_KEY not in forged.metadata

    expires_at = NOW + timedelta(hours=2)
    stamped = await remember_raw_memory(
        organization_id="org-expiry",
        principal_id="user_a",
        source_id="stamped",
        raw_content="Validated expiry wins over a forged one.",
        embedding_provider=None,
        metadata={CAPTURE_EXPIRES_AT_METADATA_KEY: "2099-01-01T00:00:00Z"},
        expires_at=expires_at,
    )
    assert stamped.metadata[CAPTURE_EXPIRES_AT_METADATA_KEY] == "2026-10-30T14:00:00Z"


async def _team_notice(runtime, monkeypatch, *, expires_at: datetime, text: str):
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(return_value=runtime),
    )
    memory = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="oncall-agent",
        source_id=f"incident:{text}",
        raw_content=text,
        memory_scope="team",
        scope_key=TEAM,
        embedding_provider=None,
        expires_at=expires_at,
    )
    note = Entity(
        id=f"note-{memory.id}",
        name="Active incident",
        content=text,
        entity_type=EntityType.NOTE,
        metadata={
            "raw_memory_id": memory.id,
            "raw_source_id": memory.source_id,
            "memory_scope": "team",
            "scope_key": TEAM,
            "principal_id": "oncall-agent",
        },
    )
    await runtime.entity_manager.create_direct(note, generate_embedding=False)
    return memory, note


async def _team_recall(runtime, query: str) -> list[str]:
    rows = await recall_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="teammate",
        query=query,
        memory_scope="team",
        scope_key=TEAM,
    )
    return [row.id for row in rows]


async def test_expired_team_notice_leaves_graph_reads_and_recall(
    runtime, content_store, monkeypatch
) -> None:
    group = runtime.client.group_id
    expired, expired_note = await _team_notice(
        runtime, monkeypatch, expires_at=NOW + timedelta(hours=1), text="checkout is down"
    )
    live, live_note = await _team_notice(
        runtime, monkeypatch, expires_at=NOW + timedelta(hours=5), text="checkout deploy freeze"
    )
    both = [expired_note.id, live_note.id]
    assert set(await available_graph_entities(group, both, runtime=runtime)) == set(both)
    assert expired.id in await _team_recall(runtime, "checkout")

    result = await expire_due_captures(now=NOW + timedelta(hours=2))

    assert [item.memory.id for item in result.expired] == [expired.id]
    assert result.expired[0].corrected
    assert set(await available_graph_entities(group, both, runtime=runtime)) == {live_note.id}
    recalled = await _team_recall(runtime, "checkout")
    assert expired.id not in recalled
    assert live.id in recalled

    stored = await get_raw_memory(organization_id=group, memory_id=expired.id)
    assert stored is not None
    lifecycle = memory_lifecycle_from_metadata(
        stored.metadata, source_id=stored.id, review_state=stored.review_state
    )
    assert (str(lifecycle.state), lifecycle.action, lifecycle.reason) == (
        "contested",
        "mark_stale",
        "expired",
    )
    assert stored.metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY) is None
    assert stored.metadata[CAPTURE_EXPIRED_AT_METADATA_KEY] == "2026-10-30T13:00:00Z"
    history = stored.metadata["correction_history"]
    assert [entry["reason"] for entry in history] == ["expired"]

    # A handled capture has left the due range, so the next tick is a no-op.
    again = await expire_due_captures(now=NOW + timedelta(hours=2))
    assert again.expired == []


async def test_resolved_early_notice_is_not_corrected_twice(
    runtime, content_store, monkeypatch
) -> None:
    group = runtime.client.group_id
    memory, note = await _team_notice(
        runtime, monkeypatch, expires_at=NOW + timedelta(hours=1), text="payments degraded"
    )
    resolved = await apply_memory_correction(
        organization_id=group,
        source_id=memory.id,
        principal_id="teammate",
        action="stale",
        reason="resolved",
        accessible_projects=(),
        accessible_teams=(TEAM,),
    )
    assert resolved.applied
    assert note.id not in await available_graph_entities(group, [note.id], runtime=runtime)

    result = await expire_due_captures(now=NOW + timedelta(hours=2))

    assert result.already_retired == 1
    assert [item.corrected for item in result.expired] == [False]
    stored = await get_raw_memory(organization_id=group, memory_id=memory.id)
    assert stored is not None
    assert [entry["reason"] for entry in stored.metadata["correction_history"]] == ["resolved"]
    assert stored.metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY) is None
    assert stored.metadata.get(CAPTURE_EXPIRED_AT_METADATA_KEY) is None


def _corrected(action: str, reason: str = "seen since") -> dict[str, str]:
    return {"action": action, "reason": reason}


@pytest.mark.parametrize(
    ("history", "ran_out"),
    [
        ([_corrected("mark_stale", "expired")], True),
        ([_corrected("mark_stale")], False),
        ([], False),
        ([_corrected("mark_stale", "expired"), _corrected("restore")], False),
        ([_corrected("mark_stale", "expired"), _corrected("restore"), _corrected("hide")], False),
        ([_corrected("mark_stale", "expired"), _corrected("hide")], True),
    ],
)
def test_a_stamp_alone_does_not_say_that_a_capture_ran_out(history, ran_out) -> None:
    """Earlier sweeps stamped captures that somebody had retired, and restoring one kept the stamp."""
    stamped = {CAPTURE_EXPIRED_AT_METADATA_KEY: "2026-10-30T13:00:00Z"}
    assert capture_ran_out({**stamped, "correction_history": history}) is ran_out
    assert not capture_ran_out({"correction_history": history})


async def test_restore_after_expiry_keeps_the_notice_live(
    runtime, content_store, monkeypatch
) -> None:
    group = runtime.client.group_id
    memory, note = await _team_notice(
        runtime, monkeypatch, expires_at=NOW + timedelta(hours=1), text="search index rebuild"
    )
    await expire_due_captures(now=NOW + timedelta(hours=2))
    restored = await apply_memory_correction(
        organization_id=group,
        source_id=memory.id,
        principal_id="oncall-agent",
        action="restore",
        reason="still happening",
        accessible_projects=(),
        accessible_teams=(TEAM,),
    )
    assert restored.applied

    result = await expire_due_captures(now=NOW + timedelta(hours=3))

    assert result.expired == []
    assert note.id in await available_graph_entities(group, [note.id], runtime=runtime)
    stored = await get_raw_memory(organization_id=group, memory_id=memory.id)
    assert stored is not None
    assert stored.metadata.get(CAPTURE_EXPIRED_AT_METADATA_KEY) is None


async def test_capture_not_yet_due_is_untouched(runtime, content_store, monkeypatch) -> None:
    memory, _note = await _team_notice(
        runtime, monkeypatch, expires_at=NOW + timedelta(hours=1), text="queue backlog"
    )
    plain = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="oncall-agent",
        source_id="plain",
        raw_content="A capture with no expiry at all.",
        embedding_provider=None,
    )

    result = await expire_due_captures(now=NOW + timedelta(minutes=59))

    assert result.expired == []
    for row_id in (memory.id, plain.id):
        stored = await get_raw_memory(organization_id=runtime.client.group_id, memory_id=row_id)
        assert stored is not None
        assert "correction_history" not in stored.metadata


def test_stamp_format_orders_as_time() -> None:
    earlier = capture_expiry_stamp(NOW)
    later = capture_expiry_stamp(NOW + timedelta(seconds=1))
    assert earlier < later
    assert earlier == "2026-10-30T12:00:00Z"


async def test_a_notice_whose_revision_cannot_be_read_still_expires_later(
    runtime, content_store, monkeypatch
) -> None:
    group = runtime.client.group_id
    memory, note = await _team_notice(
        runtime, monkeypatch, expires_at=NOW + timedelta(hours=1), text="registry read-only"
    )

    async def load_without_revision(**kwargs) -> RawMemory | None:
        loaded = await get_raw_memory(**kwargs)
        return loaded and replace(loaded, observed_revision=None)

    with monkeypatch.context() as unreadable:
        for module in (surreal_content, memory_correction):
            unreadable.setattr(module, "get_raw_memory", load_without_revision)
        held = await expire_due_captures(now=NOW + timedelta(hours=2))

    assert (held.refused, held.failed) == (1, 0)
    stored = await get_raw_memory(organization_id=group, memory_id=memory.id)
    assert stored is not None
    assert stored.metadata[CAPTURE_EXPIRES_AT_METADATA_KEY] == "2026-10-30T13:00:00Z"

    result = await expire_due_captures(now=NOW + timedelta(hours=2))

    assert [item.corrected for item in result.expired] == [True]
    assert await available_graph_entities(group, [note.id], runtime=runtime) == {}


def test_pack_marks_only_a_notice_that_is_still_running() -> None:
    from sibyl_core.models.context import (
        ContextFacet,
        ContextIntent,
        ContextItem,
        ContextPack,
        ContextSection,
    )
    from sibyl_core.tools.context import _lean_item_metadata
    from sibyl_core.tools.context_rendering import render_context_pack

    def item(item_id: str, metadata: dict) -> ContextItem:
        return ContextItem(
            id=item_id,
            type="raw_memory",
            name=f"Notice {item_id}",
            content="Checkout is down; hold every deploy.",
            score=1.0,
            facet=ContextFacet.RECENT_MEMORY,
            reason="matched",
            metadata=_lean_item_metadata(metadata),
        )

    deadline = capture_expiry_stamp(datetime.now(UTC) + timedelta(hours=2))
    pack = ContextPack(
        goal="checkout",
        intent=ContextIntent.BUILD,
        query="checkout",
        domain=None,
        project=None,
        sections=[
            ContextSection(
                facet=ContextFacet.RECENT_MEMORY,
                title="Recent Memory",
                items=[
                    item("live", {CAPTURE_EXPIRES_AT_METADATA_KEY: deadline}),
                    item("restored", {CAPTURE_EXPIRES_AT_METADATA_KEY: "2026-10-30T14:00:00Z"}),
                    item("history", {CAPTURE_EXPIRES_AT_METADATA_KEY: None}),
                ],
            )
        ],
        total_items=3,
    )

    lines = render_context_pack(pack).markdown.splitlines()
    live = next(line for line in lines if "Notice live" in line)
    assert f"_expires={deadline}_" in live
    for name in ("restored", "history"):
        assert "expires=" not in next(line for line in lines if f"Notice {name}" in line)
